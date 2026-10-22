"""Persistencia en SQLite."""
import os
import sqlite3
from datetime import datetime, timezone

from .models import Triaje

ESTADOS = ("pendiente", "aprobada", "descartada")

ESQUEMA = """
CREATE TABLE IF NOT EXISTS solicitudes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recibido_en TEXT NOT NULL,
    remitente TEXT NOT NULL,
    asunto TEXT NOT NULL,
    texto TEXT NOT NULL,
    categoria TEXT NOT NULL,
    urgencia TEXT NOT NULL,
    nombre TEXT NOT NULL,
    empresa TEXT NOT NULL,
    resumen TEXT NOT NULL,
    borrador TEXT NOT NULL,
    estado TEXT NOT NULL DEFAULT 'pendiente'
);
"""


def abrir(ruta: str) -> sqlite3.Connection:
    if ruta != ":memory:":
        os.makedirs(os.path.dirname(ruta) or ".", exist_ok=True)
    conexion = sqlite3.connect(ruta)
    conexion.row_factory = sqlite3.Row
    conexion.executescript(ESQUEMA)
    return conexion


def guardar(conexion: sqlite3.Connection, remitente: str, asunto: str, texto: str, triaje: Triaje) -> int:
    cursor = conexion.execute(
        "INSERT INTO solicitudes (recibido_en, remitente, asunto, texto, categoria, urgencia, "
        "nombre, empresa, resumen, borrador) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            remitente,
            asunto,
            texto,
            triaje.categoria,
            triaje.urgencia,
            triaje.nombre,
            triaje.empresa,
            triaje.resumen,
            triaje.borrador_respuesta,
        ),
    )
    conexion.commit()
    return cursor.lastrowid


def pendientes(conexion: sqlite3.Connection) -> list:
    return conexion.execute("SELECT * FROM solicitudes WHERE estado = 'pendiente' ORDER BY id").fetchall()


def cambiar_estado(conexion: sqlite3.Connection, id_solicitud: int, estado: str) -> None:
    if estado not in ESTADOS:
        raise ValueError(f"Estado no válido: {estado!r}")
    conexion.execute("UPDATE solicitudes SET estado = ? WHERE id = ?", (estado, id_solicitud))
    conexion.commit()
