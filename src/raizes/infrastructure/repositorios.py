"""Repositórios em memória + massa de dados de demonstração.

Em produção seriam substituídos por PostgreSQL (dados transacionais) e Redis
(reservas e cache de cardápio). A interface é a mesma, por isso os testes de
aplicação continuam válidos quando a infraestrutura muda.
"""
from __future__ import annotations

import threading
from datetime import date, time
from functools import cache
from decimal import Decimal

from raizes.domain.erros import Conflito, NaoEncontrado
from raizes.domain.modelos import (Canal, Cliente, Consentimento, FormatoUnidade, Papel,
                                   Pedido, Produto, Unidade)
from raizes.infrastructure.seguranca import hash_senha


class RepositorioUnidades:
    def __init__(self, unidades: list[Unidade]):
        self._dados = {u.id: u for u in unidades}
        self._lock = threading.Lock()

    def obter(self, unidade_id: str) -> Unidade:
        try:
            return self._dados[unidade_id]
        except KeyError:
            raise NaoEncontrado("Unidade não encontrada.", "UNIDADE_NAO_ENCONTRADA") from None

    def reservar(self, unidade_id: str, quantidades: dict[str, int], nomes: dict[str, str]) -> None:
        """Reserva atômica: ou reserva todos os itens, ou nenhum (evita overselling)."""
        unidade = self.obter(unidade_id)
        with self._lock:
            for codigo, qtd in quantidades.items():
                saldo = unidade.estoque.get(codigo, 0)
                if saldo < qtd:
                    raise Conflito(
                        f"Restam apenas {saldo} unidade(s) de {nomes[codigo]} nesta loja.",
                        "ESTOQUE_INSUFICIENTE",
                    )
            for codigo, qtd in quantidades.items():
                unidade.estoque[codigo] -= qtd

    def liberar(self, unidade_id: str, quantidades: dict[str, int]) -> None:
        unidade = self.obter(unidade_id)
        with self._lock:
            for codigo, qtd in quantidades.items():
                unidade.estoque[codigo] = unidade.estoque.get(codigo, 0) + qtd


class RepositorioProdutos:
    def __init__(self, produtos: list[Produto]):
        self._dados = {p.codigo: p for p in produtos}

    def obter(self, codigo: str) -> Produto | None:
        return self._dados.get(codigo)

    def todos(self) -> list[Produto]:
        return list(self._dados.values())


class RepositorioPedidos:
    def __init__(self):
        self._dados: dict[str, Pedido] = {}
        self._lock = threading.RLock()

    @property
    def lock(self):
        return self._lock

    def salvar(self, pedido: Pedido) -> None:
        with self._lock:
            self._dados[pedido.id] = pedido

    def obter(self, pedido_id: str) -> Pedido:
        pedido = self._dados.get(pedido_id)
        if pedido is None:
            raise NaoEncontrado("Pedido não encontrado.", "PEDIDO_NAO_ENCONTRADO")
        return pedido

    def por_transacao(self, transacao_id: str) -> Pedido | None:
        return next((p for p in self._dados.values() if p.transacao_id == transacao_id), None)

    def todos(self) -> list[Pedido]:
        return list(self._dados.values())

    def do_cliente(self, cliente_id: str) -> list[Pedido]:
        return [p for p in self._dados.values() if p.cliente_id == cliente_id]


class RepositorioClientes:
    def __init__(self):
        self._dados: dict[str, Cliente] = {}
        self._lock = threading.Lock()

    def salvar(self, cliente: Cliente) -> None:
        with self._lock:
            self._dados[cliente.id] = cliente

    def obter(self, cliente_id: str) -> Cliente:
        cliente = self._dados.get(cliente_id)
        if cliente is None:
            raise NaoEncontrado("Cliente não encontrado.", "CLIENTE_NAO_ENCONTRADO")
        return cliente

    def por_email(self, email: str) -> Cliente | None:
        email = (email or "").strip().lower()
        return next((c for c in self._dados.values() if c.email == email), None)


# --------------------------------------------------------------------------
# Massa de dados sintética (nenhum dado real de cliente — LGPD)
# --------------------------------------------------------------------------
PRODUTOS_DEMO = [
    Produto("TAP-CS", "Tapioca de carne de sol", Decimal("18.90")),
    Produto("CUS-RC", "Cuscuz recheado", Decimal("16.50")),
    Produto("BOL-MX", "Bolo de macaxeira", Decimal("9.00")),
    Produto("SUC-CJ", "Suco de cajá 400 ml", Decimal("8.50")),
    Produto("CAF-CD", "Café coado", Decimal("5.00")),
    Produto("CAN-JN", "Canjica (junina)", Decimal("11.00"), meses_sazonais=frozenset({6, 7})),
    Produto("BAI-DD", "Baião de dois", Decimal("29.90"), exige_cozinha_completa=True),
]


def criar_unidades_demo(estoque_padrao: int = 50) -> list[Unidade]:
    todos = {p.codigo for p in PRODUTOS_DEMO}
    return [
        Unidade("REC-01", "Recife – Boa Viagem", FormatoUnidade.COMPLETA, set(todos),
                {c: estoque_padrao for c in todos}, set(Canal)),
        Unidade("CAR-02", "Caruaru – Centro (quiosque)", FormatoUnidade.REDUZIDA, set(todos),
                {c: estoque_padrao for c in todos}, {Canal.APP, Canal.TOTEM, Canal.BALCAO, Canal.PICKUP}),
        Unidade("SPO-03", "São Paulo – Paulista", FormatoUnidade.COMPLETA, set(todos) - {"SUC-CJ"},
                {c: estoque_padrao for c in todos}, set(Canal), abertura=time(7, 0), fechamento=time(21, 0)),
    ]


@cache
def _hash_demo(senha: str) -> str:
    # hash calculado uma única vez por execução (acelera a suíte de testes)
    return hash_senha(senha)


def criar_clientes_demo(repo: RepositorioClientes, hoje: date) -> None:
    def consent(fin, ok):
        return Consentimento(fin, ok, "v1.2", "APP", f"{hoje.isoformat()}T09:00:00")

    repo.salvar(Cliente("cli-maria", "Maria das Dores", "maria@exemplo.com", _hash_demo("Raizes@2026"),
                        "35-49", consentimentos={"FIDELIDADE": consent("FIDELIDADE", True),
                                                 "MARKETING": consent("MARKETING", False)}))
    repo.salvar(Cliente("cli-joao", "João Batista", "joao@exemplo.com", _hash_demo("Cuscuz#2026"),
                        "25-34", consentimentos={"FIDELIDADE": consent("FIDELIDADE", False)}))
    repo.salvar(Cliente("op-ana", "Ana (atendente)", "ana.atendente@raizes.com", _hash_demo("Balcao!2026"),
                        None, papel=Papel.ATENDENTE))
    repo.salvar(Cliente("op-carlos", "Carlos (gerente)", "carlos.gerente@raizes.com", _hash_demo("Gerente!2026"),
                        None, papel=Papel.GERENTE))
