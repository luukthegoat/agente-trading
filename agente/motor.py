"""Motor del agente: un ciclo = leer mercado → decidir → validar riesgo → ejecutar → registrar."""
from __future__ import annotations

import logging
import threading
from dataclasses import asdict
from datetime import date

from . import indicadores
from .broker import Broker, BrokerSimulado
from .cartera import Cartera
from .config import Config
from .estrategia import EstrategiaReglas, Orden, salidas_obligatorias, validar
from .mercado import Mercado
from .storage import Storage

log = logging.getLogger(__name__)
REFERENCIA = "SPY"       # índice para comparar ("comprar y mantener")
ENFRIAMIENTO_DIAS = 10   # días sin recomprar un valor tras venderlo entero


def _dias_entre(a: str, b: str) -> int:
    return abs((date.fromisoformat(b) - date.fromisoformat(a)).days)


class Motor:
    def __init__(self, cfg: Config, mercado: Mercado | None = None, storage: Storage | None = None,
                 broker: Broker | None = None):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.mercado = mercado or Mercado(cfg.simbolos, cfg.fuente_precios, cfg.modo_mercado)
        self.storage = storage or Storage(cfg.db_path)
        self.broker = broker or BrokerSimulado(Cartera(cfg.capital_inicial, cfg.comision_pct, cfg.comision_min),
                                               cfg.deslizamiento_pct)
        self.reglas = EstrategiaReglas()
        self.claude = None
        self.error_claude: str | None = None
        self.ciclos = 0                          # ciclos con algún mercado abierto
        self.ultima_venta: dict[str, str] = {}   # símbolo -> día de la última venta total
        self.ultimo_ciclo: str | None = None     # hora del último intento (abierto o no)
        self.apertura: dict[str, str] = {}       # símbolo -> día en que se abrió la posición
        self.ops_dia: dict = {}                  # {"dia": AAAA-MM-DD, "n": operaciones del decisor ese día}
        self.mercado.cargar()
        self._restaurar()

    @property
    def cartera(self) -> Cartera:
        return self.broker.cartera

    # --------------------------------------------------------------- estado
    def _restaurar(self) -> None:
        guardada = self.storage.get_estado("cartera")
        modo_guardado = self.storage.get_estado("modo_mercado")
        if guardada and modo_guardado != self.cfg.modo_mercado:
            # No mezclar operaciones del histórico con las de mercado real
            log.warning("La base de datos era de modo %s; se empieza de cero en modo %s",
                        modo_guardado, self.cfg.modo_mercado)
            self.storage.borrar_todo()
            guardada = None
        if guardada:
            self.cartera.cargar_dict(guardada)
            self.mercado.restaurar(self.storage.get_estado("mercado", {}))
            self.ciclos = self.storage.get_estado("ciclos", 0)
            self.ultima_venta = self.storage.get_estado("ultima_venta", {}) or {}
            self.apertura = self.storage.get_estado("apertura", {}) or {}
            self.ops_dia = self.storage.get_estado("ops_dia", {}) or {}
            self._ref_inicio = self.storage.get_estado("ref_inicio")
        else:
            self._ref_inicio = None
            self._registrar_valor()
            self._guardar()

    def _guardar(self) -> None:
        self.storage.set_estado("cartera", self.cartera.a_dict())
        self.storage.set_estado("mercado", self.mercado.estado())
        self.storage.set_estado("ciclos", self.ciclos)
        self.storage.set_estado("ultima_venta", self.ultima_venta)
        self.storage.set_estado("apertura", self.apertura)
        self.storage.set_estado("ops_dia", self.ops_dia)
        self.storage.set_estado("ref_inicio", self._ref_inicio)
        self.storage.set_estado("modo_mercado", self.cfg.modo_mercado)

    def reiniciar(self) -> None:
        with self.lock:
            self.storage.borrar_todo()
            self.cartera.cargar_dict({"efectivo": self.cfg.capital_inicial, "posiciones": {}})
            self.ciclos = 0
            self.ultima_venta = {}
            self.apertura = {}
            self.ops_dia = {}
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

    def freno_activo(self, precios: dict[str, float] | None = None) -> bool:
        """Si la cartera ha perdido más de PERDIDA_MAX_PCT, el agente deja de comprar (solo puede vender)."""
        precios = precios or self.mercado.precios()
        return self.cartera.valor_total(precios) < self.cfg.capital_inicial * (1 - self.cfg.perdida_max)

    def indicadores(self, simbolo: str) -> dict:
        """En real, las señales salen de los cierres de días anteriores y el precio en vivo solo
        se usa como precio actual: así no cambian de un ciclo a otro dentro de la misma sesión."""
        if self.cfg.modo_mercado == "real":
            h = self.mercado.historia(simbolo, 61)
            if len(h) > 1:
                return indicadores.resumen(h[:-1], vivo=h[-1])
        return indicadores.resumen(self.mercado.historia(simbolo, 60))

    def _ops_hoy(self) -> int:
        return self.ops_dia["n"] if self.ops_dia.get("dia") == self.mercado.dia else 0

    def _dias_en_cartera(self, simbolo: str) -> int | None:
        d = self.apertura.get(simbolo)
        return _dias_entre(d, self.mercado.dia) if d else None

    def _turno_claude(self) -> bool:
        return self.cfg.usa_claude and (self.ciclos - 1) % self.cfg.claude_cada == 0

    # -------------------------------------------------------------- decisor
    def _decisor(self):
        """Con Claude activo solo decide Claude (cada CLAUDE_CADA ciclos); en los ciclos intermedios
        nadie propone órdenes y solo actúan los límites de riesgo. Sin Claude deciden las reglas."""
        if not self.cfg.usa_claude:
            return self.reglas
        if not self._turno_claude():
            return None
        if self.claude is None:
            try:
                from .claude_agente import AgenteClaude
                self.claude = AgenteClaude(self.cfg)
            except Exception as e:  # noqa: BLE001
                self.error_claude = f"No se pudo iniciar Claude: {e}"
                return None
        return self.claude

    def contexto(self, abiertos: dict[str, bool] | None = None) -> dict:
        precios = self.mercado.precios()
        total = self.cartera.valor_total(precios)
        abiertos = abiertos or {s: True for s in self.mercado.simbolos}
        hoy = self.mercado.dia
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
            "en_enfriamiento": sorted(s for s, d in self.ultima_venta.items()
                                      if _dias_entre(d, hoy) < ENFRIAMIENTO_DIAS),
            "mercado_cerrado": sorted(s for s, ok in abiertos.items() if not ok),
            "solo_ventas": self.freno_activo(precios),
            "operaciones_hoy": self._ops_hoy(),
            "max_operaciones_dia": self.cfg.max_ops_dia,
            "sin_vender_aun": sorted(s for s in self.cartera.posiciones
                                     if s in self.apertura
                                     and self._dias_en_cartera(s) < self.cfg.min_dias_posicion),
            "indicadores": {s: self.indicadores(s) for s in self.mercado.simbolos if abiertos.get(s)},
        }

    # ---------------------------------------------------------------- ciclo
    def ciclo(self) -> dict:
        with self.lock:
            if not self.mercado.avanzar():
                return {"ok": False, "mensaje": "Fin del histórico: reinicia la simulación"}
            self.ultimo_ciclo = self.mercado.fecha
            abiertos = self.mercado.abiertos()
            if not any(abiertos.values()):
                return {"ok": True, "mercado_cerrado": True, "fecha": self.mercado.fecha}

            self.ciclos += 1
            precios = self.mercado.precios()
            fecha = self.mercado.fecha
            ctx = self.contexto(abiertos)

            forzadas = [o for o in salidas_obligatorias(self.cartera, precios, self.cfg) if abiertos[o.simbolo]]
            decisor = self._decisor()
            turno_claude = self._turno_claude()
            propuestas, razonamiento = [], ""
            if decisor is not None:
                try:
                    propuestas, razonamiento = decisor.decidir(ctx, self.cartera, self.cfg)
                    if decisor is self.claude:
                        self.error_claude = None
                except Exception as e:  # noqa: BLE001
                    log.warning("Fallo del decisor %s: %s", decisor.nombre, e)
                    if decisor is self.claude:
                        self.error_claude = f"{e.__class__.__name__}: {e}"[:300]
                    # No se sustituye por las reglas: mezclar decisores provoca compras y ventas contradictorias
                    razonamiento = f"Claude no disponible ({e.__class__.__name__}): este turno no se opera."
            elif turno_claude:
                razonamiento = f"Claude no disponible: este turno no se opera. {self.error_claude or ''}".strip()
            nombre_decisor = decisor.nombre if decisor is not None else ("claude" if turno_claude else "riesgo")

            rechazos = []
            ya = {o.simbolo for o in forzadas}
            ordenes = list(forzadas)
            cupo = max(0, self.cfg.max_ops_dia - self._ops_hoy())
            # Ventas primero: si no caben todas, mejor reducir riesgo que añadirlo
            for o in sorted(propuestas, key=lambda o: o.accion != "venta"):
                if o.accion == "venta" and o.simbolo in ya:
                    continue
                dias = self._dias_en_cartera(o.simbolo)
                if not abiertos.get(o.simbolo, False):
                    rechazos.append(f"{o.simbolo}: mercado cerrado")
                elif o.accion == "compra" and ctx["solo_ventas"]:
                    rechazos.append(f"{o.simbolo}: freno de pérdidas activo, no se abren compras")
                elif o.accion == "venta" and dias is not None and dias < self.cfg.min_dias_posicion:
                    rechazos.append(f"{o.simbolo}: en cartera desde hace {dias} día(s); mínimo "
                                    f"{self.cfg.min_dias_posicion} antes de vender (el stop-loss sí actúa)")
                elif cupo <= 0:
                    rechazos.append(f"{o.simbolo}: límite de {self.cfg.max_ops_dia} operaciones al día alcanzado")
                else:
                    cupo -= 1
                    ordenes.append(o)
            validas, rechazos_riesgo = validar(ordenes, self.cartera, precios, self.cfg)
            rechazos += rechazos_riesgo

            ejecutadas = []
            for o in validas:
                nombre = "riesgo" if o in forzadas else nombre_decisor
                try:
                    if o.accion == "compra":
                        op = self.broker.comprar(fecha, o.simbolo, o.importe, precios[o.simbolo], o.motivo, nombre)
                    else:
                        cant = self.cartera.posiciones[o.simbolo].cantidad * o.fraccion
                        op = self.broker.vender(fecha, o.simbolo, cant, precios[o.simbolo], o.motivo, nombre)
                except (ValueError, KeyError) as e:
                    rechazos.append(f"{o.simbolo}: {e}")
                    continue
                self.storage.guardar_operacion(op)
                if op.accion == "venta" and o.simbolo not in self.cartera.posiciones:
                    self.ultima_venta[o.simbolo] = self.mercado.dia
                    self.apertura.pop(o.simbolo, None)
                elif op.accion == "compra":
                    self.apertura.setdefault(o.simbolo, self.mercado.dia)
                if nombre != "riesgo":
                    self.ops_dia = {"dia": self.mercado.dia, "n": self._ops_hoy() + 1}
                ejecutadas.append(asdict(o))

            if ejecutadas or rechazos or turno_claude or (decisor is self.reglas and self.ciclos % 10 == 0):
                self.storage.guardar_decision(fecha, nombre_decisor,
                                              razonamiento or "Sin turno del decisor: solo límites de riesgo.",
                                              ejecutadas, rechazos)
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
            abiertos = self.mercado.abiertos()
            ctx_ind = {s: self.indicadores(s) for s in self.mercado.simbolos}
            avisos = list(self.mercado.avisos[:10])
            if self.freno_activo(precios):
                avisos.append(f"Freno de pérdidas activo: la cartera ha caído más de un "
                              f"{self.cfg.perdida_max:.0%}. El agente solo puede vender.")
            if self.error_claude:
                avisos.append(self.error_claude)
            return {
                "fecha": self.mercado.fecha,
                "ultimo_ciclo": self.ultimo_ciclo,
                "ciclos": self.ciclos,
                "mercado_abierto": any(abiertos.values()),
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
                "mercado": [{"simbolo": s, "fuente": self.mercado.fuentes()[s], "abierto": abiertos[s],
                             "hora": self.mercado.hora_cotizacion(s), **ctx_ind[s]}
                            for s in self.mercado.simbolos],
                "config": {
                    "modo_mercado": self.cfg.modo_mercado, "fuente_precios": self.cfg.fuente_precios,
                    "broker": self.broker.nombre,
                    "decisor": "claude" if self.cfg.usa_claude else "reglas",
                    "max_ops_dia": self.cfg.max_ops_dia, "min_dias_posicion": self.cfg.min_dias_posicion,
                    "modelo": self.cfg.modelo if self.cfg.usa_claude else None,
                    "stop_loss": self.cfg.stop_loss, "take_profit": self.cfg.take_profit,
                    "max_peso_posicion": self.cfg.max_peso_posicion, "min_efectivo": self.cfg.min_efectivo,
                    "perdida_max": self.cfg.perdida_max,
                },
                "fin_historico": self.mercado.agotado,
                "avisos": avisos,
            }


__all__ = ["Motor", "Orden"]
