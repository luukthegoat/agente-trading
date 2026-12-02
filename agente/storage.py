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
            # Bases de datos anteriores: columnas de la cartera paralela "solo reglas".
            # Las operaciones y decisiones que ya existían son todas de la cartera del agente.
            for sql in ("ALTER TABLE historial ADD COLUMN valor_reglas REAL",
                        "ALTER TABLE operaciones ADD COLUMN cuenta TEXT NOT NULL DEFAULT 'agente'",
                        "ALTER TABLE decisiones ADD COLUMN cuenta TEXT NOT NULL DEFAULT 'agente'",
                        "ALTER TABLE decisiones ADD COLUMN valoraciones TEXT NOT NULL DEFAULT '[]'"):
                try:
                    self.con.execute(sql)
                except sqlite3.OperationalError:
                    pass
            self.con.commit()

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

    def guardar_operacion(self, op: Operacion, cuenta: str = "agente") -> None:
        d = {**asdict(op), "cuenta": cuenta}
        self._x("INSERT INTO operaciones (fecha,simbolo,accion,cantidad,precio,importe,comision,motivo,decisor,pnl,cuenta)"
                " VALUES (:fecha,:simbolo,:accion,:cantidad,:precio,:importe,:comision,:motivo,:decisor,:pnl,:cuenta)", d)

    def guardar_historial(self, fecha, valor, efectivo, invertido, referencia, valor_reglas=None) -> None:
        self._x("INSERT INTO historial (fecha,valor,efectivo,invertido,referencia,valor_reglas)"
                " VALUES (?,?,?,?,?,?)", (fecha, valor, efectivo, invertido, referencia, valor_reglas))

    def guardar_decision(self, fecha, decisor, razonamiento, ordenes, rechazos, cuenta: str = "agente",
                         valoraciones: list | None = None) -> None:
        self._x("INSERT INTO decisiones (fecha,decisor,razonamiento,ordenes,rechazos,cuenta,valoraciones)"
                " VALUES (?,?,?,?,?,?,?)",
                (fecha, decisor, razonamiento, json.dumps(ordenes, ensure_ascii=False),
                 json.dumps(rechazos, ensure_ascii=False), cuenta,
                 json.dumps(valoraciones or [], ensure_ascii=False)))

    def convertir_moneda(self, factor: float) -> None:
        """Pasa a otra moneda todo lo guardado en importes (historial, operaciones, órdenes de las
        decisiones) multiplicándolo por `factor`. Los textos ya escritos no se tocan."""
        with self.lock, self.con:
            self.con.execute("UPDATE historial SET valor = valor * ?, efectivo = efectivo * ?, invertido = invertido * ?,"
                             " referencia = referencia * ?, valor_reglas = valor_reglas * ?", (factor,) * 5)
            self.con.execute("UPDATE operaciones SET precio = precio * ?, importe = importe * ?,"
                             " comision = comision * ?, pnl = pnl * ?", (factor,) * 4)
            filas = self.con.execute("SELECT id, ordenes FROM decisiones").fetchall()
            for f in filas:
                ordenes = json.loads(f["ordenes"])
                for o in ordenes:
                    if isinstance(o, dict) and isinstance(o.get("importe"), (int, float)):
                        o["importe"] = round(o["importe"] * factor, 2)
                self.con.execute("UPDATE decisiones SET ordenes = ? WHERE id = ?",
                                 (json.dumps(ordenes, ensure_ascii=False), f["id"]))

    def ultimas_valoraciones(self, cuenta: str = "agente", buscar: int = 200) -> dict[str, dict]:
        """La valoración más reciente de cada valor (con la fecha y el decisor que la dio)."""
        res: dict[str, dict] = {}
        for f in self._q("SELECT fecha, decisor, valoraciones FROM decisiones WHERE cuenta = ?"
                         " AND valoraciones != '[]' ORDER BY id DESC LIMIT ?", (cuenta, buscar)):
            for v in json.loads(f["valoraciones"]):
                if v.get("simbolo") and v["simbolo"] not in res:
                    res[v["simbolo"]] = {**v, "fecha": f["fecha"], "decisor": f["decisor"]}
        return res

    def set_estado(self, clave: str, valor) -> None:
        self._x("INSERT OR REPLACE INTO estado (clave, valor) VALUES (?, ?)", (clave, json.dumps(valor)))

    def get_estado(self, clave: str, defecto=None):
        r = self._q("SELECT valor FROM estado WHERE clave = ?", (clave,))
        return json.loads(r[0]["valor"]) if r else defecto

    def operaciones(self, limite: int = 200, cuenta: str = "agente") -> list[dict]:
        return self._q("SELECT * FROM operaciones WHERE cuenta = ? ORDER BY id DESC LIMIT ?", (cuenta, limite))

    def historial(self) -> list[dict]:
        return self._q("SELECT fecha, valor, efectivo, invertido, referencia, valor_reglas FROM historial ORDER BY id")

    def decisiones(self, limite: int = 50, decisor: str | None = None, cuenta: str = "agente") -> list[dict]:
        if decisor:
            filas = self._q("SELECT * FROM decisiones WHERE cuenta = ? AND decisor = ? ORDER BY id DESC LIMIT ?",
                            (cuenta, decisor, limite))
        else:
            filas = self._q("SELECT * FROM decisiones WHERE cuenta = ? ORDER BY id DESC LIMIT ?", (cuenta, limite))
        for f in filas:
            f["ordenes"] = json.loads(f["ordenes"])
            f["rechazos"] = json.loads(f["rechazos"])
            f["valoraciones"] = json.loads(f.get("valoraciones") or "[]")
        return filas

    def resumen_operaciones(self, desde: str | None = None, cuenta: str = "agente") -> dict:
        r = self._q("SELECT COUNT(*) n, COALESCE(SUM(comision),0) comisiones,"
                    " COALESCE(SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END),0) ganadoras,"
                    " COALESCE(SUM(CASE WHEN pnl IS NOT NULL THEN 1 ELSE 0 END),0) cerradas,"
                    " COALESCE(SUM(pnl),0) pnl_realizado FROM operaciones WHERE fecha >= ? AND cuenta = ?", (desde or "", cuenta))[0]
        return r
