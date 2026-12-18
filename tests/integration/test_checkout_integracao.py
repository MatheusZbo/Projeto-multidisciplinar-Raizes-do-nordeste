"""Testes de integração: CheckoutService + repositórios + mock do provedor.

Validam a comunicação entre camadas (Application <-> Infrastructure) e o
contrato com o serviço externo de pagamento, inclusive sob concorrência.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from raizes.application.checkout import CheckoutService
from raizes.domain.erros import Conflito, ErroDominio, PagamentoIndisponivel
from raizes.domain.modelos import StatusPedido as S
from raizes.infrastructure.auditoria import Auditoria
from raizes.infrastructure.pagamento_mock import GatewayPagamentoMock
from raizes.infrastructure.relogio import RelogioControlado
from raizes.infrastructure.repositorios import (PRODUTOS_DEMO, RepositorioClientes, RepositorioPedidos,
                                                RepositorioProdutos, RepositorioUnidades, criar_clientes_demo,
                                                criar_unidades_demo)

pytestmark = pytest.mark.integration
MARIA = {"sub": "cli-maria", "papel": "CLIENTE"}
GERENTE = {"sub": "op-carlos", "papel": "GERENTE"}


@pytest.fixture
def mundo():
    relogio = RelogioControlado(datetime(2026, 12, 18, 11, 30))
    gateway = GatewayPagamentoMock()
    unidades = RepositorioUnidades(criar_unidades_demo(estoque_padrao=10))
    clientes = RepositorioClientes()
    criar_clientes_demo(clientes, relogio.agora().date())
    servico = CheckoutService(unidades, RepositorioProdutos(PRODUTOS_DEMO), RepositorioPedidos(), clientes,
                              gateway, Auditoria(), relogio)
    return servico, gateway, unidades, clientes, relogio


def _estoque(unidades, codigo="TAP-CS", unidade="REC-01"):
    return unidades.obter(unidade).estoque[codigo]


def _pedir(servico, qtd=2, ator=MARIA, canal="APP"):
    return servico.criar_pedido("REC-01", canal, [{"produto": "TAP-CS", "quantidade": qtd}], ator)


def test_reserva_no_pedido_e_pontos_apos_pagamento(mundo):
    servico, gateway, unidades, clientes, _ = mundo
    pedido = _pedir(servico, 2)
    assert _estoque(unidades) == 8                     # reservado
    servico.pagar(pedido.id, "CARTAO", "tok_aprovado", MARIA)
    assert pedido.status == S.PAGO and _estoque(unidades) == 8
    assert clientes.obter("cli-maria").pontos == 37    # 2 x 18,90 = 37,80
    assert gateway.cobrancas_efetivas == 1


def test_recusa_mantem_reserva_e_permite_nova_tentativa(mundo):
    servico, gateway, unidades, _, _ = mundo
    pedido = _pedir(servico)
    servico.pagar(pedido.id, "CARTAO", "tok_recusado", MARIA)
    assert pedido.status == S.PAGAMENTO_RECUSADO and _estoque(unidades) == 8
    servico.pagar(pedido.id, "PIX", "tok_aprovado", MARIA)
    assert pedido.status == S.PAGO and pedido.tentativas_pagamento == 2 and gateway.cobrancas_efetivas == 1


def test_timeout_nao_duplica_cobranca_e_webhook_confirma(mundo):
    servico, gateway, _, clientes, _ = mundo
    pedido = _pedir(servico)
    servico.pagar(pedido.id, "CARTAO", "tok_timeout", MARIA)
    assert pedido.status == S.AGUARDANDO_CONFIRMACAO
    with pytest.raises(Conflito) as e:
        servico.pagar(pedido.id, "CARTAO", "tok_aprovado", MARIA)   # cliente clica de novo
    assert e.value.codigo == "PAGAMENTO_EM_PROCESSAMENTO" and gateway.cobrancas_efetivas == 0
    servico.processar_webhook({"evento_id": "ev-1", "pedido_id": pedido.id, "status": "APROVADO",
                               "transacao_id": "trx-ext-1"})
    assert pedido.status == S.PAGO and clientes.obter("cli-maria").pontos == 37


def test_provedor_indisponivel_preserva_pedido(mundo):
    servico, _, unidades, _, _ = mundo
    pedido = _pedir(servico)
    with pytest.raises(PagamentoIndisponivel):
        servico.pagar(pedido.id, "CARTAO", "tok_indisponivel", MARIA)
    assert pedido.status == S.AGUARDANDO_PAGAMENTO and _estoque(unidades) == 8


def test_concorrencia_no_ultimo_item_nao_gera_overselling(mundo):
    servico, _, unidades, _, _ = mundo
    unidades.obter("REC-01").estoque["TAP-CS"] = 1

    def tentar(_):
        try:
            servico.criar_pedido("REC-01", "TOTEM", [{"produto": "TAP-CS", "quantidade": 1}])
            return "ok"
        except ErroDominio as e:
            return e.codigo

    with ThreadPoolExecutor(max_workers=10) as pool:
        resultados = list(pool.map(tentar, range(10)))
    assert resultados.count("ok") == 1
    assert resultados.count("ESTOQUE_INSUFICIENTE") == 9
    assert _estoque(unidades) == 0


def test_pagamentos_simultaneos_do_mesmo_pedido_cobram_uma_vez(mundo):
    servico, gateway, _, _, _ = mundo
    pedido = _pedir(servico)
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda _: servico.pagar(pedido.id, "CARTAO", "tok_aprovado", MARIA), range(5)))
    assert pedido.status == S.PAGO and gateway.cobrancas_efetivas == 1


def test_expiracao_da_reserva_devolve_estoque(mundo):
    servico, _, unidades, _, relogio = mundo
    pedido = _pedir(servico, 3)
    assert _estoque(unidades) == 7
    relogio.avancar(minutes=9)
    assert servico.expirar_reservas_vencidas() == 0
    relogio.avancar(minutes=2)
    assert servico.expirar_reservas_vencidas() == 1
    assert pedido.status == S.EXPIRADO and _estoque(unidades) == 10


def test_pagamento_em_confirmacao_respeita_janela_de_reconciliacao(mundo):
    servico, _, _, _, relogio = mundo
    pedido = _pedir(servico)
    servico.pagar(pedido.id, "CARTAO", "tok_timeout", MARIA)
    relogio.avancar(minutes=15)
    assert servico.expirar_reservas_vencidas() == 0     # ainda pode chegar a confirmação
    relogio.avancar(minutes=16)
    assert servico.expirar_reservas_vencidas() == 1


def test_confirmacao_apos_expiracao_gera_estorno_automatico(mundo):
    servico, gateway, _, _, relogio = mundo
    pedido = _pedir(servico)
    servico.pagar(pedido.id, "CARTAO", "tok_timeout", MARIA)
    relogio.avancar(minutes=31)
    servico.expirar_reservas_vencidas()
    servico.processar_webhook({"evento_id": "ev-9", "pedido_id": pedido.id, "status": "APROVADO",
                               "transacao_id": "trx-tardia"})
    assert pedido.status == S.EXPIRADO and gateway.estornos == ["trx-tardia"]


def test_webhook_duplicado_nao_credita_pontos_duas_vezes(mundo):
    servico, _, _, clientes, _ = mundo
    pedido = _pedir(servico)
    servico.pagar(pedido.id, "CARTAO", "tok_timeout", MARIA)
    evento = {"evento_id": "ev-2", "pedido_id": pedido.id, "status": "APROVADO", "transacao_id": "trx-2"}
    assert servico.processar_webhook(evento)["processado"] is True
    assert servico.processar_webhook(evento)["duplicado"] is True
    assert clientes.obter("cli-maria").pontos == 37


def test_webhook_de_recusa_apos_timeout(mundo):
    servico, _, _, _, _ = mundo
    pedido = _pedir(servico)
    servico.pagar(pedido.id, "CARTAO", "tok_timeout", MARIA)
    servico.processar_webhook({"evento_id": "ev-3", "pedido_id": pedido.id, "status": "RECUSADO",
                               "transacao_id": "trx-3"})
    assert pedido.status == S.PAGAMENTO_RECUSADO


def test_cancelamento_pos_pagamento_estorna_valor_pontos_e_estoque(mundo):
    servico, gateway, unidades, clientes, _ = mundo
    pedido = _pedir(servico)
    servico.pagar(pedido.id, "CARTAO", "tok_aprovado", MARIA)
    servico.cancelar(pedido.id, "Cliente desistiu na loja", GERENTE)
    assert pedido.status == S.CANCELADO
    assert gateway.estornos == [pedido.transacao_id]
    assert clientes.obter("cli-maria").pontos == 0 and _estoque(unidades) == 10
    auditoria = servico.auditoria.registros("CANCELAMENTO_POS_PAGAMENTO")
    assert auditoria and auditoria[0]["ator"] == "op-carlos"
