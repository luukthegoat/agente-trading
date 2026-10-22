"""Mide la precisión del clasificador contra los ejemplos etiquetados.

Uso:
    python -m triaje.evaluar --dry-run   # baseline heurístico
    python -m triaje.evaluar             # con el LLM (consume API)
    python -m triaje.evaluar --precio-entrada 0.15 --precio-salida 0.60   # US$ por millón de tokens
"""
import argparse
import json
import sys
import time
from collections import defaultdict

from .classify import crear_clasificador
from .config import Config


def evaluar(clasificador, ejemplos: list) -> dict:
    por_categoria = defaultdict(lambda: [0, 0])  # esperado -> [aciertos, total]
    errores = []
    aciertos = 0
    inicio = time.perf_counter()
    for ejemplo in ejemplos:
        esperado = ejemplo["esperado"]
        obtenido = clasificador.clasificar(ejemplo["remitente"], ejemplo["asunto"], ejemplo["texto"]).categoria
        por_categoria[esperado][1] += 1
        if obtenido == esperado:
            aciertos += 1
            por_categoria[esperado][0] += 1
        else:
            errores.append({"asunto": ejemplo["asunto"], "esperado": esperado, "obtenido": obtenido})
    total = len(ejemplos)
    return {
        "total": total,
        "aciertos": aciertos,
        "precision": aciertos / total if total else 0.0,
        "por_categoria": {c: tuple(v) for c, v in por_categoria.items()},
        "errores": errores,
        "segundos": time.perf_counter() - inicio,
        "uso": dict(getattr(clasificador, "uso", {})),  # vacío en el heurístico
    }


def coste_por_mil(uso: dict, total: int, precio_entrada: float, precio_salida: float) -> float:
    """Coste estimado (US$) de 1.000 solicitudes, con precios en US$ por millón de tokens."""
    if not total:
        return 0.0
    por_solicitud = (uso.get("entrada", 0) * precio_entrada + uso.get("salida", 0) * precio_salida) / 1_000_000 / total
    return por_solicitud * 1000


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Evalúa el clasificador")
    parser.add_argument("--ruta-ejemplos", default="data/ejemplos.json")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--precio-entrada", type=float, default=None, help="US$ por millón de tokens de entrada")
    parser.add_argument("--precio-salida", type=float, default=None, help="US$ por millón de tokens de salida")
    args = parser.parse_args(argv)

    config = Config.desde_entorno()
    try:
        clasificador = crear_clasificador(config, args.dry_run)
    except ValueError as error:
        print(f"[error] {error}", file=sys.stderr)
        return 1
    with open(args.ruta_ejemplos, encoding="utf-8") as archivo:
        resultado = evaluar(clasificador, json.load(archivo))

    print(f"Precisión global: {resultado['aciertos']}/{resultado['total']} = {resultado['precision']:.0%}")
    for categoria, (ok, total) in sorted(resultado["por_categoria"].items()):
        print(f"  {categoria:<12} {ok}/{total}")
    for error in resultado["errores"]:
        print(f"  ✗ {error['asunto']!r}: esperado {error['esperado']}, obtenido {error['obtenido']}")

    total, uso = resultado["total"], resultado["uso"]
    print(f"Tiempo: {resultado['segundos']:.1f} s ({resultado['segundos'] / max(total, 1):.2f} s por mensaje)")
    if uso.get("llamadas"):
        print(
            f"Tokens: {uso['entrada']} entrada + {uso['salida']} salida en {uso['llamadas']} llamadas "
            f"(media por mensaje: {uso['entrada'] / total:.0f} entrada, {uso['salida'] / total:.0f} salida)"
        )
        if args.precio_entrada is not None and args.precio_salida is not None:
            coste = coste_por_mil(uso, total, args.precio_entrada, args.precio_salida)
            print(f"Coste estimado: {coste:.4f} US$ por cada 1.000 solicitudes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
