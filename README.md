# Galaxy War Payment Bot

A Python 3.11+ Telegram bot for Google Play GPA Order verification and product-denomination-based BDT rewards. The bot does not link game accounts and does not require or store purchase tokens.

## Business rules

- `coins_10000 = $10 = ৳700`
- `coins_5000 = $5 = ৳350`
- `coins_4000 = $4 = ৳280`
- `coins_3000 = $3 = ৳210`
- `coins_2000 = $2 = ৳140`
- `coins_1000 = $1 = ৳70`
- `coins_500 = $0.50 = ৳35`
- Minimum withdrawal: `৳500`
- Rewards use the configured fixed product denomination. Discounted charged totals remain visible for audit but do not replace the configured product basis.
- Unknown products are rejected for manual review instead of receiving a guessed reward.

## User features

- Automatic registration and BDT wallet.
- Google Play Android Publisher `orders.get` verification by GPA Order ID.
- Duplicate GPA protection, order history, balance, statistics, profile, transaction history, and support.
- Hierarchical home navigation: opening a section replaces the full home keyboard with only that section's submenu; `/home` returns to the home screen.
- Professional English user-facing messages with safe HTML formatting.
- Withdrawal methods currently implemented: bKash, Nagad, Rocket, CellFin, and USDT wallet addresses across supported networks.
- Withdrawal order: select a payment method first, enter the amount, then confirm a saved destination or enter a new one.
- Atomic withdrawal locking and balance restoration on rejection.
- Refund, cancellation, and chargeback reversal through `/reconcile <GPA order id>`.
- Referral program: a new user must join through a personal link. The referrer receives ৳1 for every $1 of the referred user's verified Google Play charged purchase amount. New referral joins notify the referrer immediately, and `/referrals` lists referred users, verified purchase volume, and earned rewards. Repeat referrals/self-referrals are blocked, and referral rewards first offset any existing debt.
- Use **Refer & Earn** or `/referrals` to retrieve the personal invite link and view referred users, purchase volume, and rewards.

## Admin workflow

- `/admin`, `/pending`, `/resend_withdrawal <request_id>`, `/report`, `/users`, `/history <telegram_id>`, `/settings`, `/broadcast`, and `/reconcile <GPA order id>`.
- `/users` shows all registered members with pagination.
- Every withdrawal notification includes copy-friendly amount, payment number/address, username, Telegram ID, method, status, and submission time.
- Inline buttons open the user's live profile, activity/ledger, order/GPA history, and withdrawal/payment history.
- Mark Paid requires a payment-proof photo. The optional photo caption is saved as the transaction reference. The user receives a professional completion message and the proof photo.
- Reject requires a specific reason. The reason is saved in the withdrawal record and sent to the user; the locked amount is released atomically, with any outstanding refund/chargeback debt settled first.
- `/resend_withdrawal <request_id>` retries a saved paid (with proof) or rejected notification if Telegram delivery previously failed; `/pending` remains the source of truth for open requests.
- Proof file IDs, rejection reasons, transaction references, status changes, and ledger entries are retained for audit.

## Deployment

1. Use Ubuntu with Python 3.11 or newer.
2. Create a virtual environment and install the dependencies in `requirements.txt`.
3. Copy `.env.example` to `.env`; explicitly set the BotFather token, your numeric Telegram admin ID, exact Android package name, reward map, and writable database path.
4. Place the Android Publisher service-account JSON in a private `secrets/` directory; grant it only the required Play Console access.
5. Keep `.env`, service-account JSON, SQLite files, logs, and backups private. The application sets restrictive file permissions; do not commit these files.
6. Run `python -m compileall -q app && pytest -q` and verify a non-existent sample GPA ID returns “not found” rather than a permissions error.
7. Start exactly one polling instance per bot token with `python -m app.main`; use persistent storage and a supervisor for production uptime.
8. Create a consistent SQLite backup with `python scripts/backup_db.py`. The script uses SQLite's backup API, integrity-checks the snapshot, and writes it with private permissions. Keep a second copy off-host and periodically test restoration with the bot stopped.

### Render Background Worker

For a 24/7 Render deployment, create a **Background Worker** from this repository. Use `pip install -r requirements.txt` as the build command and `python -m app.main` as the start command (the repository also includes a `Procfile`). Configure the variables from `.env.example` in Render's Environment settings, upload the Google Play service-account JSON as a private secret file at `secrets/service-account.json`, and run exactly one worker instance for each bot token. Do not paste `BOT_TOKEN`, the service-account JSON, `.env`, SQLite database, or logs into GitHub.

## Operations and limitations

The FX service is an external dependency. The bot checks for USD base rates and rejects missing, invalid, or stale rates rather than guessing. The first valid claimant of an eligible GPA Order ID is credited, as required by the current business rules; game-account and purchase-token linking are intentionally not added. A user may have only one pending withdrawal request at a time; a refund/chargeback shortfall is tracked as wallet debt and offsets future rewards before they become withdrawable.

Admins must verify the payout externally before pressing **Mark Paid** and must upload the payment proof. Notification delivery is separate from the database result: check `/pending`, use `/resend_withdrawal <request_id>` for a failed completed/rejected notice, and review the private log. Review Telegram, Google Play, Bangladesh financial, tax, payment-provider, and cash-payout policies before production launch. This code is not a compliance certification or legal advice.

## Privacy and security

The service stores Telegram identifiers and profile names, GPA order and verification data, wallet/ledger/withdrawal history, payout destinations, and Telegram file IDs for payment proofs. SQLite stores payout details without application-level encryption; restrict host access and backups accordingly. Users should never send wallet PINs, banking passwords, OTPs, Google passwords, or purchase tokens. Do not describe saved payout details as encrypted unless encryption is separately implemented and key-managed.

The Telegram support link and payment methods should be reviewed by the operator before public promotion. The current implementation offers AVAX, not USDT; the chain/destination must be checked manually before payout.

## Resellers, rates, and reports

The admin can change the global future-order rate with `/setrate <bdt>`, create reseller accounts through the private admin flow, deactivate them with `/reseller_delete`, and adjust individual reseller rates with `/reseller_rate`. Resellers authenticate with their own phone and a password of at least 12 characters, receive their assigned rate on future Google Play orders, and have a minimum withdrawal of ৳1,000. Existing credited rewards are never recalculated. Do not use a password in a slash-command argument.

Users and resellers may save their own payment destinations from the bot. Supported methods in the current code are bKash, Nagad, Rocket, CellFin, and USDT networks including Tron, Ethereum, BNB Smart Chain, Avalanche C-Chain, Solana, Polygon, Arbitrum One, Optimism, TON, Celo, and Kava. During withdrawal, a saved destination can be accepted or replaced for that request.

`/report`, `/report 7`, and `/report 30` show verified USD work, BDT rewards, requested/paid/rejected/pending withdrawals, verified orders, active users, and a top-user leaderboard for the selected period.
