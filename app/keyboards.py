from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton


HOME_BUTTON = "🏠 Main Menu"


def main_menu():
    """Top-level home screen; feature handlers replace it with their own submenu."""
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📤 Submit GPA Order")],
        [KeyboardButton(text="👛 Wallet & History"), KeyboardButton(text="💸 Withdraw")],
        [KeyboardButton(text="💳 Payment Accounts"), KeyboardButton(text="👥 Refer & Earn")],
        [KeyboardButton(text="🏪 Reseller"), KeyboardButton(text="💬 Support")],
        [KeyboardButton(text="📱 App Link"), KeyboardButton(text="🎟️ Coupon Rate")],
    ], resize_keyboard=True)


def app_link_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📱 Open Galaxy War on Google Play", url="https://play.google.com/store/apps/details?id=com.galaxy_war.space_shooter")]
    ])


def join_required_chat_keyboard(url):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Join Official Telegram Group", url=url)],
        [InlineKeyboardButton(text="✅ I Joined — Check Again", callback_data="membership:check")],
    ])


def wallet_menu():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="💰 My Balance"), KeyboardButton(text="📋 My Orders")],
        [KeyboardButton(text="📊 Transaction History"), KeyboardButton(text="📈 Statistics")],
        [KeyboardButton(text="👤 My Profile")],
        [KeyboardButton(text=HOME_BUTTON)],
    ], resize_keyboard=True)


def order_menu():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📤 Submit GPA Order")],
        [KeyboardButton(text=HOME_BUTTON)],
    ], resize_keyboard=True)


def home_only():
    """Context-exit keyboard; never leave the full home screen attached to a subflow."""
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=HOME_BUTTON)]], resize_keyboard=True)


def admin_menu():
    # Keep only the shortcut implemented by a message handler.
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="🛡️ Admin Panel")],
    ], resize_keyboard=True)


def methods():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="bKash"), KeyboardButton(text="Nagad")],
        [KeyboardButton(text="Rocket"), KeyboardButton(text="CellFin")],
        [KeyboardButton(text="USDT")],
        [KeyboardButton(text="Cancel")],
    ], resize_keyboard=True, one_time_keyboard=True)


def usdt_networks_keyboard():
    networks = [
        "Tron (TRC20)", "Ethereum (ERC20)", "BNB Smart Chain (BEP20)",
        "Avalanche C-Chain", "Solana", "Polygon", "Arbitrum One",
        "Optimism", "TON", "Celo", "Kava",
    ]
    rows = [[KeyboardButton(text=network) for network in networks[i:i + 2]] for i in range(0, len(networks), 2)]
    rows.append([KeyboardButton(text="Cancel")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, one_time_keyboard=True)


def saved_choice():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="Yes, use saved number")], [KeyboardButton(text="No, use another number")], [KeyboardButton(text="Cancel")]], resize_keyboard=True, one_time_keyboard=True)


def withdrawal_actions(wid):
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="👤 Profile", callback_data=f"wd:profile:{wid}"),
            InlineKeyboardButton(text="📊 Activity", callback_data=f"wd:activity:{wid}"),
        ],
        [
            InlineKeyboardButton(text="📋 Orders / GPA", callback_data=f"wd:orders:{wid}"),
            InlineKeyboardButton(text="💳 Payments", callback_data=f"wd:payments:{wid}"),
        ],
        [
            InlineKeyboardButton(text="✅ Mark Paid", callback_data=f"wd:paid:{wid}"),
            InlineKeyboardButton(text="❌ Reject", callback_data=f"wd:reject:{wid}"),
        ],
    ])


def member_pagination(offset, has_next, has_previous):
    buttons = []
    if has_previous:
        buttons.append(InlineKeyboardButton(text="⬅️ Previous", callback_data=f"members:page:{max(0, offset - 20)}"))
    if has_next:
        buttons.append(InlineKeyboardButton(text="Next ➡️", callback_data=f"members:page:{offset + 20}"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons] if buttons else [])


def back_to_withdrawal(wid):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="↩️ Back to Request", callback_data=f"wd:back:{wid}")]])


def admin_panel_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Add Reseller", callback_data="admin:add_reseller"), InlineKeyboardButton(text="👥 Resellers", callback_data="admin:list_resellers")],
        [InlineKeyboardButton(text="💱 Change Global Rate", callback_data="admin:set_global_rate"), InlineKeyboardButton(text="📊 Reports", callback_data="admin:reports")],
        [InlineKeyboardButton(text="🔄 Live Purchase Counts", callback_data="admin:live")],
    ])
