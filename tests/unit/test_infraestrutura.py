"""Testes unitários de componentes de infraestrutura e validação."""
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from raizes.application.checkout import CheckoutService
from raizes.domain.erros import ValidacaoFalhou
from raizes.domain.validacoes import cpf_valido, email_valido, senha_forte
from raizes.infrastructure.auditoria import mascarar_cpf, mascarar_email, sanitizar
from raizes.infrastructure.pagamento_mock import GatewayPagamentoMock, ProvedorIndisponivel, TimeoutProvedor
from raizes.infrastructure.seguranca import (LimitadorTentativas, assinar_webhook, assinatura_webhook_valida,
                                             conferir_senha, gerar_token, hash_senha, validar_token)

pytestmark = pytest.mark.unit
AGORA = datetime(2026, 12, 18, 11, 30)


class TestValidacoes:
    @pytest.mark.parametrize("cpf,ok", [
        ("529.982.247-25", True), ("52998224725", True), ("529.982.247-24", False),
        ("111.111.111-11", False), ("123", False), ("", False),
    ])
    def test_cpf(self, cpf, ok):
        assert cpf_valido(cpf) is ok

    @pytest.mark.parametrize("senha,ok", [
        ("Raizes@2026", True), ("raizes@2026", False), ("RAIZES@2026", False),
        ("Raizes2026", False), ("Ra@1", False), (None, False),
    ])
    def test_politica_de_senha(self, senha, ok):
        assert senha_forte(senha) is ok

    @pytest.mark.parametrize("email,ok", [("maria@exemplo.com", True), ("maria@", False), ("sem-arroba", False)])
    def test_email(self, email, ok):
        assert email_valido(email) is ok


class TestValidacaoItens:
    @pytest.mark.parametrize("quantidade", [0, -1, 21, "2", 2.5, True, None])
    def test_quantidade_fora_do_intervalo_ou_tipo_errado(self, quantidade):
        with pytest.raises(ValidacaoFalhou) as e:
            CheckoutService._validar_itens([{"produto": "TAP-CS", "quantidade": quantidade}])
        assert e.value.codigo == "QUANTIDADE_INVALIDA"

    @pytest.mark.parametrize("quantidade", [1, 20])
    def test_quantidade_nos_limites_aceitos(self, quantidade):
        assert CheckoutService._validar_itens([{"produto": "tap-cs", "quantidade": quantidade}]) == {"TAP-CS": quantidade}

    def test_itens_repetidos_sao_somados_e_respeitam_limite(self):
        with pytest.raises(ValidacaoFalhou):
            CheckoutService._validar_itens([{"produto": "TAP-CS", "quantidade": 15}, {"produto": "TAP-CS", "quantidade": 6}])

    @pytest.mark.parametrize("itens,codigo", [([], "PEDIDO_VAZIO"), (None, "PEDIDO_VAZIO"), (["x"], "ITEM_INVALIDO"),
                                              ([{"produto": f"P{i}", "quantidade": 1} for i in range(16)], "ITENS_DEMAIS")])
    def test_estrutura_invalida(self, itens, codigo):
        with pytest.raises(ValidacaoFalhou) as e:
            CheckoutService._validar_itens(itens)
        assert e.value.codigo == codigo


class TestSeguranca:
    def test_hash_de_senha_e_conferencia(self):
        h = hash_senha("Raizes@2026")
        assert h.startswith("pbkdf2$") and "Raizes@2026" not in h
        assert conferir_senha("Raizes@2026", h) and not conferir_senha("errada", h)
        assert not conferir_senha("x", None)

    def test_token_valido_adulterado_e_expirado(self):
        token = gerar_token("cli-1", "CLIENTE", "segredo", AGORA, minutos=30)
        assert validar_token(token, "segredo", AGORA)["sub"] == "cli-1"
        corpo, assinatura = token.split(".")
        assert validar_token(corpo + "." + assinatura[::-1], "segredo", AGORA) is None
        assert validar_token(token, "outro-segredo", AGORA) is None
        assert validar_token(token, "segredo", AGORA + timedelta(minutes=31)) is None
        assert validar_token("lixo", "segredo", AGORA) is None

    def test_limitador_bloqueia_na_quinta_falha_e_libera_apos_janela(self):
        lim = LimitadorTentativas(maximo=5, janela_min=15)
        for _ in range(4):
            lim.registrar_falha("a@b.com", AGORA)
        assert not lim.bloqueado("a@b.com", AGORA)
        lim.registrar_falha("a@b.com", AGORA)
        assert lim.bloqueado("a@b.com", AGORA)
        assert not lim.bloqueado("a@b.com", AGORA + timedelta(minutes=16))

    def test_assinatura_de_webhook(self):
        corpo = b'{"evento_id":"e1"}'
        assinatura = assinar_webhook(corpo, "whsec")
        assert assinatura_webhook_valida(corpo, assinatura, "whsec")
        assert not assinatura_webhook_valida(corpo + b" ", assinatura, "whsec")
        assert not assinatura_webhook_valida(corpo, None, "whsec")


class TestAuditoria:
    def test_mascaramento(self):
        assert mascarar_cpf("529.982.247-25") == "***.***.***-25"
        assert mascarar_cpf("123") == "***"
        assert mascarar_email("maria@exemplo.com") == "m***@exemplo.com"
        assert mascarar_email("invalido") == "***"

    def test_sanitizar_remove_segredos(self):
        limpo = sanitizar({"senha": "x", "token_pagamento": "tok", "cpf": "52998224725", "pedido": "PED-1"})
        assert limpo == {"senha": "[REMOVIDO]", "token_pagamento": "[REMOVIDO]",
                         "cpf": "***.***.***-25", "pedido": "PED-1"}


class TestGatewayMock:
    def test_mesma_chave_de_idempotencia_nao_cobra_duas_vezes(self):
        gw = GatewayPagamentoMock()
        r1 = gw.autorizar(Decimal("10"), "tok_aprovado", "PED-1-T1")
        r2 = gw.autorizar(Decimal("10"), "tok_aprovado", "PED-1-T1")
        assert r1 == r2 and gw.cobrancas_efetivas == 1

    def test_comportamentos_simulados(self):
        gw = GatewayPagamentoMock()
        assert gw.autorizar(Decimal("10"), "tok_recusado", "k1").status == "RECUSADO"
        with pytest.raises(TimeoutProvedor):
            gw.autorizar(Decimal("10"), "tok_timeout", "k2")
        with pytest.raises(ProvedorIndisponivel):
            gw.autorizar(Decimal("10"), "tok_indisponivel", "k3")
        assert gw.cobrancas_efetivas == 0
