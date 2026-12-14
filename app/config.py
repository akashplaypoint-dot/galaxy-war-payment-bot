import os
from dataclasses import dataclass
from decimal import Decimal
from dotenv import load_dotenv

load_dotenv()


def _decimal_env(name: str, default: str) -> Decimal:
    raw = os.getenv(name, default).strip()
    try:
        value = Decimal(raw)
    except Exception as exc:
        raise RuntimeError(f"{name} must be a decimal number") from exc
    if not value.is_finite() or value <= 0:
        raise RuntimeError(f"{name} must be greater than zero")
    return value


def _product_map_env() -> dict[str, Decimal]:
    raw = os.getenv("PRODUCT_VALUE_MAP", "coins_10000:10,coins_5000:5,coins_4000:4,coins_3000:3,coins_2000:2,coins_1000:1,coins_500:0.50")
    result = {}
    for entry in raw.split(","):
        if not entry.strip() or ":" not in entry:
            raise RuntimeError("PRODUCT_VALUE_MAP must use product_id:usd_value pairs")
        product_id, value = entry.split(":", 1)
        product_id = product_id.strip()
        result[product_id] = _decimal_env(f"PRODUCT_VALUE_MAP[{product_id}]", value.strip())
    return result


@dataclass(frozen=True)
class Settings:
    bot_token: str
    admin_id: int
    package_name: str
    service_account_file: str
    database_path: str
    reward_bdt_per_usd: Decimal
    min_withdraw_bdt: Decimal
    support_url: str
    required_chat: str
    required_chat_url: str
    fx_api_url: str
    fx_cache_minutes: int
    reconcile_limit: int
    product_value_map: dict[str, Decimal]


def get_settings() -> Settings:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token or token == "PASTE_TELEGRAM_BOT_TOKEN":
        raise RuntimeError("BOT_TOKEN missing. Copy .env.example to .env and add your BotFather token.")
    raw_admin_id = os.getenv("ADMIN_ID", "").strip()
    if not raw_admin_id:
        raise RuntimeError("ADMIN_ID must be explicitly configured for production.")
    try:
        admin_id = int(raw_admin_id)
    except ValueError as exc:
        raise RuntimeError("ADMIN_ID must be a Telegram numeric ID") from exc
    if admin_id <= 0:
        raise RuntimeError("ADMIN_ID must be a positive Telegram numeric ID")
    try:
        cache_minutes = int(os.getenv("FX_CACHE_MINUTES", "60"))
        reconcile_limit = int(os.getenv("RECONCILE_LIMIT", "100"))
    except ValueError as exc:
        raise RuntimeError("FX_CACHE_MINUTES and RECONCILE_LIMIT must be integers") from exc
    if cache_minutes < 1 or reconcile_limit < 1:
        raise RuntimeError("FX_CACHE_MINUTES and RECONCILE_LIMIT must be positive")
    package_name = os.getenv("PACKAGE_NAME", "").strip()
    if not package_name or "." not in package_name:
        raise RuntimeError("PACKAGE_NAME must be explicitly configured as a valid Android package name.")
    return Settings(
        bot_token=token,
        admin_id=admin_id,
        package_name=package_name,
        service_account_file=os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "secrets/service-account.json").strip(),
        database_path=os.getenv("DATABASE_PATH", "data/galaxy_war.sqlite3").strip(),
        reward_bdt_per_usd=_decimal_env("REWARD_BDT_PER_USD", "70"),
        min_withdraw_bdt=_decimal_env("MIN_WITHDRAW_BDT", "500"),
        support_url=os.getenv("SUPPORT_URL", "https://t.me/qliker1").strip(),
        required_chat=os.getenv("REQUIRED_CHAT", "@akashexpress").strip(),
        required_chat_url=os.getenv("REQUIRED_CHAT_URL", "https://t.me/akashexpress").strip(),
        fx_api_url=os.getenv("FX_API_URL", "https://open.er-api.com/v6/latest/USD").strip(),
        fx_cache_minutes=cache_minutes,
        reconcile_limit=reconcile_limit,
        product_value_map=_product_map_env(),
    )
