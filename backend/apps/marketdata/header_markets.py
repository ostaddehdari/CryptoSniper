"""Independent public header quotes; browser reads shared cache only."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.utils import timezone

from apps.exchanges.adapters import AdapterError, get_adapter
from apps.exchanges.spot_base import JsonHttpTransport, decimal, observed_at, provider_symbol

PAIRS = ("BTC/USDT", "ETH/USDT")
PROVIDERS = ("nobitex", "bitunix", "lbank")
MAX_AGE = 25
RETAIN_SECONDS = 300
PREFIX = "marketdata:v3:header:"


def _key(code, symbol):
    return PREFIX + code + ":" + symbol


def _publish(code, symbol, price, seen, timestamp_source):
    now = timezone.now()
    if timezone.is_naive(seen) or not -5 <= (now - seen).total_seconds() <= MAX_AGE:
        raise ValueError("header_ticker_stale")
    price = decimal(price)
    key = _key(code, symbol)
    old = cache.get(key)
    if old and datetime.fromisoformat(old["observed_at"]) > seen:
        return
    change = None
    if old:
        previous = decimal(old["price"])
        change = str((price - previous) / previous * Decimal("100"))
    cache.set(
        key,
        {
            "provider": code,
            "symbol": symbol,
            "price": str(price),
            "unit": "IRT (تومان)" if symbol == "USDT/IRT" else "USDT",
            "observed_at": seen.isoformat(),
            "timestamp_source": timestamp_source,
            "change_percent": change,
            "change_basis": "previous_observation",
        },
        RETAIN_SECONDS,
    )


def _fetch_pair(code, symbol):
    adapter = get_adapter(code, credentials={}, environment="paper")
    ticker = adapter.fetch_ticker(symbol)
    if ticker.symbol != symbol:
        raise ValueError("header_symbol_mismatch")
    price = ticker.price / Decimal("10") if symbol == "USDT/IRT" else ticker.price
    _publish(
        code,
        symbol,
        price,
        ticker.observed_at,
        "provider" if ticker.provider_timestamp_verified else "local_observation",
    )


def _fetch_lbank():
    # V3 public market data does not use an account or permission token.
    payload = JsonHttpTransport().request(
        "POST",
        "https://openapi.lbank.com/api/v3/market/tickers",
        headers={"Content-Type": "application/json", "ex-timestamp": str(time.time_ns())},
        body=json.dumps({"category": "spot", "symbols": ["BTCUSDT", "ETHUSDT"]}),
        timeout=8,
    )
    if not isinstance(payload, dict) or payload.get("code") != 200:
        raise ValueError("lbank_v3_public_unavailable")
    rows = payload.get("data", {}).get("list")
    if not isinstance(rows, list) or len(rows) > 2:
        raise ValueError("lbank_v3_public_rows_invalid")
    by_symbol = {}
    for row in rows:
        symbol = provider_symbol(row.get("symbol"))
        if symbol in by_symbol or symbol not in {"BTCUSDT", "ETHUSDT"}:
            raise ValueError("lbank_v3_symbol_invalid")
        by_symbol[symbol] = row
    published = set()
    for pair in PAIRS:
        row = by_symbol.get(provider_symbol(pair))
        if row and row.get("ts"):
            try:
                _publish("lbank", pair, row["lastPrice"], observed_at(row["ts"]), "provider")
                published.add(pair)
            except (AdapterError, ValueError, TypeError, KeyError, InvalidOperation):
                continue
    return published


def _refresh_lbank():
    # A V3 outage or incomplete response must not block independent V2 public reads.
    errors = (AdapterError, ValueError, TypeError, KeyError, AttributeError, InvalidOperation)
    try:
        published = _fetch_lbank()
    except errors:
        published = set()
    missing = [pair for pair in PAIRS if pair not in published]

    def fallback(pair):
        try:
            _fetch_pair("lbank", pair)
            return True
        except errors:
            return False

    if missing:
        with ThreadPoolExecutor(max_workers=2) as pool:
            count = sum(pool.map(fallback, missing))
        if not published and not count:
            raise ValueError("lbank_public_unavailable")
    return 1


def refresh_header_markets():
    """One bounded refresh shared by all users. Never make private provider calls."""
    if not cache.add(PREFIX + "lock", 1, timeout=45):
        return 0

    def run(item):
        code, symbol = item
        backoff = PREFIX + "backoff:" + code + ":" + symbol
        if cache.get(backoff):
            return 0
        try:
            if code == "lbank":
                _refresh_lbank()
            else:
                _fetch_pair(code, symbol)
            return 1
        except (AdapterError, ValueError, TypeError, KeyError, AttributeError, InvalidOperation):
            cache.set(backoff, True, 15)
            return 0

    jobs = [(code, pair) for code in ("nobitex", "bitunix") for pair in PAIRS]
    jobs += [("nobitex", "USDT/IRT"), ("lbank", "batch")]
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            return sum(pool.map(run, jobs))
    finally:
        cache.delete(PREFIX + "lock")


def header_snapshot(now=None):
    now = now or timezone.now()

    def read(code, symbol):
        row = cache.get(_key(code, symbol))
        if row:
            try:
                age = (now - datetime.fromisoformat(row["observed_at"])).total_seconds()
                if -5 <= age <= RETAIN_SECONDS:
                    return {**row, "stale": age > MAX_AGE, "age_seconds": max(0, int(age))}
            except (KeyError, ValueError, TypeError):
                pass
        return {"provider": code, "symbol": symbol, "price": None, "stale": True}

    cards = {code: {pair: read(code, pair) for pair in PAIRS} for code in PROVIDERS}
    toman = read("nobitex", "USDT/IRT")
    rows = [row for card in cards.values() for row in card.values()] + [toman]
    return {
        "markets": cards,
        "toman": toman,
        "usdt_toman": toman["price"],
        "stale": any(row["stale"] for row in rows),
        "unavailable": any(row["price"] is None for row in rows),
        "display_only": True,
    }
