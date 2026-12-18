"""Caso de uso central: checkout multicanal (pedido + pagamento).

Feature escolhida para o plano de qualidade. Concentra as regras de maior
risco do negócio: disponibilidade por unidade, reserva de estoque, integração
com o provedor de pagamento externo e crédito de pontos de fidelidade.
"""
from __future__ import annotations

import threading
import uuid
from collections import defaultdict
from datetime import datetime, timedelta

from raizes.domain.erros import (AcessoNegado, Conflito, NaoAutenticado, NaoEncontrado,
                                 PagamentoIndisponivel, RegraNegocioViolada, ValidacaoFalhou)
from raizes.domain.fidelidade import calcular_pontos
from raizes.domain.modelos import (CANAIS_IDENTIFICADOS, Canal, ItemPedido, Papel, Pedido,
                                   produto_disponivel)
from raizes.domain.modelos import StatusPedido as S
from raizes.infrastructure.pagamento_mock import ProvedorIndisponivel, TimeoutProvedor

QTD_MAXIMA_POR_ITEM = 20
ITENS_DISTINTOS_MAX = 15
RESERVA_MINUTOS = 10
JANELA_RECONCILIACAO_MIN = 20
ANTECEDENCIA_PICKUP_MIN = 15
MEIOS_ONLINE = {"CARTAO", "PIX"}
EQUIPE = {Papel.ATENDENTE.value, Papel.GERENTE.value}
JA_PAGOS = {S.PAGO, S.EM_PREPARO, S.PRONTO, S.ENTREGUE}


class CheckoutService:
    def __init__(self, unidades, produtos, pedidos, clientes, gateway, auditoria, relogio):
        self.unidades = unidades
        self.produtos = produtos
        self.pedidos = pedidos
        self.clientes = clientes
        self.gateway = gateway
        self.auditoria = auditoria
        self.relogio = relogio
        self._locks = defaultdict(threading.Lock)
        self._guarda = threading.Lock()
        self._eventos_processados: set[str] = set()

    # ------------------------------------------------------------------ util
    def _lock_do_pedido(self, pedido_id: str) -> threading.Lock:
        with self._guarda:
            return self._locks[pedido_id]

    @staticmethod
    def _canal(canal_txt) -> Canal:
        try:
            return Canal(str(canal_txt).upper())
        except ValueError:
            raise ValidacaoFalhou("Canal inválido. Use APP, TOTEM, BALCAO, PICKUP ou WEB.", "CANAL_INVALIDO") from None

    @staticmethod
    def _canal_ativo(unidade, canal: Canal) -> None:
        if canal not in unidade.canais_ativos:
            raise RegraNegocioViolada(f"A unidade {unidade.nome} não atende pelo canal {canal.value}.", "CANAL_INDISPONIVEL")

    def _agora_iso(self) -> str:
        return self.relogio.agora().isoformat(timespec="seconds")

    # -------------------------------------------------------------- cardápio
    def cardapio(self, unidade_id: str, canal_txt: str) -> list[dict]:
        canal = self._canal(canal_txt)
        unidade = self.unidades.obter(unidade_id)
        self._canal_ativo(unidade, canal)
        hoje = self.relogio.agora().date()
        return [
            {"codigo": p.codigo, "nome": p.nome, "preco": f"{p.preco:.2f}",
             "esgotado": unidade.estoque.get(p.codigo, 0) <= 0}
            for p in self.produtos.todos() if produto_disponivel(p, unidade, hoje)
        ]

    # ---------------------------------------------------------------- pedido
    @staticmethod
    def _validar_itens(itens) -> dict[str, int]:
        if not isinstance(itens, list) or not itens:
            raise ValidacaoFalhou("O pedido precisa ter pelo menos um item.", "PEDIDO_VAZIO")
        linhas: dict[str, int] = {}
        for item in itens:
            if not isinstance(item, dict) or not isinstance(item.get("produto"), str):
                raise ValidacaoFalhou("Item do pedido em formato inválido.", "ITEM_INVALIDO")
            codigo, qtd = item["produto"].strip().upper(), item.get("quantidade")
            if isinstance(qtd, bool) or not isinstance(qtd, int) or not 1 <= qtd <= QTD_MAXIMA_POR_ITEM:
                raise ValidacaoFalhou(
                    f"Quantidade inválida para {codigo}: informe um número inteiro entre 1 e {QTD_MAXIMA_POR_ITEM}.",
                    "QUANTIDADE_INVALIDA")
            linhas[codigo] = linhas.get(codigo, 0) + qtd
            if linhas[codigo] > QTD_MAXIMA_POR_ITEM:
                raise ValidacaoFalhou(
                    f"Quantidade inválida para {codigo}: o máximo por item é {QTD_MAXIMA_POR_ITEM}.",
                    "QUANTIDADE_INVALIDA")
        if len(linhas) > ITENS_DISTINTOS_MAX:
            raise ValidacaoFalhou(f"O pedido aceita no máximo {ITENS_DISTINTOS_MAX} produtos diferentes.", "ITENS_DEMAIS")
        return linhas

    @staticmethod
    def _validar_retirada(horario_txt, unidade, agora: datetime) -> datetime:
        if not horario_txt:
            raise ValidacaoFalhou("Informe o horário de retirada.", "HORARIO_RETIRADA_OBRIGATORIO")
        try:
            horario = datetime.fromisoformat(str(horario_txt))
        except ValueError:
            raise ValidacaoFalhou("Horário de retirada em formato inválido.", "HORARIO_RETIRADA_INVALIDO") from None
        if horario < agora + timedelta(minutes=ANTECEDENCIA_PICKUP_MIN):
            raise RegraNegocioViolada(
                f"O horário de retirada deve ser de pelo menos {ANTECEDENCIA_PICKUP_MIN} minutos a partir de agora.",
                "HORARIO_RETIRADA_INVALIDO")
        if horario.date() != agora.date() or not unidade.abertura <= horario.time() <= unidade.fechamento:
            raise RegraNegocioViolada(
                f"A unidade {unidade.nome} funciona hoje das {unidade.abertura:%H:%M} às {unidade.fechamento:%H:%M}.",
                "FORA_DO_HORARIO")
        return horario

    def criar_pedido(self, unidade_id, canal_txt, itens, ator: dict | None = None, horario_retirada=None) -> Pedido:
        canal = self._canal(canal_txt)
        unidade = self.unidades.obter(unidade_id)
        self._canal_ativo(unidade, canal)

        cliente_id = None
        if canal in CANAIS_IDENTIFICADOS:
            if not ator or ator.get("papel") != Papel.CLIENTE.value:
                raise NaoAutenticado("Entre na sua conta para fazer pedidos por este canal.")
            cliente_id = ator["sub"]
        elif canal == Canal.BALCAO and (not ator or ator.get("papel") not in EQUIPE):
            raise AcessoNegado("Pedidos de balcão são registrados apenas pela equipe da loja.", "SOMENTE_EQUIPE")

        linhas = self._validar_itens(itens)
        agora = self.relogio.agora()
        itens_pedido, nomes = [], {}
        for codigo, qtd in linhas.items():
            produto = self.produtos.obter(codigo)
            if produto is None or not produto_disponivel(produto, unidade, agora.date()):
                nome = produto.nome if produto else codigo
                raise RegraNegocioViolada(f"{nome} não está disponível na unidade {unidade.nome}.", "PRODUTO_INDISPONIVEL")
            itens_pedido.append(ItemPedido(codigo, produto.nome, qtd, produto.preco))
            nomes[codigo] = produto.nome

        retirada = self._validar_retirada(horario_retirada, unidade, agora) if canal == Canal.PICKUP else None
        self.unidades.reservar(unidade.id, linhas, nomes)

        pedido = Pedido(
            id=f"PED-{uuid.uuid4().hex[:8].upper()}", unidade_id=unidade.id, canal=canal, itens=itens_pedido,
            criado_em=agora, reserva_expira_em=agora + timedelta(minutes=RESERVA_MINUTOS),
            cliente_id=cliente_id, horario_retirada=retirada)
        pedido.historico.append((pedido.status.value, agora.isoformat(timespec="seconds")))
        self.pedidos.salvar(pedido)
        if canal == Canal.BALCAO:
            self.auditoria.registrar("PEDIDO_BALCAO", ator["sub"], self._agora_iso(), pedido=pedido.id)
        return pedido

    # ---------------------------------------------------------- autorização
    def consultar(self, pedido_id: str, ator: dict | None) -> Pedido:
        pedido = self.pedidos.obter(pedido_id)
        self._garantir_dono(pedido, ator)
        return pedido

    @staticmethod
    def _garantir_dono(pedido: Pedido, ator: dict | None) -> None:
        if ator and ator.get("papel") in EQUIPE:
            return
        if pedido.canal == Canal.TOTEM and ator is None:
            return  # comanda anônima exibida no próprio totem, sem dado pessoal
        if ator is None:
            raise NaoAutenticado("Entre na sua conta para acessar este pedido.")
        if pedido.cliente_id != ator.get("sub"):
            # 404 em vez de 403: não revela a existência de pedidos de terceiros (OWASP A01)
            raise NaoEncontrado("Pedido não encontrado.", "PEDIDO_NAO_ENCONTRADO")

    # ------------------------------------------------------------- pagamento
    def pagar(self, pedido_id: str, meio: str, token_pagamento: str | None, ator: dict | None = None) -> Pedido:
        pedido = self.pedidos.obter(pedido_id)
        self._garantir_dono(pedido, ator)
        with self._lock_do_pedido(pedido.id):
            agora = self.relogio.agora()
            if pedido.status in JA_PAGOS:
                return pedido  # idempotente: clique duplo não gera nova cobrança
            if pedido.status == S.AGUARDANDO_CONFIRMACAO:
                raise Conflito("Seu pagamento está sendo confirmado. Aguarde a atualização do status.",
                               "PAGAMENTO_EM_PROCESSAMENTO")
            if pedido.status in (S.CANCELADO, S.EXPIRADO):
                raise RegraNegocioViolada("Este pedido não pode mais ser pago.", "PEDIDO_ENCERRADO")
            if agora > pedido.reserva_expira_em:
                self._expirar(pedido, agora)
                raise RegraNegocioViolada(
                    "O tempo para pagamento expirou e os itens foram liberados. Faça um novo pedido.",
                    "RESERVA_EXPIRADA")

            meio = str(meio or "").upper()
            if meio == "DINHEIRO":
                if pedido.canal != Canal.BALCAO or not ator or ator.get("papel") not in EQUIPE:
                    raise AcessoNegado("Pagamento em dinheiro só pode ser registrado pela equipe no balcão.",
                                       "MEIO_NAO_PERMITIDO")
                pedido.transacao_id = f"DIN-{pedido.id}"
                self._confirmar(pedido, agora)
                self.auditoria.registrar("PAGAMENTO_DINHEIRO", ator["sub"], self._agora_iso(),
                                         pedido=pedido.id, valor=f"{pedido.total:.2f}")
                return pedido
            if meio not in MEIOS_ONLINE:
                raise ValidacaoFalhou("Meio de pagamento inválido. Use CARTAO ou PIX.", "MEIO_PAGAMENTO_INVALIDO")
            if not token_pagamento:
                raise ValidacaoFalhou("Dados de pagamento ausentes.", "TOKEN_PAGAMENTO_AUSENTE")

            pedido.tentativas_pagamento += 1
            chave = f"{pedido.id}-T{pedido.tentativas_pagamento}"
            try:
                resultado = self.gateway.autorizar(pedido.total, token_pagamento, chave)
            except TimeoutProvedor:
                pedido.transicionar(S.AGUARDANDO_CONFIRMACAO, agora)
                self.auditoria.registrar("PAGAMENTO_TIMEOUT", "sistema", self._agora_iso(), pedido=pedido.id, chave=chave)
                return pedido
            except ProvedorIndisponivel:
                self.auditoria.registrar("PROVEDOR_INDISPONIVEL", "sistema", self._agora_iso(), pedido=pedido.id)
                raise PagamentoIndisponivel(
                    "O serviço de pagamento está temporariamente indisponível. Seus itens continuam reservados; "
                    "tente novamente em instantes.") from None

            pedido.transacao_id = resultado.transacao_id
            if resultado.status == "APROVADO":
                self._confirmar(pedido, agora)
            else:
                pedido.transicionar(S.PAGAMENTO_RECUSADO, agora)
            return pedido

    def _confirmar(self, pedido: Pedido, agora: datetime) -> None:
        pedido.transicionar(S.PAGO, agora)
        if not pedido.cliente_id:
            return
        cliente = self.clientes.obter(pedido.cliente_id)
        consentimento = cliente.consentimentos.get("FIDELIDADE")
        if consentimento and consentimento.concedido and not cliente.anonimizado:
            pontos = calcular_pontos(pedido.total)
            cliente.pontos += pontos
            pedido.pontos_creditados = pontos

    def _expirar(self, pedido: Pedido, agora: datetime) -> None:
        pedido.transicionar(S.EXPIRADO, agora)
        self.unidades.liberar(pedido.unidade_id, {i.produto_codigo: i.quantidade for i in pedido.itens})

    def expirar_reservas_vencidas(self) -> int:
        agora, total = self.relogio.agora(), 0
        for pedido in self.pedidos.todos():
            with self._lock_do_pedido(pedido.id):
                limite = pedido.reserva_expira_em
                if pedido.status == S.AGUARDANDO_CONFIRMACAO:
                    limite += timedelta(minutes=JANELA_RECONCILIACAO_MIN)
                if pedido.possui_reserva and agora > limite:
                    self._expirar(pedido, agora)
                    total += 1
        return total

    # --------------------------------------------------------------- webhook
    def processar_webhook(self, evento: dict) -> dict:
        evento_id, pedido_id = evento.get("evento_id"), evento.get("pedido_id")
        status, transacao = evento.get("status"), evento.get("transacao_id")
        if not all(isinstance(v, str) and v for v in (evento_id, pedido_id, status, transacao)):
            raise ValidacaoFalhou("Evento de pagamento incompleto.", "EVENTO_INVALIDO")
        pedido = self.pedidos.obter(pedido_id)
        with self._lock_do_pedido(pedido.id):
            if evento_id in self._eventos_processados:
                return {"processado": False, "duplicado": True}
            agora = self.relogio.agora()
            if status == "APROVADO":
                if pedido.status in (S.AGUARDANDO_CONFIRMACAO, S.AGUARDANDO_PAGAMENTO, S.PAGAMENTO_RECUSADO):
                    pedido.transacao_id = transacao
                    self._confirmar(pedido, agora)
                elif pedido.status == S.EXPIRADO:
                    self.gateway.estornar(transacao)  # pago depois de expirado: devolve o dinheiro
                    self.auditoria.registrar("ESTORNO_AUTOMATICO", "sistema", self._agora_iso(), pedido=pedido.id)
            elif status == "RECUSADO" and pedido.status == S.AGUARDANDO_CONFIRMACAO:
                pedido.transicionar(S.PAGAMENTO_RECUSADO, agora)
            self._eventos_processados.add(evento_id)
        return {"processado": True, "duplicado": False}

    # ----------------------------------------------------------- cancelamento
    def cancelar(self, pedido_id: str, motivo: str | None, ator: dict | None) -> Pedido:
        pedido = self.pedidos.obter(pedido_id)
        self._garantir_dono(pedido, ator)
        if ator is None:
            raise NaoAutenticado("Entre na sua conta para cancelar o pedido.")
        with self._lock_do_pedido(pedido.id):
            agora = self.relogio.agora()
            quantidades = {i.produto_codigo: i.quantidade for i in pedido.itens}
            if pedido.status == S.PAGO:
                if ator.get("papel") != Papel.GERENTE.value:
                    raise AcessoNegado("Cancelamento de pedido pago exige aprovação do gerente.",
                                       "APROVACAO_GERENTE_NECESSARIA")
                if not motivo or len(motivo.strip()) < 5:
                    raise ValidacaoFalhou("Informe o motivo do cancelamento.", "MOTIVO_OBRIGATORIO")
                pedido.transicionar(S.CANCELADO, agora)
                if pedido.transacao_id and not pedido.transacao_id.startswith("DIN-"):
                    self.gateway.estornar(pedido.transacao_id)
                self.unidades.liberar(pedido.unidade_id, quantidades)
                if pedido.cliente_id and pedido.pontos_creditados:
                    cliente = self.clientes.obter(pedido.cliente_id)
                    cliente.pontos = max(0, cliente.pontos - pedido.pontos_creditados)
                self.auditoria.registrar("CANCELAMENTO_POS_PAGAMENTO", ator["sub"], self._agora_iso(),
                                         pedido=pedido.id, motivo=motivo.strip(), valor=f"{pedido.total:.2f}")
                return pedido
            if pedido.status in (S.AGUARDANDO_PAGAMENTO, S.PAGAMENTO_RECUSADO):
                pedido.transicionar(S.CANCELADO, agora)
                self.unidades.liberar(pedido.unidade_id, quantidades)
                self.auditoria.registrar("CANCELAMENTO", ator["sub"], self._agora_iso(), pedido=pedido.id)
                return pedido
            raise Conflito("Este pedido não pode ser cancelado no status atual.", "CANCELAMENTO_NAO_PERMITIDO")
