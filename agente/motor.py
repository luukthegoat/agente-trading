"""Motor del agente: un ciclo = leer mercado → decidir → validar riesgo → ejecutar → registrar."""
from __future__ import annotations

import logging
import threading
from dataclasses import asdict

from . import indicadores
from .cartera import Cartera
from .config import Config
from .estrategia import EstrategiaReglas, Orden, salidas_obligatorias, validar
from .mercado import Mercado
from .storage import Storage

log = logging.getLogger(__name__)
REFERENCIA = "SPY"  # índice para comparar ("comprar y mantener")
ENFRIAMIENTO = 10   # sesiones sin recomprar un valor tras venderlo entero


class Motor:
    def __init__(self, cfg: Config, mercado: Mercado | None = None, storage: Storage | None = None):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.mercado = mercado or Mercado(cfg.simbolos, cfg.fuente_precios, cfg.modo_mercado)
        self.storage = storage or Storage(cfg.db_path)
        self.cartera = Cartera(cfg.capital_inicial, cfg.comision_pct, cfg.comision_min)
        self.reglas = EstrategiaReglas()
        self.claude = None
        self.error_claude: str | None = None
        self.ciclos = 0
        self.ultima_venta: dict[str, int] = {}  # símbolo -> ciclo de la última venta total
        self.ultimo_error: str | None = None
        self.mercado.cargar()
        self._restaurar()

    # --------------------------------------------------------------- estado
    def _restaurar(self) -> None:
        guardada = self.storage.get_estado("cartera")
        if guardada:
            self.cartera.cargar_dict(guardada)
            self.mercado.restaurar(self.storage.get_estado("mercado", {}))
            self.ciclos = self.storage.get_estado("ciclos", 0)
            self._ref_inicio = self.storage.get_estado("ref_inicio")
        else:
            self._ref_inicio = None
            self._registrar_valor()
            self._guardar()

    def _guardar(self) -> None:
        self.storage.set_estado("cartera", self.cartera.a_dict())
        self.storage.set_estado("mercado", self.mercado.estado())
        self.storage.set_estado("ciclos", self.ciclos)
        self.storage.set_estado("ref_inicio", self._ref_inicio)

    def reiniciar(self) -> None:
        with self.lock:
            self.storage.borrar_todo()
            self.cartera = Cartera(self.cfg.capital_inicial, self.cfg.comision_pct, self.cfg.comision_min)
            self.ciclos = 0
            self.ultima_venta = {}
            self.ultimo_error = None
            self.mercado.cargar()
            self._ref_inicio = None
            self._registrar_valor()
            self._guardar()

    def _referencia(self, precios: dict[str, float]) -> float | None:
        """Valor que tendría el capital inicial invertido en el índice de referencia."""
        ref = REFERENCIA if REFERENCIA in precios else next(iter(precios), None)
        if not ref:
            return None
        if self._ref_inicio is None:
            self._ref_inicio = precios[ref]
        return round(self.cfg.capital_inicial * precios[ref] / self._ref_inicio, 2)

    def _registrar_valor(self) -> None:
        precios = self.mercado.precios()
        self.storage.guardar_historial(
            self.mercado.fecha, round(self.cartera.valor_total(precios), 2), round(self.cartera.efectivo, 2),
            round(self.cartera.valor_posiciones(precios), 2), self._referencia(precios))

    # -------------------------------------------------------------- decisor
    def _decisor(self):
        if (self.ciclos - 1) % self.cfg.claude_cada != 0 or not self.cfg.usa_claude:
            return self.reglas
        if self.claude is None:
            try:
                from .claude_agente import AgenteClaude
                self.claude = AgenteClaude(self.cfg)
            except Exception as e:  # noqa: BLE001
                self.error_claude = f"No se pudo iniciar Claude: {e}"
                return self.reglas
        return self.claude

    def contexto(self) -> dict:
        precios = self.mercado.precios()
        total = self.cartera.valor_total(precios)
        return {
            "fecha": self.mercado.fecha,
            "valor_total": round(total, 2),
            "efectivo": round(self.cartera.efectivo, 2),
            "capital_inicial": self.cfg.capital_inicial,
            "posiciones": {
                s: {"cantidad": round(p.cantidad, 4), "coste_medio": round(p.coste_medio, 4),
                    "valor": round(p.cantidad * precios[s], 2),
                    "rentabilidad": round(precios[s] / p.coste_medio - 1, 4)}
                for s, p in self.cartera.posiciones.items()},
            "en_enfriamiento": sorted(s for s, c in self.ultima_venta.items() if self.ciclos - c < ENFRIAMIENTO),
            "indicadores": {s: indicadores.resumen(self.mercado.historia(s, 60)) for s in self.mercado.simbolos},
        }

    # ---------------------------------------------------------------- ciclo
    def ciclo(self) -> dict:
        with self.lock:
            if not self.mercado.avanzar():
                return {"ok": False, "mensaje": "Fin del histórico: reinicia la simulación"}
            self.ciclos += 1
            precios = self.mercado.precios()
            fecha = self.mercado.fecha
            ctx = self.contexto()

            forzadas = salidas_obligatorias(self.cartera, precios, self.cfg)
            decisor = self._decisor()
            try:
                propuestas, razonamiento = decisor.decidir(ctx, self.cartera, self.cfg)
                if decisor is self.claude:
                    self.error_claude = None
            except Exception as e:  # noqa: BLE001
                log.warning("Fallo del decisor %s: %s", decisor.nombre, e)
                self.error_claude = f"{e.__class__.__name__}: {e}"[:300]
                decisor = self.reglas
                propuestas, razonamiento = self.reglas.decidir(ctx, self.cartera, self.cfg)
                razonamiento = f"(Claude no disponible, se usan reglas) {razonamiento}"

            ya = {o.simbolo for o in forzadas}
            ordenes = forzadas + [o for o in propuestas if not (o.accion == "venta" and o.simbolo in ya)]
            validas, rechazos = validar(ordenes, self.cartera, precios, self.cfg)

            ejecutadas = []
            for o in validas:
                nombre = "riesgo" if o in forzadas else decisor.nombre
                try:
                    if o.accion == "compra":
                        op = self.cartera.comprar(fecha, o.simbolo, o.importe, precios[o.simbolo], o.motivo, nombre)
                    else:
                        cant = self.cartera.posiciones[o.simbolo].cantidad * o.fraccion
                        op = self.cartera.vender(fecha, o.simbolo, cant, precios[o.simbolo], o.motivo, nombre)
                except (ValueError, KeyError) as e:
                    rechazos.append(f"{o.simbolo}: {e}")
                    continue
                self.storage.guardar_operacion(op)
                if op.accion == "venta" and o.simbolo not in self.cartera.posiciones:
                    self.ultima_venta[o.simbolo] = self.ciclos
                ejecutadas.append(asdict(o))

            if ejecutadas or rechazos or decisor is self.claude or self.ciclos % 10 == 0:
                self.storage.guardar_decision(fecha, decisor.nombre, razonamiento, ejecutadas, rechazos)
            self._registrar_valor()
            self._guardar()
            return {"ok": True, "fecha": fecha, "operaciones": len(ejecutadas)}

    # ---------------------------------------------------------------- vista
    def resumen(self) -> dict:
        with self.lock:
            precios = self.mercado.precios()
            total = self.cartera.valor_total(precios)
            hist = self.storage.historial()
            pico, max_dd = 0.0, 0.0
            for h in hist:
                pico = max(pico, h["valor"])
                max_dd = min(max_dd, h["valor"] / pico - 1 if pico else 0)
            ctx_ind = {s: indicadores.resumen(self.mercado.historia(s, 60)) for s in self.mercado.simbolos}
            return {
                "fecha": self.mercado.fecha,
                "ciclos": self.ciclos,
                "capital_inicial": self.cfg.capital_inicial,
                "valor_total": round(total, 2),
                "efectivo": round(self.cartera.efectivo, 2),
                "invertido": round(self.cartera.valor_posiciones(precios), 2),
                "rentabilidad": round(total / self.cfg.capital_inicial - 1, 4),
                "referencia": hist[-1]["referencia"] if hist else None,
                "max_drawdown": round(max_dd, 4),
                "operaciones": self.storage.resumen_operaciones(),
                "posiciones": [
                    {"simbolo": s, "cantidad": round(p.cantidad, 4), "coste_medio": round(p.coste_medio, 2),
                     "precio": round(precios[s], 2), "valor": round(p.cantidad * precios[s], 2),
                     "pnl": round(p.cantidad * (precios[s] - p.coste_medio), 2),
                     "rentabilidad": round(precios[s] / p.coste_medio - 1, 4)}
                    for s, p in sorted(self.cartera.posiciones.items())],
                "mercado": [{"simbolo": s, "fuente": self.mercado.fuentes()[s], **ctx_ind[s]}
                            for s in self.mercado.simbolos],
                "config": {
                    "modo_mercado": self.cfg.modo_mercado, "fuente_precios": self.cfg.fuente_precios,
                    "decisor": "claude + reglas" if self.cfg.usa_claude else "reglas",
                    "modelo": self.cfg.modelo if self.cfg.usa_claude else None,
                    "stop_loss": self.cfg.stop_loss, "take_profit": self.cfg.take_profit,
                    "max_peso_posicion": self.cfg.max_peso_posicion, "min_efectivo": self.cfg.min_efectivo,
                },
                "fin_historico": self.mercado.agotado,
                "avisos": self.mercado.avisos[:10] + ([self.error_claude] if self.error_claude else []),
            }


__all__ = ["Motor", "Orden"]
