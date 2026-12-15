import asyncio
import html
import json
import logging
import re
import time
import unicodedata
from collections import OrderedDict, deque
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from pathlib import PurePosixPath
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware, Router, F
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, ReplyKeyboardRemove

from app.keyboards import main_menu, wallet_menu, order_menu, home_only, admin_menu, methods, saved_choice, withdrawal_actions, member_pagination, back_to_withdrawal, admin_panel_keyboard, app_link_keyboard, join_required_chat_keyboard, usdt_networks_keyboard
from app.states import OrderFlow, WithdrawFlow, ResellerFlow, PaymentProfileFlow, AdminFlow, BroadcastFlow

router = Router()
logger = logging.getLogger(__name__)
_ORDER_ATTEMPTS = OrderedDict()
_ORDER_WINDOW_SECONDS = 600
_ORDER_MAX_ATTEMPTS = 5
_ORDER_MAX_USERS = 10000
USDT_NETWORKS = {
    "Tron (TRC20)", "Ethereum (ERC20)", "BNB Smart Chain (BEP20)",
    "Avalanche C-Chain", "Solana", "Polygon", "Arbitrum One",
    "Optimism", "TON", "Celo", "Kava",
}
_MEDIA_URL_RE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
_VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".avi"}


def esc(value):
    return html.escape("-" if value is None or value == "" else str(value))


def taka(value):
    return f"৳{Decimal(str(value)):,.2f}"


def broadcast_url_kind(url):
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    suffix = PurePosixPath(parsed.path.lower()).suffix
    if suffix in _IMAGE_EXTENSIONS:
        return "photo"
    if suffix in _VIDEO_EXTENSIONS:
        return "video"
    return None


def broadcast_audit_text(kind, media, body):
    if kind == "text":
        return body
    if isinstance(media, str) and media.startswith(("http://", "https://")):
        media = urlparse(media)._replace(query="", fragment="").geturl()
    return f"[{kind}] {media}\n{body}".strip()


def dhaka_time(value=None):
    if value is None:
        value = datetime.now(timezone.utc)
    elif isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(ZoneInfo("Asia/Dhaka")).strftime("%d %b %Y, %I:%M:%S %p %Z")


def admin_panel_text(db):
    counts = db.counts()
    windows = db.purchase_window_counts()
    return (f"🛡️ <b>ADMIN PANEL</b>\n\n"
            f"Users: {counts['users']}\n"
            f"Credited Orders: {counts['orders']}\n"
            f"Pending Withdrawals: {counts['pending']}\n"
            f"Credited Rewards: {taka(counts['credited_bdt'])}\n\n"
            f"📡 <b>LIVE PURCHASE COUNTS</b>\n"
            f"Last 1 hour: <b>{windows['last_hour']}</b>\n"
            f"Last 12 hours: <b>{windows['last_12_hours']}</b>\n"
            f"Last 24 hours: <b>{windows['last_24_hours']}</b>\n"
            f"Checked: {dhaka_time()}")


def calculate_reward_bdt(usd_amount, bdt_per_usd):
    """Apply the configured product denomination, including decimal denominations."""
    amount = Decimal(str(usd_amount))
    return (amount * Decimal(str(bdt_per_usd))).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def coupon_rate_for_user(db, settings, user_id):
    global_rate = Decimal(str(db.get_setting("reward_bdt_per_usd", settings.reward_bdt_per_usd)))
    return db.reward_rate_for_user(user_id, global_rate)


def is_admin(message, settings):
    return (message.chat.type == "private" and message.from_user
            and message.from_user.id == settings.admin_id)


def is_admin_callback(query, settings):
    return (query.message is not None and query.message.chat.type == "private"
            and query.from_user.id == settings.admin_id)


async def has_required_membership(bot, user_id, settings):
    try:
        member = await bot.get_chat_member(chat_id=settings.required_chat, user_id=user_id)
        status = str(member.status)
        return status in {"creator", "administrator", "member"} or (status == "restricted" and bool(getattr(member, "is_member", False)))
    except Exception as exc:
        log_error("required Telegram membership check", exc, user_id)
        return False


class RequiredMembershipMiddleware(BaseMiddleware):
    def __init__(self, settings):
        self.settings = settings

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if not user:
            return await handler(event, data)
        if user.id == self.settings.admin_id:
            return await handler(event, data)
        if getattr(event, "data", None) == "membership:check":
            return await handler(event, data)
        if await has_required_membership(event.bot, user.id, self.settings):
            return await handler(event, data)
        text = ("🔒 <b>JOIN REQUIRED</b>\n\n"
                "Please join our official Telegram group before using this bot.\n\n"
                "After joining, press <b>✅ I Joined — Check Again</b>.")
        target = event if isinstance(event, Message) else getattr(event, "message", None)
        if target:
            await target.answer(text, reply_markup=join_required_chat_keyboard(self.settings.required_chat_url))
        if isinstance(event, CallbackQuery):
            await event.answer("Please join the official group first.")
        return None


def log_error(operation, exc, user_id=None):
    # Do not log provider/database exception text, which may contain private data.
    logger.error("%s failed (error_type=%s, user_id=%s)", operation, type(exc).__name__, user_id)


def order_attempt_allowed(user_id):
    now = time.monotonic()
    attempts = _ORDER_ATTEMPTS.pop(user_id, deque())
    while attempts and now - attempts[0] >= _ORDER_WINDOW_SECONDS:
        attempts.popleft()
    if len(attempts) >= _ORDER_MAX_ATTEMPTS:
        _ORDER_ATTEMPTS[user_id] = attempts
        return False
    attempts.append(now)
    _ORDER_ATTEMPTS[user_id] = attempts
    while len(_ORDER_ATTEMPTS) > _ORDER_MAX_USERS:
        _ORDER_ATTEMPTS.popitem(last=False)
    return True


def valid_destination(method, value):
    value = (value or "").strip()
    if not value or len(value) > 120 or any(unicodedata.category(ch) in {"Cc", "Cf"} for ch in value):
        return False
    if method == "CellFin":
        if not re.fullmatch(r"[+0-9 ()-]+", value):
            return False
        return 8 <= len(re.sub(r"\D", "", value)) <= 16
    if method in {"bKash", "Nagad", "Rocket"}:
        if not re.fullmatch(r"[+0-9 ()-]+", value):
            return False
        digits = re.sub(r"\D", "", value)
        if digits.startswith("00880"):
            national = digits[5:]
        elif digits.startswith("880"):
            national = digits[3:]
        elif digits.startswith("0"):
            national = digits[1:]
        else:
            national = digits
        return len(digits) in {10, 11, 13, 14, 15} and bool(re.fullmatch(r"1[0-9]{9}", national))
    if method.startswith("USDT:"):
        network = method.split(":", 1)[1]
        if network in {"Ethereum (ERC20)", "BNB Smart Chain (BEP20)", "Avalanche C-Chain", "Polygon", "Arbitrum One", "Optimism", "Celo", "Kava"}:
            return bool(re.fullmatch(r"0x[0-9a-fA-F]{40}", value))
        if network == "Tron (TRC20)":
            return bool(re.fullmatch(r"T[1-9A-HJ-NP-Za-km-z]{33}", value))
        if network == "Solana":
            return bool(re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", value))
        if network == "TON":
            return bool(re.fullmatch(r"(?:EQ|UQ)[A-Za-z0-9_-]{46}", value))
        return False
    return False


def mask_details(value):
    value = str(value or "")
    if len(value) <= 2:
        return "*" * len(value)
    visible = 4 if len(value) >= 8 else 2
    return "*" * (len(value) - visible) + value[-visible:]


def split_long_html_line(line, limit):
    tokens = re.findall(r"<[^>]+>|&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);|.", line, re.DOTALL)
    chunks, current, stack = [], "", []
    for token in tokens:
        closing = "".join(f"</{tag}>" for tag, _ in reversed(stack))
        if current and len(current) + len(token) + len(closing) > limit:
            chunks.append(current + closing)
            current = "".join(opening for _, opening in stack)
        current += token
        match = re.fullmatch(r"<(\/?)([A-Za-z][A-Za-z0-9]*)(?:\s+[^>]*)?(/?)>", token)
        if match:
            slash, tag, self_closing = match.groups()
            tag = tag.lower()
            if slash:
                for index in range(len(stack) - 1, -1, -1):
                    if stack[index][0] == tag:
                        del stack[index:]
                        break
            elif not self_closing and tag not in {"br", "hr", "img"}:
                stack.append((tag, token))
    if current:
        chunks.append(current + "".join(f"</{tag}>" for tag, _ in reversed(stack)))
    return chunks


async def send_long(message, text, **kwargs):
    # Keep paragraph/line boundaries intact unless a single record is oversized.
    limit = 3800
    lines = text.splitlines(keepends=True) or [""]
    chunks, current = [], ""
    for line in lines:
        pieces = split_long_html_line(line, limit) if len(line) > limit else [line]
        if len(pieces) > 1 and current:
            chunks.append(current.rstrip("\n"))
            current = ""
        for piece in pieces:
            if current and len(current) + len(piece) > limit:
                chunks.append(current.rstrip("\n"))
                current = ""
            current += piece
    if current or not chunks:
        chunks.append(current.rstrip("\n"))
    for chunk in chunks:
        await message.answer(chunk, **kwargs)


def method_prompt(method):
    if method.startswith("USDT:"):
        network = method.split(":", 1)[1]
        return f"Please send your USDT wallet address on <b>{esc(network)}</b>. Double-check the network before submitting."
    return {
        "bKash": "Please send your bKash number.",
        "Nagad": "Please send your Nagad number.",
        "Rocket": "Please send your Rocket number.",
        "CellFin": "Please send your CellFin account number.",
    }[method]


def order_text(row):
    status = {"credited": "🟢 Verified", "refunded": "↩️ Reversed", "chargeback": "↩️ Reversed", "canceled": "🔴 Cancelled"}.get(row["status"], row["status"])
    return (f"🆔 Order ID: <code>{esc(row['gpa_order_id'])}</code>\n"
            f"💳 Purchase Amount: {esc(row['gross_amount'])} {esc(row['currency_code'])}\n"
            f"📦 Product: {esc(row['product_id'])}\n"
            f"📌 Status: {status}\n"
            f"💰 Reward: {taka(row['reward_bdt'])}")


def withdrawal_summary(row):
    return (f"💸 <b>NEW WITHDRAWAL REQUEST</b>\n\n"
            f"👤 Username: @{esc(row['username'] or '-') }\n"
            f"🆔 Telegram ID: <code>{row['user_id']}</code>\n"
            f"💰 Amount: <code>{taka(row['amount_bdt'])}</code>\n"
            f"💳 Method: {esc(row['method'])}\n"
            f"📱 Account / Address: <code>{esc(row['account_details'])}</code>\n"
            f"📌 Status: Pending Review\n"
            f"🕒 Submitted: {esc(row['created_at'])}\n\n"
            "Use the buttons below to view the user's live profile, activity, orders, and payment history.")


def profile_text(profile):
    return ("👤 <b>USER PROFILE</b>\n\n"
            f"Username: @{esc(profile['username'] or '-')}\n"
            f"Telegram ID: <code>{profile['telegram_id']}</code>\n"
            f"Name: {esc(profile['first_name'])}\n"
            f"Account Status: {esc(profile['status'])}\n"
            f"Registered: {esc(profile['joined_at'])}\n\n"
            "💰 <b>ACCOUNT BALANCE</b>\n"
            f"Available: {taka(profile['available_bdt'])}\n"
            f"Locked: {taka(profile['locked_bdt'])}\n"
            f"Refund/chargeback adjustment: {taka(profile['chargeback_debt_bdt'])}\n"
            f"Total Earned: {taka(profile['total_earned_bdt'])}\n"
            f"Total Withdrawn: {taka(profile['total_withdrawn_bdt'])}\n\n"
            f"Orders: {profile['order_count']}\nWithdrawals: {profile['withdrawal_count']}")


def setup(db, settings, google, fx):
    router.message.filter(F.chat.type == "private")
    router.callback_query.filter(F.message.chat.type == "private")
    router.message.outer_middleware(RequiredMembershipMiddleware(settings))
    router.callback_query.outer_middleware(RequiredMembershipMiddleware(settings))

    @router.callback_query(F.data == "membership:check")
    async def membership_check(query: CallbackQuery, state: FSMContext):
        if await has_required_membership(query.bot, query.from_user.id, settings):
            await state.clear()
            await query.message.answer("✅ <b>Membership verified.</b> Welcome to Galaxy War Payment!", reply_markup=main_menu())
            await query.answer("Membership verified")
        else:
            await query.answer("You have not joined yet. Please join and try again.", show_alert=True)

    @router.message(CommandStart())
    async def start(message: Message, state: FSMContext):
        await state.clear()
        is_new = db.ensure_user(message.from_user)
        referred = False
        referrer_id = None
        if is_new and message.text:
            match = re.fullmatch(r"/start(?:@\w+)?\s+ref_(\d+)", message.text.strip())
            if match:
                referrer_id = int(match.group(1))
                referred = db.add_referral(referrer_id, message.from_user.id)
        if is_admin(message, settings):
            await message.answer("🛡️ <b>Welcome to the Admin Panel</b>\n\nUse the admin buttons below or open /admin for reseller, report, and withdrawal controls.", reply_markup=admin_menu())
        else:
            referral_note = "\n\nYou joined through a referral. Your referrer earns ৳1 for every $1 of your verified Google Play charged purchase." if referred else ""
            await message.answer("👋 <b>Welcome to Galaxy War Payment!</b>\n\nThis service verifies eligible Google Play purchase orders and manages rewards and withdrawal requests.\n\nChoose a section from the home screen below." + referral_note, reply_markup=main_menu())
            if referred and referrer_id:
                try:
                    username = f"@{message.from_user.username}" if message.from_user.username else "(no username)"
                    await message.bot.send_message(referrer_id, f"🔔 <b>NEW REFERRAL JOINED</b>\n\n👤 Name: {esc(message.from_user.full_name)}\n📱 Username: {esc(username)}\n🆔 Telegram ID: <code>{message.from_user.id}</code>\n\nThis user joined through your referral link. You will earn ৳1 for every $1 of their verified Google Play charged purchases.")
                except Exception as exc:
                    log_error("new referral notification", exc, referrer_id)

    @router.message(F.text == "🏠 Main Menu")
    @router.message(Command("home"))
    async def go_home(message: Message, state: FSMContext):
        await state.clear()
        if is_admin(message, settings):
            await message.answer("🛡️ <b>Admin home</b>", reply_markup=admin_menu())
        else:
            await message.answer("🏠 <b>Main Menu</b>\n\nChoose a section.", reply_markup=main_menu())

    @router.message(F.text == "👛 Wallet & History")
    async def wallet_section(message: Message):
        await message.answer("👛 <b>Wallet & History</b>\n\nChoose an account view:", reply_markup=wallet_menu())

    @router.message(F.text == "👥 Refer & Earn")
    @router.message(Command("referrals"))
    async def referral_info(message: Message):
        db.ensure_user(message.from_user)
        me = await message.bot.get_me()
        link = f"https://t.me/{me.username}?start=ref_{message.from_user.id}"
        summary = db.referral_summary(message.from_user.id)
        members = db.referral_members(message.from_user.id)
        member_lines = []
        for index, row in enumerate(members, 1):
            name = esc(row["first_name"] or row["username"] or "Unknown user")
            member_lines.append(f"{index}. {name} — <code>{row['referred_user_id']}</code>\n   Purchases: ${Decimal(str(row['qualified_usd'])):.2f} | Earned: {taka(row['reward_bdt'])} | Joined: {esc(row['created_at'])}")
        text = ("👥 <b>REFER & EARN</b>\n\n"
                "Invite users with your personal link. You earn ৳1 for every $1 of each referred user's verified Google Play charged purchases. The amount is based on the charged purchase value, not the product reward basis.\n\n"
                f"Your referral link:\n<code>{esc(link)}</code>\n\n"
                f"Invited: {summary['total']}\nQualified: {summary['qualified']}\nPending: {summary['pending']}\nReferral rewards earned: {taka(summary['earned_bdt'])}")
        text += f"\nReferred purchase volume: ${Decimal(str(summary['qualified_usd'])):.2f}\n\n<b>YOUR REFERRED USERS</b>\n" + ("\n\n".join(member_lines) if member_lines else "No referred users yet.")
        await send_long(message, text, reply_markup=home_only())

    @router.message(Command("help"))
    async def help_cmd(message: Message):
        await message.answer("Use the home screen to open a section. Use /home to return. You can submit Google Play GPA orders, review your account, save a withdrawal destination, request a withdrawal, or refer friends. Use /rules and /privacy for important information. Never share a PIN, OTP, password, or Google Play purchase token.", reply_markup=home_only())

    @router.message(Command("rules"))
    async def rules_cmd(message: Message):
        await message.answer("📌 <b>USAGE RULES</b>\n\nSubmit only eligible Google Play purchase order IDs for verification. Each order can be submitted once. Rewards are calculated using the rate shown by the bot when the order is processed. Withdrawals are manually reviewed; submitting a request does not mean it has been approved or paid. Referral rewards are paid once per new referred user after that user's verified Google Play charged totals reach $10 USD.\n\nUse only payment details that you are authorized to provide. Never share a PIN, OTP, password, or Google Play purchase token with anyone.", reply_markup=home_only())

    @router.message(Command("privacy"))
    async def privacy_cmd(message: Message):
        await message.answer("🔒 <b>PRIVACY</b>\n\nThe service stores your Telegram ID/name, order verification records, wallet and transaction history, referral attribution, payout destination, and payment-proof reference to operate the service. Admins may review account and transaction information. Payout details are stored in the service database and are not advertised as encrypted. Do not send a PIN, OTP, banking/Google password, or Google Play purchase token. Contact support for account-data questions.", reply_markup=home_only())

    @router.message(F.text.in_({"🎟️ Coupon Rate", "Coupon Rate"}))
    async def coupon_rate(message: Message):
        db.ensure_user(message.from_user)
        rate = coupon_rate_for_user(db, settings, message.from_user.id)
        await message.answer(f"🎟️ <b>COUPON RATE UPDATE</b>\n\nCurrent coupon rate: <b>{rate:,.2f} BDT per USD</b>\n\nThis rate applies to future verified Google Play orders. Submit your GPA Order ID to check your purchase.", reply_markup=home_only())

    @router.message(Command("cancel"))
    async def cancel(message: Message, state: FSMContext):
        await state.clear(); await message.answer("The current request has been cancelled.", reply_markup=main_menu())

    @router.message(F.text.in_({"📤 Submit GPA Order", "Submit GPA Order"}))
    async def submit(message: Message, state: FSMContext):
        db.ensure_user(message.from_user); await state.set_state(OrderFlow.order_id)
        rate = coupon_rate_for_user(db, settings, message.from_user.id)
        await message.answer(f"📤 <b>Submit Your Google Play Order</b>\n\nCurrent coupon rate: <b>{rate:,.2f} BDT per USD</b>\n\nPlease send your complete Google Play GPA Order ID.\n\nExample: <code>GPA.1234-5678-9012-34567</code>\n\nEach order can only be submitted once. Send /cancel to stop.", reply_markup=ReplyKeyboardRemove())

    @router.message(F.text == "📱 App Link")
    async def app_link(message: Message):
        await message.answer("📱 <b>Galaxy War App</b>\n\nDownload or open the Galaxy War app from Google Play:", reply_markup=app_link_keyboard())

    @router.message(OrderFlow.order_id)
    async def verify(message: Message, state: FSMContext):
        order_id = (message.text or "").strip()
        if len(order_id) < 8 or len(order_id) > 100 or not order_id.upper().startswith("GPA."):
            await message.answer("⚠️ <b>Invalid Order ID</b>\n\nPlease check the complete GPA Order ID and try again.", reply_markup=ReplyKeyboardRemove()); return
        if not order_attempt_allowed(message.from_user.id):
            await message.answer("You have reached the order verification limit. Please wait a few minutes and try again.", reply_markup=order_menu())
            await state.clear()
            return
        await message.answer("🔍 <b>Purchase Verification in Progress</b>\n\nYour order is being checked with Google Play. Please wait for the result.")
        try:
            db.ensure_user(message.from_user)
            result = await asyncio.to_thread(google.verify_and_extract, order_id)
            rate, source, stamp = await fx.usd_to_currency_rate(result["currency_code"])
            reward_basis = result["reward_basis_amount"]
            usd = (reward_basis / rate).quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
            purchase_usd = (result["gross_amount"] / rate).quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
            global_rate = Decimal(db.get_setting("reward_bdt_per_usd", str(settings.reward_bdt_per_usd)))
            effective_rate = db.reward_rate_for_user(message.from_user.id, global_rate)
            reward = calculate_reward_bdt(usd, effective_rate)
            payload = {"gpa_order_id": order_id, "user_id": message.from_user.id, "package_name": settings.package_name, "product_id": result["product_id"], "product_name": result["product_name"], "currency_code": result["currency_code"], "gross_amount": str(result["gross_amount"]), "reward_basis_amount": str(result["reward_basis_amount"]), "reward_basis_currency": result["reward_basis_currency"], "reward_basis_source": result["reward_basis_source"], "tax_amount": str(result["tax_amount"] or 0), "usd_amount": str(usd), "purchase_usd_amount": str(purchase_usd), "fx_rate": str(rate), "fx_source": source, "fx_fetched_at": stamp, "reward_bdt": str(reward), "reward_rate_bdt": str(effective_rate), "google_state": result["google_state"], "raw_response": json.dumps(result["raw"], ensure_ascii=False)}
            credit_result = await asyncio.to_thread(db.credit_order, payload)
            if isinstance(credit_result, dict):
                reward = Decimal(str(credit_result.get("reward_bdt", reward)))
                debt_offset = Decimal(str(credit_result.get("debt_offset_bdt", 0)))
                available_after_credit = credit_result.get("available_bdt")
                referral_award = credit_result.get("referral_reward")
            else:
                debt_offset = Decimal("0")
                available_after_credit = None
                referral_award = None
        except Exception as exc:
            log_error("order verification/credit", exc, message.from_user.id)
            await message.answer("❌ <b>PURCHASE VERIFICATION NOT COMPLETED</b>\n\nWe could not complete verification at this time. Please try again later or contact support.", reply_markup=order_menu())
            await state.clear()
            return
        if debt_offset > 0:
            balance_text = (f"\nDebt offset: {taka(debt_offset)}"
                            + (f"\nAvailable balance after credit: {taka(available_after_credit)}" if available_after_credit is not None else ""))
            credit_text = "Your verified reward was applied to your account, including outstanding account debt."
        else:
            balance_text = (f"\nAvailable balance after credit: {taka(available_after_credit)}" if available_after_credit is not None else "")
            credit_text = "Your purchase has been verified and your reward has been credited."
        success_text = (f"🎉 <b>PURCHASE VERIFIED SUCCESSFULLY!</b>\n\n{credit_text}\n\n📋 <b>PURCHASE DETAILS</b>\n🆔 Order ID: <code>{esc(order_id)}</code>\n💳 Purchase Amount: {esc(result['gross_amount'])} {esc(result['currency_code'])}\n📦 Product / Pack: {esc(result['product_id'])}\n💵 Reward Basis: {esc(result['reward_basis_amount'])} {esc(result['reward_basis_currency'])}\n📈 Applied Rate: ৳{effective_rate} per USD\n\n💰 <b>REWARD EARNED: {taka(reward)}</b>{balance_text}")
        if referral_award:
            try:
                offset_note = f" Your existing account adjustment absorbed {taka(referral_award['debt_offset_bdt'])}." if referral_award["debt_offset_bdt"] else ""
                await message.bot.send_message(referral_award["referrer_id"], f"🎉 <b>REFERRAL REWARD ADDED</b>\n\nYour referred user completed a verified Google Play purchase of ${referral_award['purchase_usd']:.2f}.\nReferral reward: {taka(referral_award['amount_bdt'])}.{offset_note}\n\nUse /referrals to see your referred users and total earnings.")
            except Exception as exc:
                log_error("referral reward notification", exc, referral_award["referrer_id"])
        try:
            username = f"@{message.from_user.username}" if message.from_user.username else "(no username)"
            windows = db.purchase_window_counts()
            purchase_time = result.get("purchase_time") or "Not provided by Google Play"
            admin_text = ("✅ <b>NEW GOOGLE PLAY PURCHASE VERIFIED</b>\n\n"
                          f"🕒 <b>Purchase time:</b> {esc(purchase_time)}\n"
                          f"🕒 <b>Verified at:</b> {dhaka_time()}\n\n"
                          f"👤 <b>User:</b> {esc(message.from_user.full_name)} ({esc(username)})\n"
                          f"🆔 <b>Telegram ID:</b> <code>{message.from_user.id}</code>\n"
                          f"📦 <b>Product:</b> {esc(result['product_id'])}\n"
                          f"🧾 <b>GPA Order ID:</b> <code>{esc(order_id)}</code>\n"
                          f"💳 <b>Charged:</b> {esc(result['gross_amount'])} {esc(result['currency_code'])}\n"
                          f"💵 <b>Reward basis:</b> {esc(result['reward_basis_amount'])} {esc(result['reward_basis_currency'])}\n"
                          f"🎁 <b>Reward credited:</b> {taka(reward)}\n"
                          f"📈 <b>Rate:</b> ৳{esc(effective_rate)} per USD\n\n"
                          f"📡 <b>Live verified purchases</b> — 1h: {windows['last_hour']} | 12h: {windows['last_12_hours']} | 24h: {windows['last_24_hours']}")
            await message.bot.send_message(settings.admin_id, admin_text)
        except Exception as exc:
            log_error("admin purchase notification", exc, message.from_user.id)
        try:
            await message.answer(success_text, reply_markup=order_menu())
        except Exception as exc:
            log_error("order credit notification", exc, message.from_user.id)
        await state.clear()

    @router.message(F.text.in_({"💰 My Balance", "My Balance"}))
    async def balance(message: Message):
        db.ensure_user(message.from_user); w = db.wallet(message.from_user.id)
        await message.answer(f"💰 <b>MY ACCOUNT BALANCE</b>\n\n💵 Available Balance: {taka(w['available_bdt'])}\n🔒 Locked Balance: {taka(w['locked_bdt'])}\n⚠️ Refund/Chargeback Adjustment: {taka(w['chargeback_debt_bdt'])}\n\n📊 <b>ACCOUNT SUMMARY</b>\nTotal Earned: {taka(w['total_earned_bdt'])}\nTotal Withdrawn: {taka(w['total_withdrawn_bdt'])}", reply_markup=wallet_menu())

    @router.message(F.text.in_({"📋 My Orders", "My Orders"}))
    async def orders(message: Message):
        db.ensure_user(message.from_user); rows = db.orders(message.from_user.id)
        text = "📋 <b>MY PURCHASE ORDERS</b>\n\n" + "\n\n".join(order_text(row) for row in rows) if rows else "📭 <b>NO ORDERS FOUND</b>\n\nYou haven't submitted any purchase orders yet."
        await send_long(message, text, reply_markup=wallet_menu())

    @router.message(F.text.in_({"📊 Transaction History", "Transaction History"}))
    async def history(message: Message):
        db.ensure_user(message.from_user); rows = db.ledger(message.from_user.id)
        labels = {"order_credit": "Purchase Reward", "withdraw_lock": "Withdrawal Reserved", "withdraw_paid": "Withdrawal Completed", "withdraw_unlock": "Withdrawal Returned", "order_reversal": "Purchase Reversal", "chargeback_offset": "Refund/Chargeback Adjustment"}
        text = "📊 <b>TRANSACTION HISTORY</b>\n\n" + "\n\n".join(f"<b>{esc(labels.get(r['entry_type'], 'Account Activity'))}</b>\n📅 {esc(r['created_at'])}\n💰 {taka(r['amount_bdt'])}\n📌 {esc(r['note'])}" for r in rows) if rows else "📭 <b>NO TRANSACTIONS YET</b>\n\nYour account activity will appear here once you start using Galaxy War Payment."
        await send_long(message, text, reply_markup=wallet_menu())

    @router.message(F.text.in_({"📈 Statistics", "Statistics"}))
    async def stats(message: Message):
        db.ensure_user(message.from_user); rows = db.orders(message.from_user.id, limit=100000); w = db.wallet(message.from_user.id)
        await message.answer(f"📈 <b>YOUR ACCOUNT STATISTICS</b>\n\n✅ Verified Orders: {len([r for r in rows if r['status']=='credited'])}\n↩️ Reversed Orders: {len([r for r in rows if r['status']!='credited'])}\n\n💰 Total Earned: {taka(w['total_earned_bdt'])}\n💸 Total Withdrawn: {taka(w['total_withdrawn_bdt'])}", reply_markup=wallet_menu())

    @router.message(F.text.in_({"👤 My Profile", "My Profile"}))
    async def profile(message: Message):
        db.ensure_user(message.from_user); await message.answer(profile_text(db.user_profile(message.from_user.id)), reply_markup=wallet_menu())

    @router.message(F.text.in_({"💬 Support", "Support"}))
    async def support(message: Message):
        await message.answer(f"💬 <b>GALAXY WAR PAYMENT SUPPORT</b>\n\nNeed help with purchases, verification, rewards, balance, or withdrawals?\n\n👤 Support Contact: {esc(settings.support_url)}", reply_markup=home_only())

    @router.message(F.text == "🏪 Reseller")
    async def reseller_start(message: Message, state: FSMContext):
        db.ensure_user(message.from_user); await state.set_state(ResellerFlow.phone)
        await message.answer("🏪 <b>RESELLER LOGIN</b>\n\nPlease send your reseller phone number.", reply_markup=ReplyKeyboardRemove())

    @router.message(ResellerFlow.phone)
    async def reseller_phone(message: Message, state: FSMContext):
        phone = (message.text or "").strip(); await state.update_data(phone=phone); await state.set_state(ResellerFlow.password)
        await message.answer("Please send your reseller password.", reply_markup=ReplyKeyboardRemove())

    @router.message(ResellerFlow.password)
    async def reseller_password(message: Message, state: FSMContext):
        password = (message.text or "").strip()
        try:
            await message.delete()
        except Exception:
            pass
        try:
            data = await state.get_data()
            row = db.authenticate_reseller(data["phone"], password)
            if not row:
                await state.clear(); await message.answer(f"No active reseller account was found or the password is incorrect. Please contact the administrator: {esc(settings.support_url)}", reply_markup=home_only()); return
            db.link_reseller(message.from_user.id, row["id"]); await state.clear()
            await message.answer(f"✅ Reseller login successful.\n\nYour rate: ৳{esc(row['rate_bdt'])} per USD\nMinimum withdrawal: ৳{esc(row['min_withdraw_bdt'])}", reply_markup=home_only())
        except Exception as exc:
            log_error("reseller login", exc, message.from_user.id)
            await state.clear(); await message.answer("We could not complete reseller login. Please try again later or contact support.", reply_markup=home_only())

    @router.message(F.text == "💳 Payment Accounts")
    async def payment_accounts(message: Message, state: FSMContext):
        db.ensure_user(message.from_user); await state.set_state(PaymentProfileFlow.method)
        await message.answer("Select the payment method whose details you want to save:", reply_markup=methods())

    @router.message(PaymentProfileFlow.method)
    async def payment_profile_method(message: Message, state: FSMContext):
        method = (message.text or "").strip()
        if method == "Cancel": await state.clear(); await message.answer("Cancelled.", reply_markup=home_only()); return
        if method not in {"bKash", "Nagad", "Rocket", "CellFin", "USDT"}:
            await message.answer("Please select bKash, Nagad, Rocket, CellFin, or USDT."); return
        if method == "USDT":
            await state.set_state(PaymentProfileFlow.network)
            await message.answer("Select the USDT network for this saved wallet address:", reply_markup=usdt_networks_keyboard())
            return
        await state.update_data(method=method); await state.set_state(PaymentProfileFlow.details)
        await message.answer(method_prompt(method), reply_markup=ReplyKeyboardRemove())

    @router.message(PaymentProfileFlow.network)
    async def payment_profile_network(message: Message, state: FSMContext):
        network = (message.text or "").strip()
        if network == "Cancel": await state.clear(); await message.answer("Cancelled.", reply_markup=home_only()); return
        if network not in USDT_NETWORKS:
            await message.answer("Please select one of the listed USDT networks.", reply_markup=usdt_networks_keyboard()); return
        method = f"USDT:{network}"
        await state.update_data(method=method); await state.set_state(PaymentProfileFlow.details)
        await message.answer(method_prompt(method), reply_markup=ReplyKeyboardRemove())

    @router.message(PaymentProfileFlow.details)
    async def payment_profile_details(message: Message, state: FSMContext):
        data = await state.get_data()
        details = (message.text or "").strip()
        if not valid_destination(data["method"], details):
            await message.answer("Please enter a valid destination for the selected payment method. Do not send a PIN, OTP, password, or purchase token.")
            return
        try:
            db.set_payment_profile(message.from_user.id, data["method"], details)
            await message.answer(f"✅ Your {esc(data['method'])} details were saved for future withdrawals.", reply_markup=home_only())
        except Exception as exc:
            log_error("save payment profile", exc, message.from_user.id)
            await message.answer("Could not save your details right now. Please try again later.", reply_markup=home_only())
        await state.clear()

    @router.message(F.text.in_({"💸 Withdraw", "Withdraw"}))
    async def withdraw_start(message: Message, state: FSMContext):
        db.ensure_user(message.from_user); w = db.wallet(message.from_user.id)
        if Decimal(w["chargeback_debt_bdt"]) > 0:
            await message.answer(f"⚠️ <b>WITHDRAWALS TEMPORARILY PAUSED</b>\n\nYour account has an outstanding refund/chargeback adjustment of {taka(w['chargeback_debt_bdt'])}. Future verified rewards will be applied to this adjustment before they become withdrawable. Contact support if you believe this is incorrect.", reply_markup=home_only()); return
        await state.set_state(WithdrawFlow.method)
        await message.answer("💸 <b>WITHDRAW YOUR REWARDS</b>\n\nFirst select your payment method:", reply_markup=methods())

    @router.message(WithdrawFlow.amount)
    async def withdraw_amount(message: Message, state: FSMContext):
        try:
            data = await state.get_data()
            amount = Decimal((message.text or "").replace(",", "")).quantize(Decimal("0.01"), rounding=ROUND_DOWN); w = db.wallet(message.from_user.id)
            minimum = Decimal("0.00") if data.get("method", "").startswith("USDT:") else db.minimum_withdraw_for_user(message.from_user.id, settings.min_withdraw_bdt)
            if amount > Decimal(w["available_bdt"]): raise ValueError
        except (InvalidOperation, ValueError, TypeError):
            await message.answer("⚠️ Please enter a valid amount within your Available Balance.", reply_markup=ReplyKeyboardRemove()); return
        if amount < minimum:
            await message.answer(f"❌ A withdrawal of {taka(amount)} is not possible. The minimum withdrawal is {taka(minimum)}. Please enter at least {taka(minimum)}.", reply_markup=ReplyKeyboardRemove())
            return
        await state.update_data(amount=str(amount))
        profile = db.payment_profile(message.from_user.id, data["method"])
        if profile:
            masked = mask_details(profile["account_details"])
            await state.set_state(WithdrawFlow.saved_choice)
            await message.answer(f"A saved {data['method']} account is available ({esc(masked)}). Do you want to use it?", reply_markup=saved_choice())
        else:
            await state.set_state(WithdrawFlow.details)
            await message.answer(method_prompt(data["method"]), reply_markup=ReplyKeyboardRemove())

    @router.message(WithdrawFlow.method)
    async def withdraw_method(message: Message, state: FSMContext):
        method = (message.text or "").strip()
        if method == "Cancel": await state.clear(); await message.answer("The withdrawal request has been cancelled.", reply_markup=home_only()); return
        if method not in {"bKash", "Nagad", "Rocket", "CellFin", "USDT"}:
            await message.answer("Please select bKash, Nagad, Rocket, CellFin, or USDT.", reply_markup=methods()); return
        if method == "USDT":
            await state.set_state(WithdrawFlow.network)
            await message.answer("Select the USDT network for your wallet address:", reply_markup=usdt_networks_keyboard())
            return
        await state.update_data(method=method); await state.set_state(WithdrawFlow.amount)
        w = db.wallet(message.from_user.id)
        minimum = db.minimum_withdraw_for_user(message.from_user.id, settings.min_withdraw_bdt)
        if method in {"bKash", "Nagad"} and Decimal(w["available_bdt"]) < minimum:
            await state.clear()
            await message.answer(f"❌ <b>INSUFFICIENT BALANCE</b>\n\nYour available balance is {taka(w['available_bdt'])}, but the minimum {esc(method)} withdrawal is {taka(minimum)}. You cannot enter an amount until your balance reaches the minimum.", reply_markup=home_only())
            return
        await message.answer(f"Payment method: <b>{esc(method)}</b>\n\nNow enter the amount to withdraw. Minimum: {taka(minimum)}\nAvailable balance: {taka(w['available_bdt'])}\n\nSend /cancel to stop.", reply_markup=ReplyKeyboardRemove())

    @router.message(WithdrawFlow.network)
    async def withdraw_network(message: Message, state: FSMContext):
        network = (message.text or "").strip()
        if network == "Cancel": await state.clear(); await message.answer("The withdrawal request has been cancelled.", reply_markup=home_only()); return
        if network not in USDT_NETWORKS:
            await message.answer("Please select one of the listed USDT networks.", reply_markup=usdt_networks_keyboard()); return
        method = f"USDT:{network}"
        await state.update_data(method=method); await state.set_state(WithdrawFlow.amount)
        w = db.wallet(message.from_user.id)
        await message.answer(f"Payment method: <b>USDT</b>\nNetwork: <b>{esc(network)}</b>\n\nEnter the amount to withdraw. <b>There is no minimum limit for USDT.</b>\nAvailable balance: {taka(w['available_bdt'])}\n\nSend /cancel to stop.", reply_markup=ReplyKeyboardRemove())

    @router.message(WithdrawFlow.saved_choice)
    async def withdraw_saved_choice(message: Message, state: FSMContext):
        data = await state.get_data(); choice = (message.text or "").strip()
        if choice == "Cancel": await state.clear(); await message.answer("The withdrawal request has been cancelled.", reply_markup=home_only()); return
        if choice == "No, use another number":
            await state.set_state(WithdrawFlow.details); await message.answer(method_prompt(data["method"]), reply_markup=ReplyKeyboardRemove()); return
        if choice != "Yes, use saved number": await message.answer("Please select Yes, No, or Cancel."); return
        saved = db.payment_profile(message.from_user.id, data["method"])
        if not saved: await state.set_state(WithdrawFlow.details); await message.answer(method_prompt(data["method"]), reply_markup=ReplyKeyboardRemove()); return
        await state.update_data(details=saved["account_details"]); await state.set_state(WithdrawFlow.details)
        await withdraw_details(message, state)

    @router.message(WithdrawFlow.details)
    async def withdraw_details(message: Message, state: FSMContext):
        data = await state.get_data()
        try:
            minimum = Decimal("0.00") if data.get("method", "").startswith("USDT:") else db.minimum_withdraw_for_user(message.from_user.id, settings.min_withdraw_bdt)
            details = (data.get("details") or (message.text or "")).strip()
            if not valid_destination(data["method"], details):
                await message.answer("Please enter a valid destination for the selected payment method. Do not send a PIN, OTP, password, or purchase token.")
                return
            request_key = f"{message.chat.id}:{message.message_id}"
            wid = await asyncio.to_thread(db.create_withdrawal, message.from_user.id, data["amount"], data["method"], details, minimum, request_key=request_key)
        except ValueError as exc:
            log_error("create withdrawal rejected", exc, message.from_user.id)
            await message.answer("❌ <b>WITHDRAWAL REQUEST NOT COMPLETED</b>\n\nA request may already be pending or the balance may have changed. Please check your account or contact support before trying again.", reply_markup=home_only())
            await state.clear()
            return
        except Exception as exc:
            log_error("create withdrawal", exc, message.from_user.id)
            await message.answer("❌ <b>WITHDRAWAL REQUEST NOT COMPLETED</b>\n\nWe could not submit your request at this time. Please check your account before retrying or contact support.", reply_markup=home_only())
            await state.clear()
            return
        # The request is committed. Notification failures must not be reported as a failed request.
        try:
            await message.answer(f"✅ <b>WITHDRAWAL REQUEST SUBMITTED</b>\n\nRequest ID: <code>#{wid}</code>\nAmount: {taka(data['amount'])}\nMethod: {esc(data['method'])}\nStatus: Pending Review\n\nOur team will manually review your request. Please do not submit it again.", reply_markup=home_only())
        except Exception as exc:
            log_error("withdrawal confirmation notification", exc, message.from_user.id)
        try:
            row = db.withdrawal(wid)
            await message.bot.send_message(settings.admin_id, withdrawal_summary(row), reply_markup=withdrawal_actions(wid))
        except Exception as exc:
            log_error("admin withdrawal notification", exc, message.from_user.id)
        await state.clear()

    @router.callback_query(F.data.startswith("wd:"))
    async def withdrawal_action(query: CallbackQuery, state: FSMContext):
        if not is_admin_callback(query, settings):
            await query.answer("Access denied", show_alert=True); return
        _, action, wid_text = query.data.split(":"); wid = int(wid_text); row = db.withdrawal(wid)
        if not row: await query.answer("Request not found", show_alert=True); return
        if action == "back":
            await query.message.answer(withdrawal_summary(row), reply_markup=withdrawal_actions(wid)); await query.answer(); return
        if action in {"profile", "activity", "orders", "payments"}:
            if action == "profile":
                content = profile_text(db.user_profile(row["user_id"]))
            elif action in {"orders", "payments"}:
                items = db.orders(row["user_id"], limit=100)
                content = "📋 <b>USER PAYMENT / ORDER HISTORY</b>\n\n" + ("\n\n".join(order_text(x) for x in items) if items else "No purchase orders found.")
            else:
                led = db.ledger(row["user_id"], limit=100); wds = db.withdrawals_for_user(row["user_id"], limit=100)
                content = "📊 <b>USER ACTIVITY</b>\n\n<b>Transactions</b>\n" + ("\n".join(f"{esc(x['created_at'])} | {esc(x['entry_type'])} | {taka(x['amount_bdt'])} | {esc(x['note'])}" for x in led) if led else "None") + "\n\n<b>Withdrawals</b>\n" + ("\n".join(f"#{x['id']} | {taka(x['amount_bdt'])} | {esc(x['method'])} | {esc(x['status'])}" for x in wds) if wds else "None")
            await send_long(query.message, content, reply_markup=back_to_withdrawal(wid)); await query.answer(); return
        if action == "reject":
            if row["status"] != "pending": await query.answer("Already processed", show_alert=True); return
            await state.set_state(AdminFlow.rejection_reason); await state.update_data(wid=wid)
            await query.message.answer(f"❌ Enter the rejection reason for withdrawal #{wid}. This reason will be sent to the user. Send /cancel to stop."); await query.answer(); return
        if action == "paid":
            if row["status"] != "pending": await query.answer("Already processed", show_alert=True); return
            await state.set_state(AdminFlow.payment_proof); await state.update_data(wid=wid)
            await query.message.answer(f"✅ Withdrawal #{wid}: please send the payment proof screenshot/photo. You may add the transaction reference in the photo caption."); await query.answer(); return

    @router.message(AdminFlow.rejection_reason)
    async def admin_rejection_reason(message: Message, state: FSMContext):
        if not is_admin(message, settings): return
        if message.text == "/cancel": await state.clear(); await message.answer("Rejection cancelled."); return
        reason = (message.text or "").strip()
        if len(reason) < 3: await message.answer("Please provide a specific rejection reason."); return
        data = await state.get_data(); wid = int(data["wid"])
        try:
            row = await asyncio.to_thread(db.decide, wid, False, reason, "")
        except Exception as exc:
            log_error("withdrawal rejection", exc, message.from_user.id)
            await message.answer("Could not process this withdrawal decision. Please try again or check its current status.")
            return
        try:
            await message.bot.send_message(row["user_id"], f"❌ <b>WITHDRAWAL REQUEST REJECTED</b>\n\nAmount: {taka(row['amount_bdt'])}\nStatus: Rejected\n\n<b>Reason:</b>\n{esc(reason)}\n\nThe reserved amount was released. If a refund/chargeback adjustment exists, released funds may be applied to it; review /balance.")
        except Exception as exc:
            log_error("withdrawal rejection notification", exc, row["user_id"])
            await message.answer(f"Withdrawal #{wid} was rejected, but the user could not be notified.")
        else:
            await message.answer(f"Withdrawal #{wid} rejected and the user was notified.")
        await state.clear()

    @router.message(AdminFlow.payment_proof, F.photo)
    async def admin_payment_proof(message: Message, state: FSMContext):
        if not is_admin(message, settings): return
        data = await state.get_data(); wid = int(data["wid"]); proof = message.photo[-1].file_id; reference = (message.caption or "").strip()[:200]
        try:
            row = await asyncio.to_thread(db.decide, wid, True, "Payment completed", reference, proof)
        except Exception as exc:
            log_error("withdrawal payout", exc, message.from_user.id)
            await message.answer("Could not process this payment decision. Please check the withdrawal status before retrying.")
            return
        caption = (f"🎉 <b>WITHDRAWAL COMPLETED!</b>\n\nGood news! Your withdrawal has been successfully processed.\n\n<b>TRANSACTION DETAILS</b>\n💰 Amount: {taka(row['amount_bdt'])}\n💳 Payment Method: {esc(row['method'])}\n📌 Status: Completed" + (f"\n🆔 Reference: <code>{esc(reference)}</code>" if reference else "") + "\n\nYour payment proof is attached below.\n\nThank you for using Galaxy War Payment!")
        try:
            await message.bot.send_photo(row["user_id"], proof, caption=caption)
        except Exception as exc:
            log_error("payout notification", exc, row["user_id"])
            await message.answer(f"Withdrawal #{wid} is marked as paid, but the user could not be notified. Please follow up directly.")
        else:
            await message.answer(f"Withdrawal #{wid} marked as paid. Payment proof sent to the user.")
        await state.clear()

    @router.message(AdminFlow.payment_proof)
    async def admin_payment_proof_missing(message: Message):
        if is_admin(message, settings): await message.answer("Please send the payment proof as a photo, or send /cancel to stop.")

    @router.callback_query(F.data.startswith("members:page:"))
    async def members_page(query: CallbackQuery):
        if not is_admin_callback(query, settings): await query.answer("Access denied", show_alert=True); return
        offset = int(query.data.rsplit(":", 1)[1]); rows = db.member_list(offset, 20); total = db.member_count()
        text = f"👥 <b>REGISTERED MEMBERS</b> ({offset + 1}-{min(offset + len(rows), total)} of {total})\n\n" + ("\n".join(f"{i}. <code>{u['telegram_id']}</code> @{esc(u['username'] or '-')} | {esc(u['first_name'])}" for i, u in enumerate(rows, offset + 1)) if rows else "No members on this page.")
        await query.message.edit_text(text, reply_markup=member_pagination(offset, offset + 20 < total, offset > 0)); await query.answer()

    @router.callback_query(F.data == "admin:add_reseller")
    async def admin_add_reseller_button(query: CallbackQuery, state: FSMContext):
        if not is_admin_callback(query, settings): await query.answer("Access denied", show_alert=True); return
        await state.set_state(AdminFlow.reseller_add)
        await query.message.answer("➕ <b>ADD RESELLER</b>\n\nStep 1 of 3: Please send the reseller phone number.")
        await query.answer()

    @router.callback_query(F.data == "admin:list_resellers")
    async def admin_list_resellers_button(query: CallbackQuery):
        if not is_admin_callback(query, settings): await query.answer("Access denied", show_alert=True); return
        rows = db.resellers()
        await send_long(query.message, "👥 <b>RESELLER ACCOUNTS</b>\n\n" + ("\n".join(f"#{r['id']} | {esc(r['phone'])} | Rate ৳{esc(r['rate_bdt'])} | Min ৳{esc(r['min_withdraw_bdt'])} | {esc(r['status'])}" for r in rows) if rows else "No reseller accounts."))
        await query.answer()

    @router.callback_query(F.data == "admin:set_global_rate")
    async def admin_set_rate_button(query: CallbackQuery, state: FSMContext):
        if not is_admin_callback(query, settings): await query.answer("Access denied", show_alert=True); return
        await state.set_state(AdminFlow.global_rate)
        await query.message.answer(f"Current global rate: ৳{esc(db.get_setting('reward_bdt_per_usd', settings.reward_bdt_per_usd))} per USD.\nSend the new BDT rate, for example <code>60</code>.")
        await query.answer()

    @router.callback_query(F.data == "admin:reports")
    async def admin_reports_button(query: CallbackQuery):
        if not is_admin_callback(query, settings): return
        await query.message.answer("Use /report for today, /report 7 for the last 7 days, or /report 30 for the last 30 days.")
        await query.answer()

    @router.callback_query(F.data == "admin:live")
    async def admin_live_button(query: CallbackQuery):
        if not is_admin_callback(query, settings): return
        await query.message.edit_text(admin_panel_text(db), reply_markup=admin_panel_keyboard())
        await query.answer("Live counts refreshed")

    @router.message(F.text == "🛡️ Admin Panel")
    async def admin_shortcut(message: Message):
        if not is_admin(message, settings): return
        await message.answer(admin_panel_text(db), reply_markup=admin_panel_keyboard())

    @router.message(Command("admin"))
    async def admin(message: Message):
        if not is_admin(message, settings): return
        await message.answer(admin_panel_text(db) + "\n\nUse the buttons below or the admin commands.", reply_markup=admin_panel_keyboard())

    @router.message(Command("live"))
    async def live(message: Message):
        if not is_admin(message, settings): return
        await message.answer(admin_panel_text(db), reply_markup=admin_panel_keyboard())

    @router.message(AdminFlow.reseller_add)
    async def admin_add_reseller_input(message: Message, state: FSMContext):
        if not is_admin(message, settings): return
        phone = (message.text or "").strip()
        if len(phone) < 5: await message.answer("Please send a valid reseller phone number."); return
        await state.update_data(reseller_phone=phone); await state.set_state(AdminFlow.reseller_password)
        await message.answer("Step 2 of 3: Please send the reseller password. Minimum 12 characters.")

    @router.message(AdminFlow.reseller_password)
    async def admin_reseller_password_input(message: Message, state: FSMContext):
        if not is_admin(message, settings): return
        password = (message.text or "").strip()
        try:
            await message.delete()
        except Exception:
            pass
        if len(password) < 12:
            await message.answer("Password must be at least 12 characters. Please try again.")
            return
        await state.update_data(reseller_password=password); await state.set_state(AdminFlow.reseller_rate)
        await message.answer("Step 3 of 3: Please send the reseller reward rate in BDT per USD, for example <code>72</code>.")

    @router.message(AdminFlow.reseller_rate)
    async def admin_reseller_rate_input(message: Message, state: FSMContext):
        if not is_admin(message, settings): return
        try:
            rate = Decimal((message.text or "").strip())
            if not rate.is_finite() or rate <= 0: raise ValueError
            data = await state.get_data(); rid = db.create_reseller(data["reseller_phone"], data["reseller_password"], rate)
            await message.answer(f"✅ Reseller #{rid} created. Rate: ৳{rate} per USD. Minimum withdrawal: ৳1,000."); await state.clear()
        except Exception as exc:
            log_error("create reseller", exc, message.from_user.id)
            await state.clear()
            await message.answer("Could not create the reseller right now. Please try again later.")

    @router.message(AdminFlow.global_rate)
    async def admin_global_rate_input(message: Message, state: FSMContext):
        if not is_admin(message, settings): return
        try:
            rate = Decimal((message.text or "").strip())
            if not rate.is_finite() or rate <= 0: raise ValueError
            db.set_setting("reward_bdt_per_usd", rate); await message.answer(f"✅ Global rate updated to ৳{rate} per USD. Future orders only."); await state.clear()
        except Exception as exc:
            log_error("set global reward rate", exc, message.from_user.id)
            await message.answer("Please send a positive number such as 60.")

    @router.message(Command("pending"))
    async def pending(message: Message):
        if not is_admin(message, settings): return
        rows = db.pending()
        if not rows: await message.answer("No pending withdrawals."); return
        for row in rows: await message.answer(withdrawal_summary(row), reply_markup=withdrawal_actions(row["id"]))

    @router.message(Command("resend_withdrawal"))
    async def resend_withdrawal(message: Message):
        if not is_admin(message, settings): return
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            await message.answer("Usage: /resend_withdrawal [request_id]")
            return
        row = db.withdrawal(int(parts[1]))
        if not row:
            await message.answer("Withdrawal request not found.")
            return
        try:
            if row["status"] == "paid" and row["proof_file_id"]:
                caption = (f"🎉 <b>WITHDRAWAL COMPLETED</b>\n\nAmount: {taka(row['amount_bdt'])}\n"
                           f"Method: {esc(row['method'])}\nStatus: Completed\n"
                           + (f"Reference: <code>{esc(row['transaction_ref'])}</code>\n" if row["transaction_ref"] else "")
                           + "Payment proof is attached.")
                await message.bot.send_photo(row["user_id"], row["proof_file_id"], caption=caption)
            elif row["status"] == "rejected":
                reason = esc(row["admin_note"] or "Please contact support for details.")
                await message.bot.send_message(row["user_id"], f"❌ <b>WITHDRAWAL REQUEST REJECTED</b>\n\nRequest #{row['id']}\nAmount: {taka(row['amount_bdt'])}\nReason: {reason}")
            else:
                await message.answer("Only completed or rejected requests can be resent. Use /pending for open requests.")
                return
        except Exception as exc:
            log_error("resend withdrawal notification", exc, row["user_id"])
            await message.answer("The saved notification could not be delivered. Please follow up directly.")
        else:
            await message.answer(f"Notification for withdrawal #{row['id']} resent.")

    @router.message(Command("users"))
    async def users(message: Message):
        if not is_admin(message, settings): return
        rows = db.member_list(0, 20); total = db.member_count()
        text = f"👥 <b>REGISTERED MEMBERS</b> (1-{min(20, total)} of {total})\n\n" + ("\n".join(f"{i}. <code>{u['telegram_id']}</code> @{esc(u['username'] or '-')} | {esc(u['first_name'])}" for i, u in enumerate(rows, 1)) if rows else "No users.")
        await message.answer(text, reply_markup=member_pagination(0, total > 20, False))

    @router.message(Command("report"))
    async def report(message: Message):
        if not is_admin(message, settings): return
        parts = (message.text or "").split(); days = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() and int(parts[1]) in {1, 7, 30} else 1
        r = db.report_period(days); title = {1: "TODAY", 7: "LAST 7 DAYS", 30: "LAST 30 DAYS"}[days]
        top = db.leaderboard(days, 10)
        leaders = "\n".join(f"{i}. @{esc(u['username'] or '-')} — {u['order_count']} orders, ${u['usd_work']:.2f}, {taka(u['reward_bdt'])}" for i, u in enumerate(top, 1)) or "No activity yet."
        await message.answer(f"📊 <b>REPORT — {title}</b>\n\n💵 Verified Work: ${r['usd_work']:.2f}\n💰 Rewards Credited: {taka(r['rewards'])}\n💸 Withdrawal Requested: {taka(r['requested'])}\n✅ Payments Completed: {taka(r['paid'])}\n❌ Payments Rejected: {taka(r['rejected'])}\n⏳ Pending Withdrawals: {taka(r['pending'])}\n📦 Verified Orders: {r['verified_orders']}\n👥 Active Users: {r['active_users']}\n\n🏆 <b>TOP USERS</b>\n{leaders}\n\nUse /report 1, /report 7, or /report 30.")

    @router.message(Command("setrate"))
    async def setrate(message: Message):
        if not is_admin(message, settings): return
        parts = (message.text or "").split()
        if len(parts) != 2:
            await message.answer(f"Current global rate: ৳{esc(db.get_setting('reward_bdt_per_usd', settings.reward_bdt_per_usd))} per USD\nUsage: /setrate 60"); return
        try:
            rate = Decimal(parts[1])
            if not rate.is_finite() or rate <= 0: raise ValueError
            old = db.get_setting("reward_bdt_per_usd", settings.reward_bdt_per_usd); db.set_setting("reward_bdt_per_usd", rate)
            await message.answer(f"✅ Global reward rate updated.\nPrevious: ৳{old} per USD\nNew: ৳{rate} per USD\nOnly future orders are affected.")
        except Exception as exc:
            log_error("set global reward rate", exc, message.from_user.id)
            await message.answer("Please provide a positive rate, for example /setrate 60")

    @router.message(Command("reseller_add"))
    async def reseller_add(message: Message):
        if not is_admin(message, settings): return
        # Never accept a password in a command: Telegram may retain command text.
        try:
            await message.delete()
        except Exception:
            pass
        await message.answer("The one-line reseller command is disabled. Use Admin Panel → Add Reseller to create an account through the step-by-step flow.")

    @router.message(Command("reseller_delete"))
    async def reseller_delete(message: Message):
        if not is_admin(message, settings): return
        parts = (message.text or "").split()
        if len(parts) != 2: await message.answer("Usage: /reseller_delete <phone>"); return
        try: db.delete_reseller(parts[1]); await message.answer("Reseller deactivated and password removed. Historical data was preserved.")
        except Exception as exc:
            log_error("delete reseller", exc, message.from_user.id)
            await message.answer("Could not update the reseller account right now.")

    @router.message(Command("reseller_rate"))
    async def reseller_rate(message: Message):
        if not is_admin(message, settings): return
        parts = (message.text or "").split()
        if len(parts) != 3: await message.answer("Usage: /reseller_rate <phone> <rate>"); return
        try: db.update_reseller_rate(parts[1], parts[2]); await message.answer(f"Reseller rate updated to ৳{parts[2]} per USD. Future orders only.")
        except Exception as exc:
            log_error("update reseller rate", exc, message.from_user.id)
            await message.answer("Could not update the reseller rate right now.")

    @router.message(Command("resellers"))
    async def resellers(message: Message):
        if not is_admin(message, settings): return
        rows = db.resellers()
        await send_long(message, "👥 <b>RESELLER ACCOUNTS</b>\n\n" + ("\n".join(f"#{r['id']} | {esc(r['phone'])} | Rate ৳{esc(r['rate_bdt'])} | Min ৳{esc(r['min_withdraw_bdt'])} | {esc(r['status'])}" for r in rows) if rows else "No reseller accounts."))

    @router.message(Command("history"))
    async def admin_history(message: Message):
        if not is_admin(message, settings): return
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit(): await message.answer("Usage: /history [telegram_id]"); return
        rows = db.ledger(int(parts[1])); await send_long(message, "📊 <b>USER TRANSACTION HISTORY</b>\n\n" + ("\n".join(f"{esc(r['created_at'])} | {esc(r['entry_type'])} | {taka(r['amount_bdt'])} | {esc(r['note'])}" for r in rows) if rows else "No transactions."))

    @router.message(Command("settings"))
    async def settings_cmd(message: Message):
        if not is_admin(message, settings): return
        rate = db.get_setting("reward_bdt_per_usd", settings.reward_bdt_per_usd)
        await message.answer(f"Package: {esc(settings.package_name)}\nGlobal Reward: $1 = {taka(rate)}\nUser Minimum Withdrawal: {taka(settings.min_withdraw_bdt)}\nReseller Minimum Withdrawal: ৳1,000.00\nDatabase: {esc(settings.database_path)}\n\nUse /setrate <bdt> to change the global rate.")

    @router.message(Command("broadcast"))
    async def broadcast_start(message: Message, state: FSMContext):
        if not is_admin(message, settings): return
        await state.set_state(BroadcastFlow.message); await message.answer("Send broadcast text, an image/video URL, or upload a photo/video with an optional caption.\n\nSupported URL examples:\n<code>https://example.com/banner.jpg</code>\n<code>https://example.com/video.mp4</code>\n\nSend /cancel to stop.")

    @router.message(BroadcastFlow.message)
    async def broadcast_send(message: Message, state: FSMContext):
        if not is_admin(message, settings): return
        text = (message.text or "").strip()
        caption = (message.caption or "").strip()
        kind = "text"; media = None; body = text or caption
        if message.photo:
            kind, media, body = "photo", message.photo[-1].file_id, caption
        elif message.video:
            kind, media, body = "video", message.video.file_id, caption
        else:
            urls = _MEDIA_URL_RE.findall(text)
            if len(urls) == 1:
                raw_url = urls[0]
                url = raw_url.rstrip(".,!?)]}")
                detected_kind = broadcast_url_kind(url)
                if detected_kind:
                    kind = detected_kind
                    media = url
                    body = text.replace(raw_url, "").strip()
                elif text.strip() == raw_url:
                    await message.answer("এই URL-এর file type বোঝা যাচ্ছে না। URL-এর শেষে .jpg, .png, .webp, .mp4, .mov বা .webm extension দিন।")
                    return
            elif len(urls) > 1:
                await message.answer("একটি broadcast-এ একসঙ্গে শুধু একটি image/video URL দিন।")
                return
        if kind == "text" and not body:
            await message.answer("Please send non-empty text, an image/video URL, or upload a photo/video.")
            return
        if kind != "text" and len(body) > 1024:
            await message.answer("Media caption সর্বোচ্চ 1024 characters হতে পারে।")
            return
        sent = failed = 0
        for user_id in db.all_active_user_ids():
            try:
                if kind == "photo":
                    await message.bot.send_photo(user_id, media, caption=body or None, parse_mode=None)
                elif kind == "video":
                    await message.bot.send_video(user_id, media, caption=body or None, parse_mode=None)
                else:
                    await message.bot.send_message(user_id, body, parse_mode=None)
                sent += 1; await asyncio.sleep(0.05)
            except Exception: failed += 1
        record_text = broadcast_audit_text(kind, media, body)
        broadcast_id = db.record_broadcast(settings.admin_id, record_text, sent, failed); await message.answer(f"Broadcast #{broadcast_id} complete. Sent: {sent}, failed: {failed}"); await state.clear()

    @router.message(Command("reconcile"))
    async def reconcile(message: Message):
        if not is_admin(message, settings): return
        parts = (message.text or "").split()
        if len(parts) != 2: await message.answer("Usage: /reconcile [GPA order id]"); return
        try:
            inspected = await asyncio.to_thread(google.inspect_order, parts[1]); changed = await asyncio.to_thread(db.reconcile_order, parts[1], inspected["google_state"], json.dumps(inspected["raw"], ensure_ascii=False)); await message.answer(f"State: {esc(inspected['google_state'])}\nWallet reversal applied: {'yes' if changed else 'no'}")
        except Exception as exc:
            log_error("order reconciliation", exc, message.from_user.id)
            await message.answer("Reconciliation could not be completed. Please try again later.")

    return router
