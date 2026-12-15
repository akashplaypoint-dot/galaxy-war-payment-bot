import json
import os
import stat
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.db import Database
from app.config import _decimal_env
from app.handlers import broadcast_url_kind, calculate_reward_bdt, coupon_rate_for_user, valid_destination, mask_details
from app.keyboards import main_menu, wallet_menu, methods
from app.services.google_play import GooglePlayClient
from app.services.fx import FXService


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "test.sqlite3"))
    database.ensure_user(SimpleNamespace(id=123, username="tester", first_name="Test"))
    return database


def payload(order_id="GPA.1", reward="700.00", usd="10.00", purchase_usd="10.00"):
    return {
        "gpa_order_id": order_id, "user_id": 123, "package_name": "com.example",
        "product_id": "coins,booster", "product_name": "coins,booster", "currency_code": "USD",
        "gross_amount": "10.00", "tax_amount": "0", "usd_amount": usd, "purchase_usd_amount": purchase_usd, "fx_rate": "1",
        "fx_source": "test", "fx_fetched_at": "2026-01-01T00:00:00+00:00", "reward_bdt": reward,
        "google_state": "PROCESSED", "raw_response": json.dumps({"state": "PROCESSED"}),
    }


@pytest.mark.parametrize("url", [
    "https://cdn.example.com/banner.jpg",
    "https://cdn.example.com/banner.png?token=abc",
    "http://images.example.com/photo.webp",
])
def test_broadcast_image_url_kind(url):
    assert broadcast_url_kind(url) == "photo"


@pytest.mark.parametrize("url", [
    "https://cdn.example.com/launch.mp4",
    "https://cdn.example.com/launch.webm?token=abc",
    "http://videos.example.com/clip.mov",
])
def test_broadcast_video_url_kind(url):
    assert broadcast_url_kind(url) == "video"


@pytest.mark.parametrize("url", [
    "ftp://cdn.example.com/banner.jpg",
    "https://cdn.example.com/banner.txt",
    "not-a-url",
])
def test_broadcast_rejects_invalid_or_unsupported_url(url):
    assert broadcast_url_kind(url) is None


def test_broadcast_plain_text_is_not_media_url():
    assert broadcast_url_kind("This is a normal broadcast") is None


def test_navigation_menus_are_section_specific():
    home = {button.text for row in main_menu().keyboard for button in row}
    wallet = {button.text for row in wallet_menu().keyboard for button in row}
    payment_methods = {button.text for row in methods().keyboard for button in row}
    assert "👛 Wallet & History" in home
    assert "👥 Refer & Earn" in home
    assert "🎟️ Coupon Rate" in home
    assert "💰 My Balance" not in home
    assert "💰 My Balance" in wallet
    assert "🏠 Main Menu" in wallet
    assert "👥 Refer & Earn" not in wallet
    assert payment_methods == {"bKash", "Nagad", "Rocket", "CellFin", "USDT", "Cancel"}


def test_coupon_rate_uses_live_global_setting():
    class FakeDB:
        def get_setting(self, key, default):
            assert key == "reward_bdt_per_usd"
            return "70"

        def reward_rate_for_user(self, user_id, default_rate):
            assert user_id == 123
            assert default_rate == Decimal("70")
            return default_rate

    settings = SimpleNamespace(reward_bdt_per_usd=60)
    assert coupon_rate_for_user(FakeDB(), settings, 123) == Decimal("70")


def test_credit_and_duplicate_are_atomic(db):
    db.credit_order(payload())
    wallet = db.wallet(123)
    assert Decimal(wallet["available_bdt"]) == Decimal("700.00")
    with pytest.raises(ValueError):
        db.credit_order(payload())
    assert Decimal(db.wallet(123)["available_bdt"]) == Decimal("700.00")


def test_referral_awards_one_bdt_per_verified_usd(db):
    new_user = SimpleNamespace(id=456, username="referred", first_name="Friend")
    assert db.ensure_user(new_user) is True
    assert db.ensure_user(new_user) is False
    assert db.add_referral(123, 456) is True
    assert db.add_referral(123, 456) is False
    assert db.add_referral(456, 456) is False

    first = payload("GPA.456-1", reward="420.00", usd="10.00", purchase_usd="6.00")
    first["user_id"] = 456
    first_reward = db.credit_order(first)["referral_reward"]
    assert first_reward["amount_bdt"] == Decimal("6.00")
    assert Decimal(db.wallet(123)["available_bdt"]) == Decimal("6.00")

    second = payload("GPA.456-2", reward="280.00", usd="10.00", purchase_usd="4.00")
    second["user_id"] = 456
    reward = db.credit_order(second)["referral_reward"]
    assert reward["referrer_id"] == 123
    assert reward["amount_bdt"] == Decimal("4.00")
    assert Decimal(db.wallet(123)["available_bdt"]) == Decimal("10.00")
    summary = db.referral_summary(123)
    assert summary["total"] == 1
    assert summary["qualified"] == 1
    assert summary["pending"] == 0
    assert Decimal(str(summary["earned_bdt"])) == Decimal("10.00")
    assert len(db.referral_members(123)) == 1

    third = payload("GPA.456-3", reward="70.00", usd="1.00", purchase_usd="1.00")
    third["user_id"] = 456
    assert db.credit_order(third)["referral_reward"]["amount_bdt"] == Decimal("1.00")
    assert Decimal(db.wallet(123)["available_bdt"]) == Decimal("11.00")


def test_referral_reward_offsets_referrer_debt(db):
    referred = SimpleNamespace(id=789, username="friend2", first_name="Friend")
    db.ensure_user(referred)
    assert db.add_referral(123, 789)
    with db.connect() as c:
        c.execute("UPDATE wallets SET chargeback_debt_bdt='4.00' WHERE user_id=123")
    order = payload("GPA.789-1", reward="700.00", usd="10.00")
    order["user_id"] = 789

    award = db.credit_order(order)["referral_reward"]
    wallet = db.wallet(123)
    assert award["debt_offset_bdt"] == Decimal("4.00")
    assert Decimal(wallet["available_bdt"]) == Decimal("6.00")
    assert Decimal(wallet["chargeback_debt_bdt"]) == Decimal("0.00")


def test_withdrawal_lock_and_decision(db):
    db.credit_order(payload())
    wid = db.create_withdrawal(123, "500", "bKash", "01700000000", "500")
    assert Decimal(db.wallet(123)["available_bdt"]) == Decimal("200.00")
    db.decide(wid, False, "Invalid account")
    wallet = db.wallet(123)
    assert Decimal(wallet["available_bdt"]) == Decimal("700.00")
    assert Decimal(wallet["locked_bdt"]) == Decimal("0.00")


def test_refund_reversal_is_idempotent(db):
    db.credit_order(payload())
    assert db.reconcile_order("GPA.1", "REFUNDED", '{"state":"REFUNDED"}') is True
    assert db.reconcile_order("GPA.1", "REFUNDED", '{"state":"REFUNDED"}') is False
    assert Decimal(db.wallet(123)["available_bdt"]) == Decimal("0.00")
    assert db.orders(123)[0]["status"] == "refunded"


def test_google_order_normalization_without_account_linking():
    client = object.__new__(GooglePlayClient)
    client.get_order = lambda _order_id: {
        "state": "PROCESSED", "total": {"currencyCode": "EUR", "units": "12", "nanos": 500000000},
        "tax": {"currencyCode": "EUR", "units": "2", "nanos": 0},
        "lineItems": [
            {"productId": "coins", "total": {"currencyCode": "EUR", "units": "10", "nanos": 0}, "listingPrice": {"currencyCode": "EUR", "units": "20", "nanos": 0}},
            {"productId": "booster", "total": {"currencyCode": "EUR", "units": "2", "nanos": 500000000}, "listingPrice": {"currencyCode": "EUR", "units": "5", "nanos": 0}},
        ],
    }
    result = client.verify_and_extract("GPA.1")
    assert result["currency_code"] == "EUR"
    assert result["gross_amount"] == Decimal("12.5")
    assert result["reward_basis_amount"] == Decimal("25")
    assert result["reward_basis_source"] == "listing_price"
    assert result["product_id"] == "coins,booster"


def test_reward_uses_exact_product_denomination():
    assert calculate_reward_bdt("10", "70") == Decimal("700.00")
    assert calculate_reward_bdt("4", "70") == Decimal("280.00")
    assert calculate_reward_bdt("0.50", "70") == Decimal("35.00")


def test_product_mapping_is_reward_basis():
    client = object.__new__(GooglePlayClient)
    client.product_value_map = {"coins_10000": Decimal("10")}
    client.get_order = lambda _order_id: {
        "state": "PROCESSED", "total": {"currencyCode": "USD", "nanos": 530000000},
        "lineItems": [{"productId": "coins_10000", "total": {"currencyCode": "USD", "nanos": 530000000}, "listingPrice": {"currencyCode": "USD", "units": "10", "nanos": 510000000}}],
    }
    result = client.verify_and_extract("GPA.2")
    assert result["reward_basis_amount"] == Decimal("10")
    assert result["reward_basis_source"] == "product_mapping"


def test_withdrawal_profile_history_and_payment_proof(db):
    db.credit_order(payload())
    wid = db.create_withdrawal(123, "500", "bKash", "01700000000", "500")
    row = db.withdrawal(wid)
    assert row["username"] == "tester"
    assert row["account_details"] == "01700000000"
    paid = db.decide(wid, True, "Payment completed", "TXN-123", "telegram-file-id")
    assert paid["status"] == "paid"
    saved = db.withdrawal(wid)
    assert saved["proof_file_id"] == "telegram-file-id"
    assert saved["transaction_ref"] == "TXN-123"
    assert db.withdrawals_for_user(123)[0]["status"] == "paid"
    assert db.user_profile(123)["withdrawal_count"] == 1


def test_rejection_reason_is_saved_and_balance_is_restored(db):
    db.credit_order(payload())
    wid = db.create_withdrawal(123, "500", "Nagad", "01800000000", "500")
    db.decide(wid, False, "Incorrect Nagad number")
    saved = db.withdrawal(wid)
    assert saved["status"] == "rejected"
    assert saved["admin_note"] == "Incorrect Nagad number"
    assert Decimal(db.wallet(123)["available_bdt"]) == Decimal("700.00")


def test_reseller_rate_login_saved_payment_and_minimum(db):
    with pytest.raises(ValueError, match="at least 12 characters"):
        db.create_reseller("01700000001", "too-short", "72")
    rid = db.create_reseller("01700000000", "River-Moon-2026!", "72")
    reseller = db.authenticate_reseller("01700000000", "River-Moon-2026!")
    assert reseller["id"] == rid
    assert db.authenticate_reseller("01700000000", "wrong") is None
    db.link_reseller(123, rid)
    assert db.reward_rate_for_user(123, "70") == Decimal("72.00")
    assert db.minimum_withdraw_for_user(123, "500") == Decimal("1000.00")
    db.set_payment_profile(123, "CellFin", "01900000000")
    assert db.payment_profile(123, "CellFin")["account_details"] == "01900000000"


def test_report_and_leaderboard_include_recent_work(db):
    db.credit_order(payload())
    report = db.report_period(1)
    assert report["verified_orders"] == 1
    assert Decimal(str(report["rewards"])) == Decimal("700")
    assert db.leaderboard(1)[0]["telegram_id"] == 123
    windows = db.purchase_window_counts()
    assert windows == {"last_hour": 1, "last_12_hours": 1, "last_24_hours": 1}


def test_refund_shortfall_becomes_debt_and_future_credit_offsets_it(db):
    db.credit_order(payload())
    wid = db.create_withdrawal(123, "500", "bKash", "01700000000", "500")
    db.decide(wid, True, "Payment completed", "TXN-123", "proof-id")
    assert db.reconcile_order("GPA.1", "REFUNDED") is True
    wallet = db.wallet(123)
    assert Decimal(wallet["available_bdt"]) == Decimal("0.00")
    assert Decimal(wallet["chargeback_debt_bdt"]) == Decimal("500.00")

    result = db.credit_order(payload(order_id="GPA.2", reward="700.00"))
    wallet = db.wallet(123)
    assert result["debt_offset_bdt"] == Decimal("500.00")
    assert Decimal(wallet["chargeback_debt_bdt"]) == Decimal("0.00")
    assert Decimal(wallet["available_bdt"]) == Decimal("200.00")
    assert any(row["entry_type"] == "chargeback_offset" for row in db.ledger(123))


def test_withdrawal_request_is_idempotent_and_only_one_pending(db):
    db.credit_order(payload())
    wid = db.create_withdrawal(123, "500", "bKash", "01700000000", "500", request_key="123:message:1")
    repeated = db.create_withdrawal(123, "500", "bKash", "01700000000", "500", request_key="123:message:1")
    assert repeated == wid
    with pytest.raises(ValueError, match="pending withdrawal"):
        db.create_withdrawal(123, "500", "Nagad", "01800000000", "500", request_key="123:message:2")
    assert Decimal(db.wallet(123)["available_bdt"]) == Decimal("200.00")


def test_pending_withdrawal_rejection_settles_refund_debt(db):
    db.credit_order(payload())
    wid = db.create_withdrawal(123, "500", "bKash", "01700000000", "500")
    db.reconcile_order("GPA.1", "REFUNDED")
    with pytest.raises(ValueError, match="adjustment remains unresolved"):
        db.decide(wid, True, "Payment completed", "TXN-123", "proof-id")

    rejected = db.decide(wid, False, "Refund adjustment", "")
    wallet = db.wallet(123)
    assert rejected["status"] == "rejected"
    assert Decimal(wallet["available_bdt"]) == Decimal("0.00")
    assert Decimal(wallet["locked_bdt"]) == Decimal("0.00")
    assert Decimal(wallet["chargeback_debt_bdt"]) == Decimal("0.00")
    assert any(row["entry_type"] == "chargeback_offset" for row in db.ledger(123))


def test_payment_destination_validation_and_masking():
    assert valid_destination("bKash", "+8801712345678")
    assert valid_destination("Nagad", "01812345678")
    assert valid_destination("CellFin", "01912345678")
    assert valid_destination("USDT:Avalanche C-Chain", "0x" + "a" * 40)
    assert valid_destination("USDT:BNB Smart Chain (BEP20)", "0x" + "b" * 40)
    assert valid_destination("USDT:Solana", "1" * 32)
    assert valid_destination("USDT:Tron (TRC20)", "T" + "1" * 33)
    assert not valid_destination("bKash", "123")
    assert not valid_destination("USDT:Solana", "not-a-wallet")
    assert mask_details("01700000000") == "*******0000"


def test_database_file_permissions_are_private(db):
    mode = stat.S_IMODE(os.stat(db.path).st_mode)
    assert mode == 0o600


def test_google_play_rejects_non_finite_amounts():
    with pytest.raises(ValueError, match="non-finite"):
        GooglePlayClient.money({"currencyCode": "USD", "units": "Infinity", "nanos": 0})


def test_financial_configuration_rejects_infinity(monkeypatch):
    monkeypatch.delenv("TEST_REWARD_RATE", raising=False)
    with pytest.raises(RuntimeError, match="greater than zero"):
        _decimal_env("TEST_REWARD_RATE", "Infinity")


def test_fx_provider_requires_usd_base_and_fresh_rate(monkeypatch):
    import asyncio
    import time

    class Response:
        def __init__(self, payload):
            self.payload = payload
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return None
        def raise_for_status(self):
            return None
        async def json(self):
            return self.payload

    class Session:
        def __init__(self, payload):
            self.payload = payload
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return None
        def get(self, *args, **kwargs):
            return Response(self.payload)

    payload = {"result": "success", "base_code": "USD", "time_last_update_unix": int(time.time()), "rates": {"BDT": 122.5}}
    monkeypatch.setattr("app.services.fx.aiohttp.ClientSession", lambda **kwargs: Session(payload))
    service = FXService("https://fx.example/rates")
    rate, source, _ = asyncio.run(service.usd_to_currency_rate("BDT"))
    assert rate == Decimal("122.5")
    assert "open.er-api.com" in source

    payload["base_code"] = "EUR"
    service = FXService("https://fx.example/rates")
    with pytest.raises(ValueError, match="unavailable"):
        asyncio.run(service.usd_to_currency_rate("BDT"))
