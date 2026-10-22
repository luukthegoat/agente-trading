"""Modelo del resultado del triaje y su validación.

Todo lo que devuelve el LLM se trata como dato no fiable: se valida aquí
antes de guardarlo o enviarlo a nadie.
"""
from dataclasses import dataclass

CATEGORIAS = ("presupuesto", "soporte", "factura", "otro", "spam")
URGENCIAS = ("alta", "media", "baja")


def _texto(datos: dict, clave: str, obligatorio: bool = False, maximo: int = 500) -> str:
    valor = datos.get(clave, "")
    if valor is None:
        valor = ""
    if not isinstance(valor, str):
        raise ValueError(f"'{clave}' debe ser texto")
    valor = valor.strip()
    if obligatorio and not valor:
        raise ValueError(f"'{clave}' es obligatorio")
    return valor[:maximo]


@dataclass(frozen=True)
class Triaje:
    categoria: str
    urgencia: str
    nombre: str
    empresa: str
    resumen: str
    borrador_respuesta: str

    @classmethod
    def desde_dict(cls, datos: dict) -> "Triaje":
        if not isinstance(datos, dict):
            raise ValueError("El triaje debe ser un objeto JSON")
        categoria = _texto(datos, "categoria", obligatorio=True).lower()
        if categoria not in CATEGORIAS:
            raise ValueError(f"Categoría no válida: {categoria!r}")
        urgencia = _texto(datos, "urgencia", obligatorio=True).lower()
        if urgencia not in URGENCIAS:
            raise ValueError(f"Urgencia no válida: {urgencia!r}")
        return cls(
            categoria=categoria,
            urgencia=urgencia,
            nombre=_texto(datos, "nombre", maximo=120),
            empresa=_texto(datos, "empresa", maximo=120),
            resumen=_texto(datos, "resumen", obligatorio=True, maximo=300),
            borrador_respuesta=_texto(datos, "borrador_respuesta", maximo=2000),
        )
