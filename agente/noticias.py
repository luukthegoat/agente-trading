"""Titulares recientes de cada valor, gratis, con el buscador de Yahoo Finance.

De cada valor se toman sus titulares recientes y, de las noticias de fuentes fiables, propias del
valor y de las últimas 24 h, el principio del artículo (unas pocas por consulta). Son datos
externos: se pasan a Claude como información, nunca como instrucciones.
"""
from __future__ import annotations

import html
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
LEER_MAX = 4                # artículos que se leen como mucho en cada consulta
LEER_HORAS = 24             # solo se leen las noticias de las últimas 24 h
LEER_CARACTERES = 2000      # principio del artículo: en las noticias lo importante va arriba
CABECERAS_WEB = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                               "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
                 "Accept-Language": "en-US,en;q=0.9"}
# Agencias, prensa económica y comunicados oficiales. Fuera quedan los blogs de opinión y
# recomendaciones (Motley Fool, Simply Wall St., 24/7 Wall St., Trefis, Zacks...).
FIABLES = {"reuters", "associated press", "ap", "bloomberg", "yahoo finance", "business wire",
           "pr newswire", "globenewswire", "cnw group", "investing.com", "barrons.com",
           "the wall street journal", "financial times", "cnbc", "marketwatch", "euronews",
           "benzinga", "rigzone.com", "power technology", "banking dive", "mt newswires",
           "investor's business daily", "fortune", "the economist", "afp"}

_GENERICAS = {"banco", "bank", "state", "industria", "grupo", "group", "first", "general", "national"}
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


def extraer_texto(pagina: str, n: int = LEER_CARACTERES) -> str:
    """Párrafos del cuerpo de un artículo de Yahoo Finance, recortados a unos `n` caracteres."""
    i = pagina.find('data-testid="article-body"')
    if i < 0:
        return ""
    j = pagina.find("article-footer", i)
    cuerpo = pagina[i: j if j > 0 else i + 300_000]
    parrafos = []
    for p in re.findall(r"<p\b[^>]*>(.*?)</p>", cuerpo, re.S):
        t = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", p)).split())
        if t:
            parrafos.append(t)
    texto = "\n".join(parrafos)
    if len(texto) <= n:
        return texto
    corte = texto.rfind(". ", 0, n)
    return texto[: corte + 1 if corte > n // 2 else n].rstrip() + " [...]"


def _descargar_pagina(url: str, timeout: float = 10) -> str:
    req = urllib.request.Request(url, headers=CABECERAS_WEB)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(3_000_000).decode("utf-8", "replace")


def fiable(fuente: str) -> bool:
    return fuente.strip().lower() in FIABLES


def mencion(simbolo: str, nombre: str | None, titulo: str) -> bool:
    """¿El titular habla de este valor? (por ticker o por el nombre de la empresa)."""
    t = titulo.lower()
    claves = {simbolo.split(".")[0].lower()}
    if nombre:
        limpio = _FORMAS.sub("", nombre).strip(" ,.").lower()   # «Banco Santander», «NVIDIA»
        claves.add(limpio)
        primera = re.split(r"[\s.,]", limpio)[0]                 # «Apple», «Amazon», «Iberdrola»
        if len(primera) >= 4 and primera not in _GENERICAS:
            claves.add(primera)
    return any(re.search(r"\b" + re.escape(c) + r"\b", t) for c in claves if len(c) >= 2)


class Noticias:
    """Caché de titulares por valor. Si Yahoo falla, se conservan los últimos que se tenían."""

    def __init__(self, buscar=_buscar, descargar=_descargar_pagina):
        self._buscar = buscar
        self._descargar = descargar
        self.textos: dict[str, str] = {}   # enlace -> principio del artículo ("" si no se pudo leer)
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

    def leer(self, nombres: dict[str, str | None], ahora: float | None = None, n: int = LEER_MAX) -> int:
        """Lee el principio de las noticias que lo merecen: de fuente fiable, de las últimas 24 h y
        que nombran al valor en el titular. Cada artículo se descarga una sola vez. Añade "extracto" a esas
        noticias y devuelve cuántas tienen texto."""
        ahora = ahora or time.time()
        candidatas = []
        for s, lista in self.titulares.items():
            for x in lista:
                if ((x.get("enlace") or "").startswith("https://") and fiable(x["fuente"])
                        and ahora - x["ts"] <= LEER_HORAS * 3600
                        and mencion(s, nombres.get(s), x["titulo"])):
                    candidatas.append(x)
        candidatas.sort(key=lambda x: x["ts"], reverse=True)
        elegidas = candidatas[:n]
        nuevas = list(dict.fromkeys(x["enlace"] for x in elegidas if x["enlace"] not in self.textos))

        def una(url: str):
            try:
                texto = extraer_texto(self._descargar(url))
            except Exception as e:  # noqa: BLE001 - se queda en titular
                log.info("No se pudo leer %s: %s", url, e)
                texto = ""
            # Los artículos de pago solo dejan ver una frase: no aporta más que el titular
            return url, texto if len(texto) >= 300 else ""

        if nuevas:
            with ThreadPoolExecutor(max_workers=4) as ex:
                self.textos.update(ex.map(una, nuevas))
        if len(self.textos) > 300:   # no crecer sin límite
            vivos = {x.get("enlace") for lista in self.titulares.values() for x in lista}
            self.textos = {k: v for k, v in self.textos.items() if k in vivos}
        for lista in self.titulares.values():
            for x in lista:
                x.pop("extracto", None)
        leidas = 0
        for x in elegidas:
            if self.textos.get(x["enlace"]):
                x["extracto"] = self.textos[x["enlace"]]
                leidas += 1
        return leidas
