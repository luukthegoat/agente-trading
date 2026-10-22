"""Configuración leída de variables de entorno (.env opcional)."""
import os
from dataclasses import dataclass

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # python-dotenv es opcional
    pass


@dataclass(frozen=True)
class Config:
    proveedor: str = "anthropic"
    api_key: str = ""
    base_url: str = ""
    modelo: str = ""
    anthropic_api_key: str = ""
    telegram_token: str = ""
    telegram_chat_id: str = ""
    imap_host: str = ""
    imap_user: str = ""
    imap_password: str = ""
    db_path: str = "data/triaje.db"

    @classmethod
    def desde_entorno(cls) -> "Config":
        return cls(
            proveedor=os.getenv("PROVEEDOR") or cls.proveedor,
            api_key=os.getenv("API_KEY", ""),
            base_url=os.getenv("BASE_URL", ""),
            modelo=os.getenv("MODELO", ""),
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", ""),
            telegram_token=os.getenv("TELEGRAM_TOKEN", ""),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
            imap_host=os.getenv("IMAP_HOST", ""),
            imap_user=os.getenv("IMAP_USER", ""),
            imap_password=os.getenv("IMAP_PASSWORD", ""),
            db_path=os.getenv("DB_PATH") or cls.db_path,
        )
