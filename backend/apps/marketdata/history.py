"""Public historical-candle acquisition with strict normalization and bounded pages."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import HistoricalCandle

BINANCE_KLINES = "https://api.binance.com/api/v3/klines"
BITUNIX_KLINES = "https://openapi.bitunix.com/api/spot/v1/market/kline/history"
NOBITEX_KLINES = "https://apiv2.nobitex.ir/market/udf/history"
BITUNIX_INTERVALS = {"1m": "1", "5m": "5", "15m": "15", "1h": "60", "4h": "240", "1d": "D"}
NOBITEX_INTERVALS = BITUNIX_INTERVALS
INTERVAL_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


class PublicJsonTransport:
    def request(self, method, url, timeout=15):
        request = Request(
            url,
            method=method,
            headers={"Accept": "application/json", "User-Agent": "CryptoSniper/0.22"},
        )
        try:
            with urlopen(request, timeout=timeout) as response:  # noqa: S310
                return json.loads(response.read())
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as error:
            raise ValidationError("دریافت تاریخچه عمومی بازار ناموفق بود.") from error


def _decimal(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValidationError("داده کندل عدد معتبر ندارد.") from error
    if not number.is_finite() or number < 0:
        raise ValidationError("داده کندل عدد معتبر ندارد.")
    return number


def fetch_bitunix_history(symbol, start, end, *, interval="1h", limit=300, transport=None):
    """Store bounded public candles for the traded Bitunix pair, with source provenance."""
    if interval not in BITUNIX_INTERVALS or start >= end or not 1 <= limit <= 500:
        raise ValidationError("بازه یا تعداد کندل Bitunix معتبر نیست.")
    transport = transport or PublicJsonTransport()
    query = urlencode(
        {
            "symbol": symbol.replace("/", "").upper(),
            "interval": BITUNIX_INTERVALS[interval],
            "endTime": int(end.timestamp()) + 1,
            "limit": limit,
        }
    )
    payload = transport.request("GET", BITUNIX_KLINES + "?" + query, timeout=15)
    if (
        not isinstance(payload, dict)
        or payload.get("code") not in {0, "0"}
        or payload.get("success") is False
        or not isinstance(payload.get("data"), list)
        or len(payload["data"]) > limit
    ):
        raise ValidationError("پاسخ کندل Bitunix معتبر نیست.")
    candles = []
    for item in payload["data"]:
        if not isinstance(item, dict):
            raise ValidationError("ساختار کندل Bitunix معتبر نیست.")
        if (
            item.get("symbol")
            and str(item["symbol"]).replace("/", "").upper() != symbol.replace("/", "").upper()
        ):
            raise ValidationError("نماد کندل با بازار معامله یکسان نیست.")
        try:
            observed = parse_datetime(str(item.get("ts", "")))
        except ValueError as error:
            raise ValidationError("زمان کندل Bitunix معتبر نیست.") from error
        if observed is None or timezone.is_naive(observed):
            raise ValidationError("زمان کندل Bitunix معتبر نیست.")
        if observed < start or observed > end:
            continue
        prices = [_decimal(item.get(key)) for key in ("open", "high", "low", "close")]
        opening, high, low, closing = prices
        if low <= 0 or not (low <= opening <= high and low <= closing <= high):
            raise ValidationError("محدوده قیمت کندل Bitunix معتبر نیست.")
        candles.append(
            HistoricalCandle(
                provider="bitunix_public",
                symbol=symbol.upper(),
                interval=interval,
                open_time=observed,
                close_time=observed + timedelta(milliseconds=INTERVAL_MS[interval]),
                open_price=opening,
                high_price=high,
                low_price=low,
                close_price=closing,
                volume=_decimal(item.get("volume", 0)),
            )
        )
    HistoricalCandle.objects.bulk_create(
        candles,
        update_conflicts=True,
        update_fields=(
            "close_time",
            "open_price",
            "high_price",
            "low_price",
            "close_price",
            "volume",
        ),
        unique_fields=("provider", "symbol", "interval", "open_time"),
    )
    return len(candles)


def fetch_nobitex_history(symbol, start, end, *, interval="1h", limit=300, transport=None):
    """Store bounded OHLC from the traded Nobitex pair, never a Binance proxy."""
    if interval not in NOBITEX_INTERVALS or start >= end or not 1 <= limit <= 500:
        raise ValidationError("بازه یا تعداد کندل نوبیتکس معتبر نیست.")
    transport = transport or PublicJsonTransport()
    query = urlencode(
        {
            "symbol": symbol.replace("/", "").upper(),
            "resolution": NOBITEX_INTERVALS[interval],
            "from": int(start.timestamp()),
            "to": int(end.timestamp()),
            "countback": limit,
        }
    )
    payload = transport.request("GET", NOBITEX_KLINES + "?" + query, timeout=15)
    if not isinstance(payload, dict):
        raise ValidationError("پاسخ کندل نوبیتکس معتبر نیست.")
    if payload.get("s") == "no_data":
        return 0
    keys = ("t", "o", "h", "l", "c", "v")
    if (
        payload.get("s") != "ok"
        or any(not isinstance(payload.get(key), list) for key in keys)
        or len(payload["t"]) > limit
        or any(len(payload[key]) != len(payload["t"]) for key in keys)
    ):
        raise ValidationError("ساختار کندل نوبیتکس معتبر نیست.")
    candles = []
    for timestamp, opening, high, low, closing, volume in zip(
        *(payload[key] for key in keys), strict=True
    ):
        try:
            observed = datetime.fromtimestamp(int(timestamp), tz=UTC)
        except (ValueError, TypeError, OSError, OverflowError) as error:
            raise ValidationError("زمان کندل نوبیتکس معتبر نیست.") from error
        if observed < start or observed > end:
            continue
        opening, high, low, closing, volume = map(_decimal, (opening, high, low, closing, volume))
        if low <= 0 or not (low <= opening <= high and low <= closing <= high):
            raise ValidationError("محدوده قیمت کندل نوبیتکس معتبر نیست.")
        candles.append(
            HistoricalCandle(
                provider="nobitex_public",
                symbol=symbol.upper(),
                interval=interval,
                open_time=observed,
                close_time=observed + timedelta(milliseconds=INTERVAL_MS[interval]),
                open_price=opening,
                high_price=high,
                low_price=low,
                close_price=closing,
                volume=volume,
            )
        )
    HistoricalCandle.objects.bulk_create(
        candles,
        update_conflicts=True,
        update_fields=(
            "close_time",
            "open_price",
            "high_price",
            "low_price",
            "close_price",
            "volume",
        ),
        unique_fields=("provider", "symbol", "interval", "open_time"),
    )
    return len(candles)


def fetch_binance_history(symbol, start, end, *, interval="1h", transport=None, max_pages=20):
    if interval not in INTERVAL_MS or start >= end:
        raise ValidationError("بازه یا interval تاریخچه معتبر نیست.")
    transport = transport or PublicJsonTransport()
    provider_symbol = symbol.replace("/", "").upper()
    cursor = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    rows = []
    for _ in range(max_pages):
        query = urlencode(
            {
                "symbol": provider_symbol,
                "interval": interval,
                "startTime": cursor,
                "endTime": end_ms,
                "limit": 1000,
            }
        )
        payload = transport.request("GET", BINANCE_KLINES + "?" + query, timeout=15)
        if not isinstance(payload, list):
            raise ValidationError("پاسخ تاریخچه بازار معتبر نیست.")
        if not payload:
            break
        for item in payload:
            if not isinstance(item, list) or len(item) < 7:
                raise ValidationError("ساختار کندل بازار معتبر نیست.")
            rows.append(
                HistoricalCandle(
                    provider="binance_public",
                    symbol=symbol.upper(),
                    interval=interval,
                    open_time=datetime.fromtimestamp(int(item[0]) / 1000, tz=UTC),
                    close_time=datetime.fromtimestamp(int(item[6]) / 1000, tz=UTC),
                    open_price=_decimal(item[1]),
                    high_price=_decimal(item[2]),
                    low_price=_decimal(item[3]),
                    close_price=_decimal(item[4]),
                    volume=_decimal(item[5]),
                )
            )
        next_cursor = int(payload[-1][0]) + INTERVAL_MS[interval]
        if next_cursor <= cursor or next_cursor > end_ms or len(payload) < 1000:
            break
        cursor = next_cursor
    HistoricalCandle.objects.bulk_create(
        rows,
        update_conflicts=True,
        update_fields=(
            "close_time",
            "open_price",
            "high_price",
            "low_price",
            "close_price",
            "volume",
        ),
        unique_fields=("provider", "symbol", "interval", "open_time"),
    )
    return len(rows)
