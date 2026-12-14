import asyncio
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, BotCommandScopeDefault, BotCommandScopeChat
from app.config import get_settings
from app.db import Database
from app.services.google_play import GooglePlayClient
from app.services.fx import FXService
from app.handlers import setup


def configure_logging():
    os.umask(0o077)
    log_dir = Path("logs")
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(log_dir, 0o700)
    log_path = log_dir / "bot.log"
    file_handler = RotatingFileHandler(log_path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    os.chmod(log_path, 0o600)
    stream_handler = logging.StreamHandler()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler.setFormatter(formatter)
    stream_handler.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(stream_handler)


async def main():
    configure_logging()
    logger = logging.getLogger(__name__)
    settings = get_settings()
    db = Database(settings.database_path)
    google = GooglePlayClient(settings.package_name, settings.service_account_file, settings.product_value_map)
    fx = FXService(settings.fx_api_url, settings.fx_cache_minutes)
    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dispatcher = Dispatcher()
    dispatcher.include_router(setup(db, settings, google, fx))
    await bot.set_my_commands([
        BotCommand(command="start", description="Start or register"),
        BotCommand(command="home", description="Return to the home screen"),
        BotCommand(command="referrals", description="Referral link and rewards"),
        BotCommand(command="help", description="How the service works"),
        BotCommand(command="rules", description="Reward and withdrawal rules"),
        BotCommand(command="privacy", description="Data and privacy information"),
        BotCommand(command="cancel", description="Cancel current action"),
    ], scope=BotCommandScopeDefault())
    await bot.set_my_commands([
        BotCommand(command="start", description="Start or register"),
        BotCommand(command="home", description="Return to the home screen"),
        BotCommand(command="referrals", description="Referral link and rewards"),
        BotCommand(command="admin", description="Admin panel"),
        BotCommand(command="live", description="Live purchase counts"),
        BotCommand(command="pending", description="Pending withdrawals"),
        BotCommand(command="resend_withdrawal", description="Resend a decision notice"),
        BotCommand(command="report", description="Reports"),
        BotCommand(command="setrate", description="Set global reward rate"),
        BotCommand(command="reseller_add", description="Add reseller"),
        BotCommand(command="reseller_delete", description="Deactivate reseller"),
        BotCommand(command="reseller_rate", description="Set reseller rate"),
        BotCommand(command="resellers", description="List resellers"),
        BotCommand(command="users", description="Registered members"),
        BotCommand(command="history", description="User transaction history"),
        BotCommand(command="settings", description="Bot settings"),
        BotCommand(command="broadcast", description="Broadcast message"),
        BotCommand(command="reconcile", description="Reconcile a Google order"),
        BotCommand(command="cancel", description="Cancel current action"),
    ], scope=BotCommandScopeChat(chat_id=settings.admin_id))
    try:
        await bot.send_message(settings.admin_id, "Galaxy War Payment Bot started.")
    except Exception as exc:
        logger.warning("Unable to send startup notice to admin (%s); polling will continue.", type(exc).__name__)
    try:
        logger.info("Bot initialized; starting a single polling instance.")
        await dispatcher.start_polling(bot)
    finally:
        logger.info("Closing Telegram client session.")
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
