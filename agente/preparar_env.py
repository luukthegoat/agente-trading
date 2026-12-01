"""Crea o actualiza .env a partir de .env.example conservando la clave de Anthropic.

Si .env no existe, o es de una versión anterior (no tiene AUTO_INICIO), se regenera
con los valores nuevos por defecto y se mantiene la ANTHROPIC_API_KEY que hubiera.
"""
from __future__ import annotations

import re
from pathlib import Path


def preparar(env: Path = Path(".env"), ejemplo: Path = Path(".env.example")) -> str:
    plantilla = ejemplo.read_text(encoding="utf-8")
    actual = env.read_text(encoding="utf-8") if env.exists() else ""
    if actual and "AUTO_INICIO" in actual:
        return "La configuración ya está al día."
    m = re.search(r"^ANTHROPIC_API_KEY=(.*)$", actual, re.M)
    clave = m.group(1).strip() if m else ""
    nuevo = re.sub(r"^ANTHROPIC_API_KEY=.*$", lambda _: f"ANTHROPIC_API_KEY={clave}", plantilla, flags=re.M)
    env.write_text(nuevo, encoding="utf-8")
    estado = "con tu clave de Anthropic" if clave else "sin clave de Anthropic (decidirán las reglas)"
    return f".env {'actualizado' if actual else 'creado'} en modo real, {estado}."



def guardar_variable(nombre: str, valor: str, env: Path = Path(".env")) -> None:
    """Escribe (o vacía) una variable en .env sin tocar el resto del archivo."""
    texto = env.read_text(encoding="utf-8") if env.exists() else ""
    linea = f"{nombre}={valor}"
    patron = rf"^{re.escape(nombre)}=.*$"
    if re.search(patron, texto, re.M):
        texto = re.sub(patron, lambda _: linea, texto, flags=re.M)
    else:
        texto = texto.rstrip("\n") + ("\n" if texto else "") + linea + "\n"
    env.write_text(texto, encoding="utf-8")


def guardar_clave(clave: str, env: Path = Path(".env")) -> None:
    """Escribe (o borra, con clave vacía) ANTHROPIC_API_KEY en .env sin tocar el resto."""
    guardar_variable("ANTHROPIC_API_KEY", clave, env)


if __name__ == "__main__":
    print(preparar())
