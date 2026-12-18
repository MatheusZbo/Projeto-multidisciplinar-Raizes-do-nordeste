"""Camada de API (Flask). Só traduz HTTP <-> casos de uso; não contém regra."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException

from raizes.application.checkout import CheckoutService
from raizes.application.conta import ContaService
from raizes.domain.erros import ErroDominio, NaoAutenticado, ValidacaoFalhou
from raizes.domain.modelos import StatusPedido as S
from raizes.infrastructure.auditoria import Auditoria
from raizes.infrastructure.pagamento_mock import GatewayPagamentoMock
from raizes.infrastructure.relogio import RelogioSistema
from raizes.infrastructure.repositorios import (PRODUTOS_DEMO, RepositorioClientes, RepositorioPedidos,
                                                RepositorioProdutos, RepositorioUnidades, criar_clientes_demo,
                                                criar_unidades_demo)
from raizes.infrastructure.seguranca import LimitadorTentativas, assinatura_webhook_valida, validar_token

log = logging.getLogger("raizes.api")

MENSAGENS_STATUS = {
    S.AGUARDANDO_PAGAMENTO: "Pedido criado. Seus itens ficam reservados por 10 minutos.",
    S.PAGO: "Pagamento aprovado! Seu pedido já foi enviado para a cozinha.",
    S.PAGAMENTO_RECUSADO: "Pagamento não aprovado pelo emissor. Tente outro cartão ou pague com Pix.",
    S.AGUARDANDO_CONFIRMACAO: "Estamos confirmando seu pagamento com a operadora. Você não será cobrado duas vezes.",
    S.CANCELADO: "Pedido cancelado.",
}
HTTP_POR_STATUS_PAGAMENTO = {S.PAGO: 200, S.AGUARDANDO_CONFIRMACAO: 202, S.PAGAMENTO_RECUSADO: 402}


def serializar(pedido) -> dict:
    return {
        "id": pedido.id, "unidade_id": pedido.unidade_id, "canal": pedido.canal.value, "status": pedido.status.value,
        "itens": [{"produto": i.produto_codigo, "nome": i.nome, "quantidade": i.quantidade,
                   "preco_unitario": f"{i.preco_unitario:.2f}", "subtotal": f"{i.subtotal:.2f}"} for i in pedido.itens],
        "total": f"{pedido.total:.2f}",
        "reserva_expira_em": pedido.reserva_expira_em.isoformat(timespec="seconds"),
        "horario_retirada": pedido.horario_retirada.isoformat(timespec="minutes") if pedido.horario_retirada else None,
        "pontos_creditados": pedido.pontos_creditados,
        "mensagem": MENSAGENS_STATUS.get(pedido.status, ""),
    }


def create_app(config: dict | None = None) -> Flask:
    cfg = {"SEGREDO_TOKEN": "dev-troque-em-producao", "SEGREDO_WEBHOOK": "whsec_demo",
           "RELOGIO": RelogioSistema(), "GATEWAY": None, "ESTOQUE_PADRAO": 50}
    cfg.update(config or {})
    relogio = cfg["RELOGIO"]
    gateway = cfg["GATEWAY"] or GatewayPagamentoMock()

    unidades = RepositorioUnidades(criar_unidades_demo(cfg["ESTOQUE_PADRAO"]))
    produtos = RepositorioProdutos(PRODUTOS_DEMO)
    pedidos = RepositorioPedidos()
    clientes = RepositorioClientes()
    criar_clientes_demo(clientes, relogio.agora().date())
    auditoria = Auditoria()

    ctx = SimpleNamespace(
        relogio=relogio, gateway=gateway, unidades=unidades, pedidos=pedidos, clientes=clientes, auditoria=auditoria,
        checkout=CheckoutService(unidades, produtos, pedidos, clientes, gateway, auditoria, relogio),
        conta=ContaService(clientes, pedidos, auditoria, relogio, LimitadorTentativas(), cfg["SEGREDO_TOKEN"]),
    )

    app = Flask(__name__)
    app.json.ensure_ascii = False
    app.extensions["raizes"] = ctx

    # ------------------------------------------------------------ helpers
    def ator_atual() -> dict | None:
        cabecalho = request.headers.get("Authorization", "")
        if not cabecalho:
            return None
        if not cabecalho.startswith("Bearer "):
            raise NaoAutenticado("Sessão inválida ou expirada. Entre novamente.", "TOKEN_INVALIDO")
        carga = validar_token(cabecalho[7:], cfg["SEGREDO_TOKEN"], relogio.agora())
        if carga is None:
            raise NaoAutenticado("Sessão inválida ou expirada. Entre novamente.", "TOKEN_INVALIDO")
        return carga

    def exigir_ator() -> dict:
        ator = ator_atual()
        if ator is None:
            raise NaoAutenticado("Entre na sua conta para continuar.")
        return ator

    def corpo() -> dict:
        dados = request.get_json(silent=True)
        if not isinstance(dados, dict):
            raise ValidacaoFalhou("O corpo da requisição deve ser um JSON válido.", "JSON_INVALIDO")
        return dados

    # ----------------------------------------------------- tratamento de erro
    @app.errorhandler(ErroDominio)
    def _erro_dominio(e: ErroDominio):
        return jsonify(codigo=e.codigo, mensagem=e.mensagem), e.http_status

    @app.errorhandler(Exception)
    def _erro_generico(e: Exception):
        if isinstance(e, HTTPException):
            return jsonify(codigo=f"HTTP_{e.code}", mensagem="Requisição não atendida."), e.code
        log.exception("erro inesperado")  # detalhe só no log interno, nunca na resposta (OWASP A10)
        return jsonify(codigo="ERRO_INTERNO", mensagem="Não foi possível concluir a operação. Tente novamente."), 500

    @app.after_request
    def _cabecalhos_seguranca(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    # -------------------------------------------------------------- rotas
    @app.get("/health")
    def health():
        return jsonify(status="ok")

    @app.post("/api/v1/auth/login")
    def login():
        dados = corpo()
        return jsonify(token=ctx.conta.login(dados.get("email"), dados.get("senha")))

    @app.post("/api/v1/clientes")
    def cadastrar():
        cliente = ctx.conta.cadastrar(corpo(), request.headers.get("X-Canal", "APP"))
        return jsonify(id=cliente.id, faixa_etaria=cliente.faixa_etaria,
                       consentimentos={f: c.concedido for f, c in cliente.consentimentos.items()}), 201

    @app.get("/api/v1/clientes/me/dados")
    def exportar():
        return jsonify(ctx.conta.exportar_dados(exigir_ator()["sub"]))

    @app.post("/api/v1/clientes/me/consentimentos")
    def consentir():
        dados = corpo()
        cliente = ctx.conta.atualizar_consentimento(exigir_ator()["sub"], dados.get("finalidade"),
                                                    dados.get("concedido"), request.headers.get("X-Canal", "APP"))
        return jsonify(consentimentos={f: c.concedido for f, c in cliente.consentimentos.items()})

    @app.delete("/api/v1/clientes/me")
    def excluir_conta():
        ctx.conta.anonimizar(exigir_ator()["sub"])
        return "", 204

    @app.get("/api/v1/unidades/<unidade_id>/cardapio")
    def cardapio(unidade_id):
        return jsonify(itens=ctx.checkout.cardapio(unidade_id, request.args.get("canal", "")))

    @app.post("/api/v1/pedidos")
    def criar_pedido():
        dados = corpo()
        pedido = ctx.checkout.criar_pedido(dados.get("unidade_id"), dados.get("canal"), dados.get("itens"),
                                           ator_atual(), dados.get("horario_retirada"))
        return jsonify(serializar(pedido)), 201

    @app.get("/api/v1/pedidos/<pedido_id>")
    def consultar(pedido_id):
        return jsonify(serializar(ctx.checkout.consultar(pedido_id, ator_atual())))

    @app.post("/api/v1/pedidos/<pedido_id>/pagamento")
    def pagar(pedido_id):
        dados = corpo()
        pedido = ctx.checkout.pagar(pedido_id, dados.get("meio"), dados.get("token_pagamento"), ator_atual())
        return jsonify(serializar(pedido)), HTTP_POR_STATUS_PAGAMENTO.get(pedido.status, 200)

    @app.post("/api/v1/pedidos/<pedido_id>/cancelamento")
    def cancelar(pedido_id):
        dados = request.get_json(silent=True) or {}
        pedido = ctx.checkout.cancelar(pedido_id, dados.get("motivo"), ator_atual())
        return jsonify(serializar(pedido))

    @app.post("/api/v1/webhooks/pagamento")
    def webhook():
        bruto = request.get_data()
        if not assinatura_webhook_valida(bruto, request.headers.get("X-Assinatura"), cfg["SEGREDO_WEBHOOK"]):
            ctx.auditoria.registrar("WEBHOOK_REJEITADO", "provedor", relogio.agora().isoformat(timespec="seconds"))
            raise NaoAutenticado("Assinatura do evento inválida.", "ASSINATURA_INVALIDA")
        try:
            evento = json.loads(bruto)
        except json.JSONDecodeError:
            evento = None
        if not isinstance(evento, dict):
            raise ValidacaoFalhou("Evento em formato inválido.", "EVENTO_INVALIDO")
        return jsonify(ctx.checkout.processar_webhook(evento))

    return app
