"""Public historical-candle acquisition with strict normalization and bounded pages."""

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import HistoricalCandle

logger = logging.getLogger(__name__)

BINANCE_KLINES = "https://api.binance.com/api/v3/klines"
BITUNIX_KLINES = "https://openapi.bitunix.com/api/spot/v1/market/kline/history"
NOBITEX_KLINES = "https://apiv2.nobitex.ir/market/udf/history"
BITUNIX_INTERVALS = {"1m": "1", "5m": "5", "15m": "15", "1h": "60", "4h": "240", "1d": "D"}
NOBITEX_INTERVALS = BITUNIX_INTERVALS
LBANK_KLINES = "https://api.lbkex.com/v2/kline.do"
WEEX_KLINES = "https://api-spot.weex.com/api/v3/market/historyKlines"
OURBIT_KLINES = "https://api.ourbit.com/api/v3/klines"
LBANK_INTERVALS = {
    "1m": "minute1",
    "5m": "minute5",
    "15m": "minute15",
    "1h": "hour1",
    "4h": "hour4",
    "1d": "day1",
}
OURBIT_INTERVALS = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "60m", "4h": "4h", "1d": "1d"}
INTERVAL_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


class HistoryError(ValidationError):
    def __init__(self, code):
        self.history_code = code
        super().__init__("دریافت تاریخچه عمومی بازار ناموفق بود.", code=code)


class HistoryCount(int):
    """Persisted row count with diagnostics for rejected, malformed observations."""

    def __new__(cls, value, invalid_rows=0):
        result = super().__new__(cls, value)
        result.invalid_rows = invalid_rows
        return result


class PublicJsonTransport:
    def request(self, method, url, timeout=15):
        request = Request(
            url,
            method=method,
            headers={"Accept": "application/json", "User-Agent": "CryptoSniper/0.31"},
        )
        for attempt in range(2):
            try:
                with urlopen(request, timeout=min(timeout, 5)) as response:  # noqa: S310
                    return json.loads(response.read(4_000_001), parse_float=Decimal)
            except HTTPError as error:
                code = f"http_{error.code}"
                # Do not retry rate-limited, forbidden or malformed requests.
                transient = 500 <= error.code < 600
            except (URLError, TimeoutError):
                code, transient = "network_timeout", True
            except (json.JSONDecodeError, UnicodeDecodeError):
                code, transient = "invalid_json", False
            if not transient or attempt == 1:
                raise HistoryError(code)
            time.sleep(0.25)
        raise HistoryError("unavailable")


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
    invalid_rows = 0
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
        try:
            opening, high, low, closing = [
                _decimal(item.get(key)) for key in ("open", "high", "low", "close")
            ]
            volume = _decimal(item.get("volume", 0))
            _validate_ohlc(opening, high, low, closing)
        except ValidationError:
            invalid_rows += 1
            continue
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
                volume=volume,
            )
        )
    if invalid_rows:
        logger.warning(
            "Bitunix %s %s: rejected %s malformed candle rows", symbol, interval, invalid_rows
        )
        if not candles:
            raise HistoryError("invalid_ohlc")
    candles = list({row.open_time: row for row in candles}.values())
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
            "fetched_at",
        ),
        unique_fields=("provider", "symbol", "interval", "open_time"),
    )
    return HistoryCount(len(candles), invalid_rows)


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
    candles = list({row.open_time: row for row in candles}.values())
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
            "fetched_at",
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
        if not isinstance(payload, list) or len(payload) > 1000:
            raise ValidationError("پاسخ تاریخچه بازار معتبر نیست.")
        if not payload:
            break
        for item in payload:
            if not isinstance(item, list) or len(item) < 7:
                raise ValidationError("ساختار کندل بازار معتبر نیست.")
            observed = _timestamp(item[0], milliseconds=True)
            if not start <= observed <= end:
                continue
            opening, high, low, closing, volume = map(_decimal, item[1:6])
            _validate_ohlc(opening, high, low, closing)
            rows.append(
                HistoricalCandle(
                    provider="binance_public",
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
        next_cursor = int(payload[-1][0]) + INTERVAL_MS[interval]
        if next_cursor <= cursor or next_cursor > end_ms or len(payload) < 1000:
            break
        cursor = next_cursor
    rows = list({row.open_time: row for row in rows}.values())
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
            "fetched_at",
        ),
        unique_fields=("provider", "symbol", "interval", "open_time"),
    )
    return len(rows)


def _timestamp(value, *, milliseconds):
    try:
        return datetime.fromtimestamp(int(value) / (1000 if milliseconds else 1), tz=UTC)
    except (TypeError, ValueError, OSError, OverflowError) as exc:
        raise HistoryError("invalid_timestamp") from exc


def _validate_ohlc(opening, high, low, closing):
    if low <= 0 or not (low <= opening <= high and low <= closing <= high):
        raise HistoryError("invalid_ohlc")


def _array_candles(
    payload, provider, symbol, interval, start, end, *, milliseconds, limit, rejected=None
):
    if not isinstance(payload, list) or len(payload) > limit:
        raise HistoryError("invalid_payload")
    result = {}
    for item in payload:
        if not isinstance(item, (list, tuple)) or len(item) < 6:
            raise HistoryError("invalid_row")
        observed = _timestamp(item[0], milliseconds=milliseconds)
        if not start <= observed <= end:
            continue
        try:
            opening, high, low, closing, volume = map(_decimal, item[1:6])
            _validate_ohlc(opening, high, low, closing)
        except ValidationError:
            if rejected is None:
                raise
            rejected.append(observed)
            continue
        result[observed] = HistoricalCandle(
            provider=provider,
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
    return result


def _store_candles(rows):
    HistoricalCandle.objects.bulk_create(
        list(rows.values()),
        update_conflicts=True,
        update_fields=(
            "close_time",
            "open_price",
            "high_price",
            "low_price",
            "close_price",
            "volume",
            "fetched_at",
        ),
        unique_fields=("provider", "symbol", "interval", "open_time"),
    )
    return len(rows)


def _check_window(interval, start, end, limit):
    if interval not in INTERVAL_MS or start >= end or not 1 <= limit <= 500:
        raise HistoryError("invalid_window")


def fetch_lbank_history(symbol, start, end, *, interval="1h", limit=300, transport=None):
    _check_window(interval, start, end, limit)
    transport = transport or PublicJsonTransport()
    params = {
        "symbol": symbol.lower().replace("/", "_"),
        "size": limit,
        "type": LBANK_INTERVALS[interval],
        "time": int(start.timestamp()),
    }
    payload = transport.request("GET", LBANK_KLINES + "?" + urlencode(params), timeout=15)
    if (
        not isinstance(payload, dict)
        or payload.get("result") not in (True, "true")
        or str(payload.get("error_code", 0)) != "0"
    ):
        raise HistoryError("provider_rejected")
    # A successful public response may contain isolated inconsistent OHLC rows.
    # Never widen price bounds or manufacture data to make them valid.
    rejected = []
    rows = _array_candles(
        payload.get("data"),
        "lbank_public",
        symbol,
        interval,
        start,
        end,
        milliseconds=False,
        limit=limit,
        rejected=rejected,
    )
    if rejected:
        logger.warning(
            "LBank %s %s: rejected %s malformed candle rows", symbol, interval, len(rejected)
        )
        if not rows:
            raise HistoryError("invalid_ohlc")
    return HistoryCount(_store_candles(rows), len(rejected))


def fetch_weex_history(symbol, start, end, *, interval="1h", limit=300, transport=None):
    _check_window(interval, start, end, limit)
    transport = transport or PublicJsonTransport()
    # WEEX requires startTime AND endTime, and allows at most 100 bars per request.
    rows = {}
    cursor = end
    step = timedelta(milliseconds=INTERVAL_MS[interval])
    for _ in range((limit + 99) // 100 + 1):
        page_start = max(start, cursor - step * 99)
        params = {
            "symbol": symbol.replace("/", "").upper(),
            "interval": interval,
            "startTime": int(page_start.timestamp() * 1000),
            "endTime": int(cursor.timestamp() * 1000),
            "limit": 100,
        }
        payload = transport.request("GET", WEEX_KLINES + "?" + urlencode(params), timeout=15)
        page = _array_candles(
            payload,
            "weex_public",
            symbol,
            interval,
            page_start,
            cursor,
            milliseconds=True,
            limit=100,
        )
        rows.update(page)
        if len(rows) >= limit or page_start <= start:
            break
        cursor = page_start - timedelta(milliseconds=1)
    return _store_candles(dict(sorted(rows.items())[-limit:]))


def fetch_ourbit_history(symbol, start, end, *, interval="1h", limit=300, transport=None):
    _check_window(interval, start, end, limit)
    transport = transport or PublicJsonTransport()
    params = {
        "symbol": symbol.replace("/", "").upper(),
        "interval": OURBIT_INTERVALS[interval],
        "startTime": int(start.timestamp() * 1000),
        "endTime": int(end.timestamp() * 1000),
        "limit": limit,
    }
    payload = transport.request("GET", OURBIT_KLINES + "?" + urlencode(params), timeout=15)
    return _store_candles(
        _array_candles(
            payload, "ourbit_public", symbol, interval, start, end, milliseconds=True, limit=limit
        )
    )
