"""Ejecución de órdenes.

El motor solo habla con un Broker. Hoy existe BrokerSimulado (dinero ficticio a
precio de mercado). Para conectar un broker de verdad se añadirá otra clase con
los mismos métodos, empezando por su cuenta demo, sin tocar el resto del agente.
"""
from __future__ import annotations

from typing import Protocol

from .cartera import Cartera, Operacion


class Broker(Protocol):
    nombre: str
    cartera: Cartera

    def comprar(self, fecha: str, simbolo: str, importe: float, precio: float, motivo: str, decisor: str) -> Operacion: ...

    def vender(self, fecha: str, simbolo: str, cantidad: float, precio: float, motivo: str, decisor: str) -> Operacion: ...


class BrokerSimulado:
    """Ejecuta al precio de mercado con un pequeño deslizamiento en contra.

    En la realidad una orden a mercado no se llena exactamente al último precio
    visto: se compra algo más caro y se vende algo más barato. El deslizamiento
    (por defecto 0,05 %) lo simula para que los resultados no sean optimistas.
    """

    nombre = "simulado"

    def __init__(self, cartera: Cartera, deslizamiento_pct: float = 0.05):
        self.cartera = cartera
        self.desl = deslizamiento_pct / 100

    def comprar(self, fecha, simbolo, importe, precio, motivo, decisor) -> Operacion:
        return self.cartera.comprar(fecha, simbolo, importe, precio * (1 + self.desl), motivo, decisor)

    def vender(self, fecha, simbolo, cantidad, precio, motivo, decisor) -> Operacion:
        return self.cartera.vender(fecha, simbolo, cantidad, precio * (1 - self.desl), motivo, decisor)
