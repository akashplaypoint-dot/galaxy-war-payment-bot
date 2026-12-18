# Galaxy War Payment Bot

A Python 3.11+ Telegram bot for verifying Google Play GPA Order IDs through the Android Publisher API and crediting configurable BDT wallet rewards. The implementation does not link purchases to game accounts and does not request or store Google Play purchase tokens.

This repository contains a runnable polling bot (not a website or Android app). The entry point is `python -m app.main`; there is no webhook server, container definition, or CI workflow in the repository.

## Features

- Telegram private-chat registration, wallet, order history, statistics, profile, transaction ledger, help/rules/privacy messages, support link, and home navigation.
- Google Play `orders.get` verification of submitted GPA Order IDs, processed-order checks, duplicate-order protection, and product-denomination-based reward calculation. Unknown products are rejected rather than assigned an inferred reward.
- Default product map and rates: `coins_10000` = $10, `coins_5000` = $5, `coins_4000` = $4, `coins_3000` = $3, `coins_2000` = $2, `coins_1000` = $1, `coins_500` = $0.50. At the default rate of ৳70/USD these map to ৳700, ৳350, ৳280, ৳210, ৳140, ৳70, and ৳35 respectively. These are configurable; existing credited rewards are not recalculated when rates change.
- USD conversion for purchases charged in other currencies using the configured FX endpoint. Missing, invalid, or stale rates fail closed rather than being guessed.
- Wallet withdrawal requests using bKash, Nagad, Rocket, CellFin, or USDT addresses on the networks listed in the bot. Requests lock available funds; admins can mark them paid with a proof photo or reject them with a reason. A user can have only one pending withdrawal at a time.
- Referral links and rewards: eligible verified referred purchases award the referrer ৳1 per USD of charged purchase value. Referral awards and future user rewards offset outstanding refund/chargeback debt.
- Admin/reseller operations: withdrawal queue and decision notices, reports, user/order/history views, broadcasts, order reconciliation, reseller accounts, and configurable global/per-reseller reward rates. See **Commands and roles** below; admin commands are private to the configured admin.

## Requirements

- Python 3.11 or newer.
- A Telegram bot token from BotFather and the administrator's positive numeric Telegram user ID.
- A Google Play Android Publisher service-account JSON file with appropriate access to the relevant Play Console application and Android Publisher API enabled.
- An exact Android package name and product IDs matching the app's Google Play configuration. The checked-in defaults in `.env.example` should be confirmed by the operator.
- Network access to Telegram, Google APIs, and the configured exchange-rate API. The FX service is external and may be unavailable.
- A persistent, writable filesystem for SQLite and logs. Run exactly one polling process for each bot token; do not start multiple workers against the same token/database.

Dependencies are declared in `requirements.txt` (aiogram 3, python-dotenv, Google API/auth libraries, aiohttp, and pytest). Dependencies are version-ranged, not fully lock-pinned.

## Installation and configuration

Run these commands from the repository root on Linux/macOS:

```sh
python3 --version
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env
mkdir -p secrets data
```

On Windows, create/activate the virtual environment with the platform's Python `venv` activation command; the remaining `python` and `pip` commands are the same.

Edit `.env` locally. Replace the token and numeric admin ID placeholders, verify `PACKAGE_NAME`, and review the support and required-membership chat details before launch. `ADMIN_ID` must be a positive Telegram numeric ID. The bot uses `REQUIRED_CHAT` and `REQUIRED_CHAT_URL` for the join gate; make sure the bot can check membership in that chat. The service-account path defaults to `secrets/service-account.json`; place the credential file there securely, or set `GOOGLE_SERVICE_ACCOUNT_FILE` to another private path. Grant the service account only necessary Play Console permissions. Never commit or paste credentials into issues, chat logs, or source.

Supported environment variables (defaults are from `.env.example` / `app/config.py`):

| Variable | Purpose |
| --- | --- |
| `BOT_TOKEN` | Required Telegram bot token. |
| `ADMIN_ID` | Required positive numeric Telegram admin ID. |
| `PACKAGE_NAME` | Required Google Play/Android package name. |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | Google service-account JSON path; default `secrets/service-account.json`. |
| `DATABASE_PATH` | SQLite file path; default `data/galaxy_war.sqlite3`. Relative paths resolve from the process working directory. |
| `REWARD_BDT_PER_USD` | Positive BDT reward rate per USD; default `70`. Applies to future rewards. |
| `MIN_WITHDRAW_BDT` | Positive minimum withdrawal in BDT; default `500`. |
| `PRODUCT_VALUE_MAP` | Comma-separated `product_id:usd_value` pairs; default map is listed above. Each value must be a positive decimal. Ensure every eligible product ID is mapped. |
| `SUPPORT_URL` | User-facing support link. |
| `REQUIRED_CHAT` / `REQUIRED_CHAT_URL` | Telegram chat checked for required membership and its join link. |
| `FX_API_URL` | FX endpoint; default `https://open.er-api.com/v6/latest/USD`. |
| `FX_CACHE_MINUTES` | Positive integer cache duration; default `60`. |
| `RECONCILE_LIMIT` | Positive integer limit used by order reconciliation; default `100`. |

The bot loads `.env` from the current working directory through `python-dotenv`. Preserve `.env`, service-account JSON, SQLite files, logs, and backups as private operational data. `.gitignore` excludes the standard local locations; verify `git status` before committing.

## Run locally and verify

Start the long-running Telegram polling process from the repository root:

```sh
python -m app.main
```

Stop it with Ctrl+C or your process supervisor. The app creates `logs/bot.log` and the database path as needed, with restrictive permissions on local files/directories. Keep the process working directory stable because relative database and log paths are based on it.

Run the repository's syntax and test checks:

```sh
python -m compileall -q app
pytest -q
```

The tests cover core database, reward, referral, withdrawal, destination-validation, and order-normalization behavior without contacting Telegram or Google Play. Before production, perform a controlled end-to-end check with credentials and a test order/account appropriate to the operator. Run `PYTHONPATH=. python scripts/check_order.py <GPA_ORDER_ID>` from the repository root to use the configured Google Play credentials. It prints order details, including the provider response; treat its output as private and do not use it with a real order in public logs.

## Admin and user commands

The bot registers `/start`, `/home`, `/referrals`, `/help`, `/rules`, `/privacy`, and `/cancel` for users. Admin-only commands are registered in the configured admin's private chat and include `/admin`, `/live`, `/pending`, `/resend_withdrawal <request_id>`, `/report [days]`, `/setrate <bdt>`, `/reseller_add`, `/reseller_delete`, `/reseller_rate`, `/resellers`, `/users`, `/history <telegram_id>`, `/settings`, `/broadcast`, and `/reconcile <GPA order id>`. Some admin flows continue interactively after invoking a command. Do not put reseller passwords in slash-command arguments.

Admins must verify payouts outside the bot before marking requests paid and attach the required payment-proof photo. `/pending` and the database are the source of truth if Telegram notification delivery fails; `/resend_withdrawal` retries saved completed/rejected notifications. Reconcile commands use Google Play order state to record cancellation, refund, or chargeback effects. Review generated reports, payout destinations, and order records as financial data.

## Build, deployment, and backups

There is no separate compile/build bundle. `python -m compileall -q app` is a syntax check; `pytest -q` runs tests. The repository's `Procfile` declares a worker process as `python -m app.main`, confirming that this is a background polling worker rather than a web service.

For a host or platform that supports persistent background workers, install dependencies with `pip install -r requirements.txt`, configure the environment variables above, make the service-account JSON available as a private file, and use `python -m app.main` (or the checked-in Procfile worker command) as the start command. Configure exactly one running worker per bot token and attach durable storage for the SQLite database; ephemeral filesystems are unsuitable for production data. A Render Background Worker can use the same commands and persistent-disk considerations, but no platform-specific deployment configuration is checked into this repository. Confirm the provider's secret-file path and mount semantics rather than assuming a relative path.

Create a consistent SQLite snapshot with:

```sh
python scripts/backup_db.py
```

The script reads `DATABASE_PATH` from `.env` (or uses its default), writes backups to a sibling `backups` directory by default, uses SQLite's backup API, checks database integrity, and applies restrictive local permissions. Optional CLI overrides are `--database PATH` and `--backup-dir PATH`. Store backups off-host securely and periodically test restore procedures with the bot stopped. The backup includes wallet, order, withdrawal, and payout-destination data.

## Limitations and security

- The bot uses Telegram long polling; a webhook deployment is not implemented. Do not run more than one polling process for a token.
- It verifies Google Play order data but does not prove which game account made the purchase, bind a GPA order to a game account, or use purchase tokens. The first valid claimant of a GPA ID is protected from later duplicate credit, not matched to an in-game identity.
- FX conversion depends on the configured external service and rejects stale or invalid rates. Rate/product configuration changes affect future credit; they do not recalculate old ledger entries.
- SQLite has no application-level encryption. The database stores Telegram/profile identifiers, GPA and transaction history, wallet balances, withdrawal destinations, admin notes, and Telegram payment-proof file IDs. Restrict access to the host, environment, logs, and backups.
- A refund/chargeback after funds have been withdrawn can create a wallet debt that offsets future earnings and may pause withdrawals. Payment settlement itself is external; the bot does not send money or verify a bank/crypto transfer.
- Telegram, Google Play, FX, hosting, and payout-provider availability/policies are external dependencies. Operators must assess applicable platform, financial, tax, privacy, and payment requirements before launch. This project is not compliance certification or legal advice.

## Contributing

No contribution guide, CI workflow, or formal release process is currently included. For changes, keep credentials and real financial/user data out of commits, run `python -m compileall -q app` and `pytest -q`, and describe changes and validation in the pull request. Please do not include real bot tokens, service-account files, database snapshots, or production logs.
