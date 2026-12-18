"""Testes de segurança (OWASP Top 10:2025) e de privacidade (LGPD)."""
import json

import pytest

pytestmark = pytest.mark.security


def test_cabecalhos_de_seguranca_em_todas_as_respostas(client):
    for r in (client.get("/health"), client.get("/rota-inexistente")):
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        assert r.headers["Cache-Control"] == "no-store"
        assert "default-src 'none'" in r.headers["Content-Security-Policy"]
        assert r.headers["Strict-Transport-Security"].startswith("max-age=")


def test_erro_inesperado_nao_vaza_detalhe_interno(client, ctx, monkeypatch):
    def quebrar(*_):
        raise RuntimeError("senha do banco: postgres123")
    monkeypatch.setattr(ctx.checkout, "cardapio", quebrar)
    r = client.get("/api/v1/unidades/REC-01/cardapio?canal=APP")
    assert r.status_code == 500 and r.get_json()["codigo"] == "ERRO_INTERNO"
    assert "postgres123" not in r.get_data(as_text=True) and "Traceback" not in r.get_data(as_text=True)


def test_token_adulterado_ou_sem_bearer_e_rejeitado(client, auth):
    token = auth("maria")["Authorization"]
    for cabecalho in (token[:-3] + "abc", "Basic abc", token.replace("Bearer ", "Bearer x")):
        r = client.get("/api/v1/clientes/me/dados", headers={"Authorization": cabecalho})
        assert r.status_code == 401 and r.get_json()["codigo"] == "TOKEN_INVALIDO"


@pytest.mark.parametrize("unidade", ["REC-01' OR '1'='1", "../../etc/passwd", "REC-01;DROP TABLE pedidos"])
def test_entrada_maliciosa_em_parametro_de_rota(client, unidade):
    r = client.get(f"/api/v1/unidades/{unidade}/cardapio?canal=APP")
    assert r.status_code in (404,) and r.get_json()["codigo"] in ("UNIDADE_NAO_ENCONTRADA", "HTTP_404")


def test_script_em_parametro_nao_e_ecoado(client):
    r = client.get("/api/v1/unidades/REC-01/cardapio?canal=<script>alert(1)</script>")
    assert r.status_code == 400 and "<script>" not in r.get_data(as_text=True)


@pytest.mark.parametrize("corpo", ["{nao e json", "[1,2,3]", ""])
def test_json_malformado_retorna_400(client, corpo):
    r = client.post("/api/v1/pedidos", data=corpo, content_type="application/json")
    assert r.status_code == 400 and r.get_json()["codigo"] == "JSON_INVALIDO"


def test_webhook_sem_assinatura_e_corpo_invalido(client):
    assert client.post("/api/v1/webhooks/pagamento", json={"x": 1}).status_code == 401


def test_hash_de_senha_nunca_aparece_em_respostas(client, auth):
    r = client.get("/api/v1/clientes/me/dados", headers=auth("maria"))
    assert "pbkdf2" not in r.get_data(as_text=True) and "senha" not in r.get_json()


def test_auditoria_nao_registra_dado_pessoal_em_claro(client, ctx):
    client.post("/api/v1/auth/login", json={"email": "maria@exemplo.com", "senha": "Errada@1"})
    client.post("/api/v1/clientes", json={
        "nome": "Joana Prado", "email": "joana@exemplo.com", "senha": "Forro@2026", "cpf": "529.982.247-25",
        "data_nascimento": "1999-01-01", "aceite_politica": True, "versao_politica": "v1.2"})
    log = json.dumps(ctx.auditoria.registros(), ensure_ascii=False)
    assert "maria@exemplo.com" not in log and "joana@exemplo.com" not in log
    assert "m***@exemplo.com" in log and "Errada@1" not in log and "529.982.247-25" not in log


def test_menor_de_idade_nao_pode_ativar_marketing(client):
    corpo = {"nome": "Pedro Neto", "email": "pedro@exemplo.com", "senha": "Forro@2026",
             "data_nascimento": "2010-05-05", "aceite_politica": True, "versao_politica": "v1.2",
             "consentimentos": {"MARKETING": True}}
    r = client.post("/api/v1/clientes", json=corpo)
    assert r.status_code == 400 and r.get_json()["codigo"] == "CONSENTIMENTO_NAO_PERMITIDO"
    corpo["consentimentos"] = {"FIDELIDADE": True}
    assert client.post("/api/v1/clientes", json=corpo).status_code == 201


def test_cpf_e_opcional_mas_validado_quando_informado(client):
    base = {"nome": "Rita Melo", "senha": "Forro@2026", "data_nascimento": "1995-02-02",
            "aceite_politica": True, "versao_politica": "v1.2"}
    assert client.post("/api/v1/clientes", json={**base, "email": "rita@exemplo.com"}).status_code == 201
    r = client.post("/api/v1/clientes", json={**base, "email": "rita2@exemplo.com", "cpf": "111.111.111-11"})
    assert r.status_code == 400 and r.get_json()["codigo"] == "CPF_INVALIDO"


@pytest.mark.parametrize("campo,valor,codigo", [
    ("nome", "A", "NOME_INVALIDO"), ("email", "invalido", "EMAIL_INVALIDO"), ("senha", "123", "SENHA_FRACA"),
    ("data_nascimento", "2030-01-01", "DATA_NASCIMENTO_INVALIDA"), ("data_nascimento", "ontem", "DATA_NASCIMENTO_INVALIDA"),
    ("consentimentos", {"VENDER_DADOS": True}, "CONSENTIMENTO_INVALIDO"),
])
def test_validacao_de_cadastro(client, campo, valor, codigo):
    corpo = {"nome": "Rita Melo", "email": "rita3@exemplo.com", "senha": "Forro@2026",
             "data_nascimento": "1995-02-02", "aceite_politica": True, "versao_politica": "v1.2", campo: valor}
    r = client.post("/api/v1/clientes", json=corpo)
    assert r.status_code == 400 and r.get_json()["codigo"] == codigo


def test_email_duplicado_nao_revela_cadastro_existente(client):
    r = client.post("/api/v1/clientes", json={
        "nome": "Outra Maria", "email": "maria@exemplo.com", "senha": "Forro@2026",
        "data_nascimento": "1990-01-01", "aceite_politica": True, "versao_politica": "v1.2"})
    assert r.status_code == 409 and "maria@exemplo.com" not in r.get_data(as_text=True)


def test_revogacao_de_fidelidade_interrompe_acumulo(client, auth, novo_pedido, ctx):
    h = auth("maria")
    client.post("/api/v1/clientes/me/consentimentos", json={"finalidade": "FIDELIDADE", "concedido": False}, headers=h)
    pedido = novo_pedido("APP", headers=h).get_json()
    r = client.post(f"/api/v1/pedidos/{pedido['id']}/pagamento",
                    json={"meio": "PIX", "token_pagamento": "tok_aprovado"}, headers=h)
    assert r.get_json()["pontos_creditados"] == 0
    assert ctx.auditoria.registros("CONSENTIMENTO_REVOGADO")


def test_consentimento_invalido_e_restricao_para_menores_na_atualizacao(client, auth, ctx):
    h = auth("maria")
    r = client.post("/api/v1/clientes/me/consentimentos", json={"finalidade": "MARKETING", "concedido": "sim"}, headers=h)
    assert r.status_code == 400
    ctx.clientes.obter("cli-maria").faixa_etaria = "MENOR_DE_18"
    r = client.post("/api/v1/clientes/me/consentimentos", json={"finalidade": "MARKETING", "concedido": True}, headers=h)
    assert r.status_code == 400 and r.get_json()["codigo"] == "CONSENTIMENTO_NAO_PERMITIDO"


def test_rotas_protegidas_exigem_autenticacao(client):
    assert client.get("/api/v1/clientes/me/dados").status_code == 401
    assert client.delete("/api/v1/clientes/me").status_code == 401
