"""Entidades e regras puras do domínio (sem dependência de framework)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum

from .erros import Conflito


class Canal(str, Enum):
    APP = "APP"
    TOTEM = "TOTEM"
    BALCAO = "BALCAO"
    PICKUP = "PICKUP"
    WEB = "WEB"


# Canais em que o cliente precisa estar autenticado (há conta, histórico e pontos).
# Totem e balcão aceitam pedido anônimo: minimização de dados (LGPD, art. 6º, III).
CANAIS_IDENTIFICADOS = frozenset({Canal.APP, Canal.WEB, Canal.PICKUP})


class FormatoUnidade(str, Enum):
    COMPLETA = "COMPLETA"   # cozinha completa
    REDUZIDA = "REDUZIDA"   # quiosque / formato compacto


class Papel(str, Enum):
    CLIENTE = "CLIENTE"
    ATENDENTE = "ATENDENTE"
    GERENTE = "GERENTE"


class StatusPedido(str, Enum):
    AGUARDANDO_PAGAMENTO = "AGUARDANDO_PAGAMENTO"
    AGUARDANDO_CONFIRMACAO = "AGUARDANDO_CONFIRMACAO"
    PAGAMENTO_RECUSADO = "PAGAMENTO_RECUSADO"
    PAGO = "PAGO"
    EM_PREPARO = "EM_PREPARO"
    PRONTO = "PRONTO"
    ENTREGUE = "ENTREGUE"
    CANCELADO = "CANCELADO"
    EXPIRADO = "EXPIRADO"


S = StatusPedido
TRANSICOES_PERMITIDAS: dict[StatusPedido, frozenset[StatusPedido]] = {
    S.AGUARDANDO_PAGAMENTO: frozenset({S.AGUARDANDO_CONFIRMACAO, S.PAGO, S.PAGAMENTO_RECUSADO, S.CANCELADO, S.EXPIRADO}),
    S.PAGAMENTO_RECUSADO: frozenset({S.AGUARDANDO_CONFIRMACAO, S.PAGO, S.PAGAMENTO_RECUSADO, S.CANCELADO, S.EXPIRADO}),
    S.AGUARDANDO_CONFIRMACAO: frozenset({S.PAGO, S.PAGAMENTO_RECUSADO, S.EXPIRADO}),
    S.PAGO: frozenset({S.EM_PREPARO, S.CANCELADO}),
    S.EM_PREPARO: frozenset({S.PRONTO}),
    S.PRONTO: frozenset({S.ENTREGUE}),
    S.ENTREGUE: frozenset(),
    S.CANCELADO: frozenset(),
    S.EXPIRADO: frozenset(),
}

# Estados em que a reserva de estoque ainda está "presa" ao pedido.
STATUS_COM_RESERVA = frozenset({S.AGUARDANDO_PAGAMENTO, S.PAGAMENTO_RECUSADO, S.AGUARDANDO_CONFIRMACAO})


@dataclass(frozen=True)
class Produto:
    codigo: str
    nome: str
    preco: Decimal
    exige_cozinha_completa: bool = False
    meses_sazonais: frozenset[int] | None = None  # None = disponível o ano todo


@dataclass
class Unidade:
    id: str
    nome: str
    formato: FormatoUnidade
    cardapio_ativo: set[str]
    estoque: dict[str, int]
    canais_ativos: set[Canal]
    abertura: time = time(6, 0)
    fechamento: time = time(22, 0)


def produto_disponivel(produto: Produto, unidade: Unidade, em: date) -> bool:
    """RN01 – um produto só aparece/é vendido se estiver ativo na unidade,
    se a unidade tiver a estrutura de cozinha exigida e se estiver na época."""
    if produto.codigo not in unidade.cardapio_ativo:
        return False
    if produto.exige_cozinha_completa and unidade.formato != FormatoUnidade.COMPLETA:
        return False
    if produto.meses_sazonais is not None and em.month not in produto.meses_sazonais:
        return False
    return True


@dataclass
class ItemPedido:
    produto_codigo: str
    nome: str
    quantidade: int
    preco_unitario: Decimal

    @property
    def subtotal(self) -> Decimal:
        return self.preco_unitario * self.quantidade


@dataclass
class Pedido:
    id: str
    unidade_id: str
    canal: Canal
    itens: list[ItemPedido]
    criado_em: datetime
    reserva_expira_em: datetime
    cliente_id: str | None = None
    horario_retirada: datetime | None = None
    status: StatusPedido = StatusPedido.AGUARDANDO_PAGAMENTO
    tentativas_pagamento: int = 0
    transacao_id: str | None = None
    pontos_creditados: int = 0
    historico: list[tuple[str, str]] = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return sum((i.subtotal for i in self.itens), Decimal("0.00"))

    @property
    def possui_reserva(self) -> bool:
        return self.status in STATUS_COM_RESERVA

    def transicionar(self, novo: StatusPedido, quando: datetime) -> None:
        if novo not in TRANSICOES_PERMITIDAS[self.status]:
            raise Conflito(
                f"Não é possível alterar o pedido de {self.status.value} para {novo.value}.",
                "TRANSICAO_INVALIDA",
            )
        self.historico.append((novo.value, quando.isoformat(timespec="seconds")))
        self.status = novo


@dataclass
class Consentimento:
    finalidade: str
    concedido: bool
    versao_politica: str
    canal: str
    registrado_em: str


@dataclass
class Cliente:
    id: str
    nome: str | None
    email: str | None
    senha_hash: str | None
    faixa_etaria: str | None           # guardamos só a faixa, não a data (minimização)
    cpf: str | None = None             # opcional: só se o cliente quiser CPF na nota
    papel: Papel = Papel.CLIENTE
    pontos: int = 0
    consentimentos: dict[str, Consentimento] = field(default_factory=dict)
    anonimizado: bool = False


def faixa_etaria(nascimento: date, hoje: date) -> str:
    idade = hoje.year - nascimento.year - ((hoje.month, hoje.day) < (nascimento.month, nascimento.day))
    if idade < 18:
        return "MENOR_DE_18"
    if idade <= 24:
        return "18-24"
    if idade <= 34:
        return "25-34"
    if idade <= 49:
        return "35-49"
    if idade <= 64:
        return "50-64"
    return "65+"
