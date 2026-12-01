"""Persistencia en SQLite: operaciones, evolución del valor, decisiones y estado."""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import asdict

from .cartera import Operacion

ESQUEMA = """
CREATE TABLE IF NOT EXISTS operaciones (
  id INTEGER PRIMARY KEY, fecha TEXT, simbolo TEXT, accion TEXT, cantidad REAL, precio REAL,
  importe REAL, comision REAL, motivo TEXT, decisor TEXT, pnl REAL);
CREATE TABLE IF NOT EXISTS historial (
  id INTEGER PRIMARY KEY, fecha TEXT, valor REAL, efectivo REAL, invertido REAL, referencia REAL);
CREATE TABLE IF NOT EXISTS decisiones (
  id INTEGER PRIMARY KEY, fecha TEXT, decisor TEXT, razonamiento TEXT, ordenes TEXT, rechazos TEXT);
CREATE TABLE IF NOT EXISTS estado (clave TEXT PRIMARY KEY, valor TEXT);
"""


class Storage:
    def __init__(self, ruta: str):
        self.con = sqlite3.connect(ruta, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.con.executescript(ESQUEMA)
            try:  # bases de datos anteriores: valor de la cartera paralela "solo reglas"
                self.con.execute("ALTER TABLE historial ADD COLUMN valor_reglas REAL")
                self.con.commit()
            except sqlite3.OperationalError:
                pass

    def _q(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def _x(self, sql: str, args=()) -> None:
        with self.lock:
            self.con.execute(sql, args)
            self.con.commit()

    def borrar_todo(self) -> None:
        with self.lock:
            for t in ("operaciones", "historial", "decisiones", "estado"):
                self.con.execute(f"DELETE FROM {t}")
            self.con.commit()

    def guardar_operacion(self, op: Operacion) -> None:
        d = asdict(op)
        self._x("INSERT INTO operaciones (fecha,simbolo,accion,cantidad,precio,importe,comision,motivo,decisor,pnl)"
                " VALUES (:fecha,:simbolo,:accion,:cantidad,:precio,:importe,:comision,:motivo,:decisor,:pnl)", d)

    def guardar_historial(self, fecha, valor, efectivo, invertido, referencia, valor_reglas=None) -> None:
        self._x("INSERT INTO historial (fecha,valor,efectivo,invertido,referencia,valor_reglas)"
                " VALUES (?,?,?,?,?,?)", (fecha, valor, efectivo, invertido, referencia, valor_reglas))

    def guardar_decision(self, fecha, decisor, razonamiento, ordenes, rechazos) -> None:
        self._x("INSERT INTO decisiones (fecha,decisor,razonamiento,ordenes,rechazos) VALUES (?,?,?,?,?)",
                (fecha, decisor, razonamiento, json.dumps(ordenes, ensure_ascii=False),
                 json.dumps(rechazos, ensure_ascii=False)))

    def set_estado(self, clave: str, valor) -> None:
        self._x("INSERT OR REPLACE INTO estado (clave, valor) VALUES (?, ?)", (clave, json.dumps(valor)))

    def get_estado(self, clave: str, defecto=None):
        r = self._q("SELECT valor FROM estado WHERE clave = ?", (clave,))
        return json.loads(r[0]["valor"]) if r else defecto

    def operaciones(self, limite: int = 200) -> list[dict]:
        return self._q("SELECT * FROM operaciones ORDER BY id DESC LIMIT ?", (limite,))

    def historial(self) -> list[dict]:
        return self._q("SELECT fecha, valor, efectivo, invertido, referencia, valor_reglas FROM historial ORDER BY id")

    def decisiones(self, limite: int = 50, decisor: str | None = None) -> list[dict]:
        if decisor:
            filas = self._q("SELECT * FROM decisiones WHERE decisor = ? ORDER BY id DESC LIMIT ?", (decisor, limite))
        else:
            filas = self._q("SELECT * FROM decisiones ORDER BY id DESC LIMIT ?", (limite,))
        for f in filas:
            f["ordenes"] = json.loads(f["ordenes"])
            f["rechazos"] = json.loads(f["rechazos"])
        return filas

    def resumen_operaciones(self, desde: str | None = None) -> dict:
        r = self._q("SELECT COUNT(*) n, COALESCE(SUM(comision),0) comisiones,"
                    " COALESCE(SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END),0) ganadoras,"
                    " COALESCE(SUM(CASE WHEN pnl IS NOT NULL THEN 1 ELSE 0 END),0) cerradas,"
                    " COALESCE(SUM(pnl),0) pnl_realizado FROM operaciones WHERE fecha >= ?", (desde or "",))[0]
        return r
