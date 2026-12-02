"""Horario de las bolsas: el agente solo opera un valor si su mercado está abierto.

Fuente principal: el periodo de negociación que devuelve Yahoo (tiene en cuenta
festivos). Si no está disponible, se usa un horario fijo por bolsa.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

# Sufijo de Yahoo -> (zona horaria, apertura, cierre)
BOLSAS = {
    ".MC": ("Europe/Madrid", time(9, 0), time(17, 30)),
    ".PA": ("Europe/Paris", time(9, 0), time(17, 30)),
    ".DE": ("Europe/Berlin", time(9, 0), time(17, 30)),
    ".AS": ("Europe/Amsterdam", time(9, 0), time(17, 30)),
    ".MI": ("Europe/Rome", time(9, 0), time(17, 30)),
    ".L": ("Europe/London", time(8, 0), time(16, 30)),
}
USA = ("America/New_York", time(9, 30), time(16, 0))
ZONA_LOCAL = ZoneInfo("Europe/Madrid")


def bolsa(simbolo: str) -> tuple[str, time, time]:
    for sufijo, datos in BOLSAS.items():
        if simbolo.upper().endswith(sufijo):
            return datos
    return USA


def es_cripto(simbolo: str) -> bool:
    return simbolo.upper().endswith(("-USD", "-EUR"))


def abierto_por_horario(simbolo: str, ahora: datetime | None = None) -> bool:
    """Horario fijo, sin festivos. Respaldo cuando Yahoo no da el periodo de negociación."""
    if es_cripto(simbolo):
        return True
    zona, apertura, cierre = bolsa(simbolo)
    ahora = (ahora or datetime.now(timezone.utc)).astimezone(ZoneInfo(zona))
    return ahora.weekday() < 5 and apertura <= ahora.time() < cierre


def abierto(simbolo: str, periodo: tuple[int, int] | None, ahora: datetime | None = None) -> bool:
    """periodo = (inicio, fin) en segundos epoch de la sesión regular según Yahoo."""
    if es_cripto(simbolo):
        return True
    if periodo:
        t = (ahora or datetime.now(timezone.utc)).timestamp()
        return periodo[0] <= t < periodo[1]
    return abierto_por_horario(simbolo, ahora)


NOMBRES = {"Europe/Madrid": "Madrid", "America/New_York": "Nueva York", "Europe/Paris": "París",
           "Europe/Berlin": "Fráncfort", "Europe/Amsterdam": "Ámsterdam", "Europe/Rome": "Milán",
           "Europe/London": "Londres"}


def proxima_apertura(simbolos: list[str], ahora: datetime | None = None) -> tuple[str, datetime] | None:
    """Próxima apertura (por horario fijo, sin contar festivos) de alguna bolsa de `simbolos`."""
    ahora = ahora or datetime.now(timezone.utc)
    mejor: tuple[str, datetime] | None = None
    for zona, apertura, _ in {bolsa(s) for s in simbolos if not es_cripto(s)}:
        z = ZoneInfo(zona)
        hoy = ahora.astimezone(z).date()
        for d in range(8):
            dia = hoy + timedelta(days=d)
            if dia.weekday() >= 5:
                continue
            inicio = datetime.combine(dia, apertura, tzinfo=z)
            if inicio > ahora:
                if mejor is None or inicio < mejor[1]:
                    mejor = (NOMBRES.get(zona, zona.split("/")[-1]), inicio)
                break
    return mejor


def hora_local(ts: float | None = None) -> str:
    """Fecha y hora en España, formato corto para la app."""
    d = datetime.fromtimestamp(ts, timezone.utc) if ts else datetime.now(timezone.utc)
    return d.astimezone(ZONA_LOCAL).strftime("%Y-%m-%d %H:%M")
