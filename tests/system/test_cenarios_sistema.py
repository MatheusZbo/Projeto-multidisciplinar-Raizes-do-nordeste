"""Testes de sistema (ponta a ponta via API REST).

Cada teste implementa um cenário do Plano de Testes (CT-xx), com as mesmas
entradas e saídas esperadas descritas no documento.
"""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from raizes.api.app import create_app
from raizes.infrastructure.relogio import RelogioControlado
from raizes.infrastructure.seguranca import assinar_webhook

pytestmark = pytest.mark.system


def _pagar(client, pedido_id, token="tok_aprovado", meio="CARTAO", headers=None):
    return client.post(f"/api/v1/pedidos/{pedido_id}/pagamento", json={"meio": meio, "token_pagamento": token},
                       headers=headers or {})


def _webhook(client, evento, segredo="whsec_demo"):
    corpo = json.dumps(evento).encode()
    return client.post("/api/v1/webhooks/pagamento", data=corpo, content_type="application/json",
                       headers={"X-Assinatura": assinar_webhook(corpo, segredo)})


# ---------------------------------------------------------------- APP / WEB
def test_ct01_pedido_completo_no_app_com_cartao_aprovado(client, auth, novo_pedido, ctx):
    r = novo_pedido("APP", headers=auth("maria"))
    assert r.status_code == 201
    pedido = r.get_json()
    assert pedido["status"] == "AGUARDANDO_PAGAMENTO" and pedido["total"] == "46.30"
    r = _pagar(client, pedido["id"], headers=auth("maria"))
    assert r.status_code == 200
    corpo = r.get_json()
    assert corpo["status"] == "PAGO" and corpo["pontos_creditados"] == 46
    assert corpo["mensagem"] == "Pagamento aprovado! Seu pedido já foi enviado para a cozinha."
    assert ctx.unidades.obter("REC-01").estoque["TAP-CS"] == 48


def test_ct02_pagamento_recusado_pelo_emissor(client, auth, novo_pedido, ctx):
    pedido = novo_pedido("APP", headers=auth("maria")).get_json()
    r = _pagar(client, pedido["id"], "tok_recusado", headers=auth("maria"))
    assert r.status_code == 402
    corpo = r.get_json()
    assert corpo["status"] == "PAGAMENTO_RECUSADO" and corpo["pontos_creditados"] == 0
    assert corpo["mensagem"] == "Pagamento não aprovado pelo emissor. Tente outro cartão ou pague com Pix."
    assert ctx.unidades.obter("REC-01").estoque["TAP-CS"] == 48   # reserva mantida para nova tentativa


def test_ct03_timeout_do_provedor_sem_cobranca_duplicada(client, auth, novo_pedido, gateway):
    pedido = novo_pedido("APP", headers=auth("maria")).get_json()
    r = _pagar(client, pedido["id"], "tok_timeout", headers=auth("maria"))
    assert r.status_code == 202 and r.get_json()["status"] == "AGUARDANDO_CONFIRMACAO"
    assert "não será cobrado duas vezes" in r.get_json()["mensagem"]
    r = _pagar(client, pedido["id"], "tok_aprovado", headers=auth("maria"))
    assert r.status_code == 409 and r.get_json()["codigo"] == "PAGAMENTO_EM_PROCESSAMENTO"
    r = _webhook(client, {"evento_id": "ev-100", "pedido_id": pedido["id"], "status": "APROVADO",
                          "transacao_id": "trx-ext-100"})
    assert r.status_code == 200
    assert client.get(f"/api/v1/pedidos/{pedido['id']}", headers=auth("maria")).get_json()["status"] == "PAGO"
    assert gateway.cobrancas_efetivas == 0   # a cobrança aconteceu uma única vez, do lado do provedor


def test_ct04_provedor_de_pagamento_fora_do_ar(client, auth, novo_pedido):
    pedido = novo_pedido("WEB", headers=auth("maria")).get_json()
    r = _pagar(client, pedido["id"], "tok_indisponivel", headers=auth("maria"))
    assert r.status_code == 503 and r.get_json()["codigo"] == "PAGAMENTO_INDISPONIVEL"
    assert "continuam reservados" in r.get_json()["mensagem"]
    r = _pagar(client, pedido["id"], "tok_aprovado", headers=auth("maria"))   # nova tentativa funciona
    assert r.status_code == 200 and r.get_json()["status"] == "PAGO"


# --------------------------------------------- cardápio por unidade / época
def test_ct05_item_de_cozinha_completa_bloqueado_em_quiosque(client, novo_pedido):
    cardapio = client.get("/api/v1/unidades/CAR-02/cardapio?canal=TOTEM").get_json()["itens"]
    assert "BAI-DD" not in {i["codigo"] for i in cardapio}
    r = novo_pedido("TOTEM", itens=[{"produto": "BAI-DD", "quantidade": 1}], unidade="CAR-02")
    assert r.status_code == 422
    assert r.get_json() == {"codigo": "PRODUTO_INDISPONIVEL",
                            "mensagem": "Baião de dois não está disponível na unidade Caruaru – Centro (quiosque)."}


def test_ct06_produto_junino_so_aparece_no_periodo():
    for data, esperado in [(datetime(2026, 12, 18, 10), False), (datetime(2026, 6, 20, 10), True)]:
        client = create_app({"RELOGIO": RelogioControlado(data)}).test_client()
        itens = client.get("/api/v1/unidades/REC-01/cardapio?canal=TOTEM").get_json()["itens"]
        assert ("CAN-JN" in {i["codigo"] for i in itens}) is esperado
        r = client.post("/api/v1/pedidos", json={"unidade_id": "REC-01", "canal": "TOTEM",
                                                  "itens": [{"produto": "CAN-JN", "quantidade": 1}]})
        assert r.status_code == (201 if esperado else 422)


def test_ct07_estoque_insuficiente_informa_saldo(client, auth, novo_pedido, ctx):
    ctx.unidades.obter("REC-01").estoque["BOL-MX"] = 2
    r = novo_pedido("APP", itens=[{"produto": "BOL-MX", "quantidade": 3}], headers=auth("maria"))
    assert r.status_code == 409
    assert r.get_json() == {"codigo": "ESTOQUE_INSUFICIENTE",
                            "mensagem": "Restam apenas 2 unidade(s) de Bolo de macaxeira nesta loja."}


def test_ct08_dois_clientes_disputam_o_ultimo_item(client, auth, ctx):
    ctx.unidades.obter("REC-01").estoque["CUS-RC"] = 1
    cabecalhos = [auth("maria"), auth("joao")]

    def pedir(h):
        return client.post("/api/v1/pedidos", json={"unidade_id": "REC-01", "canal": "APP",
                                                     "itens": [{"produto": "CUS-RC", "quantidade": 1}]},
                           headers=h).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codigos = sorted(pool.map(pedir, cabecalhos))
    assert codigos == [201, 409] and ctx.unidades.obter("REC-01").estoque["CUS-RC"] == 0


@pytest.mark.parametrize("quantidade", [0, -1, 21, "dois"])
def test_ct09_quantidade_invalida(novo_pedido, auth, quantidade):
    r = novo_pedido("APP", itens=[{"produto": "TAP-CS", "quantidade": quantidade}], headers=auth("maria"))
    assert r.status_code == 400 and r.get_json()["codigo"] == "QUANTIDADE_INVALIDA"


# -------------------------------------------------------------------- login
def test_ct10_login_invalido_e_bloqueio_por_tentativas(client):
    for email in ["maria@exemplo.com", "naoexiste@exemplo.com"]:
        r = client.post("/api/v1/auth/login", json={"email": email, "senha": "Errada@123"})
        assert r.status_code == 401 and r.get_json()["mensagem"] == "E-mail ou senha inválidos."
    for _ in range(4):
        client.post("/api/v1/auth/login", json={"email": "maria@exemplo.com", "senha": "Errada@123"})
    r = client.post("/api/v1/auth/login", json={"email": "maria@exemplo.com", "senha": "Raizes@2026"})
    assert r.status_code == 429 and r.get_json()["codigo"] == "MUITAS_TENTATIVAS"


def test_ct10b_bloqueio_expira_apos_15_minutos(client, relogio):
    for _ in range(5):
        client.post("/api/v1/auth/login", json={"email": "maria@exemplo.com", "senha": "Errada@123"})
    relogio.avancar(minutes=16)
    r = client.post("/api/v1/auth/login", json={"email": "maria@exemplo.com", "senha": "Raizes@2026"})
    assert r.status_code == 200 and "token" in r.get_json()


# ----------------------------------------------------- TOTEM / BALCÃO / PICKUP
def test_ct11_pedido_anonimo_no_totem_sem_dados_pessoais(client, novo_pedido):
    r = novo_pedido("TOTEM", itens=[{"produto": "CAF-CD", "quantidade": 2}])
    assert r.status_code == 201
    pedido = r.get_json()
    r = _pagar(client, pedido["id"], "tok_aprovado")
    assert r.status_code == 200 and r.get_json()["status"] == "PAGO" and r.get_json()["pontos_creditados"] == 0
    assert client.get(f"/api/v1/pedidos/{pedido['id']}").status_code == 200   # comanda exibida no totem


def test_ct12_pedido_no_app_exige_login(novo_pedido):
    r = novo_pedido("APP")
    assert r.status_code == 401 and r.get_json()["codigo"] == "AUTENTICACAO_NECESSARIA"


def test_ct13_balcao_atendente_registra_pagamento_em_dinheiro(client, auth, novo_pedido, ctx):
    r = novo_pedido("BALCAO", headers=auth("atendente"))
    assert r.status_code == 201
    r = _pagar(client, r.get_json()["id"], token=None, meio="DINHEIRO", headers=auth("atendente"))
    assert r.status_code == 200 and r.get_json()["status"] == "PAGO"
    registro = ctx.auditoria.registros("PAGAMENTO_DINHEIRO")[0]
    assert registro["ator"] == "op-ana" and registro["dados"]["valor"] == "46.30"


def test_ct14_cliente_nao_usa_fluxo_exclusivo_do_balcao(client, auth, novo_pedido):
    r = novo_pedido("BALCAO", headers=auth("maria"))
    assert r.status_code == 403 and r.get_json()["codigo"] == "SOMENTE_EQUIPE"
    pedido = novo_pedido("APP", headers=auth("maria")).get_json()
    r = _pagar(client, pedido["id"], token=None, meio="DINHEIRO", headers=auth("maria"))
    assert r.status_code == 403 and r.get_json()["codigo"] == "MEIO_NAO_PERMITIDO"


@pytest.mark.parametrize("horario,status,codigo", [
    ("2026-12-18T11:40", 422, "HORARIO_RETIRADA_INVALIDO"),   # só 10 min de antecedência
    ("2026-12-18T23:00", 422, "FORA_DO_HORARIO"),
    (None, 400, "HORARIO_RETIRADA_OBRIGATORIO"),
    ("2026-12-18T11:45", 201, None),                         # exatamente 15 min: aceito
])
def test_ct15_pickup_valida_horario_de_retirada(novo_pedido, auth, horario, status, codigo):
    r = novo_pedido("PICKUP", headers=auth("maria"), horario_retirada=horario)
    assert r.status_code == status
    if codigo:
        assert r.get_json()["codigo"] == codigo
    else:
        assert r.get_json()["horario_retirada"] == "2026-12-18T11:45"


# ------------------------------------------------------ segurança / LGPD
def test_ct16_webhook_com_assinatura_invalida_e_evento_duplicado(client, auth, novo_pedido, ctx):
    pedido = novo_pedido("APP", headers=auth("maria")).get_json()
    _pagar(client, pedido["id"], "tok_timeout", headers=auth("maria"))
    evento = {"evento_id": "ev-200", "pedido_id": pedido["id"], "status": "APROVADO", "transacao_id": "trx-200"}
    r = _webhook(client, evento, segredo="segredo-falso")
    assert r.status_code == 401 and r.get_json()["codigo"] == "ASSINATURA_INVALIDA"
    assert ctx.pedidos.obter(pedido["id"]).status.value == "AGUARDANDO_CONFIRMACAO"
    assert _webhook(client, evento).get_json() == {"processado": True, "duplicado": False}
    assert _webhook(client, evento).get_json() == {"processado": False, "duplicado": True}
    assert ctx.clientes.obter("cli-maria").pontos == 46


def test_ct17_cliente_nao_acessa_pedido_de_outro(client, auth, novo_pedido):
    pedido = novo_pedido("APP", headers=auth("maria")).get_json()
    r = client.get(f"/api/v1/pedidos/{pedido['id']}", headers=auth("joao"))
    assert r.status_code == 404 and r.get_json()["codigo"] == "PEDIDO_NAO_ENCONTRADO"
    assert _pagar(client, pedido["id"], headers=auth("joao")).status_code == 404


def test_ct18_cadastro_com_consentimento_granular_e_desmarcado_por_padrao(client, ctx):
    r = client.post("/api/v1/clientes", json={
        "nome": "Severino Lima", "email": "severino@exemplo.com", "senha": "Forro@2026",
        "data_nascimento": "1988-04-10", "aceite_politica": True, "versao_politica": "v1.2",
        "consentimentos": {"FIDELIDADE": True}})
    assert r.status_code == 201
    corpo = r.get_json()
    assert corpo["consentimentos"] == {"FIDELIDADE": True, "MARKETING": False, "PERSONALIZACAO": False}
    assert corpo["faixa_etaria"] == "35-49" and "data_nascimento" not in corpo
    cliente = ctx.clientes.obter(corpo["id"])
    assert cliente.consentimentos["FIDELIDADE"].versao_politica == "v1.2"
    assert cliente.consentimentos["FIDELIDADE"].registrado_em == "2026-12-18T11:30:00"


def test_ct18b_cadastro_sem_aceite_da_politica_e_recusado(client):
    r = client.post("/api/v1/clientes", json={
        "nome": "Severino Lima", "email": "sev2@exemplo.com", "senha": "Forro@2026",
        "data_nascimento": "1988-04-10", "aceite_politica": False, "versao_politica": "v1.2"})
    assert r.status_code == 400 and r.get_json()["codigo"] == "ACEITE_POLITICA_OBRIGATORIO"


def test_ct19_sem_consentimento_de_fidelidade_nao_acumula_pontos(client, auth, novo_pedido, ctx):
    pedido = novo_pedido("APP", headers=auth("joao")).get_json()
    r = _pagar(client, pedido["id"], headers=auth("joao"))
    assert r.get_json()["status"] == "PAGO" and r.get_json()["pontos_creditados"] == 0
    assert ctx.clientes.obter("cli-joao").pontos == 0


def test_ct20_direitos_do_titular_exportar_revogar_e_excluir(client, auth, novo_pedido):
    h = auth("maria")
    pedido = novo_pedido("APP", headers=h).get_json()
    _pagar(client, pedido["id"], headers=h)
    dados = client.get("/api/v1/clientes/me/dados", headers=h).get_json()
    assert dados["email"] == "maria@exemplo.com" and len(dados["pedidos"]) == 1
    assert "senha_hash" not in dados
    r = client.post("/api/v1/clientes/me/consentimentos", json={"finalidade": "FIDELIDADE", "concedido": False},
                    headers=h)
    assert r.get_json()["consentimentos"]["FIDELIDADE"] is False
    assert client.delete("/api/v1/clientes/me", headers=h).status_code == 204
    r = client.post("/api/v1/auth/login", json={"email": "maria@exemplo.com", "senha": "Raizes@2026"})
    assert r.status_code == 401


def test_ct21_reserva_expirada_antes_do_pagamento(client, auth, novo_pedido, relogio, ctx):
    pedido = novo_pedido("APP", headers=auth("maria")).get_json()
    relogio.avancar(minutes=11)
    r = _pagar(client, pedido["id"], headers=auth("maria"))
    assert r.status_code == 422 and r.get_json()["codigo"] == "RESERVA_EXPIRADA"
    assert ctx.unidades.obter("REC-01").estoque["TAP-CS"] == 50


def test_ct22_cancelamento_de_pedido_pago_exige_gerente(client, auth, novo_pedido, ctx, gateway):
    pedido = novo_pedido("APP", headers=auth("maria")).get_json()
    _pagar(client, pedido["id"], headers=auth("maria"))
    url = f"/api/v1/pedidos/{pedido['id']}/cancelamento"
    r = client.post(url, json={"motivo": "Cliente desistiu"}, headers=auth("atendente"))
    assert r.status_code == 403 and r.get_json()["codigo"] == "APROVACAO_GERENTE_NECESSARIA"
    r = client.post(url, json={"motivo": ""}, headers=auth("gerente"))
    assert r.status_code == 400 and r.get_json()["codigo"] == "MOTIVO_OBRIGATORIO"
    r = client.post(url, json={"motivo": "Cliente desistiu"}, headers=auth("gerente"))
    assert r.status_code == 200 and r.get_json()["status"] == "CANCELADO"
    assert len(gateway.estornos) == 1 and ctx.auditoria.registros("CANCELAMENTO_POS_PAGAMENTO")


def test_ct23_cliente_cancela_pedido_ainda_nao_pago(client, auth, novo_pedido, ctx):
    pedido = novo_pedido("APP", headers=auth("maria")).get_json()
    r = client.post(f"/api/v1/pedidos/{pedido['id']}/cancelamento", headers=auth("maria"))
    assert r.status_code == 200 and r.get_json()["status"] == "CANCELADO"
    assert ctx.unidades.obter("REC-01").estoque["TAP-CS"] == 50
    r = client.post(f"/api/v1/pedidos/{pedido['id']}/cancelamento", headers=auth("maria"))
    assert r.status_code == 409 and r.get_json()["codigo"] == "CANCELAMENTO_NAO_PERMITIDO"


def test_ct24_canal_desativado_na_unidade(client):
    r = client.get("/api/v1/unidades/CAR-02/cardapio?canal=WEB")
    assert r.status_code == 422 and r.get_json()["codigo"] == "CANAL_INDISPONIVEL"
