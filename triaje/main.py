"""Punto de entrada: lee solicitudes, las clasifica, las guarda y avisa.

Uso:
    python -m triaje.main --dry-run                 # sin API ni Telegram
    python -m triaje.main                           # con LLM sobre los ejemplos
    python -m triaje.main --fuente imap --limite 10 # con tu buzón
"""
import argparse
import itertools
import sys

from .classify import crear_clasificador
from .config import Config
from .ingest import desde_imap, desde_json
from .notify import formatear, notificar
from .storage import abrir, guardar


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Agente de triaje de solicitudes")
    parser.add_argument("--fuente", choices=("ejemplos", "imap"), default="ejemplos")
    parser.add_argument("--ruta-ejemplos", default="data/ejemplos.json")
    parser.add_argument("--dry-run", action="store_true", help="usa el clasificador heurístico (sin API)")
    parser.add_argument("--limite", type=int, default=None, help="máximo de solicitudes a procesar")
    args = parser.parse_args(argv)

    config = Config.desde_entorno()
    try:
        clasificador = crear_clasificador(config, args.dry_run)
    except ValueError as error:
        print(f"[error] {error}", file=sys.stderr)
        return 1

    if args.fuente == "imap":
        if not (config.imap_host and config.imap_user and config.imap_password):
            print("[error] Faltan IMAP_HOST, IMAP_USER o IMAP_PASSWORD en el entorno", file=sys.stderr)
            return 1
        origen = desde_imap(config.imap_host, config.imap_user, config.imap_password)
    else:
        origen = desde_json(args.ruta_ejemplos)

    conexion = abrir(config.db_path)
    procesadas = fallidas = 0
    for solicitud in itertools.islice(origen, args.limite):
        try:
            remitente, asunto, texto = solicitud["remitente"], solicitud["asunto"], solicitud["texto"]
            triaje = clasificador.clasificar(remitente, asunto, texto)
            id_solicitud = guardar(conexion, remitente, asunto, texto, triaje)
            notificar(config, formatear(id_solicitud, remitente, asunto, triaje))
            procesadas += 1
        except Exception as error:  # una solicitud mala no debe parar el resto
            fallidas += 1
            # Solo el tipo de error: el texto de excepciones de red puede incluir el token en la URL.
            detalle = f": {error}" if isinstance(error, (ValueError, KeyError)) else ""
            print(f"[error] solicitud omitida ({type(error).__name__}{detalle})", file=sys.stderr)

    print(f"Procesadas: {procesadas} · Con error: {fallidas}")
    return 0 if fallidas == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
