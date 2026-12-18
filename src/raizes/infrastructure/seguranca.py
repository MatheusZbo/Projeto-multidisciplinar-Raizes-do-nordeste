"""Primitivas de segurança: hash de senha, token assinado, limitador de
tentativas e assinatura de webhook. Usa apenas a biblioteca padrão."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
from datetime import datetime, timedelta

ITERACOES_PBKDF2 = 100_000


def hash_senha(senha: str, sal: bytes | None = None) -> str:
    sal = sal or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode(), sal, ITERACOES_PBKDF2)
    return f"pbkdf2${sal.hex()}${dk.hex()}"


def conferir_senha(senha: str, armazenado: str | None) -> bool:
    if not armazenado:
        return False
    _, sal_hex, dk_hex = armazenado.split("$")
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode(), bytes.fromhex(sal_hex), ITERACOES_PBKDF2)
    return hmac.compare_digest(dk.hex(), dk_hex)


def _b64(dados: bytes) -> str:
    return base64.urlsafe_b64encode(dados).decode().rstrip("=")


def _unb64(texto: str) -> bytes:
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def gerar_token(sujeito: str, papel: str, segredo: str, agora: datetime, minutos: int = 30) -> str:
    carga = {"sub": sujeito, "papel": papel, "exp": (agora + timedelta(minutes=minutos)).isoformat()}
    corpo = _b64(json.dumps(carga, separators=(",", ":")).encode())
    assinatura = _b64(hmac.new(segredo.encode(), corpo.encode(), hashlib.sha256).digest())
    return f"{corpo}.{assinatura}"


def validar_token(token: str, segredo: str, agora: datetime) -> dict | None:
    try:
        corpo, assinatura = token.split(".")
        esperado = _b64(hmac.new(segredo.encode(), corpo.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(esperado, assinatura):
            return None
        carga = json.loads(_unb64(corpo))
        if datetime.fromisoformat(carga["exp"]) < agora:
            return None
        return carga
    except (ValueError, KeyError, json.JSONDecodeError):
        return None


def assinar_webhook(corpo: bytes, segredo: str) -> str:
    return hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()


def assinatura_webhook_valida(corpo: bytes, assinatura: str | None, segredo: str) -> bool:
    if not assinatura:
        return False
    return hmac.compare_digest(assinar_webhook(corpo, segredo), assinatura)


class LimitadorTentativas:
    """Bloqueia a chave (e-mail) após N falhas dentro da janela (anti força bruta)."""

    def __init__(self, maximo: int = 5, janela_min: int = 15):
        self.maximo = maximo
        self.janela = timedelta(minutes=janela_min)
        self._falhas: dict[str, list[datetime]] = {}
        self._lock = threading.Lock()

    def bloqueado(self, chave: str, agora: datetime) -> bool:
        with self._lock:
            recentes = [t for t in self._falhas.get(chave, []) if agora - t < self.janela]
            self._falhas[chave] = recentes
            return len(recentes) >= self.maximo

    def registrar_falha(self, chave: str, agora: datetime) -> None:
        with self._lock:
            self._falhas.setdefault(chave, []).append(agora)

    def limpar(self, chave: str) -> None:
        with self._lock:
            self._falhas.pop(chave, None)
