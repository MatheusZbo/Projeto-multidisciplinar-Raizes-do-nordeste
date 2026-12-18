"""Regras do programa de fidelização."""
from decimal import Decimal, ROUND_FLOOR

PONTOS_POR_REAL = 1


def calcular_pontos(valor_pago: Decimal) -> int:
    """RN07 – 1 ponto a cada R$ 1,00 efetivamente pago (centavos descartados)."""
    if valor_pago <= 0:
        return 0
    return int(valor_pago.to_integral_value(rounding=ROUND_FLOOR)) * PONTOS_POR_REAL
