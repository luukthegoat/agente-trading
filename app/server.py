"""Servidor web: API JSON + panel de control. Ejecuta: uvicorn app.server:app"""
from __future__ import annotations

import asyncio
import time
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from fastapi.staticfiles import StaticFiles

from agente.config import Config
from agente.motor import Motor
from agente.preparar_env import guardar_clave, guardar_variable

MODELOS = {"claude-haiku-5-5": "Haiku", "claude-sonnet-5-5": "Sonnet", "claude-opus-5-5": "Opus"}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
ESTATICOS = Path(__file__).parent / "static"


class Piloto:
    """Bucle en segundo plano que ejecuta ciclos mientras el piloto automático está activo."""

    def __init__(self, motor: Motor):
        self.motor = motor
        self.activo = motor.cfg.auto_inicio
        self.velocidad = motor.cfg.intervalo_seg
        self.tarea: asyncio.Task | None = None
        self.proximo: float | None = None   # momento (epoch) de la próxima comprobación
        self.comprobando = False

    async def bucle(self) -> None:
        while True:
            if self.activo:
                self.comprobando = True
                try:
                    r = await asyncio.to_thread(self.motor.ciclo)
                    if not r["ok"]:
                        self.activo = False
                except Exception:  # noqa: BLE001 - un fallo puntual (red, etc.) no debe parar el piloto
                    logging.getLogger("piloto").exception("Fallo en el ciclo")
                finally:
                    self.comprobando = False
            # Espera en pasos cortos para reaccionar rápido si se pausa o cambia la velocidad
            inicio = time.time()
            esperado = 0.0
            while esperado < (self.velocidad if self.activo else 0.5):
                self.proximo = inicio + self.velocidad if self.activo else None
                await asyncio.sleep(0.5)
                esperado += 0.5


@asynccontextmanager
async def lifespan(app: FastAPI):
    motor = await asyncio.to_thread(Motor, Config.desde_entorno())
    app.state.piloto = Piloto(motor)
    app.state.piloto.tarea = asyncio.create_task(app.state.piloto.bucle())
    yield
    app.state.piloto.tarea.cancel()


app = FastAPI(title="Agente de trading simulado", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ESTATICOS), name="static")


@app.middleware("http")
async def sin_cache_del_panel(request, call_next):
    """Que el navegador compruebe siempre si hay una versión nueva del panel tras actualizar
    (con ETag, si no ha cambiado solo recibe un 304 sin contenido)."""
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


def _piloto() -> Piloto:
    return app.state.piloto


@app.get("/")
def inicio():
    return FileResponse(ESTATICOS / "index.html")


def _cuenta(cuenta: str) -> str:
    if cuenta not in ("agente", "reglas"):
        raise HTTPException(400, "cuenta debe ser agente o reglas")
    return cuenta


@app.get("/api/estado")
def estado(cuenta: str = "agente"):
    p = _piloto()
    return {**p.motor.resumen(_cuenta(cuenta)), "auto": p.activo, "velocidad": p.velocidad,
            "claude_conectado": bool(os.environ.get("ANTHROPIC_API_KEY")),
            "proxima_comprobacion_seg": (None if not p.activo or p.proximo is None
                                         else max(0, round(p.proximo - time.time()))),
            "comprobando": p.comprobando,
            "ajustes": {"modelo": p.motor.cfg.modelo, "claude_cada": p.motor.cfg.claude_cada,
                        "claude_modo": p.motor.cfg.claude_modo,
                        "modelos": MODELOS}}


@app.get("/api/historial")
def historial():
    return _piloto().motor.storage.historial()


@app.get("/api/operaciones")
def operaciones(limite: int = 100, cuenta: str = "agente"):
    return _piloto().motor.storage.operaciones(limite, _cuenta(cuenta))


@app.get("/api/decisiones")
def decisiones(limite: int = 30, cuenta: str = "agente"):
    return _piloto().motor.storage.decisiones(limite, cuenta=_cuenta(cuenta))


@app.get("/api/oportunidades")
def oportunidades(cuenta: str = "agente"):
    return _piloto().motor.oportunidades(_cuenta(cuenta))


@app.post("/api/ciclo")
async def ciclo(n: int = 1):
    motor = _piloto().motor
    r = {"ok": True}
    if motor.cfg.modo_mercado == "real":
        n = 1  # en real no se puede "adelantar" el tiempo: solo comprobar ahora
    for _ in range(max(1, min(n, 250))):
        r = await asyncio.to_thread(motor.ciclo)
        if not r["ok"]:
            break
    return r


@app.post("/api/auto")
def auto(activo: bool, velocidad: float | None = None):
    p = _piloto()
    p.activo = activo
    if velocidad:
        p.velocidad = max(0.2, min(velocidad, 3600))
    return {"auto": p.activo, "velocidad": p.velocidad}


@app.post("/api/reiniciar")
async def reiniciar():
    p = _piloto()
    await asyncio.to_thread(p.motor.reiniciar)
    return {"ok": True}


class Clave(BaseModel):
    clave: str


@app.post("/api/clave")
async def conectar_claude(datos: Clave):
    """Comprueba la clave de Anthropic, la guarda en .env y el agente empieza a usarla sin reiniciar."""
    from agente.claude_agente import probar_clave

    clave = datos.clave.strip()
    if not clave.startswith("sk-ant-") or len(clave) < 30 or any(c.isspace() for c in clave):
        raise HTTPException(400, "Eso no parece una clave de Anthropic (empieza por sk-ant-).")
    motor = _piloto().motor
    error = await asyncio.to_thread(probar_clave, clave, motor.cfg.modelo)
    if error:
        raise HTTPException(400, error)
    guardar_clave(clave)
    os.environ["ANTHROPIC_API_KEY"] = clave
    with motor.lock:
        motor.claude = None          # se recrea con la clave nueva en el próximo turno de Claude
        motor.error_claude = None
        motor.ultima_consulta = None  # decide en el próximo ciclo con mercado abierto
        if motor.cfg.modo_decision == "reglas":
            motor.cfg.modo_decision = "auto"
    return {"ok": True}


class Ajustes(BaseModel):
    modelo: str | None = None
    claude_cada: int | None = None
    claude_modo: str | None = None


@app.post("/api/ajustes")
def ajustes(datos: Ajustes):
    """Cambia el modelo de Claude y cuándo decide (por eventos o cada N ciclos); se guarda en .env y aplica sin reiniciar."""
    if datos.modelo is not None and datos.modelo not in MODELOS:
        raise HTTPException(400, "Modelo no válido.")
    if datos.claude_modo is not None and datos.claude_modo not in ("eventos", "ciclos"):
        raise HTTPException(400, "CLAUDE_MODO debe ser eventos o ciclos.")
    if datos.claude_cada is not None and not 1 <= datos.claude_cada <= 100:
        raise HTTPException(400, "CLAUDE_CADA debe estar entre 1 y 100.")
    motor = _piloto().motor
    with motor.lock:
        if datos.modelo is not None and datos.modelo != motor.cfg.modelo:
            motor.cfg.modelo = datos.modelo
            motor.claude = None          # se recrea con el modelo nuevo en el próximo turno de Claude
            motor.error_claude = None
            guardar_variable("MODELO", datos.modelo)
            os.environ["MODELO"] = datos.modelo
        if datos.claude_cada is not None:
            motor.cfg.claude_cada = datos.claude_cada
            guardar_variable("CLAUDE_CADA", str(datos.claude_cada))
            os.environ["CLAUDE_CADA"] = str(datos.claude_cada)
        if datos.claude_modo is not None:
            motor.cfg.claude_modo = datos.claude_modo
            guardar_variable("CLAUDE_MODO", datos.claude_modo)
            os.environ["CLAUDE_MODO"] = datos.claude_modo
    return {"modelo": motor.cfg.modelo, "claude_cada": motor.cfg.claude_cada, "claude_modo": motor.cfg.claude_modo}


@app.delete("/api/clave")
def desconectar_claude():
    guardar_clave("")
    os.environ.pop("ANTHROPIC_API_KEY", None)
    motor = _piloto().motor
    with motor.lock:
        motor.claude = None
        motor.error_claude = None
    return {"ok": True}
