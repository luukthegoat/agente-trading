"""Avisos por Telegram (o por consola si no hay credenciales)."""
from .models import Triaje

LIMITE_TELEGRAM = 4000  # el máximo real de Telegram es 4096


def formatear(id_solicitud: int, remitente: str, asunto: str, triaje: Triaje) -> str:
    lineas = [
        f"Solicitud #{id_solicitud} · {triaje.categoria.upper()} · urgencia {triaje.urgencia}",
        f"De: {remitente}",
        f"Asunto: {asunto}",
        f"Resumen: {triaje.resumen}",
    ]
    if triaje.borrador_respuesta:
        lineas += ["", "Borrador de respuesta (pendiente de aprobación):", triaje.borrador_respuesta]
    return "\n".join(lineas)


def enviar_telegram(token: str, chat_id: str, texto: str) -> None:
    import requests

    respuesta = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": texto[:LIMITE_TELEGRAM]},
        timeout=10,
    )
    respuesta.raise_for_status()


def notificar(config, texto: str) -> None:
    if config.telegram_token and config.telegram_chat_id:
        enviar_telegram(config.telegram_token, config.telegram_chat_id, texto)
    else:
        print(texto)
        print("-" * 60)
