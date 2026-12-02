"""Cartera simulada: efectivo, posiciones (se admiten fracciones) y comisiones."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Posicion:
    cantidad: float
    coste_medio: float  # por acción, en la moneda de la cartera, comisiones incluidas
    parcial: bool = False  # ya se recogió beneficio parcial en esta posición


@dataclass
class Operacion:
    fecha: str
    simbolo: str
    accion: str        # compra | venta
    cantidad: float
    precio: float
    importe: float     # bruto, sin comisión
    comision: float
    motivo: str
    decisor: str
    pnl: float | None = None  # beneficio realizado en ventas


@dataclass
class Cartera:
    efectivo: float
    comision_pct: float = 0.1
    comision_min: float = 1.0
    posiciones: dict[str, Posicion] = field(default_factory=dict)

    def comision(self, importe: float) -> float:
        return round(max(self.comision_min, importe * self.comision_pct / 100), 2)

    def valor_posiciones(self, precios: dict[str, float]) -> float:
        return sum(p.cantidad * precios.get(s, p.coste_medio) for s, p in self.posiciones.items())

    def valor_total(self, precios: dict[str, float]) -> float:
        return self.efectivo + self.valor_posiciones(precios)

    def comprar(self, fecha, simbolo, importe, precio, motivo, decisor) -> Operacion:
        com = self.comision(importe)
        if importe <= 0 or importe + com > self.efectivo + 1e-9:
            raise ValueError("Efectivo insuficiente")
        cant = importe / precio
        p = self.posiciones.get(simbolo)
        if p:
            coste_total = p.cantidad * p.coste_medio + importe + com
            p.cantidad += cant
            p.coste_medio = coste_total / p.cantidad
        else:
            self.posiciones[simbolo] = Posicion(cant, (importe + com) / cant)
        self.efectivo -= importe + com
        return Operacion(fecha, simbolo, "compra", cant, precio, importe, com, motivo, decisor)

    def vender(self, fecha, simbolo, cantidad, precio, motivo, decisor) -> Operacion:
        p = self.posiciones.get(simbolo)
        if not p or cantidad <= 0:
            raise ValueError(f"No hay posición en {simbolo}")
        cantidad = min(cantidad, p.cantidad)
        importe = cantidad * precio
        com = self.comision(importe)
        pnl = importe - com - cantidad * p.coste_medio
        p.cantidad -= cantidad
        p.parcial = True
        if p.cantidad * precio < 0.01:
            del self.posiciones[simbolo]
        self.efectivo += importe - com
        return Operacion(fecha, simbolo, "venta", cantidad, precio, importe, com, motivo, decisor, round(pnl, 2))

    # ----------------------------------------------------------- persistencia
    def a_dict(self) -> dict:
        return {"efectivo": self.efectivo,
                "posiciones": {s: [p.cantidad, p.coste_medio, p.parcial] for s, p in self.posiciones.items()}}

    def cargar_dict(self, d: dict) -> None:
        self.efectivo = float(d["efectivo"])
        self.posiciones = {s: Posicion(float(v[0]), float(v[1]), bool(v[2]) if len(v) > 2 else False)
                           for s, v in d["posiciones"].items()}
