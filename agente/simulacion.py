"""Simulación histórica (backtest) de los últimos N años: Claude frente a las reglas.

    python -m agente.simulacion --anos 2                # híbrido Claude + reglas frente a solo reglas
    python -m agente.simulacion --anos 2 --solo-claude  # Claude decide solo (sin reglas)
    python -m agente.simulacion --anos 2 --reglas       # solo reglas, sin gastar API

Se recorre el histórico real de Yahoo sesión a sesión. Cada día, cada decisor solo ve los cierres
hasta ese día (nada del futuro). Para que Claude no pueda usar lo que sabe de cómo fue el mercado,
recibe los valores ANONIMIZADOS: nombres ocultos (VALOR_A...), sin fechas (sesión n.º N) y con los
precios reescalados a base 100 al inicio. No hay noticias: Yahoo solo da las de los últimos días.
Los resultados se guardan en simulaciones/ (JSON) y en una base de datos aparte.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import time
from datetime import date, timedelta

from .config import Config
from .mercado import Mercado
from .motor import Motor

log = logging.getLogger("simulacion")
ESCALADOS = ("precio", "cierre", "sma20", "sma50", "coste_medio")
AVISO_CIEGO = (
    "SIMULACIÓN HISTÓRICA A CIEGAS: los valores están anonimizados (VALOR_A, VALOR_B...; uno de ellos "
    "puede ser un índice o una acción de cualquier bolsa), las fechas son números de sesión y los precios "
    "están reescalados (base 100 al inicio de la simulación). No hay noticias. No intentes adivinar qué "
    "empresa o qué época es: decide solo con estos datos.")


class MercadoHistorico(Mercado):
    """Mercado en replay que descarga varios años y empieza `anos` atrás (con 60 sesiones de calentamiento)."""

    def __init__(self, simbolos, anos: int, moneda: str):
        super().__init__(simbolos, "yahoo", "replay", moneda=moneda)
        self.anos = anos
        self._cargado = False

    def cargar(self, rango: str = "1y") -> None:
        if self._cargado:
            return
        super().cargar("5y" if self.anos <= 4 else "10y")
        inicio = (date.today() - timedelta(days=365 * self.anos)).isoformat()
        i0 = next(i for i, f in enumerate(self.fechas) if f >= inicio)
        corte = max(0, i0 - self.calentamiento)
        self.fechas = self.fechas[corte:]
        self.matriz = {s: fila[corte:] for s, fila in self.matriz.items()}
        self.cursor = i0 - corte
        self._cargado = True


class AgenteCiego:
    """Envuelve al agente de Claude: le pasa el contexto anonimizado y traduce su respuesta."""
    nombre = "claude"

    def __init__(self, cfg: Config, mercado: Mercado, semilla: int = 7):
        from .claude_agente import AgenteClaude
        self.real = AgenteClaude(cfg)
        simbolos = list(mercado.simbolos)
        random.Random(semilla).shuffle(simbolos)
        self.alias = {s: f"VALOR_{chr(65 + i)}" for i, s in enumerate(simbolos)}
        self.inverso = {a: s for s, a in self.alias.items()}
        p0 = mercado.precios()
        self.escala = {s: 100 / p0[s] for s in simbolos}
        self.sesion = {f: i for i, f in enumerate(mercado.fechas)}
        self.i0 = mercado.cursor
        self._re_sim = re.compile(r"(?<![\w.])(" + "|".join(re.escape(s) for s in
                                  sorted(simbolos, key=len, reverse=True)) + r")(?![\w])")
        self._re_fecha = re.compile(r"\d{4}-\d{2}-\d{2}")
        self.valoraciones: list[dict] = []
        self.uso = {"llamadas": 0, "entrada": 0, "salida": 0}

    # ------------------------------------------------------------ traducción
    def _texto(self, t: str) -> str:
        t = self._re_sim.sub(lambda m: self.alias[m.group(1)], t)
        return self._re_fecha.sub(lambda m: f"sesión {self.sesion.get(m.group(0), 0) - self.i0}", t)

    def _escalar(self, d: dict, s: str) -> dict:
        k = self.escala.get(s, 1)
        return {c: (round(v * k, 4) if c in ESCALADOS and isinstance(v, (int, float)) else v) for c, v in d.items()}

    def _anon(self, x, clave: str | None = None):
        if isinstance(x, dict):
            if clave in ("indicadores", "posiciones"):
                return {self.alias.get(s, s): self._anon(self._escalar(v, s)) for s, v in x.items()}
            if "simbolo" in x and "precio" in x:     # operaciones de la memoria
                x = self._escalar(x, x["simbolo"])
            return {self.alias.get(c, c): self._anon(v, c) for c, v in x.items()}
        if isinstance(x, list):
            return [self._anon(v) for v in x]
        if isinstance(x, str):
            return self.alias.get(x) or self._texto(x)
        return x

    def _real(self, t: str) -> str:
        return re.sub(r"VALOR_[A-Z]\b", lambda m: self.inverso.get(m.group(0), m.group(0)), t)

    # ------------------------------------------------------------- decisión
    def decidir(self, contexto: dict, cartera, cfg: Config):
        ctx = self._anon(contexto)
        ctx["fecha"] = f"sesión {self.sesion.get(contexto['fecha'], 0) - self.i0}"
        ctx["aviso"] = AVISO_CIEGO
        cliente = self.real.cliente
        original = cliente.messages.create

        def crear(**kw):                       # para contar tokens
            r = original(**kw)
            self.uso["llamadas"] += 1
            self.uso["entrada"] += r.usage.input_tokens
            self.uso["salida"] += r.usage.output_tokens
            return r
        cliente.messages.create = crear
        try:
            ordenes, razonamiento = self.real.decidir(ctx, cartera, cfg)
        finally:
            cliente.messages.create = original
        for o in ordenes:
            o.simbolo = self.inverso.get(o.simbolo, o.simbolo)
            o.motivo = self._real(o.motivo)
        self.valoraciones = [{**v, "simbolo": self.inverso.get(v["simbolo"], v["simbolo"]),
                              "motivo": self._real(v["motivo"])} for v in self.real.valoraciones]
        return ordenes, self._real(razonamiento)


def simular(anos: int = 2, con_claude: bool = True, salida: str = "simulaciones", modo: str = "hibrido",
            capital: float | None = None, continuar: bool = False) -> dict:
    os.makedirs(salida, exist_ok=True)
    etiqueta = f"{date.today().isoformat()}_{anos}a_{modo if con_claude else 'reglas'}"
    cfg = Config.desde_entorno()
    cfg.modo_mercado = "replay"
    cfg.fuente_precios = "yahoo"
    cfg.noticias = False
    cfg.modo_decision = modo if con_claude else "reglas"
    if capital:
        cfg.capital_inicial = capital
    cfg.claude_modo = "eventos"            # en replay: una consulta por sesión ("nueva sesión")
    cfg.db_path = os.path.join(salida, f"{etiqueta}.db")
    if os.path.exists(cfg.db_path) and not continuar:
        os.remove(cfg.db_path)   # con --continuar se sigue desde la última sesión guardada
    mk = MercadoHistorico(cfg.simbolos, anos, cfg.moneda)
    motor = Motor(cfg, mercado=mk)
    ciego = None
    if con_claude:
        ciego = AgenteCiego(cfg, mk)
        motor.claude = ciego
    inicio = mk.fecha
    total = len(mk.fechas) - 1 - mk.cursor
    t0 = time.time()
    n = 0
    while motor.ciclo().get("ok"):
        n += 1
        if n % 20 == 0 or n == total:
            h = motor.storage.historial()[-1]
            uso = f" | Claude: {ciego.uso}" if ciego else ""
            print(f"[{n}/{total}] {mk.fecha}  agente {h['valor']:.2f}  reglas {h['valor_reglas']:.2f}  "
                  f"SPY {h['referencia']:.2f}  ({time.time() - t0:.0f}s){uso}", flush=True)
        if mk.agotado:
            break

    st = motor.storage
    hist = st.historial()
    res = {
        "desde": hist[0]["fecha"] if hist else inicio, "hasta": mk.fecha, "sesiones": n, "capital": motor.capital, "moneda": cfg.moneda,
        "decisor_principal": cfg.decisor, "modelo": cfg.modelo if con_claude else None,
        "alias": ciego.alias if ciego else None, "uso_claude": ciego.uso if ciego else None,
        "comparacion": motor.comparacion(),
        "final": {k: motor.resumen(k)["posiciones"] for k in ("agente", "reglas")},
        "valores_finales": {k: v for k, v in motor.resumen()["carteras"].items()},
        "historial": st.historial(),
        "operaciones": {k: list(reversed(st.operaciones(100000, cuenta=k))) for k in ("agente", "reglas")},
        "decisiones": list(reversed(st.decisiones(100000, cuenta="agente"))),
    }
    ruta = os.path.join(salida, f"{etiqueta}.json")
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1, default=str)
    print(f"Guardado en {ruta}")
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--anos", type=int, default=2)
    ap.add_argument("--capital", type=float, help="capital inicial (por defecto, el de .env)")
    ap.add_argument("--reglas", action="store_true", help="solo reglas (sin Claude)")
    ap.add_argument("--solo-claude", action="store_true", help="Claude decide solo, sin reglas")
    ap.add_argument("--continuar", action="store_true", help="seguir una simulación de hoy que se cortó")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    r = simular(a.anos, con_claude=not a.reglas, modo="claude" if a.solo_claude else "hibrido", capital=a.capital,
                continuar=a.continuar)
    c = r["comparacion"]
    for k in ("agente", "reglas", "spy"):
        print(k, {x: c[k].get(x) for x in ("rentabilidad", "max_drawdown", "operaciones", "comisiones")})


if __name__ == "__main__":
    main()
