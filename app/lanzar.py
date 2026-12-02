"""Arranca el servidor en el primer puerto libre (8000-8020) y abre el navegador cuando está listo."""
from __future__ import annotations

import socket
import threading
import time
import urllib.request
import webbrowser

import uvicorn


def puerto_libre(desde: int = 8000, hasta: int = 8020) -> int:
    for p in range(desde, hasta + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise SystemExit(f"No hay ningún puerto libre entre {desde} y {hasta}. Cierra otras ventanas del agente.")


def agente_abierto(desde: int = 8000, hasta: int = 8020, timeout: float = 1.5) -> str | None:
    """URL de un agente que ya esté funcionando en este PC, o None.

    Dos copias a la vez comparten trading.db: comprobarían el mercado y podrían operar dos veces.
    Se reconoce por la página del panel (no espera al ciclo en curso, como haría /api/estado)."""
    for p in range(desde, hasta + 1):
        url = f"http://localhost:{p}/"
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{p}/", timeout=timeout) as r:
                if b"Agente de Trading" in r.read(8192):
                    return url
        except Exception:  # noqa: BLE001 - puerto libre u ocupado por otro programa
            continue
    return None


def abrir_cuando_listo(url: str, espera_max: float = 120) -> None:
    fin = time.time() + espera_max
    while time.time() < fin:
        try:
            urllib.request.urlopen(url + "api/estado", timeout=2)
            webbrowser.open(url)
            return
        except Exception:  # noqa: BLE001
            time.sleep(1)


def main() -> None:
    abierto = agente_abierto()
    if abierto:
        print(f"Ya hay un agente funcionando en {abierto}: se abre ese panel y no se arranca otro.")
        print("Si acabas de actualizar y quieres la version nueva, cierra la ventana del agente")
        print("que esta abierto y vuelve a ejecutar iniciar.bat.")
        webbrowser.open(abierto)
        return
    puerto = puerto_libre()
    url = f"http://localhost:{puerto}/"
    if puerto != 8000:
        print(f"El puerto 8000 está ocupado (¿otra ventana del agente abierta?). Se usa el {puerto}.")
    print(f"Panel: {url}  (se abrirá solo cuando esté listo; no cierres esta ventana)")
    threading.Thread(target=abrir_cuando_listo, args=(url,), daemon=True).start()
    uvicorn.run("app.server:app", host="127.0.0.1", port=puerto)


if __name__ == "__main__":
    main()
