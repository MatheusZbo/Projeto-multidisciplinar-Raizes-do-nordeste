"""Testes unitários do domínio: regras puras, sem banco, sem HTTP."""
from datetime import date, datetime
from decimal import Decimal

import pytest

from raizes.domain.erros import Conflito
from raizes.domain.fidelidade import calcular_pontos
from raizes.domain.modelos import (Canal, FormatoUnidade, ItemPedido, Pedido, Produto, StatusPedido as S,
                                   Unidade, faixa_etaria, produto_disponivel)

pytestmark = pytest.mark.unit
AGORA = datetime(2026, 12, 18, 11, 30)


def _pedido(status=S.AGUARDANDO_PAGAMENTO):
    p = Pedido("PED-1", "REC-01", Canal.APP,
               [ItemPedido("TAP-CS", "Tapioca", 3, Decimal("18.90")), ItemPedido("SUC-CJ", "Suco", 2, Decimal("8.50"))],
               AGORA, AGORA)
    p.status = status
    return p


def _unidade(formato=FormatoUnidade.COMPLETA, ativos=("CAN-JN", "BAI-DD", "TAP-CS")):
    return Unidade("U1", "Teste", formato, set(ativos), {}, set(Canal))


class TestPedido:
    def test_total_soma_subtotais_com_precisao_decimal(self):
        assert _pedido().total == Decimal("73.70")  # 3 x 18,90 + 2 x 8,50

    def test_transicao_valida_registra_historico(self):
        p = _pedido()
        p.transicionar(S.PAGO, AGORA)
        assert p.status == S.PAGO and p.historico[-1][0] == "PAGO"

    @pytest.mark.parametrize("origem,destino", [
        (S.ENTREGUE, S.CANCELADO),
        (S.PAGO, S.AGUARDANDO_PAGAMENTO),
        (S.EXPIRADO, S.PAGO),
        (S.AGUARDANDO_CONFIRMACAO, S.CANCELADO),
        (S.CANCELADO, S.PAGO),
    ])
    def test_transicoes_invalidas_sao_bloqueadas(self, origem, destino):
        with pytest.raises(Conflito) as erro:
            _pedido(origem).transicionar(destino, AGORA)
        assert erro.value.codigo == "TRANSICAO_INVALIDA"

    def test_reserva_existe_apenas_antes_do_pagamento(self):
        assert _pedido(S.AGUARDANDO_PAGAMENTO).possui_reserva
        assert _pedido(S.AGUARDANDO_CONFIRMACAO).possui_reserva
        assert not _pedido(S.PAGO).possui_reserva


class TestDisponibilidade:
    canjica = Produto("CAN-JN", "Canjica", Decimal("11"), meses_sazonais=frozenset({6, 7}))
    baiao = Produto("BAI-DD", "Baião", Decimal("29.9"), exige_cozinha_completa=True)

    @pytest.mark.parametrize("mes,esperado", [(5, False), (6, True), (7, True), (8, False), (12, False)])
    def test_produto_sazonal_respeita_limites_do_periodo(self, mes, esperado):
        assert produto_disponivel(self.canjica, _unidade(), date(2026, mes, 15)) is esperado

    def test_unidade_reduzida_nao_vende_item_de_cozinha_completa(self):
        assert produto_disponivel(self.baiao, _unidade(FormatoUnidade.COMPLETA), date(2026, 12, 18))
        assert not produto_disponivel(self.baiao, _unidade(FormatoUnidade.REDUZIDA), date(2026, 12, 18))

    def test_produto_inativo_na_unidade_nao_aparece(self):
        assert not produto_disponivel(self.baiao, _unidade(ativos=("TAP-CS",)), date(2026, 12, 18))


class TestFidelidade:
    @pytest.mark.parametrize("valor,pontos", [
        ("0", 0), ("-5", 0), ("0.99", 0), ("1.00", 1), ("1.99", 1), ("73.70", 73), ("150.00", 150),
    ])
    def test_um_ponto_por_real_pago_com_valores_limite(self, valor, pontos):
        assert calcular_pontos(Decimal(valor)) == pontos


class TestFaixaEtaria:
    hoje = date(2026, 12, 18)

    @pytest.mark.parametrize("nascimento,faixa", [
        (date(2008, 12, 19), "MENOR_DE_18"),  # faz 18 amanhã
        (date(2008, 12, 18), "18-24"),        # faz 18 hoje
        (date(2002, 1, 1), "18-24"),
        (date(2001, 12, 18), "25-34"),
        (date(1990, 6, 1), "35-49"),
        (date(1970, 3, 3), "50-64"),
        (date(1950, 3, 3), "65+"),
    ])
    def test_faixa_etaria_nos_limites(self, nascimento, faixa):
        assert faixa_etaria(nascimento, self.hoje) == faixa
