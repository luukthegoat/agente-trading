"""Ejecución sin interfaz: python -m agente.main --ciclos 100 [--reiniciar]"""
from __future__ import annotations

import argparse
import logging

from .config import Config
from .motor import Motor


def main() -> None:
    ap = argparse.ArgumentParser(description="Agente de trading simulado (sin dinero real)")
    ap.add_argument("--ciclos", type=int, default=50, help="sesiones a simular")
    ap.add_argument("--reiniciar", action="store_true", help="empezar de cero con el capital inicial")
    ap.add_argument("--reglas", action="store_true", help="no usar Claude aunque haya clave")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)

    cfg = Config.desde_entorno()
    if args.reglas:
        cfg.modo_decision = "reglas"
    motor = Motor(cfg)
    if args.reiniciar:
        motor.reiniciar()
    for aviso in motor.mercado.avisos:
        print("aviso:", aviso)
    if cfg.modo_mercado == "real" and args.ciclos > 1:
        print("Modo real: se hace una sola comprobación (para operar de forma continua usa el servidor web).")
        args.ciclos = 1
    for _ in range(args.ciclos):
        if not motor.ciclo()["ok"]:
            print("Fin del histórico.")
            break
    r = motor.resumen()
    m = cfg.simbolo_moneda
    print(f"\nFecha simulada: {r['fecha']}  ·  ciclos: {r['ciclos']}  ·  decisor: {r['config']['decisor']}")
    print(f"Valor: {r['valor_total']:.2f} {m}  ({r['rentabilidad']:+.2%})  ·  efectivo: {r['efectivo']:.2f} {m}"
          f"  ·  referencia SPY: {r['referencia']} {m}  ·  máx. caída: {r['max_drawdown']:.2%}")
    for p in r["posiciones"]:
        print(f"  {p['simbolo']:8} {p['cantidad']:>10.4f}  valor {p['valor']:>8.2f} {m}  {p['rentabilidad']:+.2%}")
    o = r["operaciones"]
    print(f"Operaciones: {o['n']}  ·  comisiones: {o['comisiones']:.2f} {m}  ·  P&L realizado: {o['pnl_realizado']:.2f} {m}")


if __name__ == "__main__":
    main()
