"""Decisores: estrategia por reglas y límites de riesgo comunes a todos."""
from __future__ import annotations

from dataclasses import dataclass

from .cartera import Cartera
from .config import Config


@dataclass
class Orden:
    simbolo: str
    accion: str            # compra | venta
    importe: float = 0.0   # compras: importe a invertir (en la moneda de la cartera)
    fraccion: float = 0.0  # ventas: parte de la posición (0-1]
    motivo: str = ""


def salidas_obligatorias(cartera: Cartera, precios: dict[str, float], cfg: Config) -> list[Orden]:
    """Stop-loss y take-profit: se aplican siempre, decida quien decida."""
    ordenes = []
    for s, p in cartera.posiciones.items():
        precio = precios.get(s)
        if not precio:
            continue
        rent = precio / p.coste_medio - 1
        if rent <= -cfg.stop_loss:
            ordenes.append(Orden(s, "venta", fraccion=1.0, motivo=f"Stop-loss: {rent:+.1%} sobre coste medio"))
        elif rent >= cfg.take_profit and not p.parcial:
            ordenes.append(Orden(s, "venta", fraccion=0.5, motivo=f"Take-profit: {rent:+.1%}, se asegura la mitad"))
    return ordenes


def validar(ordenes: list[Orden], cartera: Cartera, precios: dict[str, float], cfg: Config) -> tuple[list[Orden], list[str]]:
    """Recorta o descarta órdenes que violan los límites de riesgo. Devuelve (válidas, rechazos)."""
    total = cartera.valor_total(precios)
    efectivo = cartera.efectivo
    validas, rechazos = [], []
    vistos_venta = set()
    # Ventas primero: liberan efectivo
    for o in sorted(ordenes, key=lambda o: o.accion != "venta"):
        if o.simbolo not in precios:
            rechazos.append(f"{o.simbolo}: símbolo no negociable")
            continue
        if o.accion == "venta":
            p = cartera.posiciones.get(o.simbolo)
            if not p or o.simbolo in vistos_venta:
                rechazos.append(f"{o.simbolo}: venta sin posición")
                continue
            o.fraccion = min(max(o.fraccion, 0.0), 1.0)
            if o.fraccion <= 0:
                continue
            valor_pos = p.cantidad * precios[o.simbolo]
            # Evita ventas diminutas o dejar restos que solo generan comisiones
            if o.fraccion < 1 and (valor_pos * o.fraccion < cfg.orden_minima
                                   or valor_pos * (1 - o.fraccion) < cfg.orden_minima):
                o.fraccion = 1.0
            vistos_venta.add(o.simbolo)
            efectivo += p.cantidad * o.fraccion * precios[o.simbolo]
            validas.append(o)
        elif o.accion == "compra":
            p = cartera.posiciones.get(o.simbolo)
            ya = p.cantidad * precios[o.simbolo] if p else 0.0
            hueco_peso = cfg.max_peso_posicion * total - ya
            hueco_efectivo = efectivo - cfg.min_efectivo * total
            importe = min(o.importe, hueco_peso, hueco_efectivo - cartera.comision(o.importe))
            if importe < cfg.orden_minima:
                rechazos.append(f"{o.simbolo}: compra de {o.importe:.0f} {cfg.simbolo_moneda} bloqueada por límites de riesgo")
                continue
            if importe < o.importe - 0.5:
                o.motivo += f" (recortada a {importe:.0f} {cfg.simbolo_moneda} por límites de riesgo)"
            o.importe = round(importe, 2)
            efectivo -= o.importe + cartera.comision(o.importe)
            validas.append(o)
        else:
            rechazos.append(f"{o.simbolo}: acción desconocida '{o.accion}'")
    return validas, rechazos


VETO = ("vender",)            # postura de Claude que saca un valor del plan (y lo vende si se tiene)
AJUSTE_INTERES = 0.05        # cada punto de interés de Claude (sobre 3) suma 5 puntos de momentum
OPINION_FUERTE = 4           # interés mínimo para que Claude meta un valor entre revisiones


class EstrategiaReglas:
    """Rotación por momentum: en cada revisión (cada REBALANCEO_DIAS) se queda con los N valores
    con más fuerza (momentum de 60 sesiones) que están por encima de su media de 50, a partes iguales.

    Con `contexto["opiniones"]` (las valoraciones de Claude) funciona como híbrido:
    - un valor que Claude quiere vender sale del plan (y se vende ya si está en cartera);
    - el interés de Claude (1-5) sube o baja cada valor en el ranking («evitar» con interés bajo
      lo baja, pero no lo veta: en el histórico, vetar por sobrecompra sacaba a la cartera de
      los valores que más subían);
    - entre revisiones, si hay hueco, compra un valor que Claude recomienda con fuerza.
    Fuera de eso, entre revisiones no se opera: menos comisiones y no se persigue el ruido."""

    nombre = "reglas"

    def __init__(self):
        self.valoraciones: list[dict] = []   # opinión sobre cada valor en la última decisión

    @staticmethod
    def ranking(indicadores: dict, opiniones: dict | None = None) -> list[dict]:
        """Todos los valores ordenados de más a menos atractivos según las reglas (y Claude)."""
        opiniones = opiniones or {}
        filas = []
        for s, ind in indicadores.items():
            mom = ind.get("momentum60")
            op = opiniones.get(s)
            filtro = ind.get("sma50") is not None and mom is not None and ind["cierre"] > ind["sma50"]
            veto = bool(op and op.get("postura") in VETO)
            nota = (mom or 0) + (AJUSTE_INTERES * (op.get("interes", 3) - 3) if op else 0)
            filas.append({"simbolo": s, "momentum60": None if mom is None else round(mom, 4),
                          "sobre_sma50": filtro, "veto_claude": veto, "puntuacion": round(nota, 4),
                          "apto": filtro and not veto})
        filas.sort(key=lambda f: (f["apto"], f["puntuacion"]), reverse=True)
        return filas

    def decidir(self, contexto: dict, cartera: Cartera, cfg: Config) -> tuple[list[Orden], str]:
        ind = contexto["indicadores"]
        opiniones = contexto.get("opiniones") or {}
        rebalanceo = contexto.get("rebalanceo", True)
        total = contexto["valor_total"]
        precios = {s: i["precio"] for s, i in ind.items()}
        n = cfg.n_posiciones
        peso = min(cfg.max_peso_posicion, (1 - cfg.min_efectivo - 0.01) / n)
        rank = self.ranking(ind, opiniones)
        por_simbolo = {f["simbolo"]: f for f in rank}
        plan = [f["simbolo"] for f in rank if f["apto"]][:n]
        puesto = {f["simbolo"]: i + 1 for i, f in enumerate(rank)}
        ordenes: list[Orden] = []
        valoraciones: dict[str, dict] = {}
        held = set(cartera.posiciones) & set(ind)

        def ia(s):
            op = opiniones.get(s)
            return f" Claude: {op['motivo']}" if op and op.get("motivo") else ""

        def valora(s, postura, interes, motivo):
            valoraciones[s] = {"simbolo": s, "postura": postura, "interes": interes,
                               "motivo": (motivo + ia(s))[:300]}

        def desc(s):
            f = por_simbolo[s]
            m = "sin datos" if f["momentum60"] is None else f"{f['momentum60']:+.1%}"
            return f"momentum a 60 sesiones {m}, puesto {puesto[s]} de {len(rank)}"

        # 1) Vetos de Claude: se venden ya, haya revisión o no
        for s in sorted(held):
            op = opiniones.get(s)
            if op and op.get("postura") in VETO:
                ordenes.append(Orden(s, "venta", fraccion=1.0,
                                     motivo=f"Claude recomienda salir ({op['postura']}): {op.get('motivo', '')}"[:300]))
                valora(s, "vender", 1, "Se vende por la opinión de Claude.")
        vendidos = {o.simbolo for o in ordenes}

        if rebalanceo:
            for s in sorted(held - vendidos):
                v = cartera.posiciones[s].cantidad * precios[s]
                if s not in plan:
                    porque = ("ha caído bajo su media de 50 sesiones" if not por_simbolo[s]["sobre_sma50"]
                              else "hay valores con más fuerza")
                    ordenes.append(Orden(s, "venta", fraccion=1.0,
                                         motivo=f"Revisión del plan: sale porque {porque} ({desc(s)})"))
                    valora(s, "vender", 2, f"Sale del plan: {porque} ({desc(s)}).")
                elif v / total - peso > cfg.banda_rebalanceo:
                    fr = (v - peso * total) / v
                    ordenes.append(Orden(s, "venta", fraccion=round(fr, 4),
                                         motivo=f"Revisión del plan: pesa un {v / total:.0%}, se recorta al {peso:.0%}"))
                    valora(s, "mantener", 4, f"Sigue en el plan ({desc(s)}); se recorta para no pesar demasiado.")
                else:
                    valora(s, "mantener", 4, f"Sigue en el plan ({desc(s)}).")
            for s in plan:
                ya = cartera.posiciones[s].cantidad * precios[s] if s in held else 0.0
                falta = peso * total - ya
                if s not in held and falta >= cfg.orden_minima:
                    ordenes.append(Orden(s, "compra", importe=round(falta, 2),
                                         motivo=f"Entra en el plan: de los más fuertes y sobre su media de 50 ({desc(s)})"))
                    valora(s, "comprar", 5, f"Entra en el plan ({desc(s)}).")
                elif s in held and falta / total > cfg.banda_rebalanceo:
                    ordenes.append(Orden(s, "compra", importe=round(falta, 2),
                                         motivo=f"Revisión del plan: se completa hasta el {peso:.0%} ({desc(s)})"))
        else:
            # Entre revisiones solo entra lo que Claude recomienda con fuerza, si hay hueco
            libres = n - len(set(cartera.posiciones) - vendidos)
            for f in rank:
                s = f["simbolo"]
                op = opiniones.get(s)
                if (libres > 0 and s not in cartera.posiciones and f["apto"] and op
                        and op.get("postura") == "comprar" and op.get("interes", 0) >= OPINION_FUERTE):
                    ordenes.append(Orden(s, "compra", importe=round(peso * total, 2),
                                         motivo=f"Claude lo recomienda y cumple las reglas ({desc(s)}): "
                                                f"{op.get('motivo', '')}"[:300]))
                    valora(s, "comprar", 5, f"Entra antes de la revisión por recomendación de Claude ({desc(s)}).")
                    libres -= 1
            for s in sorted(held - vendidos):
                if s not in valoraciones:
                    valora(s, "mantener", 4 if s in plan else 3,
                           f"En cartera ({desc(s)}); se revisa en la próxima revisión del plan.")

        for f in rank:
            s = f["simbolo"]
            if s in valoraciones:
                continue
            if f["veto_claude"]:
                valora(s, "evitar", 1, "Claude recomienda vender: queda fuera del plan.")
            elif not f["sobre_sma50"]:
                valora(s, "evitar", 2 if (f["momentum60"] or 0) > 0 else 1,
                       f"Por debajo de su media de 50 sesiones ({desc(s)}).")
            elif s in plan:
                valora(s, "vigilar", 4, f"Entre los {n} más fuertes ({desc(s)}); entra en la próxima revisión si sigue así.")
            else:
                valora(s, "vigilar", 3, f"Tendencia sana, pero hay {n} valores con más fuerza ({desc(s)}).")
        self.valoraciones = list(valoraciones.values())
        nota = ("Revisión del plan" if rebalanceo else "Sin revisión hoy") + \
            f". Plan: {', '.join(plan) or 'ninguno (todo en efectivo)'}."
        if opiniones:
            nota += f" Tiene en cuenta la opinión de Claude sobre {len(opiniones)} valor(es)."
        if not ordenes:
            nota += " Sin cambios en la cartera."
        return ordenes, nota
