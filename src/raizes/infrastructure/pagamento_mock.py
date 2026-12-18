"""Simulador (mock) do provedor externo de pagamentos.

A Raízes do Nordeste não processa pagamentos: apenas solicita, recebe a
resposta, registra e atualiza o pedido. Este mock reproduz, de forma
determinística, os comportamentos que precisamos testar:

    tok_aprovado      -> pagamento aprovado
    tok_recusado      -> recusado pelo emissor
    tok_timeout       -> provedor não responde dentro do limite (timeout)
    tok_indisponivel  -> provedor fora do ar (HTTP 503)

Qualquer chamada repetida com a mesma chave de idempotência devolve o mesmo
resultado e NÃO gera nova cobrança — comportamento exigido do provedor real.
"""
from __future__ import annotations

import random
import threading
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal


class TimeoutProvedor(Exception):
    pass


class ProvedorIndisponivel(Exception):
    pass


@dataclass(frozen=True)
class ResultadoPagamento:
    status: str            # APROVADO | RECUSADO
    transacao_id: str
    motivo: str | None = None


class GatewayPagamentoMock:
    def __init__(self, latencia_ms: tuple[int, int] = (0, 0), semente: int = 42):
        self._latencia = latencia_ms
        self._rnd = random.Random(semente)
        self._por_chave: dict[str, ResultadoPagamento] = {}
        self._lock = threading.Lock()
        self.cobrancas_efetivas = 0
        self.chamadas = 0
        self.estornos: list[str] = []

    def _simular_latencia(self) -> None:
        minimo, maximo = self._latencia
        if maximo:
            time.sleep(self._rnd.uniform(minimo, maximo) / 1000)

    def autorizar(self, valor: Decimal, token: str, chave_idempotencia: str) -> ResultadoPagamento:
        self._simular_latencia()
        with self._lock:
            self.chamadas += 1
            if chave_idempotencia in self._por_chave:
                return self._por_chave[chave_idempotencia]
            if token == "tok_timeout":
                raise TimeoutProvedor("provedor não respondeu em 5 s")
            if token == "tok_indisponivel":
                raise ProvedorIndisponivel("HTTP 503 do provedor")
            transacao = f"trx_{uuid.uuid4().hex[:12]}"
            if token == "tok_aprovado":
                resultado = ResultadoPagamento("APROVADO", transacao)
                self.cobrancas_efetivas += 1
            else:
                resultado = ResultadoPagamento("RECUSADO", transacao, "Recusado pelo emissor")
            self._por_chave[chave_idempotencia] = resultado
            return resultado

    def estornar(self, transacao_id: str) -> None:
        with self._lock:
            self.estornos.append(transacao_id)
