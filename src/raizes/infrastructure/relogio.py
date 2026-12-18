from datetime import datetime, timedelta


class RelogioSistema:
    def agora(self) -> datetime:
        return datetime.now()


class RelogioControlado:
    """Relógio manipulável usado nos testes (expiração de reserva, sazonalidade)."""

    def __init__(self, inicio: datetime):
        self._agora = inicio

    def agora(self) -> datetime:
        return self._agora

    def avancar(self, **kwargs) -> None:
        self._agora += timedelta(**kwargs)
