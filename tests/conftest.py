from datetime import datetime

import pytest

from raizes.api.app import create_app
from raizes.infrastructure.pagamento_mock import GatewayPagamentoMock
from raizes.infrastructure.relogio import RelogioControlado

# Data-base dos testes: 18/12/2026, 11h30 (fora do período junino)
AGORA = datetime(2026, 12, 18, 11, 30)

CREDENCIAIS = {
    "maria": ("maria@exemplo.com", "Raizes@2026"),        # cliente com consentimento de fidelidade
    "joao": ("joao@exemplo.com", "Cuscuz#2026"),          # cliente SEM consentimento de fidelidade
    "atendente": ("ana.atendente@raizes.com", "Balcao!2026"),
    "gerente": ("carlos.gerente@raizes.com", "Gerente!2026"),
}


@pytest.fixture
def relogio():
    return RelogioControlado(AGORA)


@pytest.fixture
def gateway():
    return GatewayPagamentoMock()


@pytest.fixture
def app(relogio, gateway):
    return create_app({"RELOGIO": relogio, "GATEWAY": gateway, "ESTOQUE_PADRAO": 50})


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def ctx(app):
    return app.extensions["raizes"]


@pytest.fixture
def auth(client):
    """auth('maria') -> cabeçalho Authorization pronto para uso."""
    cache = {}

    def _auth(quem: str) -> dict:
        if quem not in cache:
            email, senha = CREDENCIAIS[quem]
            r = client.post("/api/v1/auth/login", json={"email": email, "senha": senha})
            assert r.status_code == 200, r.get_json()
            cache[quem] = {"Authorization": f"Bearer {r.get_json()['token']}"}
        return cache[quem]

    return _auth


@pytest.fixture
def novo_pedido(client):
    def _novo(canal="APP", itens=None, headers=None, unidade="REC-01", **extra):
        corpo = {"unidade_id": unidade, "canal": canal,
                 "itens": itens or [{"produto": "TAP-CS", "quantidade": 2}, {"produto": "SUC-CJ", "quantidade": 1}]}
        corpo.update(extra)
        return client.post("/api/v1/pedidos", json=corpo, headers=headers or {})

    return _novo
