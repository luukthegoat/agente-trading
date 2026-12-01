"""Datos de mercado: cotizaciones reales de Yahoo Finance o series sintéticas.

Todos los precios se convierten a euros. En modo "replay" el mercado recorre
el histórico diario día a día (un ciclo = una sesión), lo que permite ver al
agente operar en minutos. En modo "real" cada ciclo usa el último precio.
"""
from __future__ import annotations

import json
import logging
import math
import random
import urllib.request
from dataclasses import dataclass, field
from datetime import date, timedelta

log = logging.getLogger(__name__)

URL_YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{simbolo}?range={rango}&interval=1d"
CABECERAS = {"User-Agent": "Mozilla/5.0 (paper-trading-simulator)"}

# Precio inicial aproximado (en EUR) para las series sintéticas
PRECIO_BASE = {"AAPL": 210, "MSFT": 390, "NVDA": 120, "AMZN": 180, "SPY": 520,
               "SAN.MC": 4.5, "ITX.MC": 48, "IBE.MC": 13.5}


@dataclass
class Serie:
    simbolo: str
    fechas: list[str]
    cierres: list[float]          # en EUR
    moneda: str = "EUR"
    fuente: str = "sintetico"


def _descargar_yahoo(simbolo: str, rango: str = "1y", timeout: float = 10) -> tuple[list[str], list[float], str]:
    req = urllib.request.Request(URL_YAHOO.format(simbolo=simbolo, rango=rango), headers=CABECERAS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        datos = json.load(r)
    res = datos["chart"]["result"][0]
    moneda = res["meta"].get("currency", "USD")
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
    return fechas, valores, moneda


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


def _a_eur(fechas: list[str], valores: list[float], moneda: str, fx: dict[str, float] | None) -> list[float]:
    if moneda == "EUR":
        return valores
    if moneda == "GBp":  # peniques
        valores = [v / 100 for v in valores]
        moneda = "GBP"
    if moneda == "USD" and fx:
        ultimo = next(iter(fx.values()))
        res = []
        for f, v in zip(fechas, valores):
            ultimo = fx.get(f, ultimo)
            res.append(v / ultimo)  # EURUSD = USD por 1 EUR
        return res
    # Sin tipo de cambio: aproximación fija
    return [v / 1.08 for v in valores]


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

    # ------------------------------------------------------------------ carga
    def cargar(self, rango: str = "1y") -> None:
        self.avisos.clear()
        fx: dict[str, float] | None = None
        if self.fuente != "sintetico":
            try:
                f, v, _ = _descargar_yahoo("EURUSD=X", rango)
                fx = dict(zip(f, v))
            except Exception as e:  # noqa: BLE001
                self.avisos.append(f"Sin tipo de cambio EUR/USD ({e.__class__.__name__}); se usa 1,08")
        fallidos = []
        for s in self.simbolos:
            serie = None
            if self.fuente != "sintetico":
                try:
                    f, v, moneda = _descargar_yahoo(s, rango)
                    serie = Serie(s, f, [round(x, 4) for x in _a_eur(f, v, moneda, fx)], moneda, "yahoo")
                except Exception as e:  # noqa: BLE001
                    if self.fuente == "yahoo":
                        raise RuntimeError(f"No se pudo descargar {s} de Yahoo: {e}") from e
                    fallidos.append(s)
                    log.info("%s: Yahoo no disponible (%s)", s, e)
            self.series[s] = serie or _serie_sintetica(s)
        if fallidos:
            todos = "todos los valores" if len(fallidos) == len(self.simbolos) else ", ".join(fallidos)
            self.avisos.append(f"Yahoo Finance no accesible para {todos}: se usan precios sintéticos. "
                               "Permite query1.finance.yahoo.com en la red para usar cotizaciones reales.")
        self._alinear()
        self.cursor = min(self.calentamiento, len(self.fechas) - 1) if self.modo == "replay" else len(self.fechas) - 1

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
        return self.fechas[self.cursor] if self.fechas else ""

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
