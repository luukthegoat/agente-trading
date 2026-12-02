"""Datos de mercado: cotizaciones reales de Yahoo Finance o series sintéticas.

Todos los precios se convierten a la moneda de la cartera (dólares por defecto; también
euros). En modo "replay" el mercado recorre
el histórico diario día a día (un ciclo = una sesión), lo que permite ver al
agente operar en minutos. En modo "real" cada ciclo usa el último precio.
"""
from __future__ import annotations

import json
import logging
import math
import random
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from . import horario

log = logging.getLogger(__name__)

URL_YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{simbolo}?range={rango}&interval=1d"
CABECERAS = {"User-Agent": "Mozilla/5.0 (paper-trading-simulator)"}

FX_DEFECTO = 1.08   # dólares por euro si no se puede descargar el tipo de cambio

# Precio inicial aproximado para las series sintéticas (ya en la moneda de la cartera)
PRECIO_BASE = {"AAPL": 210, "MSFT": 390, "NVDA": 120, "AMZN": 180, "SPY": 520,
               "SAN.MC": 4.5, "ITX.MC": 48, "IBE.MC": 13.5}


@dataclass
class Serie:
    simbolo: str
    fechas: list[str]
    cierres: list[float]          # en la moneda de la cartera
    moneda: str = "EUR"
    fuente: str = "sintetico"
    vivo: dict = field(default_factory=dict)   # precio en vivo (ya convertido), hora y sesión (solo Yahoo)


def _descargar_yahoo(simbolo: str, rango: str = "1y", timeout: float = 8) -> tuple[list[str], list[float], str, dict]:
    req = urllib.request.Request(URL_YAHOO.format(simbolo=simbolo, rango=rango), headers=CABECERAS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        datos = json.load(r)
    return _parsear_yahoo(simbolo, datos)


def _parsear_yahoo(simbolo: str, datos: dict) -> tuple[list[str], list[float], str, dict]:
    """Devuelve (fechas, cierres, moneda, vivo) donde vivo = precio actual, su hora y la sesión."""
    res = datos["chart"]["result"][0]
    meta = res["meta"]
    moneda = meta.get("currency", "USD")
    regular = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    vivo = {
        "precio": meta.get("regularMarketPrice"),
        "ts": meta.get("regularMarketTime"),
        "periodo": (regular["start"], regular["end"]) if "start" in regular and "end" in regular else None,
        "nombre": meta.get("longName") or meta.get("shortName"),
    }
    ts = res.get("timestamp") or []
    cierres = res["indicators"]["quote"][0]["close"]
    fechas, valores = [], []
    for t, c in zip(ts, cierres):
        if c is None:
            continue
        fechas.append(date.fromtimestamp(t).isoformat())
        valores.append(float(c))
    if len(valores) < 30:
        raise ValueError(f"Muy pocos datos para {simbolo}")
    return fechas, valores, moneda, vivo


def _serie_sintetica(simbolo: str, dias: int = 260, semilla: int | None = None) -> Serie:
    """Paseo aleatorio geométrico con tendencia y volatilidad propias de cada símbolo."""
    rnd = random.Random(semilla if semilla is not None else sum(map(ord, simbolo)))
    precio = PRECIO_BASE.get(simbolo, rnd.uniform(20, 300))
    deriva = rnd.uniform(-0.0004, 0.0012)
    vol = rnd.uniform(0.012, 0.03)
    fechas, cierres = [], []
    d = date.today() - timedelta(days=int(dias * 1.45))
    while len(cierres) < dias:
        d += timedelta(days=1)
        if d.weekday() >= 5:
            continue
        # Cambio de régimen ocasional para que haya tendencias
        if rnd.random() < 0.02:
            deriva = rnd.uniform(-0.002, 0.0025)
        precio *= math.exp(deriva - vol * vol / 2 + vol * rnd.gauss(0, 1))
        fechas.append(d.isoformat())
        cierres.append(round(precio, 4))
    return Serie(simbolo, fechas, cierres, "EUR", "sintetico")


def _factor(moneda: str, base: str, eurusd: float | None) -> float:
    """Multiplicador para pasar un precio en `moneda` a `base` (USD o EUR). eurusd = dólares por euro."""
    eurusd = eurusd or FX_DEFECTO
    if moneda == "GBp":          # peniques
        return _factor("GBP", base, eurusd) / 100
    a_eur = {"EUR": 1.0, "USD": 1 / eurusd, "GBP": 1.17}.get(moneda, 1 / eurusd)
    return a_eur if base == "EUR" else a_eur * eurusd


def _factor_eur(moneda: str, fx_actual: float | None) -> float:
    """Divisor para pasar un precio en `moneda` a euros (compatibilidad)."""
    return 1 / _factor(moneda, "EUR", fx_actual)


def _a_base(fechas: list[str], valores: list[float], moneda: str, fx: dict[str, float] | None,
            base: str = "EUR") -> list[float]:
    """Convierte una serie diaria a la moneda base con el tipo de cambio de cada día."""
    if moneda == base:
        return valores
    if not fx:
        f = _factor(moneda, base, None)
        return [v * f for v in valores]
    ultimo = next(iter(fx.values()))
    res = []
    for d, v in zip(fechas, valores):
        ultimo = fx.get(d, ultimo)
        res.append(v * _factor(moneda, base, ultimo))
    return res


def _a_eur(fechas: list[str], valores: list[float], moneda: str, fx: dict[str, float] | None) -> list[float]:
    return _a_base(fechas, valores, moneda, fx, "EUR")


@dataclass
class Mercado:
    simbolos: list[str]
    fuente: str = "auto"          # auto | yahoo | sintetico
    modo: str = "replay"          # replay | real
    calentamiento: int = 60       # sesiones previas que el agente "ve" antes de empezar
    series: dict[str, Serie] = field(default_factory=dict)
    fechas: list[str] = field(default_factory=list)
    matriz: dict[str, list[float]] = field(default_factory=dict)
    cursor: int = 0
    avisos: list[str] = field(default_factory=list)
    minutos_retraso_max: int = 90   # cotización más antigua que esto con la bolsa "abierta" = no fiable
    moneda: str = "EUR"             # moneda de la cartera: USD | EUR
    eurusd: float | None = None     # último tipo de cambio (dólares por euro), si se pudo descargar

    # ------------------------------------------------------------------ carga
    def cargar(self, rango: str = "1y") -> None:
        self.avisos.clear()
        fx: dict[str, float] | None = None
        fx_actual: float | None = None
        descargas: dict[str, object] = {}
        if self.fuente != "sintetico":
            # Todas las descargas en paralelo: arrancar no debe tardar 10 veces más que una sola
            def bajar(sim):
                try:
                    return _descargar_yahoo(sim, rango)
                except Exception as e:  # noqa: BLE001
                    return e
            with ThreadPoolExecutor(max_workers=10) as ex:
                descargas = dict(zip(["EURUSD=X", *self.simbolos], ex.map(bajar, ["EURUSD=X", *self.simbolos])))
            r = descargas["EURUSD=X"]
            if isinstance(r, Exception):
                self.avisos.append(f"Sin tipo de cambio EUR/USD ({r.__class__.__name__}); se usa {FX_DEFECTO}")
            else:
                f, v, _, vivo_fx = r
                fx = dict(zip(f, v))
                fx_actual = vivo_fx.get("precio") or v[-1]
                self.eurusd = fx_actual
        fallidos = []
        for s in self.simbolos:
            serie = None
            if self.fuente != "sintetico":
                try:
                    r = descargas[s]
                    if isinstance(r, Exception):
                        raise r
                    f, v, moneda, vivo = r
                    if vivo.get("precio"):
                        vivo["precio"] = round(vivo["precio"] * _factor(moneda, self.moneda, fx_actual), 4)
                    serie = Serie(s, f, [round(x, 4) for x in _a_base(f, v, moneda, fx, self.moneda)],
                                  moneda, "yahoo", vivo)
                except Exception as e:  # noqa: BLE001
                    if self.fuente == "yahoo":
                        raise RuntimeError(f"No se pudo descargar {s} de Yahoo: {e}") from e
                    fallidos.append(s)
                    log.info("%s: Yahoo no disponible (%s)", s, e)
                    anterior = self.series.get(s)
                    if self.modo == "real" and anterior and anterior.fuente == "yahoo":
                        serie = anterior  # mejor la última cotización real que una inventada
            self.series[s] = serie or _serie_sintetica(s)
        if fallidos:
            todos = "todos los valores" if len(fallidos) == len(self.simbolos) else ", ".join(fallidos)
            self.avisos.append(f"Yahoo Finance no accesible para {todos}: se usan precios sintéticos. "
                               "Permite query1.finance.yahoo.com en la red para usar cotizaciones reales.")
        self._alinear()
        if self.modo == "real":
            self.cursor = len(self.fechas) - 1
            # El último valor de cada serie pasa a ser su precio en vivo
            for s, serie in self.series.items():
                if serie.vivo.get("precio"):
                    self.matriz[s][-1] = serie.vivo["precio"]
            if any(serie.fuente != "yahoo" for serie in self.series.values()):
                self.avisos.append("Modo real sin cotizaciones reales: el agente no operará esos valores "
                                   "hasta que Yahoo responda.")
        else:
            self.cursor = min(self.calentamiento, len(self.fechas) - 1)

    def _alinear(self) -> None:
        """Une todas las fechas y rellena huecos (festivos distintos por bolsa) con el último cierre."""
        todas = sorted({f for s in self.series.values() for f in s.fechas})
        self.fechas = todas
        self.matriz = {}
        for s, serie in self.series.items():
            mapa = dict(zip(serie.fechas, serie.cierres))
            ultimo = serie.cierres[0]
            fila = []
            for f in todas:
                ultimo = mapa.get(f, ultimo)
                fila.append(ultimo)
            self.matriz[s] = fila

    # ------------------------------------------------------------ consultas
    @property
    def fecha(self) -> str:
        if self.modo == "real":
            return horario.hora_local()
        return self.fechas[self.cursor] if self.fechas else ""

    @property
    def dia(self) -> str:
        """Día (AAAA-MM-DD) del momento actual del mercado, real o simulado."""
        return self.fecha[:10]

    def abiertos(self, ahora: datetime | None = None) -> dict[str, bool]:
        """Qué valores se pueden negociar ahora. En replay, todos (cada ciclo es una sesión)."""
        if self.modo != "real":
            return {s: True for s in self.simbolos}
        ahora = ahora or datetime.now(timezone.utc)
        res = {}
        for s in self.simbolos:
            serie = self.series.get(s)
            if not serie or serie.fuente != "yahoo" or not serie.vivo.get("precio"):
                res[s] = False  # nunca operar en real con precios inventados
                continue
            ok = horario.abierto(s, serie.vivo.get("periodo"), ahora)
            ts = serie.vivo.get("ts")
            if ok and ts and ahora.timestamp() - ts > self.minutos_retraso_max * 60:
                ok = False  # festivo o cotización congelada
            res[s] = ok
        return res

    def hora_cotizacion(self, simbolo: str) -> str | None:
        ts = self.series[simbolo].vivo.get("ts") if simbolo in self.series else None
        return horario.hora_local(ts) if ts else None

    @property
    def agotado(self) -> bool:
        return self.modo == "replay" and self.cursor >= len(self.fechas) - 1

    def precios(self) -> dict[str, float]:
        return {s: fila[self.cursor] for s, fila in self.matriz.items()}

    def historia(self, simbolo: str, n: int = 60) -> list[float]:
        fila = self.matriz[simbolo]
        return fila[max(0, self.cursor - n + 1): self.cursor + 1]

    def fuentes(self) -> dict[str, str]:
        return {s: serie.fuente for s, serie in self.series.items()}

    def nombres(self) -> dict[str, str | None]:
        """Nombre de la empresa según Yahoo (p. ej. «Banco Santander, S.A.»), si se conoce."""
        return {s: serie.vivo.get("nombre") for s, serie in self.series.items()}

    # ------------------------------------------------------------- avanzar
    def avanzar(self) -> bool:
        """Avanza una sesión (replay) o refresca precios (real). Devuelve False si no hay más datos."""
        if self.modo == "real":
            self.cargar(rango="6mo")
            return True
        if self.agotado:
            return False
        self.cursor += 1
        return True

    def estado(self) -> dict:
        return {"cursor": self.cursor}

    def restaurar(self, estado: dict) -> None:
        if self.modo == "replay" and "cursor" in estado:
            self.cursor = min(int(estado["cursor"]), len(self.fechas) - 1)
