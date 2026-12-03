"""Motor del agente: un ciclo = leer mercado → decidir → validar riesgo → ejecutar → registrar.

Hay dos cuentas con los mismos precios:
- la principal, la del agente (decide Claude si está conectado; si no, las reglas);
- una cartera paralela que solo sigue las reglas, para medir si Claude aporta algo.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import asdict
from datetime import date, datetime

from . import horario, indicadores
from .broker import Broker, BrokerSimulado
from .cartera import Cartera, Operacion
from .config import Config
from .estrategia import EstrategiaReglas, Orden, salidas_obligatorias, validar
from .mercado import Mercado
from .metricas import metricas
from .noticias import Noticias
from .storage import Storage

log = logging.getLogger(__name__)
REFERENCIA = "SPY"       # índice para comparar ("comprar y mantener")
ENFRIAMIENTO_DIAS = 10   # días sin recomprar un valor tras venderlo entero
MEMORIA_DECISIONES = 5   # decisiones anteriores de Claude que se le recuerdan
MEMORIA_OPERACIONES = 10


OPINION_DIAS = 5         # días que vale una opinión de Claude en el modo híbrido
MARGEN_ALERTA = 0.02     # avisar a Claude cuando una posición esté a 2 puntos del stop/take-profit


def _dias_entre(a: str, b: str) -> int:
    return abs((date.fromisoformat(b) - date.fromisoformat(a)).days)


def _minutos_entre(a: str, b: str) -> float:
    """Minutos entre dos fechas "AAAA-MM-DD[ HH:MM]" (en replay solo hay día)."""
    return abs((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()) / 60


def _bolsa(simbolo: str) -> str:
    return "Madrid" if simbolo.upper().endswith(".MC") else "Nueva York"


class Cuenta:
    """Una cartera con su broker y el estado que necesitan los límites de riesgo."""

    def __init__(self, broker: Broker):
        self.broker = broker
        self.ultima_venta: dict[str, str] = {}   # símbolo -> día de la última venta total
        self.apertura: dict[str, str] = {}       # símbolo -> día en que se abrió la posición
        self.ops_dia: dict = {}                  # {"dia": AAAA-MM-DD, "n": operaciones del decisor ese día}
        self.rebalanceo: str | None = None       # día de la última revisión del plan de las reglas

    @property
    def cartera(self) -> Cartera:
        return self.broker.cartera

    def a_dict(self) -> dict:
        return {"cartera": self.cartera.a_dict(), "ultima_venta": self.ultima_venta,
                "apertura": self.apertura, "ops_dia": self.ops_dia, "rebalanceo": self.rebalanceo}

    def cargar(self, d: dict) -> None:
        self.cartera.cargar_dict(d["cartera"])
        self.ultima_venta = dict(d.get("ultima_venta") or {})
        self.apertura = dict(d.get("apertura") or {})
        self.ops_dia = dict(d.get("ops_dia") or {})
        self.rebalanceo = d.get("rebalanceo")

    def vaciar(self, capital: float) -> None:
        self.cargar({"cartera": {"efectivo": capital, "posiciones": {}}})


def _convertir_cartera(c: dict, factor: float) -> dict:
    return {"efectivo": c["efectivo"] * factor,
            "posiciones": {s: [v[0], v[1] * factor, *v[2:]] for s, v in c["posiciones"].items()}}


class Motor:
    def __init__(self, cfg: Config, mercado: Mercado | None = None, storage: Storage | None = None,
                 broker: Broker | None = None):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.mercado = mercado or Mercado(cfg.simbolos, cfg.fuente_precios, cfg.modo_mercado, moneda=cfg.moneda)
        # Capital de partida de esta cartera. Suele ser el de .env, pero tras convertir de moneda es el
        # convertido (se guarda en la base de datos). cfg no se toca: al reiniciar se vuelve al de .env.
        self.capital = cfg.capital_inicial
        self.storage = storage or Storage(cfg.db_path)
        self.principal = Cuenta(broker or self._broker_simulado())
        self.sombra = Cuenta(self._broker_simulado())   # cartera paralela: solo reglas
        self.reglas = EstrategiaReglas()
        self.reglas_sombra = EstrategiaReglas()
        self.claude = None
        self.error_claude: str | None = None
        self.ciclos = 0                          # ciclos con algún mercado abierto
        self.ultimo_ciclo: str | None = None     # hora del último intento (abierto o no)
        # Última consulta a Claude (None: le toca ya). No se guarda en disco a propósito:
        # tras arrancar, Claude decide en el primer ciclo con mercado abierto.
        self.ultima_consulta: dict | None = None
        self.consultas_dia: dict = {}            # {"dia", "n"}: para el máximo diario (sí se guarda)
        self.limite_consultas = False
        self.sombra_desde: str | None = None     # desde cuándo existe la cartera paralela
        self.stats_sombra: dict = {}
        self.opiniones: dict[str, dict] = {}    # híbrido: última opinión de Claude por valor (con su día)
        self.noticias = Noticias()
        self.mercado.cargar()
        self._restaurar()

    def _broker_simulado(self) -> BrokerSimulado:
        c = self.cfg
        return BrokerSimulado(Cartera(c.capital_inicial, c.comision_pct, c.comision_min), c.deslizamiento_pct)

    # La cuenta principal, con los nombres de siempre
    @property
    def broker(self) -> Broker:
        return self.principal.broker

    @property
    def cartera(self) -> Cartera:
        return self.principal.cartera

    @property
    def apertura(self) -> dict[str, str]:
        return self.principal.apertura

    @property
    def ultima_venta(self) -> dict[str, str]:
        return self.principal.ultima_venta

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
            capital = self.storage.get_estado("capital_inicial")
            if capital:
                self.capital = float(capital)
            moneda_guardada = self.storage.get_estado("moneda") or "EUR"   # antes todo era en euros
            if moneda_guardada != self.cfg.moneda:
                self._convertir_moneda(moneda_guardada)
                guardada = self.storage.get_estado("cartera")
        if not guardada:
            self._ref_inicio = None
            self._iniciar_sombra()
            self._registrar_valor()
            self._guardar()
            return
        self.principal.cargar({"cartera": guardada,
                               "ultima_venta": self.storage.get_estado("ultima_venta", {}),
                               "apertura": self.storage.get_estado("apertura", {}),
                               "ops_dia": self.storage.get_estado("ops_dia", {}),
                               "rebalanceo": self.storage.get_estado("rebalanceo")})
        self.opiniones = self.storage.get_estado("opiniones", {}) or {}
        self.mercado.restaurar(self.storage.get_estado("mercado", {}))
        self.ciclos = self.storage.get_estado("ciclos", 0)
        self.consultas_dia = self.storage.get_estado("consultas_dia", {}) or {}
        self._ref_inicio = self.storage.get_estado("ref_inicio")
        sombra = self.storage.get_estado("sombra")
        if sombra:
            self.sombra.cargar(sombra)
            self.sombra_desde = self.storage.get_estado("sombra_desde")
            self.stats_sombra = self.storage.get_estado("stats_sombra", {}) or {}
        else:
            # Base de datos anterior: la cartera paralela arranca como copia de la actual
            self._iniciar_sombra()
            self._registrar_valor()
            self._guardar()

    def _convertir_moneda(self, desde: str) -> None:
        """Pasa la cartera guardada (y su historial) de `desde` a la moneda de la configuración al
        tipo de cambio de hoy, para seguir con la misma evolución en otra moneda."""
        fx = self.mercado.eurusd
        if not fx:
            from .mercado import FX_DEFECTO
            fx = FX_DEFECTO
            self.mercado.avisos.append(f"Conversión a {self.cfg.moneda} sin tipo de cambio real: se usó {fx}.")
        factor = fx if (desde, self.cfg.moneda) == ("EUR", "USD") else 1 / fx
        log.warning("Se convierte la cartera de %s a %s (x%.4f)", desde, self.cfg.moneda, factor)
        for clave in ("cartera",):
            c = self.storage.get_estado(clave)
            self.storage.set_estado(clave, _convertir_cartera(c, factor))
        sombra = self.storage.get_estado("sombra")
        if sombra:
            sombra["cartera"] = _convertir_cartera(sombra["cartera"], factor)
            self.storage.set_estado("sombra", sombra)
        stats = self.storage.get_estado("stats_sombra") or {}
        if "comisiones" in stats:
            stats["comisiones"] = round(stats["comisiones"] * factor, 2)
            self.storage.set_estado("stats_sombra", stats)
        ref = self.storage.get_estado("ref_inicio")
        if ref:
            self.storage.set_estado("ref_inicio", ref * factor)
        self.storage.convertir_moneda(factor)
        self.capital = round(self.capital * factor, 2)
        self.storage.set_estado("capital_inicial", self.capital)
        self.storage.set_estado("moneda", self.cfg.moneda)
        self.storage.set_estado("conversion", {"desde": desde, "a": self.cfg.moneda, "tipo": round(fx, 4),
                                               "fecha": horario.hora_local()})

    def _iniciar_sombra(self) -> None:
        self.sombra.cargar(self.principal.a_dict())
        self.sombra_desde = self.mercado.fecha
        self.stats_sombra = {"n": 0, "comisiones": 0.0, "cerradas": 0, "ganadoras": 0}

    def _guardar(self) -> None:
        p = self.principal
        self.storage.set_estado("cartera", p.cartera.a_dict())
        self.storage.set_estado("ultima_venta", p.ultima_venta)
        self.storage.set_estado("apertura", p.apertura)
        self.storage.set_estado("ops_dia", p.ops_dia)
        self.storage.set_estado("rebalanceo", p.rebalanceo)
        self.storage.set_estado("opiniones", self.opiniones)
        self.storage.set_estado("sombra", self.sombra.a_dict())
        self.storage.set_estado("sombra_desde", self.sombra_desde)
        self.storage.set_estado("stats_sombra", self.stats_sombra)
        self.storage.set_estado("mercado", self.mercado.estado())
        self.storage.set_estado("ciclos", self.ciclos)
        self.storage.set_estado("consultas_dia", self.consultas_dia)
        self.storage.set_estado("ref_inicio", self._ref_inicio)
        self.storage.set_estado("modo_mercado", self.cfg.modo_mercado)
        self.storage.set_estado("moneda", self.cfg.moneda)
        self.storage.set_estado("capital_inicial", self.capital)

    def reiniciar(self) -> None:
        with self.lock:
            self.storage.borrar_todo()
            self.capital = self.cfg.capital_inicial   # al reiniciar, el capital de .env en la moneda actual
            self.principal.vaciar(self.capital)
            self.ciclos = 0
            self.ultima_consulta = None
            self.consultas_dia = {}
            self.opiniones = {}
            self.mercado.cargar()
            self._ref_inicio = None
            self._iniciar_sombra()
            self._registrar_valor()
            self._guardar()

    def _referencia(self, precios: dict[str, float]) -> float | None:
        """Valor que tendría el capital inicial invertido en el índice de referencia."""
        ref = REFERENCIA if REFERENCIA in precios else next(iter(precios), None)
        if not ref:
            return None
        if self._ref_inicio is None:
            self._ref_inicio = precios[ref]
        return round(self.capital * precios[ref] / self._ref_inicio, 2)

    def _registrar_valor(self) -> None:
        precios = self.mercado.precios()
        self.storage.guardar_historial(
            self.mercado.fecha, round(self.cartera.valor_total(precios), 2), round(self.cartera.efectivo, 2),
            round(self.cartera.valor_posiciones(precios), 2), self._referencia(precios),
            round(self.sombra.cartera.valor_total(precios), 2))

    def freno_activo(self, precios: dict[str, float] | None = None, cuenta: Cuenta | None = None) -> bool:
        """Si la cartera ha perdido más de PERDIDA_MAX_PCT, el agente deja de comprar (solo puede vender)."""
        precios = precios or self.mercado.precios()
        cartera = (cuenta or self.principal).cartera
        return cartera.valor_total(precios) < self.capital * (1 - self.cfg.perdida_max)

    def indicadores(self, simbolo: str) -> dict:
        """En real, las señales salen de los cierres de días anteriores y el precio en vivo solo
        se usa como precio actual: así no cambian de un ciclo a otro dentro de la misma sesión."""
        if self.cfg.modo_mercado == "real":
            h = self.mercado.historia(simbolo, 131)
            if len(h) > 1:
                return indicadores.resumen(h[:-1], vivo=h[-1])
        return indicadores.resumen(self.mercado.historia(simbolo, 130))

    def _ops_hoy(self, cuenta: Cuenta) -> int:
        return cuenta.ops_dia["n"] if cuenta.ops_dia.get("dia") == self.mercado.dia else 0

    def _dias_en_cartera(self, cuenta: Cuenta, simbolo: str) -> int | None:
        d = cuenta.apertura.get(simbolo)
        return _dias_entre(d, self.mercado.dia) if d else None

    def _consultas_hoy(self) -> int:
        return self.consultas_dia["n"] if self.consultas_dia.get("dia") == self.mercado.dia else 0

    def _alertas_posiciones(self, precios: dict[str, float]) -> dict[str, str]:
        """Posiciones cerca del stop-loss o de la toma de beneficios (a menos de MARGEN_ALERTA)."""
        alertas = {}
        for s, p in self.cartera.posiciones.items():
            if s not in precios:
                continue
            rent = precios[s] / p.coste_medio - 1
            if rent <= -(self.cfg.stop_loss - MARGEN_ALERTA):
                alertas[f"{s}:stop"] = f"{s} cerca del stop-loss ({rent:+.1%})"
            elif rent >= self.cfg.take_profit - MARGEN_ALERTA and not p.parcial:
                alertas[f"{s}:take"] = f"{s} cerca de la toma de beneficios ({rent:+.1%})"
        return alertas

    def motivos_claude(self, abiertos: dict[str, bool], ind: dict[str, dict],
                       precios: dict[str, float]) -> list[str]:
        """Por qué consultar ahora a Claude (lista vacía: no hace falta).

        Modo "eventos": cuando hay algo nuevo que valorar (arranque, nueva sesión, apertura de una
        bolsa, movimiento fuerte, posición cerca del stop/take-profit, cambio de tendencia) o como
        revisión periódica. Modo "ciclos": cada CLAUDE_CADA ciclos, como antes."""
        cfg = self.cfg
        if not cfg.usa_claude:
            return []
        u = self.ultima_consulta
        if cfg.claude_modo == "ciclos":
            if u is None:
                return ["primera consulta tras arrancar"]
            return [f"turno cada {cfg.claude_cada} ciclos"] if self.ciclos - u["ciclo"] >= cfg.claude_cada else []
        if u is None:
            return ["primera consulta tras arrancar"]
        if u["dia"] != self.mercado.dia:
            return ["nueva sesión"]
        motivos = []
        nuevas = {_bolsa(s) for s, ok in abiertos.items() if ok and s not in u["abiertos"]}
        motivos += [f"abre la bolsa de {b}" for b in sorted(nuevas)]
        for s, ok in abiertos.items():
            p0 = u["precios"].get(s)
            if ok and p0 and abs(precios[s] / p0 - 1) >= cfg.umbral_movimiento:
                motivos.append(f"{s} se ha movido {precios[s] / p0 - 1:+.1%} desde la última consulta")
        for clave, texto in self._alertas_posiciones(precios).items():
            if clave not in u["alertas"] and abiertos.get(clave.split(":")[0]):
                motivos.append(texto)
        for s, i in ind.items():
            t0 = u["tendencias"].get(s)
            if t0 and i.get("tendencia") and i["tendencia"] != t0:
                motivos.append(f"{s} pasa a tendencia {i['tendencia']}")
        if not motivos and cfg.claude_latido_min and _minutos_entre(u["fecha"], self.mercado.fecha) >= cfg.claude_latido_min:
            motivos.append("revisión periódica")
        return motivos

    def _registrar_consulta(self, abiertos: dict[str, bool], ind: dict[str, dict], precios: dict[str, float]) -> None:
        """Foto del momento de la consulta: los disparadores se miden contra ella."""
        self.ultima_consulta = {
            "fecha": self.mercado.fecha, "dia": self.mercado.dia, "ciclo": self.ciclos,
            "precios": dict(precios), "abiertos": [s for s, ok in abiertos.items() if ok],
            "tendencias": {s: i.get("tendencia") for s, i in ind.items()},
            "alertas": list(self._alertas_posiciones(precios)),
        }
        self.consultas_dia = {"dia": self.mercado.dia, "n": self._consultas_hoy() + 1}

    # -------------------------------------------------------------- decisor
    def _decisor(self, turno_claude: bool):
        """Con Claude activo solo decide Claude (en sus turnos); en los ciclos intermedios
        nadie propone órdenes y solo actúan los límites de riesgo. Sin Claude deciden las reglas."""
        if not self.cfg.usa_claude:
            return self.reglas
        if not turno_claude:
            return None
        if self.claude is None:
            try:
                from .claude_agente import AgenteClaude
                self.claude = AgenteClaude(self.cfg)
            except Exception as e:  # noqa: BLE001
                self.error_claude = f"No se pudo iniciar Claude: {e}"
                return None
        return self.claude

    def contexto(self, abiertos: dict[str, bool] | None = None, cuenta: Cuenta | None = None,
                 ind: dict[str, dict] | None = None) -> dict:
        cuenta = cuenta or self.principal
        cartera = cuenta.cartera
        precios = self.mercado.precios()
        abiertos = abiertos or {s: True for s in self.mercado.simbolos}
        hoy = self.mercado.dia
        if ind is None:
            ind = {s: self.indicadores(s) for s in self.mercado.simbolos if abiertos.get(s)}
        return {
            "fecha": self.mercado.fecha,
            "valor_total": round(cartera.valor_total(precios), 2),
            "efectivo": round(cartera.efectivo, 2),
            "capital_inicial": self.capital,
            "moneda": self.cfg.moneda,
            "posiciones": {
                s: {"cantidad": round(p.cantidad, 4), "coste_medio": round(p.coste_medio, 4),
                    "valor": round(p.cantidad * precios[s], 2),
                    "rentabilidad": round(precios[s] / p.coste_medio - 1, 4),
                    "dias_en_cartera": self._dias_en_cartera(cuenta, s)}
                for s, p in cartera.posiciones.items()},
            "en_enfriamiento": sorted(s for s, d in cuenta.ultima_venta.items()
                                      if _dias_entre(d, hoy) < ENFRIAMIENTO_DIAS),
            "mercado_cerrado": sorted(s for s, ok in abiertos.items() if not ok),
            "solo_ventas": self.freno_activo(precios, cuenta),
            "operaciones_hoy": self._ops_hoy(cuenta),
            "max_operaciones_dia": self.cfg.max_ops_dia,
            "sin_vender_aun": sorted(s for s in cartera.posiciones
                                     if s in cuenta.apertura
                                     and self._dias_en_cartera(cuenta, s) < self.cfg.min_dias_posicion),
            "indicadores": ind,
        }

    def memoria(self) -> dict:
        """Lo que Claude decidió y lo que pasó en la cartera hace poco, para que siga un plan coherente."""
        decisiones = []
        for d in reversed(self.storage.decisiones(MEMORIA_DECISIONES, decisor="claude", cuenta="agente")):
            decisiones.append({
                "fecha": d["fecha"],
                "razonamiento": d["razonamiento"][:600],
                "ejecutadas": [f"{o['accion']} {o['simbolo']} "
                               + (f"{o['importe']:.0f} {self.cfg.simbolo_moneda}" if o["accion"] == "compra"
                                  else f"{o['fraccion']:.0%}")
                               for o in d["ordenes"]],
                "rechazadas": d["rechazos"][:5],
            })
        operaciones = [{"fecha": o["fecha"], "simbolo": o["simbolo"], "accion": o["accion"],
                        "importe": round(o["importe"], 2), "precio": round(o["precio"], 2),
                        "pnl": o["pnl"], "decidio": o["decisor"], "motivo": (o["motivo"] or "")[:150]}
                       for o in reversed(self.storage.operaciones(MEMORIA_OPERACIONES, cuenta="agente"))]
        return {"tus_decisiones_recientes": decisiones, "operaciones_recientes": operaciones}

    # ---------------------------------------------------------------- ciclo
    def _operar(self, cuenta: Cuenta, propuestas: list[Orden], nombre_decisor: str,
                ctx: dict, precios: dict[str, float], abiertos: dict[str, bool]) -> tuple[list, list, list[Operacion]]:
        """Añade stop-loss/take-profit, aplica límites y ejecuta. Devuelve (ejecutadas, rechazos, operaciones)."""
        cfg, fecha, dia = self.cfg, self.mercado.fecha, self.mercado.dia
        forzadas = [o for o in salidas_obligatorias(cuenta.cartera, precios, cfg) if abiertos[o.simbolo]]
        rechazos = []
        ya = {o.simbolo for o in forzadas}
        ordenes = list(forzadas)
        cupo = max(0, cfg.max_ops_dia - self._ops_hoy(cuenta))
        # Ventas primero: si no caben todas, mejor reducir riesgo que añadirlo
        for o in sorted(propuestas, key=lambda o: o.accion != "venta"):
            if o.accion == "venta" and o.simbolo in ya:
                continue
            dias = self._dias_en_cartera(cuenta, o.simbolo)
            if not abiertos.get(o.simbolo, False):
                rechazos.append(f"{o.simbolo}: mercado cerrado")
            elif o.accion == "compra" and ctx["solo_ventas"]:
                rechazos.append(f"{o.simbolo}: freno de pérdidas activo, no se abren compras")
            elif o.accion == "venta" and dias is not None and dias < cfg.min_dias_posicion:
                rechazos.append(f"{o.simbolo}: en cartera desde hace {dias} día(s); mínimo "
                                f"{cfg.min_dias_posicion} antes de vender (el stop-loss sí actúa)")
            elif cupo <= 0:
                rechazos.append(f"{o.simbolo}: límite de {cfg.max_ops_dia} operaciones al día alcanzado")
            else:
                cupo -= 1
                ordenes.append(o)
        validas, rechazos_riesgo = validar(ordenes, cuenta.cartera, precios, cfg)
        rechazos += rechazos_riesgo

        ejecutadas, operaciones = [], []
        for o in validas:
            nombre = "riesgo" if o in forzadas else nombre_decisor
            try:
                if o.accion == "compra":
                    op = cuenta.broker.comprar(fecha, o.simbolo, o.importe, precios[o.simbolo], o.motivo, nombre)
                else:
                    cant = cuenta.cartera.posiciones[o.simbolo].cantidad * o.fraccion
                    op = cuenta.broker.vender(fecha, o.simbolo, cant, precios[o.simbolo], o.motivo, nombre)
            except (ValueError, KeyError) as e:
                rechazos.append(f"{o.simbolo}: {e}")
                continue
            if op.accion == "venta" and o.simbolo not in cuenta.cartera.posiciones:
                cuenta.ultima_venta[o.simbolo] = dia
                cuenta.apertura.pop(o.simbolo, None)
            elif op.accion == "compra":
                cuenta.apertura.setdefault(o.simbolo, dia)
            if nombre != "riesgo":
                cuenta.ops_dia = {"dia": dia, "n": self._ops_hoy(cuenta) + 1}
            ejecutadas.append(asdict(o))
            operaciones.append(op)
        return ejecutadas, rechazos, operaciones

    def _toca_rebalanceo(self, cuenta: Cuenta, abiertos: dict[str, bool]) -> bool:
        """Toca revisar el plan de las reglas si han pasado REBALANCEO_DIAS desde la última. Se espera
        a que estén abiertas todas las bolsas para poder vender y comprar a la vez (si tarda más de
        3 días, por festivos, se revisa con lo que haya abierto)."""
        u = cuenta.rebalanceo
        if u and _dias_entre(u, self.mercado.dia) < self.cfg.rebalanceo_dias:
            return False
        if all(abiertos.values()):
            return True
        return bool(u) and _dias_entre(u, self.mercado.dia) >= self.cfg.rebalanceo_dias + 3

    def _opiniones_vigentes(self) -> dict[str, dict]:
        return {s: o for s, o in self.opiniones.items()
                if s in self.mercado.simbolos and _dias_entre(o["fecha"], self.mercado.dia) <= OPINION_DIAS}

    def _decidir_reglas(self, estrategia: EstrategiaReglas, cuenta: Cuenta, ctx: dict,
                        abiertos: dict[str, bool]) -> tuple[list[Orden], str]:
        ctx["rebalanceo"] = self._toca_rebalanceo(cuenta, abiertos)
        propuestas, razonamiento = estrategia.decidir(ctx, cuenta.cartera, self.cfg)
        if ctx["rebalanceo"]:
            cuenta.rebalanceo = self.mercado.dia
        return propuestas, razonamiento

    def _consultar_claude_hibrido(self, ctx: dict, motivos: list[str]) -> None:
        """Modo híbrido: Claude da su opinión sobre cada valor; no da órdenes."""
        claude = self._decisor(True)
        fecha = self.mercado.fecha
        if claude is None:
            self.storage.guardar_decision(fecha, "claude", f"Claude no disponible: siguen solo las reglas. "
                                                           f"{self.error_claude or ''}".strip(), [], [])
            return
        c = dict(ctx)
        c["memoria"] = self.memoria()
        c["motivo_consulta"] = motivos
        noticias = self.titulares()
        if noticias:
            c["noticias"] = noticias
        vigentes = self._opiniones_vigentes()
        c["opiniones"] = {s: {k: o.get(k) for k in ("postura", "interes", "motivo", "fecha")} for s, o in vigentes.items()}
        c["plan_reglas"] = {
            "posiciones_objetivo": self.cfg.n_posiciones,
            "dias_entre_revisiones": self.cfg.rebalanceo_dias,
            "ultima_revision": self.principal.rebalanceo,
            "ranking": EstrategiaReglas.ranking(ctx["indicadores"], vigentes),
        }
        try:
            _, razonamiento = claude.decidir(c, self.cartera, self.cfg)
            v = getattr(claude, "valoraciones", None)
            valoraciones = list(v) if isinstance(v, list) else []
            self.error_claude = None
        except Exception as e:  # noqa: BLE001 - sin Claude, las reglas siguen solas
            log.warning("Fallo de Claude: %s", e)
            self.error_claude = f"{e.__class__.__name__}: {e}"[:300]
            self.storage.guardar_decision(fecha, "claude", f"Claude no disponible ({e.__class__.__name__}): "
                                                           "este turno deciden solo las reglas.", [], [])
            return
        for o in valoraciones:
            self.opiniones[o["simbolo"]] = {**o, "fecha": self.mercado.dia}
        self.storage.guardar_decision(fecha, "claude", f"Motivo: {'; '.join(motivos)}. {razonamiento}", [], [],
                                      valoraciones=valoraciones)

    def _ciclo_sombra(self, ind: dict, precios: dict[str, float], abiertos: dict[str, bool]) -> None:
        """La cartera paralela decide siempre con reglas, con los mismos precios y límites."""
        ctx = self.contexto(abiertos, self.sombra, ind)
        try:
            propuestas, razonamiento = self._decidir_reglas(self.reglas_sombra, self.sombra, ctx, abiertos)
        except Exception:  # noqa: BLE001 - la comparación nunca debe parar al agente
            log.exception("Fallo en la cartera paralela")
            return
        ejecutadas, rechazos, ops = self._operar(self.sombra, propuestas, "reglas", ctx, precios, abiertos)
        if ejecutadas or rechazos or ctx["rebalanceo"]:
            self.storage.guardar_decision(self.mercado.fecha, "reglas", razonamiento, ejecutadas, rechazos,
                                          cuenta="reglas", valoraciones=self.reglas_sombra.valoraciones)
        s = self.stats_sombra
        for op in ops:
            self.storage.guardar_operacion(op, cuenta="reglas")
            s["n"] = s.get("n", 0) + 1
            s["comisiones"] = round(s.get("comisiones", 0) + op.comision, 2)
            if op.pnl is not None:
                s["cerradas"] = s.get("cerradas", 0) + 1
                s["ganadoras"] = s.get("ganadoras", 0) + (op.pnl > 0)

    def titulares(self, forzar: bool = False) -> dict[str, list[dict]]:
        """Titulares recientes para Claude: {simbolo: [{titulo, fuente, hace}]}. Solo en modo real."""
        if not self.cfg.noticias or self.mercado.modo != "real":
            return {}
        try:
            nombres = self.mercado.nombres()
            todos = self.noticias.obtener(self.mercado.simbolos, nombres, forzar)
            self.noticias.leer(nombres)
        except Exception as e:  # noqa: BLE001 - sin noticias se decide igual
            log.info("Sin noticias: %s", e)
            return {}
        return {s: [{k: n[k] for k in ("titulo", "fuente", "hace", "extracto") if k in n} for n in lista]
                for s, lista in todos.items() if lista and s in self.mercado.simbolos}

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
            ind = {s: self.indicadores(s) for s in self.mercado.simbolos if abiertos.get(s)}
            ctx = self.contexto(abiertos, self.principal, ind)

            motivos = self.motivos_claude(abiertos, ind, precios)
            self.limite_consultas = bool(motivos) and self._consultas_hoy() >= self.cfg.claude_max_dia
            turno_claude = bool(motivos) and not self.limite_consultas
            if turno_claude:
                self._registrar_consulta(abiertos, ind, precios)
            decisor = None if self.cfg.hibrido else self._decisor(turno_claude)
            propuestas, razonamiento, valoraciones = [], "", []
            if self.cfg.hibrido:
                if turno_claude:
                    self._consultar_claude_hibrido(ctx, motivos)
                ctx["opiniones"] = self._opiniones_vigentes()
                try:
                    propuestas, razonamiento = self._decidir_reglas(self.reglas, self.principal, ctx, abiertos)
                    valoraciones = list(self.reglas.valoraciones)
                except Exception as e:  # noqa: BLE001
                    log.exception("Fallo de las reglas")
                    razonamiento = f"Fallo de las reglas ({e.__class__.__name__}): este turno no se opera."
            elif decisor is not None:
                if decisor is self.claude:
                    ctx["memoria"] = self.memoria()
                    ctx["motivo_consulta"] = motivos
                    noticias = self.titulares()
                    if noticias:
                        ctx["noticias"] = noticias
                try:
                    if decisor is self.reglas:
                        propuestas, razonamiento = self._decidir_reglas(self.reglas, self.principal, ctx, abiertos)
                    else:
                        propuestas, razonamiento = decisor.decidir(ctx, self.cartera, self.cfg)
                    v = getattr(decisor, "valoraciones", None)
                    valoraciones = list(v) if isinstance(v, list) else []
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
            if self.cfg.hibrido:
                nombre_decisor = "hibrido"
            else:
                nombre_decisor = decisor.nombre if decisor is not None else ("claude" if turno_claude else "riesgo")
                if turno_claude:
                    razonamiento = f"Motivo: {'; '.join(motivos)}. {razonamiento}"

            ejecutadas, rechazos, ops = self._operar(self.principal, propuestas, nombre_decisor, ctx, precios, abiertos)
            for op in ops:
                self.storage.guardar_operacion(op, cuenta="agente")
            if self.cfg.hibrido:
                guardar = bool(ejecutadas or rechazos or ctx.get("rebalanceo"))
            elif decisor is self.reglas:
                guardar = bool(ejecutadas or rechazos or ctx.get("rebalanceo"))
            else:
                guardar = bool(ejecutadas or rechazos or turno_claude)
            if guardar:
                self.storage.guardar_decision(fecha, nombre_decisor,
                                              razonamiento or "Sin turno del decisor: solo límites de riesgo.",
                                              ejecutadas, rechazos, valoraciones=valoraciones)
            self._ciclo_sombra(ind, precios, abiertos)
            self._registrar_valor()
            self._guardar()
            return {"ok": True, "fecha": fecha, "operaciones": len(ejecutadas)}

    # ---------------------------------------------------------------- vista
    def oportunidades(self, cuenta: str = "agente") -> list[dict]:
        """Última opinión del decisor sobre cada valor, de más a menos interesante para entrar."""
        with self.lock:
            c = self.sombra if cuenta == "reglas" else self.principal
            vals = self.storage.ultimas_valoraciones(cuenta)
            nombres = self.mercado.nombres()
            precios = self.mercado.precios()
            abiertos = self.mercado.abiertos()
            orden = {"comprar": 0, "vigilar": 1, "mantener": 2, "vender": 3, "evitar": 4}
            res = []
            for s in self.mercado.simbolos:
                ind = self.indicadores(s)
                v = vals.get(s)
                res.append({
                    "simbolo": s, "nombre": nombres.get(s),
                    "en_cartera": s in c.cartera.posiciones,
                    "precio": round(precios[s], 2) if s in precios else None,
                    "var_1d": ind.get("var_1d"), "tendencia": ind.get("tendencia"),
                    "abierto": abiertos.get(s, False),
                    "postura": v["postura"] if v else None, "interes": v["interes"] if v else None,
                    "motivo": v["motivo"] if v else None, "fecha": v["fecha"] if v else None,
                    "decisor": v["decisor"] if v else None,
                })
            res.sort(key=lambda x: (x["postura"] is None, orden.get(x["postura"], 9), -(x["interes"] or 0), x["simbolo"]))
            return res

    def cuenta_atras(self, mercado_abierto: bool) -> dict:
        """Lo que está programado (las operaciones no lo están: dependen de lo que vea el decisor)."""
        res: dict = {"proxima_apertura": None, "claude_revision_seg": None, "claude_en_ciclos": None}
        if self.cfg.modo_mercado == "real" and not mercado_abierto:
            pa = horario.proxima_apertura(self.mercado.simbolos)
            if pa:
                dias = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
                local = pa[1].astimezone(horario.ZONA_LOCAL)
                res["proxima_apertura"] = {"bolsa": pa[0], "hora": f"{dias[local.weekday()]} {local:%H:%M}",
                                           "seg": max(0, int((pa[1] - datetime.now(pa[1].tzinfo)).total_seconds()))}
        u = self.ultima_consulta
        if self.cfg.usa_claude and u:
            if self.cfg.claude_modo == "ciclos":
                res["claude_en_ciclos"] = max(1, self.cfg.claude_cada - (self.ciclos - u["ciclo"]))
            elif self.cfg.claude_latido_min and self.cfg.modo_mercado == "real":
                transcurrido = _minutos_entre(u["fecha"], horario.hora_local())
                res["claude_revision_seg"] = max(0, int((self.cfg.claude_latido_min - transcurrido) * 60))
        return res

    def comparacion(self, hist: list[dict] | None = None) -> dict:
        """Agente frente a la cartera paralela de solo reglas y al SPY, desde que existe la paralela."""
        hist = hist if hist is not None else self.storage.historial()
        filas = [h for h in hist if h.get("valor_reglas") is not None]
        desde = filas[0]["fecha"] if filas else self.sombra_desde
        ops = self.storage.resumen_operaciones(desde, cuenta="agente")
        s = self.stats_sombra
        return {
            "desde": desde,
            "claude_activo": self.cfg.usa_claude,
            "agente": {**metricas([(h["fecha"], h["valor"]) for h in filas]),
                       "operaciones": ops["n"], "comisiones": round(ops["comisiones"], 2)},
            "reglas": {**metricas([(h["fecha"], h["valor_reglas"]) for h in filas]),
                       "operaciones": s.get("n", 0), "comisiones": round(s.get("comisiones", 0), 2)},
            "spy": {**metricas([(h["fecha"], h["referencia"]) for h in filas]),
                    "operaciones": None, "comisiones": None},
        }

    def resumen(self, cuenta: str = "agente") -> dict:
        """Estado para el panel. `cuenta`: "agente" (la principal) o "reglas" (la paralela)."""
        with self.lock:
            reglas = cuenta == "reglas"
            c = self.sombra if reglas else self.principal
            cartera = c.cartera
            precios = self.mercado.precios()
            total = cartera.valor_total(precios)
            hist = self.storage.historial()
            pico, max_dd = 0.0, 0.0
            for h in hist:
                # Antes de existir la paralela, las dos carteras eran la misma
                v = (h["valor_reglas"] if h.get("valor_reglas") is not None else h["valor"]) if reglas else h["valor"]
                pico = max(pico, v)
                max_dd = min(max_dd, v / pico - 1 if pico else 0)
            abiertos = self.mercado.abiertos()
            ctx_ind = {s: self.indicadores(s) for s in self.mercado.simbolos}
            avisos = list(self.mercado.avisos[:10])
            if self.freno_activo(precios, c):
                avisos.append(f"Freno de pérdidas activo: la cartera ha caído más de un "
                              f"{self.cfg.perdida_max:.0%}. El agente solo puede vender.")
            if self.error_claude and not reglas:
                avisos.append(self.error_claude)
            if self.limite_consultas and not reglas:
                avisos.append(f"Claude ya ha decidido {self.cfg.claude_max_dia} veces hoy (CLAUDE_MAX_DIA): "
                              "hasta mañana solo actúan los límites de riesgo.")
            return {
                "cuenta": "reglas" if reglas else "agente",
                "fecha": self.mercado.fecha,
                "ultimo_ciclo": self.ultimo_ciclo,
                "ciclos": self.ciclos,
                "mercado_abierto": any(abiertos.values()),
                "capital_inicial": self.capital,
                "moneda": self.cfg.moneda,
                "valor_total": round(total, 2),
                "efectivo": round(cartera.efectivo, 2),
                "invertido": round(cartera.valor_posiciones(precios), 2),
                "rentabilidad": round(total / self.capital - 1, 4),
                "referencia": hist[-1]["referencia"] if hist else None,
                "max_drawdown": round(max_dd, 4),
                "operaciones": self.storage.resumen_operaciones(cuenta="reglas" if reglas else "agente"),
                "comparacion": self.comparacion(hist),
                "carteras": {
                    n: {"valor": round(x.cartera.valor_total(precios), 2),
                        "rentabilidad": round(x.cartera.valor_total(precios) / self.capital - 1, 4),
                        "posiciones": len(x.cartera.posiciones)}
                    for n, x in (("agente", self.principal), ("reglas", self.sombra))},
                "posiciones": [
                    {"simbolo": s, "cantidad": round(p.cantidad, 4), "coste_medio": round(p.coste_medio, 2),
                     "precio": round(precios[s], 2), "valor": round(p.cantidad * precios[s], 2),
                     "pnl": round(p.cantidad * (precios[s] - p.coste_medio), 2),
                     "rentabilidad": round(precios[s] / p.coste_medio - 1, 4)}
                    for s, p in sorted(cartera.posiciones.items())],
                "mercado": [{"simbolo": s, "fuente": self.mercado.fuentes()[s], "abierto": abiertos[s],
                             "hora": self.mercado.hora_cotizacion(s), **ctx_ind[s]}
                            for s in self.mercado.simbolos],
                "config": {
                    "modo_mercado": self.cfg.modo_mercado, "fuente_precios": self.cfg.fuente_precios,
                    "broker": self.broker.nombre,
                    "decisor": self.cfg.decisor, "n_posiciones": self.cfg.n_posiciones,
                    "rebalanceo_dias": self.cfg.rebalanceo_dias, "ultima_revision": c.rebalanceo,
                    "max_ops_dia": self.cfg.max_ops_dia,
                    "claude_modo": self.cfg.claude_modo, "consultas_hoy": self._consultas_hoy(),
                    "claude_max_dia": self.cfg.claude_max_dia, "min_dias_posicion": self.cfg.min_dias_posicion,
                    "modelo": self.cfg.modelo if self.cfg.usa_claude else None,
                    "stop_loss": self.cfg.stop_loss, "take_profit": self.cfg.take_profit,
                    "max_peso_posicion": self.cfg.max_peso_posicion, "min_efectivo": self.cfg.min_efectivo,
                    "perdida_max": self.cfg.perdida_max,
                },
                "cuenta_atras": self.cuenta_atras(any(abiertos.values())),
                "noticias": ({} if reglas or not self.cfg.noticias else
                             {s: [{k: n.get(k) for k in ("titulo", "fuente", "hace", "enlace")}
                                  | {"leida": bool(n.get("extracto"))} for n in l]
                              for s, l in self.noticias.titulares.items() if l}),
                "noticias_hora": (horario.hora_local(self.noticias.actualizado)
                                  if self.noticias.actualizado and not reglas else None),
                "fin_historico": self.mercado.agotado,
                "avisos": avisos,
            }


__all__ = ["Motor", "Orden", "Cuenta"]
