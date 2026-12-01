"""Métricas para comparar carteras: rentabilidad, caída máxima, volatilidad y Sharpe."""
from __future__ import annotations

import math


def _diarios(serie: list[tuple[str, float]]) -> list[float]:
    """Último valor de cada día (en modo real hay un valor por ciclo, cada pocos minutos)."""
    por_dia: dict[str, float] = {}
    for fecha, valor in serie:
        por_dia[fecha[:10]] = valor
    return [por_dia[d] for d in sorted(por_dia)]


def metricas(serie: list[tuple[str, float]]) -> dict:
    """`serie`: (fecha, valor) en orden. Sharpe y volatilidad son anuales, con rentabilidades
    diarias y tipo sin riesgo 0; hacen falta al menos 5 días para calcularlos."""
    valores = [v for _, v in serie if v]
    if len(valores) < 2:
        return {"rentabilidad": None, "max_drawdown": None, "volatilidad": None, "sharpe": None, "dias": 0}
    pico, max_dd = valores[0], 0.0
    for v in valores:
        pico = max(pico, v)
        max_dd = min(max_dd, v / pico - 1)
    diarios = _diarios([(f, v) for f, v in serie if v])
    rent = [b / a - 1 for a, b in zip(diarios, diarios[1:])]
    vol = sharpe = None
    if len(rent) >= 5:
        media = sum(rent) / len(rent)
        desv = math.sqrt(sum((r - media) ** 2 for r in rent) / (len(rent) - 1))
        vol = desv * math.sqrt(252)
        sharpe = media / desv * math.sqrt(252) if desv > 0 else None
    r = lambda x, d=4: None if x is None else round(x, d)  # noqa: E731
    return {"rentabilidad": r(valores[-1] / valores[0] - 1), "max_drawdown": r(max_dd),
            "volatilidad": r(vol), "sharpe": r(sharpe, 2), "dias": len(diarios)}
