"""Titulares recientes de cada valor, gratis, con el buscador de Yahoo Finance.

Solo se leen titulares (no el artículo completo). Son datos externos: se pasan a Claude
como información, nunca como instrucciones.
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger(__name__)
URL = "https://query1.finance.yahoo.com/v1/finance/search?"
CABECERAS = {"User-Agent": "Mozilla/5.0"}
REFRESCO_SEG = 30 * 60      # como mucho, nuevos titulares cada 30 min
MAX_HORAS = 72              # titulares de los últimos 3 días
POR_VALOR = 3

_FORMAS = re.compile(r",?\s*\b(S\.?A\.?U?|Inc|Corp(oration)?|Ltd|PLC|N\.?V|AG|SE|Co)\b\.?", re.I)


def termino_busqueda(simbolo: str, nombre: str | None) -> str:
    """Los valores de EE. UU. se buscan por ticker; los demás (p. ej. .MC) por nombre de empresa,
    porque Yahoo apenas devuelve noticias para «SAN.MC» y sí para «Banco Santander»."""
    if "." not in simbolo or not nombre:
        return simbolo
    limpio = _FORMAS.sub("", nombre).strip(" ,.")
    return limpio or simbolo


def _buscar(termino: str, timeout: float = 8) -> list[dict]:
    q = urllib.parse.urlencode({"q": termino, "quotesCount": 0, "newsCount": 10})
    req = urllib.request.Request(URL + q, headers=CABECERAS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r).get("news") or []


def seleccionar(simbolo: str, noticias: list[dict], ahora: float, n: int = POR_VALOR) -> list[dict]:
    """Las más relacionadas y recientes primero: las que hablan solo de este valor, antes que
    las que lo mencionan entre muchos otros."""
    def nota(x: dict) -> tuple:
        rel = x.get("relatedTickers") or []
        propio = simbolo in rel or simbolo.split(".")[0] in rel
        return (propio and len(rel) <= 2, propio, x.get("providerPublishTime") or 0)

    recientes = [x for x in noticias if x.get("title")
                 and ahora - (x.get("providerPublishTime") or 0) <= MAX_HORAS * 3600]
    vistos, res = set(), []
    for x in sorted(recientes, key=nota, reverse=True):
        titulo = " ".join(str(x["title"]).split())[:200]
        if titulo in vistos:
            continue
        vistos.add(titulo)
        horas = max(0, (ahora - x["providerPublishTime"]) / 3600)
        res.append({"titulo": titulo, "fuente": str(x.get("publisher") or "")[:60],
                    "hace": f"{horas:.0f} h" if horas >= 1 else f"{horas * 60:.0f} min",
                    "ts": x["providerPublishTime"], "enlace": x.get("link")})
        if len(res) >= n:
            break
    return res


class Noticias:
    """Caché de titulares por valor. Si Yahoo falla, se conservan los últimos que se tenían."""

    def __init__(self, buscar=_buscar):
        self._buscar = buscar
        self.titulares: dict[str, list[dict]] = {}
        self.actualizado: float = 0.0
        self.error: str | None = None

    def obtener(self, simbolos: list[str], nombres: dict[str, str | None], forzar: bool = False) -> dict[str, list[dict]]:
        if not forzar and time.time() - self.actualizado < REFRESCO_SEG and self.titulares:
            return self.titulares
        ahora = time.time()

        def uno(s: str):
            termino = termino_busqueda(s, nombres.get(s))
            try:
                return s, seleccionar(s, self._buscar(termino), ahora)
            except Exception as e:  # noqa: BLE001 - sin noticias no se para el agente
                return s, e

        with ThreadPoolExecutor(max_workers=8) as ex:
            resultados = list(ex.map(uno, simbolos))
        fallos = [s for s, r in resultados if isinstance(r, Exception)]
        for s, r in resultados:
            if not isinstance(r, Exception):
                self.titulares[s] = r
        self.error = (f"No se pudieron leer noticias de {', '.join(fallos)}" if fallos else None)
        if fallos:
            log.info(self.error)
        self.actualizado = ahora
        return self.titulares
