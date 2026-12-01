"""Indicadores técnicos sencillos sobre listas de cierres."""
from __future__ import annotations

import math


def sma(v: list[float], n: int) -> float | None:
    return sum(v[-n:]) / n if len(v) >= n else None


def rsi(v: list[float], n: int = 14) -> float | None:
    if len(v) <= n:
        return None
    subidas = bajadas = 0.0
    for a, b in zip(v[-n - 1:-1], v[-n:]):
        d = b - a
        if d > 0:
            subidas += d
        else:
            bajadas -= d
    if bajadas == 0:
        return 100.0
    rs = (subidas / n) / (bajadas / n)
    return 100 - 100 / (1 + rs)


def momentum(v: list[float], n: int = 20) -> float | None:
    return v[-1] / v[-n - 1] - 1 if len(v) > n else None


def volatilidad(v: list[float], n: int = 20) -> float | None:
    if len(v) <= n:
        return None
    r = [math.log(b / a) for a, b in zip(v[-n - 1:-1], v[-n:])]
    m = sum(r) / n
    return math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1)) * math.sqrt(252)


def resumen(v: list[float]) -> dict:
    """Indicadores redondeados para mostrar en la app o enviar a Claude."""
    def r(x, d=4):
        return None if x is None else round(x, d)
    s20, s50 = sma(v, 20), sma(v, 50)
    return {
        "precio": r(v[-1]),
        "sma20": r(s20),
        "sma50": r(s50),
        "tendencia": None if s20 is None or s50 is None else ("alcista" if s20 > s50 else "bajista"),
        "rsi14": r(rsi(v), 1),
        "momentum20": r(momentum(v, 20)),
        "var_1d": r(v[-1] / v[-2] - 1) if len(v) > 1 else None,
        "volatilidad_anual": r(volatilidad(v)),
    }
