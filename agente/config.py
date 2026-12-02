"""Configuración leída de variables de entorno (y de .env si existe)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _cargar_dotenv(ruta: str = ".env") -> None:
    p = Path(ruta)
    if not p.exists():
        return
    for linea in p.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        os.environ.setdefault(clave.strip(), valor.strip())


@dataclass
class Config:
    capital_inicial: float = 1000.0
    simbolos: list[str] = field(default_factory=lambda: ["AAPL", "MSFT", "NVDA", "AMZN", "SPY", "SAN.MC", "ITX.MC", "IBE.MC"])
    fuente_precios: str = "auto"      # auto | yahoo | sintetico
    modo_mercado: str = "real"        # real | replay
    modo_decision: str = "auto"       # auto | claude | reglas
    moneda: str = "USD"               # moneda de la cartera y de todos los precios: USD | EUR
    modelo: str = "claude-haiku-5-5"
    claude_cada: int = 5              # solo en modo "ciclos"
    claude_modo: str = "eventos"      # eventos (cuando hay novedades) | ciclos (cada claude_cada ciclos)
    claude_max_dia: int = 12          # máximo de consultas a Claude al día
    claude_latido_min: int = 120      # en modo eventos, revisión aunque no pase nada (minutos; 0 = nunca)
    umbral_movimiento: float = 0.02   # en modo eventos, consulta si un valor se mueve este % desde la última
    noticias: bool = True             # titulares recientes para Claude (solo en modo real)
    comision_pct: float = 0.1
    comision_min: float = 1.0
    intervalo_seg: float = 300.0      # 5 min en modo real; 3 s en replay si no se indica
    auto_inicio: bool = True          # el piloto automático arranca solo con el servidor
    deslizamiento_pct: float = 0.05   # compras algo más caras y ventas algo más baratas
    db_path: str = "trading.db"
    # Límites de riesgo (no configurables por el agente)
    max_peso_posicion: float = 0.25   # máx. 25 % de la cartera en un valor
    min_efectivo: float = 0.10        # mantener al menos 10 % en efectivo
    stop_loss: float = 0.08           # vender si cae 8 % bajo el coste medio
    take_profit: float = 0.20         # vender la mitad si sube 20 %
    orden_minima: float = 25.0        # no operar por menos de 25 (en la moneda de la cartera)
    perdida_max: float = 0.25         # freno: con -25 % sobre el capital inicial solo se permite vender
    max_ops_dia: int = 4              # máx. operaciones al día del decisor (stop-loss y take-profit aparte)
    min_dias_posicion: int = 3        # días mínimos en cartera antes de que el decisor pueda vender

    @property
    def simbolo_moneda(self) -> str:
        return "$" if self.moneda == "USD" else "€"

    @property
    def usa_claude(self) -> bool:
        if self.modo_decision == "reglas":
            return False
        if self.modo_decision == "claude":
            return True
        return bool(os.environ.get("ANTHROPIC_API_KEY"))

    @classmethod
    def desde_entorno(cls) -> "Config":
        _cargar_dotenv()
        e = os.environ.get
        c = cls()
        c.capital_inicial = float(e("CAPITAL_INICIAL", c.capital_inicial))
        if e("SIMBOLOS"):
            c.simbolos = [s.strip().upper() for s in e("SIMBOLOS", "").split(",") if s.strip()]
        c.fuente_precios = e("FUENTE_PRECIOS", c.fuente_precios).lower()
        c.modo_mercado = e("MODO_MERCADO", c.modo_mercado).lower()
        c.modo_decision = e("MODO_DECISION", c.modo_decision).lower()
        c.moneda = (e("MONEDA") or c.moneda).upper()
        if c.moneda not in ("USD", "EUR"):
            c.moneda = "USD"
        c.modelo = e("MODELO", c.modelo)
        c.claude_cada = max(1, int(e("CLAUDE_CADA", c.claude_cada)))
        c.claude_modo = (e("CLAUDE_MODO") or c.claude_modo).lower()
        if c.claude_modo not in ("eventos", "ciclos"):
            c.claude_modo = "eventos"
        c.claude_max_dia = max(1, int(e("CLAUDE_MAX_DIA") or c.claude_max_dia))
        c.claude_latido_min = max(0, int(e("CLAUDE_REVISION_MIN") or c.claude_latido_min))
        c.umbral_movimiento = float(e("UMBRAL_MOVIMIENTO_PCT") or c.umbral_movimiento * 100) / 100
        c.noticias = (e("NOTICIAS") or "true").lower() in ("1", "true", "si", "sí", "yes")
        c.comision_pct = float(e("COMISION_PCT", c.comision_pct))
        c.comision_min = float(e("COMISION_MIN", c.comision_min))
        c.intervalo_seg = float(e("INTERVALO_SEG") or (300 if c.modo_mercado == "real" else 3))
        c.auto_inicio = e("AUTO_INICIO", "true").lower() in ("1", "true", "si", "sí", "yes")
        c.deslizamiento_pct = float(e("DESLIZAMIENTO_PCT", c.deslizamiento_pct))
        c.perdida_max = float(e("PERDIDA_MAX_PCT", c.perdida_max * 100)) / 100
        c.max_ops_dia = max(1, int(e("MAX_OPERACIONES_DIA") or c.max_ops_dia))
        c.min_dias_posicion = max(0, int(e("MIN_DIAS_POSICION") or c.min_dias_posicion))
        c.db_path = e("DB_PATH", c.db_path)
        return c
