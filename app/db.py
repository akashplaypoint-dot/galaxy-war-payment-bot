import os
import sqlite3
from contextlib import contextmanager
import hashlib
import hmac
import secrets
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

MONEY = Decimal("0.01")
REFERRAL_QUALIFY_USD = Decimal("10.00")
REFERRAL_REWARD_BDT_PER_USD = Decimal("1.00")


class Database:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.init()
        os.chmod(self.path, 0o600)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            yield conn
            if conn.in_transaction:
                conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    def init(self):
        with self.connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS users(
                telegram_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
                joined_at TEXT DEFAULT CURRENT_TIMESTAMP, status TEXT DEFAULT 'active'
            );
            CREATE TABLE IF NOT EXISTS wallets(
                user_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
                available_bdt TEXT NOT NULL DEFAULT '0.00', locked_bdt TEXT NOT NULL DEFAULT '0.00',
                total_earned_bdt TEXT NOT NULL DEFAULT '0.00', total_withdrawn_bdt TEXT NOT NULL DEFAULT '0.00',
                chargeback_debt_bdt TEXT NOT NULL DEFAULT '0.00'
            );
            CREATE TABLE IF NOT EXISTS orders(
                id INTEGER PRIMARY KEY AUTOINCREMENT, gpa_order_id TEXT UNIQUE NOT NULL,
                user_id INTEGER NOT NULL REFERENCES users(telegram_id), package_name TEXT NOT NULL,
                product_id TEXT, product_name TEXT, currency_code TEXT NOT NULL,
                gross_amount TEXT NOT NULL, tax_amount TEXT, usd_amount TEXT NOT NULL,
                purchase_usd_amount TEXT NOT NULL DEFAULT '0.00',
                fx_rate TEXT NOT NULL, fx_source TEXT NOT NULL, fx_fetched_at TEXT NOT NULL,
                reward_bdt TEXT NOT NULL, google_state TEXT, status TEXT NOT NULL DEFAULT 'credited',
                raw_response TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS ledger(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
                order_id TEXT, entry_type TEXT NOT NULL, amount_bdt TEXT NOT NULL,
                note TEXT, idempotency_key TEXT UNIQUE NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS withdrawals(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, amount_bdt TEXT NOT NULL,
                method TEXT NOT NULL, account_details TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                admin_note TEXT, transaction_ref TEXT, proof_file_id TEXT,
                request_key TEXT UNIQUE,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS broadcasts(id INTEGER PRIMARY KEY AUTOINCREMENT, admin_id INTEGER NOT NULL,
                message TEXT NOT NULL, sent_count INTEGER NOT NULL DEFAULT 0, failed_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS reseller_accounts(
                id INTEGER PRIMARY KEY AUTOINCREMENT, phone TEXT UNIQUE NOT NULL, password_hash TEXT,
                rate_bdt TEXT, min_withdraw_bdt TEXT NOT NULL DEFAULT '1000.00',
                status TEXT NOT NULL DEFAULT 'active', created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS payment_profiles(
                user_id INTEGER NOT NULL REFERENCES users(telegram_id), method TEXT NOT NULL,
                account_details TEXT NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(user_id, method)
            );
            CREATE TABLE IF NOT EXISTS referrals(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                referrer_id INTEGER NOT NULL REFERENCES users(telegram_id),
                referred_user_id INTEGER UNIQUE NOT NULL REFERENCES users(telegram_id),
                qualified_usd TEXT NOT NULL DEFAULT '0.00',
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','qualified')),
                reward_bdt TEXT NOT NULL DEFAULT '10.00',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                qualified_at TEXT,
                CHECK(referrer_id != referred_user_id)
            );
            CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_ledger_user ON ledger(user_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_withdrawals_status ON withdrawals(status, created_at);
            CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals(referrer_id, status);
            """)
            columns = {row[1] for row in c.execute("PRAGMA table_info(orders)").fetchall()}
            for name in ("reward_basis_amount", "reward_basis_currency", "reward_basis_source"):
                if name not in columns:
                    c.execute(f"ALTER TABLE orders ADD COLUMN {name} TEXT")
            wallet_columns = {row[1] for row in c.execute("PRAGMA table_info(wallets)").fetchall()}
            if "chargeback_debt_bdt" not in wallet_columns:
                c.execute("ALTER TABLE wallets ADD COLUMN chargeback_debt_bdt TEXT NOT NULL DEFAULT '0.00'")
            withdrawal_columns = {row[1] for row in c.execute("PRAGMA table_info(withdrawals)").fetchall()}
            if "proof_file_id" not in withdrawal_columns:
                c.execute("ALTER TABLE withdrawals ADD COLUMN proof_file_id TEXT")
            if "request_key" not in withdrawal_columns:
                c.execute("ALTER TABLE withdrawals ADD COLUMN request_key TEXT")
            user_columns = {row[1] for row in c.execute("PRAGMA table_info(users)").fetchall()}
            if "reseller_id" not in user_columns:
                c.execute("ALTER TABLE users ADD COLUMN reseller_id INTEGER")
            order_columns = {row[1] for row in c.execute("PRAGMA table_info(orders)").fetchall()}
            if "reward_rate_bdt" not in order_columns:
                c.execute("ALTER TABLE orders ADD COLUMN reward_rate_bdt TEXT")
            if "purchase_usd_amount" not in order_columns:
                c.execute("ALTER TABLE orders ADD COLUMN purchase_usd_amount TEXT NOT NULL DEFAULT '0.00'")
            # Legacy pending referrals used a default reward placeholder of ৳10 but had not been paid.
            c.execute("UPDATE referrals SET reward_bdt='0.00' WHERE status='pending'")

    @staticmethod
    def _money(value) -> Decimal:
        amount = Decimal(str(value))
        if not amount.is_finite():
            raise ValueError("Money values must be finite.")
        return amount.quantize(MONEY, rounding=ROUND_DOWN)

    def ensure_user(self, user):
        with self.connect() as c:
            inserted = c.execute("INSERT OR IGNORE INTO users(telegram_id,username,first_name) VALUES(?,?,?)", (user.id, user.username, user.first_name or "")).rowcount == 1
            c.execute("UPDATE users SET username=?, first_name=? WHERE telegram_id=?", (user.username, user.first_name or "", user.id))
            c.execute("INSERT OR IGNORE INTO wallets(user_id) VALUES(?)", (user.id,))
            return inserted

    def add_referral(self, referrer_id, referred_user_id):
        if int(referrer_id) == int(referred_user_id):
            return False
        with self.connect() as c:
            users = c.execute("SELECT COUNT(*) FROM users WHERE telegram_id IN (?,?)", (referrer_id, referred_user_id)).fetchone()[0]
            if users != 2:
                return False
            cur = c.execute("INSERT OR IGNORE INTO referrals(referrer_id,referred_user_id,reward_bdt) VALUES(?,?,?)", (referrer_id, referred_user_id, "0.00"))
            return cur.rowcount == 1

    def referral_summary(self, referrer_id):
        with self.connect() as c:
            row = c.execute("""SELECT COUNT(*) total,
                COALESCE(SUM(CASE WHEN status='qualified' THEN 1 ELSE 0 END),0) qualified,
                COALESCE(SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END),0) pending,
                COALESCE(SUM(CAST(qualified_usd AS REAL)),0) qualified_usd,
                COALESCE(SUM(CAST(reward_bdt AS REAL)),0) earned_bdt
                FROM referrals WHERE referrer_id=?""", (referrer_id,)).fetchone()
            return dict(row)

    def referral_members(self, referrer_id, limit=50):
        with self.connect() as c:
            return c.execute("""SELECT r.*, u.username, u.first_name, u.joined_at
                FROM referrals r JOIN users u ON u.telegram_id=r.referred_user_id
                WHERE r.referrer_id=? ORDER BY r.created_at DESC LIMIT ?""", (referrer_id, limit)).fetchall()

    def wallet(self, uid):
        with self.connect() as c:
            return c.execute("SELECT * FROM wallets WHERE user_id=?", (uid,)).fetchone()

    def user_profile(self, uid):
        with self.connect() as c:
            return c.execute("""SELECT u.*, w.available_bdt, w.locked_bdt, w.total_earned_bdt, w.total_withdrawn_bdt, w.chargeback_debt_bdt,
                (SELECT COUNT(*) FROM orders o WHERE o.user_id=u.telegram_id) order_count,
                (SELECT COUNT(*) FROM withdrawals x WHERE x.user_id=u.telegram_id) withdrawal_count
                FROM users u LEFT JOIN wallets w ON w.user_id=u.telegram_id WHERE u.telegram_id=?""", (uid,)).fetchone()

    def orders(self, uid, limit=20):
        with self.connect() as c:
            return c.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, limit)).fetchall()

    def ledger(self, uid, limit=30):
        with self.connect() as c:
            return c.execute("SELECT * FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, limit)).fetchall()

    def withdrawals_for_user(self, uid, limit=30):
        with self.connect() as c:
            return c.execute("SELECT * FROM withdrawals WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, limit)).fetchall()

    def credit_order(self, d):
        reward = self._money(d["reward_bdt"])
        if reward <= 0:
            raise ValueError("Reward must be positive.")
        purchase_usd = Decimal(str(d.get("purchase_usd_amount", d["usd_amount"])))
        if not purchase_usd.is_finite() or purchase_usd <= 0:
            raise ValueError("Verified purchase value must be a positive finite USD amount.")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute("SELECT 1 FROM orders WHERE gpa_order_id=?", (d["gpa_order_id"],)).fetchone():
                raise ValueError("This Google Play Order ID has already been submitted.")
            c.execute("""INSERT INTO orders(gpa_order_id,user_id,package_name,product_id,product_name,currency_code,gross_amount,reward_basis_amount,reward_basis_currency,reward_basis_source,tax_amount,usd_amount,purchase_usd_amount,fx_rate,fx_source,fx_fetched_at,reward_bdt,google_state,raw_response)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (d["gpa_order_id"], d["user_id"], d["package_name"], d["product_id"], d["product_name"], d["currency_code"], d["gross_amount"], d.get("reward_basis_amount", d["gross_amount"]), d.get("reward_basis_currency", d["currency_code"]), d.get("reward_basis_source", "charged_total"), d["tax_amount"], d["usd_amount"], str(purchase_usd), d["fx_rate"], d["fx_source"], d["fx_fetched_at"], str(reward), d["google_state"], d["raw_response"]))
            c.execute("UPDATE orders SET reward_rate_bdt=? WHERE gpa_order_id=?", (str(d.get("reward_rate_bdt", "")), d["gpa_order_id"]))
            w = c.execute("SELECT * FROM wallets WHERE user_id=?", (d["user_id"],)).fetchone()
            if not w:
                raise ValueError("User wallet missing; restart with /start.")
            debt = self._money(w["chargeback_debt_bdt"])
            debt_offset = min(reward, debt)
            debt -= debt_offset
            available = self._money(w["available_bdt"]) + reward - debt_offset
            earned = self._money(w["total_earned_bdt"]) + reward
            c.execute("UPDATE wallets SET available_bdt=?, total_earned_bdt=?, chargeback_debt_bdt=? WHERE user_id=?", (str(available), str(earned), str(debt), d["user_id"]))
            c.execute("INSERT INTO ledger(user_id,order_id,entry_type,amount_bdt,note,idempotency_key) VALUES(?,?,?,?,?,?)", (d["user_id"], d["gpa_order_id"], "order_credit", str(reward), f"Google Play {d.get('reward_basis_source', 'charged_total')} reward basis", "order:" + d["gpa_order_id"]))
            if debt_offset:
                c.execute("INSERT INTO ledger(user_id,order_id,entry_type,amount_bdt,note,idempotency_key) VALUES(?,?,?,?,?,?)", (d["user_id"], d["gpa_order_id"], "chargeback_offset", str(-debt_offset), "Order reward applied to prior refunded/charged-back balance", "debt-offset:" + d["gpa_order_id"]))
            referral_reward = None
            referral = c.execute("SELECT * FROM referrals WHERE referred_user_id=?", (d["user_id"],)).fetchone()
            if referral:
                qualifying_total = Decimal(referral["qualified_usd"]) + purchase_usd
                bonus = self._money(purchase_usd * REFERRAL_REWARD_BDT_PER_USD)
                c.execute("UPDATE referrals SET qualified_usd=?, status=?, reward_bdt=CAST(reward_bdt AS REAL)+?, qualified_at=COALESCE(qualified_at, CURRENT_TIMESTAMP) WHERE id=?", (str(qualifying_total), "qualified" if bonus > 0 else referral["status"], str(bonus), referral["id"]))
                if bonus > 0:
                    referrer_wallet = c.execute("SELECT * FROM wallets WHERE user_id=?", (referral["referrer_id"],)).fetchone()
                    if not referrer_wallet:
                        raise ValueError("Referrer wallet missing; manual review required.")
                    bonus_debt_offset = min(bonus, self._money(referrer_wallet["chargeback_debt_bdt"]))
                    new_debt = self._money(referrer_wallet["chargeback_debt_bdt"]) - bonus_debt_offset
                    new_available = self._money(referrer_wallet["available_bdt"]) + bonus - bonus_debt_offset
                    new_earned = self._money(referrer_wallet["total_earned_bdt"]) + bonus
                    c.execute("UPDATE wallets SET available_bdt=?, total_earned_bdt=?, chargeback_debt_bdt=? WHERE user_id=?", (str(new_available), str(new_earned), str(new_debt), referral["referrer_id"]))
                    c.execute("INSERT INTO ledger(user_id,entry_type,amount_bdt,note,idempotency_key) VALUES(?,?,?,?,?)", (referral["referrer_id"], "referral_reward", str(bonus), f"Referral purchase by {d['user_id']} (${purchase_usd})", f"referral-bonus:{referral['id']}:{d['gpa_order_id']}"))
                    if bonus_debt_offset:
                        c.execute("INSERT INTO ledger(user_id,order_id,entry_type,amount_bdt,note,idempotency_key) VALUES(?,?,?,?,?,?)", (referral["referrer_id"], d["gpa_order_id"], "chargeback_offset", str(-bonus_debt_offset), "Referral reward applied to refund/chargeback adjustment", f"referral-offset:{referral['id']}:{d['gpa_order_id']}"))
                    referral_reward = {"referrer_id": referral["referrer_id"], "referred_user_id": d["user_id"], "amount_bdt": bonus, "debt_offset_bdt": bonus_debt_offset, "purchase_usd": purchase_usd}
            c.commit()
            return {"reward_bdt": reward, "debt_offset_bdt": debt_offset, "available_bdt": available, "referral_reward": referral_reward}

    def reconcile_order(self, order_id: str, google_state: str, raw_response: str = ""):
        state = google_state.upper()
        if state not in {"PROCESSED", "CANCELED", "CANCELLED", "REFUNDED", "CHARGEBACK"}:
            return False
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            order = c.execute("SELECT * FROM orders WHERE gpa_order_id=?", (order_id,)).fetchone()
            if not order:
                c.rollback(); return False
            if state == "PROCESSED":
                c.execute("UPDATE orders SET google_state=?, raw_response=?, updated_at=CURRENT_TIMESTAMP WHERE gpa_order_id=?", (state, raw_response, order_id)); c.commit(); return False
            if order["status"] in {"refunded", "chargeback", "canceled"}:
                c.commit(); return False
            amount = self._money(order["reward_bdt"])
            wallet = c.execute("SELECT * FROM wallets WHERE user_id=?", (order["user_id"],)).fetchone()
            current_available = self._money(wallet["available_bdt"])
            current_debt = self._money(wallet["chargeback_debt_bdt"])
            shortfall = max(Decimal("0.00"), amount - current_available)
            available = max(Decimal("0.00"), current_available - amount)
            debt = current_debt + shortfall
            status = "chargeback" if state == "CHARGEBACK" else ("canceled" if state in {"CANCELED", "CANCELLED"} else "refunded")
            c.execute("UPDATE wallets SET available_bdt=?, chargeback_debt_bdt=? WHERE user_id=?", (str(available), str(debt), order["user_id"]))
            c.execute("UPDATE orders SET status=?, google_state=?, raw_response=?, updated_at=CURRENT_TIMESTAMP WHERE gpa_order_id=?", (status, state, raw_response, order_id))
            c.execute("INSERT INTO ledger(user_id,order_id,entry_type,amount_bdt,note,idempotency_key) VALUES(?,?,?,?,?,?)", (order["user_id"], order_id, "order_reversal", str(-amount), f"Google Play {status} reversal", "reversal:" + order_id)); c.commit(); return True

    def create_withdrawal(self, uid, amount, method, details, minimum, request_key=None):
        amount, minimum = self._money(amount), self._money(minimum)
        method, details = method.strip(), details.strip()
        if not details or len(details) > 256: raise ValueError("Account details are required and must be at most 256 characters.")
        if amount <= 0: raise ValueError("Withdrawal amount must be greater than zero.")
        if amount < minimum: raise ValueError(f"Minimum withdrawal {minimum}")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if request_key:
                existing = c.execute("SELECT id FROM withdrawals WHERE request_key=?", (request_key,)).fetchone()
                if existing:
                    c.commit(); return existing[0]
            w = c.execute("SELECT * FROM wallets WHERE user_id=?", (uid,)).fetchone()
            if not w: raise ValueError("Wallet missing; use /start first.")
            if self._money(w["chargeback_debt_bdt"]) > 0:
                raise ValueError("Your account has an unresolved refund/chargeback adjustment; new withdrawals are paused until it is settled.")
            pending = c.execute("SELECT id FROM withdrawals WHERE user_id=? AND status='pending' ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
            if pending:
                raise ValueError(f"You already have pending withdrawal #{pending[0]}; wait for it to be reviewed before submitting another.")
            available = self._money(w["available_bdt"])
            if available < amount: raise ValueError("Your available balance is insufficient.")
            cur = c.execute("INSERT INTO withdrawals(user_id,amount_bdt,method,account_details,request_key) VALUES(?,?,?,?,?)", (uid, str(amount), method, details, request_key))
            locked = self._money(w["locked_bdt"]) + amount
            c.execute("UPDATE wallets SET available_bdt=?, locked_bdt=? WHERE user_id=?", (str(available - amount), str(locked), uid))
            c.execute("INSERT INTO ledger(user_id,entry_type,amount_bdt,note,idempotency_key) VALUES(?,?,?,?,?)", (uid, "withdraw_lock", str(-amount), f"Withdrawal #{cur.lastrowid}", f"withdraw-lock:{cur.lastrowid}")); c.commit(); return cur.lastrowid

    def pending(self):
        with self.connect() as c:
            return c.execute("SELECT w.*,u.username,u.first_name FROM withdrawals w LEFT JOIN users u ON u.telegram_id=w.user_id WHERE w.status='pending' ORDER BY w.id").fetchall()

    def withdrawal(self, wid):
        with self.connect() as c:
            return c.execute("SELECT w.*,u.username,u.first_name FROM withdrawals w LEFT JOIN users u ON u.telegram_id=w.user_id WHERE w.id=?", (wid,)).fetchone()

    def decide(self, wid, paid, note="", transaction_ref="", proof_file_id=None):
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM withdrawals WHERE id=?", (wid,)).fetchone()
            if not row or row["status"] != "pending": raise ValueError("Request already processed or missing.")
            wallet = c.execute("SELECT * FROM wallets WHERE user_id=?", (row["user_id"],)).fetchone()
            amount, locked = self._money(row["amount_bdt"]), self._money(wallet["locked_bdt"])
            if locked < amount: raise ValueError("Wallet lock invariant failed; manual review required.")
            if paid:
                if self._money(wallet["chargeback_debt_bdt"]) > 0:
                    raise ValueError("Cannot mark paid while a refund/chargeback adjustment remains unresolved.")
                c.execute("UPDATE wallets SET locked_bdt=?, total_withdrawn_bdt=? WHERE user_id=?", (str(locked - amount), str(self._money(wallet["total_withdrawn_bdt"]) + amount), row["user_id"]))
                status, entry, ledger_amount = "paid", "withdraw_paid", -amount
            else:
                current_debt = self._money(wallet["chargeback_debt_bdt"])
                debt_offset = min(amount, current_debt)
                debt = current_debt - debt_offset
                available = self._money(wallet["available_bdt"]) + amount - debt_offset
                c.execute("UPDATE wallets SET available_bdt=?, locked_bdt=?, chargeback_debt_bdt=? WHERE user_id=?", (str(available), str(locked - amount), str(debt), row["user_id"]))
                status, entry, ledger_amount = "rejected", "withdraw_unlock", amount
            c.execute("UPDATE withdrawals SET status=?, admin_note=?, transaction_ref=?, proof_file_id=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (status, note[:500], transaction_ref[:200], proof_file_id, wid))
            c.execute("INSERT INTO ledger(user_id,entry_type,amount_bdt,note,idempotency_key) VALUES(?,?,?,?,?)", (row["user_id"], entry, str(ledger_amount), note, f"withdraw-{status}:{wid}"))
            if not paid and debt_offset:
                c.execute("INSERT INTO ledger(user_id,entry_type,amount_bdt,note,idempotency_key) VALUES(?,?,?,?,?)", (row["user_id"], "chargeback_offset", str(-debt_offset), "Released withdrawal funds applied to refund/chargeback adjustment", f"withdraw-debt-offset:{wid}"))
            c.commit()
            return dict(row) | {"status": status, "admin_note": note, "transaction_ref": transaction_ref, "proof_file_id": proof_file_id}

    def member_list(self, offset=0, limit=20):
        with self.connect() as c:
            return c.execute("SELECT * FROM users ORDER BY joined_at DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()

    def member_count(self):
        with self.connect() as c:
            return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def counts(self):
        with self.connect() as c:
            return c.execute("SELECT (SELECT COUNT(*) FROM users) users,(SELECT COUNT(*) FROM orders WHERE status='credited') orders,(SELECT COUNT(*) FROM withdrawals WHERE status='pending') pending,(SELECT COALESCE(SUM(CAST(reward_bdt AS REAL)),0) FROM orders WHERE status='credited') credited_bdt").fetchone()

    def purchase_window_counts(self):
        with self.connect() as c:
            row = c.execute("""SELECT
                (SELECT COUNT(*) FROM orders WHERE status='credited' AND created_at >= datetime('now', '-1 hour')) last_hour,
                (SELECT COUNT(*) FROM orders WHERE status='credited' AND created_at >= datetime('now', '-12 hours')) last_12_hours,
                (SELECT COUNT(*) FROM orders WHERE status='credited' AND created_at >= datetime('now', '-24 hours')) last_24_hours
            """).fetchone()
            return dict(row)

    def reports(self):
        with self.connect() as c:
            return c.execute("SELECT COUNT(*) users, (SELECT COUNT(*) FROM orders WHERE status='credited') credited_orders, (SELECT COUNT(*) FROM orders WHERE status IN ('refunded','chargeback','canceled')) reversed_orders, (SELECT COALESCE(SUM(CAST(amount_bdt AS REAL)),0) FROM withdrawals WHERE status='paid') paid_withdrawals, (SELECT COUNT(*) FROM withdrawals WHERE status='pending') pending_withdrawals FROM users").fetchone()

    def recent_users(self, limit=20):
        return self.member_list(0, limit)

    def all_active_user_ids(self):
        with self.connect() as c:
            return [r[0] for r in c.execute("SELECT telegram_id FROM users WHERE status='active'").fetchall()]

    def record_broadcast(self, admin_id, message, sent, failed):
        with self.connect() as c:
            cur = c.execute("INSERT INTO broadcasts(admin_id,message,sent_count,failed_count) VALUES(?,?,?,?)", (admin_id, message, sent, failed)); return cur.lastrowid

    def get_setting(self, key, default=None):
        with self.connect() as c:
            row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone(); return row[0] if row else default

    def set_setting(self, key, value):
        with self.connect() as c:
            c.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP", (key, str(value)))

    @staticmethod
    def _password_hash(password):
        salt = secrets.token_bytes(16)
        rounds = 310000
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
        return f"pbkdf2_sha256${rounds}${salt.hex()}${digest.hex()}"

    @staticmethod
    def _password_matches(password, encoded):
        try:
            _, rounds, salt_hex, digest_hex = encoded.split("$", 3)
            digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(rounds))
            return hmac.compare_digest(digest.hex(), digest_hex)
        except Exception:
            return False

    def create_reseller(self, phone, password, rate_bdt):
        phone = phone.strip(); rate = self._money(rate_bdt)
        if not phone or len(password) < 12 or rate <= 0:
            raise ValueError("Phone, a password of at least 12 characters, and a positive rate are required.")
        with self.connect() as c:
            cur = c.execute("INSERT INTO reseller_accounts(phone,password_hash,rate_bdt) VALUES(?,?,?)", (phone, self._password_hash(password), str(rate)))
            return cur.lastrowid

    def delete_reseller(self, phone):
        with self.connect() as c:
            row = c.execute("SELECT id FROM reseller_accounts WHERE phone=?", (phone.strip(),)).fetchone()
            if not row: raise ValueError("Reseller not found.")
            c.execute("UPDATE reseller_accounts SET status='inactive', password_hash=NULL, updated_at=CURRENT_TIMESTAMP WHERE phone=?", (phone.strip(),))
            c.execute("UPDATE users SET reseller_id=NULL WHERE reseller_id=?", (row[0],))

    def update_reseller_rate(self, phone, rate_bdt):
        rate = self._money(rate_bdt)
        if rate <= 0: raise ValueError("Rate must be positive.")
        with self.connect() as c:
            cur = c.execute("UPDATE reseller_accounts SET rate_bdt=?, updated_at=CURRENT_TIMESTAMP WHERE phone=? AND status='active'", (str(rate), phone.strip()))
            if cur.rowcount == 0: raise ValueError("Active reseller not found.")

    def resellers(self):
        with self.connect() as c:
            return c.execute("SELECT * FROM reseller_accounts ORDER BY id DESC").fetchall()

    def authenticate_reseller(self, phone, password):
        with self.connect() as c:
            row = c.execute("SELECT * FROM reseller_accounts WHERE phone=? AND status='active'", (phone.strip(),)).fetchone()
            if not row or not row["password_hash"] or not self._password_matches(password, row["password_hash"]):
                return None
            return row

    def link_reseller(self, user_id, reseller_id):
        with self.connect() as c:
            c.execute("UPDATE users SET reseller_id=? WHERE telegram_id=?", (reseller_id, user_id))

    def reseller_for_user(self, user_id):
        with self.connect() as c:
            return c.execute("SELECT r.* FROM users u JOIN reseller_accounts r ON r.id=u.reseller_id WHERE u.telegram_id=? AND r.status='active'", (user_id,)).fetchone()

    def set_payment_profile(self, user_id, method, details):
        details = details.strip()
        if not details or len(details) > 256: raise ValueError("Payment details must be 1 to 256 characters.")
        with self.connect() as c:
            c.execute("INSERT INTO payment_profiles(user_id,method,account_details,updated_at) VALUES(?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(user_id,method) DO UPDATE SET account_details=excluded.account_details, updated_at=CURRENT_TIMESTAMP", (user_id, method, details))

    def payment_profile(self, user_id, method):
        with self.connect() as c:
            return c.execute("SELECT * FROM payment_profiles WHERE user_id=? AND method=?", (user_id, method)).fetchone()

    def payment_profiles(self, user_id):
        with self.connect() as c:
            return c.execute("SELECT * FROM payment_profiles WHERE user_id=? ORDER BY method", (user_id,)).fetchall()

    def reward_rate_for_user(self, user_id, default_rate):
        row = self.reseller_for_user(user_id)
        return Decimal(row["rate_bdt"]) if row and row["rate_bdt"] else Decimal(str(default_rate))

    def minimum_withdraw_for_user(self, user_id, default_minimum):
        row = self.reseller_for_user(user_id)
        return Decimal(row["min_withdraw_bdt"]) if row else Decimal(str(default_minimum))

    def report_period(self, days):
        with self.connect() as c:
            since = f"-{int(days) - 1} days"
            return c.execute("""SELECT
                (SELECT COUNT(*) FROM orders WHERE status='credited' AND created_at >= datetime('now', ?)) verified_orders,
                (SELECT COALESCE(SUM(CAST(usd_amount AS REAL)),0) FROM orders WHERE status='credited' AND created_at >= datetime('now', ?)) usd_work,
                (SELECT COALESCE(SUM(CAST(reward_bdt AS REAL)),0) FROM orders WHERE status='credited' AND created_at >= datetime('now', ?)) rewards,
                (SELECT COALESCE(SUM(CAST(amount_bdt AS REAL)),0) FROM withdrawals WHERE created_at >= datetime('now', ?)) requested,
                (SELECT COALESCE(SUM(CAST(amount_bdt AS REAL)),0) FROM withdrawals WHERE status='paid' AND updated_at >= datetime('now', ?)) paid,
                (SELECT COALESCE(SUM(CAST(amount_bdt AS REAL)),0) FROM withdrawals WHERE status='rejected' AND updated_at >= datetime('now', ?)) rejected,
                (SELECT COALESCE(SUM(CAST(amount_bdt AS REAL)),0) FROM withdrawals WHERE status='pending' AND created_at >= datetime('now', ?)) pending,
                (SELECT COUNT(DISTINCT user_id) FROM ledger WHERE created_at >= datetime('now', ?)) active_users
            """, (since,) * 8).fetchone()

    def leaderboard(self, days, limit=10):
        since = f"-{int(days) - 1} days"
        with self.connect() as c:
            return c.execute("""SELECT u.telegram_id,u.username,u.first_name,
                COUNT(o.id) order_count, COALESCE(SUM(CAST(o.usd_amount AS REAL)),0) usd_work,
                COALESCE(SUM(CAST(o.reward_bdt AS REAL)),0) reward_bdt,
                COALESCE((SELECT SUM(CAST(w.amount_bdt AS REAL)) FROM withdrawals w WHERE w.user_id=u.telegram_id AND w.status='paid' AND w.updated_at >= datetime('now', ?)),0) paid_bdt
                FROM users u LEFT JOIN orders o ON o.user_id=u.telegram_id AND o.status='credited' AND o.created_at >= datetime('now', ?)
                GROUP BY u.telegram_id ORDER BY order_count DESC, reward_bdt DESC LIMIT ?""", (since, since, limit)).fetchall()
