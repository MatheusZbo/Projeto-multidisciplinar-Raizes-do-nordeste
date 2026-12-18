"""Trilha de auditoria com mascaramento de dados pessoais.

Operações sensíveis (cancelamento, pagamento em dinheiro, revogação de
consentimento, anonimização) são registradas para a matriz, mas nenhum dado
pessoal sai em claro no log (LGPD art. 46 / OWASP A09).
"""
import re
import threading

CAMPOS_SENSIVEIS = {"cpf", "email", "senha", "token", "token_pagamento", "nome"}


def mascarar_cpf(cpf: str) -> str:
    digitos = re.sub(r"\D", "", cpf or "")
    if len(digitos) != 11:
        return "***"
    return f"***.***.***-{digitos[-2:]}"


def mascarar_email(email: str) -> str:
    if not email or "@" not in email:
        return "***"
    usuario, dominio = email.split("@", 1)
    return f"{usuario[0]}***@{dominio}"


def sanitizar(dados: dict) -> dict:
    limpo = {}
    for chave, valor in dados.items():
        if chave == "cpf":
            limpo[chave] = mascarar_cpf(str(valor))
        elif chave == "email":
            limpo[chave] = mascarar_email(str(valor))
        elif chave in CAMPOS_SENSIVEIS:
            limpo[chave] = "[REMOVIDO]"
        else:
            limpo[chave] = valor
    return limpo


class Auditoria:
    def __init__(self):
        self._registros: list[dict] = []
        self._lock = threading.Lock()

    def registrar(self, acao: str, ator: str, quando: str, **dados) -> None:
        with self._lock:
            self._registros.append({"acao": acao, "ator": ator, "quando": quando, "dados": sanitizar(dados)})

    def registros(self, acao: str | None = None) -> list[dict]:
        return [r for r in self._registros if acao is None or r["acao"] == acao]
