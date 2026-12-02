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


class EstrategiaReglas:
    """Tendencia + momentum + RSI. Compra fuerza, vende debilidad."""

    nombre = "reglas"

    def __init__(self):
        self.valoraciones: list[dict] = []   # opinión sobre cada valor en la última decisión

    def decidir(self, contexto: dict, cartera: Cartera, cfg: Config) -> tuple[list[Orden], str]:
        total = contexto["valor_total"]
        candidatos, ordenes, notas = [], [], []
        valoraciones: dict[str, dict] = {}

        def valora(s, postura, interes, motivo):
            valoraciones[s] = {"simbolo": s, "postura": postura, "interes": interes, "motivo": motivo}

        for s, ind in contexto["indicadores"].items():
            if ind["sma50"] is None:
                valora(s, "vigilar", 1, "Aún no hay histórico suficiente para las medias de 50 días.")
                continue
            en_cartera = s in cartera.posiciones
            alcista = ind["tendencia"] == "alcista"
            mom, rsi = ind["momentum20"] or 0, ind["rsi14"] or 50
            cierre, sma20 = ind["cierre"], ind["sma20"]  # señales con el cierre: no cambian durante el día
            if en_cartera and not alcista and (mom < -0.04 or cierre < ind["sma50"] * 0.97):
                motivo = f"Tendencia bajista (SMA20<SMA50) y momentum {mom:+.1%}"
                ordenes.append(Orden(s, "venta", fraccion=1.0, motivo=motivo))
                valora(s, "vender", 1, motivo + ": se sale del valor.")
            elif en_cartera and rsi > 78 and not cartera.posiciones[s].parcial:
                motivo = f"Sobrecompra (RSI {rsi:.0f}), recoge parte"
                ordenes.append(Orden(s, "venta", fraccion=0.3, motivo=motivo))
                valora(s, "vender", 2, motivo + " y mantiene el resto.")
            elif en_cartera:
                valora(s, "mantener", 4 if alcista else 3,
                       f"Sin señal de venta: tendencia {ind['tendencia']}, momentum {mom:+.1%}, RSI {rsi:.0f}.")
            elif s in contexto.get("en_enfriamiento", []):
                valora(s, "evitar", 1, "Vendido hace poco: espera unos días antes de recomprar.")
            elif alcista and mom > 0.04 and cierre > sma20 and 45 < rsi < 70:
                candidatos.append((mom, s, rsi))
                valora(s, "vigilar", 4, f"Cumple las condiciones de compra (momentum {mom:+.1%}, RSI {rsi:.0f}), "
                                        "pero hay otros candidatos con más fuerza o no queda hueco.")
            elif alcista and rsi >= 70:
                valora(s, "vigilar", 3, f"Tendencia alcista pero sobrecomprado (RSI {rsi:.0f}): mejor esperar un respiro.")
            elif alcista:
                valora(s, "vigilar", 3, f"Tendencia alcista, pero aún sin fuerza suficiente (momentum {mom:+.1%}).")
            else:
                valora(s, "evitar", 1 if mom < 0 else 2, f"Tendencia bajista (SMA20<SMA50), momentum {mom:+.1%}.")
        candidatos.sort(reverse=True)
        for mom, s, rsi in candidatos[:2]:
            motivo = f"Tendencia alcista, momentum {mom:+.1%}, RSI {rsi:.0f}"
            ordenes.append(Orden(s, "compra", importe=round(total * 0.20, 2), motivo=motivo))
            valora(s, "comprar", 5, motivo + ": cumple todas las condiciones de compra.")
        self.valoraciones = list(valoraciones.values())
        if not ordenes:
            notas.append("Sin señales claras: mantener posiciones y efectivo.")
        else:
            notas.append(f"{len(ordenes)} señal(es) por reglas técnicas.")
        return ordenes, " ".join(notas)
