"""Fuentes de solicitudes: archivo JSON de ejemplos o buzón IMAP."""
import email
import imaplib
import json
from email import policy
from typing import Iterator


def desde_json(ruta: str) -> Iterator[dict]:
    with open(ruta, encoding="utf-8") as archivo:
        yield from json.load(archivo)


def desde_imap(host: str, usuario: str, password: str, carpeta: str = "INBOX", limite: int = 20) -> Iterator[dict]:
    """Lee correos no leídos. Se marcan como leídos solo tras procesarlos."""
    with imaplib.IMAP4_SSL(host) as imap:
        imap.login(usuario, password)
        imap.select(carpeta)
        _, datos = imap.search(None, "UNSEEN")
        for numero in datos[0].split()[:limite]:
            _, partes = imap.fetch(numero, "(BODY.PEEK[])")
            mensaje = email.message_from_bytes(partes[0][1], policy=policy.default)
            cuerpo = mensaje.get_body(preferencelist=("plain",))
            yield {
                "remitente": str(mensaje["From"] or ""),
                "asunto": str(mensaje["Subject"] or ""),
                "texto": cuerpo.get_content() if cuerpo else "",
            }
            imap.store(numero, "+FLAGS", "\\Seen")
