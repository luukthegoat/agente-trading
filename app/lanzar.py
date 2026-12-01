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
    puerto = puerto_libre()
    url = f"http://localhost:{puerto}/"
    if puerto != 8000:
        print(f"El puerto 8000 está ocupado (¿otra ventana del agente abierta?). Se usa el {puerto}.")
    print(f"Panel: {url}  (se abrirá solo cuando esté listo; no cierres esta ventana)")
    threading.Thread(target=abrir_cuando_listo, args=(url,), daemon=True).start()
    uvicorn.run("app.server:app", host="127.0.0.1", port=puerto)


if __name__ == "__main__":
    main()
