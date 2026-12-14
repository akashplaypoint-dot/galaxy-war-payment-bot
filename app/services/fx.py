import time
import asyncio
import time
from datetime import datetime, timezone
from decimal import Decimal
import aiohttp


class FXService:
    def __init__(self, url: str, cache_minutes: int = 60):
        self.url = url
        self.cache_seconds = cache_minutes * 60
        self._cache = {}
        self._lock = asyncio.Lock()

    async def usd_to_currency_rate(self, currency: str):
        currency = currency.upper()
        if currency == "USD":
            return Decimal("1"), "USD base", datetime.now(timezone.utc).isoformat()
        cached = self._cache.get(currency)
        if cached and time.monotonic() - cached[0] < self.cache_seconds:
            return cached[1], cached[2], cached[3]
        async with self._lock:
            cached = self._cache.get(currency)
            if cached and time.monotonic() - cached[0] < self.cache_seconds:
                return cached[1], cached[2], cached[3]
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                async with session.get(self.url, headers={"Accept": "application/json"}) as response:
                    response.raise_for_status()
                    data = await response.json()
            if data.get("result") != "success" or data.get("base_code") != "USD":
                raise ValueError(f"FX rate unavailable for {currency}; manual review needed.")
            updated_unix = data.get("time_last_update_unix")
            try:
                updated_unix = int(updated_unix)
            except (TypeError, ValueError) as exc:
                raise ValueError("FX provider did not return a valid update time.") from exc
            age_seconds = time.time() - updated_unix
            if age_seconds < -300 or age_seconds > 72 * 60 * 60:
                raise ValueError("FX provider rate is stale or has a future timestamp; manual review needed.")
            raw_rate = (data.get("rates") or {}).get(currency)
            if raw_rate is None:
                raise ValueError(f"FX rate unavailable for {currency}; manual review needed.")
            rate = Decimal(str(raw_rate))
            if not rate.is_finite() or rate <= 0:
                raise ValueError(f"Invalid FX rate for {currency}.")
            source = f"open.er-api.com:{data.get('time_last_update_utc', updated_unix)}"
            stamp = datetime.now(timezone.utc).isoformat()
            self._cache[currency] = (time.monotonic(), rate, source, stamp)
            return rate, source, stamp
