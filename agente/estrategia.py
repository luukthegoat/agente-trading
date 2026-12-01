"""Decisores: estrategia por reglas y límites de riesgo comunes a todos."""
from __future__ import annotations

from dataclasses import dataclass

from .cartera import Cartera
from .config import Config


@dataclass
class Orden:
    simbolo: str
    accion: str            # compra | venta
    importe: float = 0.0   # compras: EUR a invertir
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
                rechazos.append(f"{o.simbolo}: compra de {o.importe:.0f} € bloqueada por límites de riesgo")
                continue
            if importe < o.importe - 0.5:
                o.motivo += f" (recortada a {importe:.0f} € por límites de riesgo)"
            o.importe = round(importe, 2)
            efectivo -= o.importe + cartera.comision(o.importe)
            validas.append(o)
        else:
            rechazos.append(f"{o.simbolo}: acción desconocida '{o.accion}'")
    return validas, rechazos


class EstrategiaReglas:
    """Tendencia + momentum + RSI. Compra fuerza, vende debilidad."""

    nombre = "reglas"

    def decidir(self, contexto: dict, cartera: Cartera, cfg: Config) -> tuple[list[Orden], str]:
        total = contexto["valor_total"]
        candidatos, ordenes, notas = [], [], []
        for s, ind in contexto["indicadores"].items():
            if ind["sma50"] is None:
                continue
            en_cartera = s in cartera.posiciones
            alcista = ind["tendencia"] == "alcista"
            mom, rsi = ind["momentum20"] or 0, ind["rsi14"] or 50
            cierre, sma20 = ind["cierre"], ind["sma20"]  # señales con el cierre: no cambian durante el día
            if en_cartera and not alcista and (mom < -0.04 or cierre < ind["sma50"] * 0.97):
                ordenes.append(Orden(s, "venta", fraccion=1.0,
                                     motivo=f"Tendencia bajista (SMA20<SMA50) y momentum {mom:+.1%}"))
            elif en_cartera and rsi > 78 and not cartera.posiciones[s].parcial:
                ordenes.append(Orden(s, "venta", fraccion=0.3, motivo=f"Sobrecompra (RSI {rsi:.0f}), recoge parte"))
            elif (not en_cartera and s not in contexto.get("en_enfriamiento", [])
                  and alcista and mom > 0.04 and cierre > sma20 and 45 < rsi < 70):
                candidatos.append((mom, s, rsi))
        candidatos.sort(reverse=True)
        for mom, s, rsi in candidatos[:2]:
            ordenes.append(Orden(s, "compra", importe=round(total * 0.20, 2),
                                 motivo=f"Tendencia alcista, momentum {mom:+.1%}, RSI {rsi:.0f}"))
        if not ordenes:
            notas.append("Sin señales claras: mantener posiciones y efectivo.")
        else:
            notas.append(f"{len(ordenes)} señal(es) por reglas técnicas.")
        return ordenes, " ".join(notas)
