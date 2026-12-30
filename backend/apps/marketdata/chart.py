"""Stage24 chart payload for live UI.

Candles are display-only public market data. Trade/signal overlays are private and owner scoped.
"""

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.accounts.audit import record_audit
from apps.accounts.security import session_api_required
from apps.core.public_scope import real_accounts
from apps.operations.models import ExternalObservation, ExternalTradePolicy
from apps.signals.models import Signal, SignalOutcome
from apps.trading.models import PaperExitFill, Trade

from .feeds import get_quote, refresh_quote
from .history import (
    INTERVAL_MS,
    fetch_binance_history,
    fetch_bitunix_history,
    fetch_lbank_history,
    fetch_nobitex_history,
    fetch_ourbit_history,
    fetch_weex_history,
)
from .models import HistoricalCandle
from .search import eligible_markets

CHART_INTERVALS = ("1m", "5m", "15m", "1h", "4h", "1d")
MAX_BARS = 300
logger = logging.getLogger(__name__)
HISTORY_REFRESH_SECONDS = 25


def _unit(market):
    unit = market.quote_asset.symbol.upper()
    # Nobitex's IRT market API returns rial-denominated amounts, as does its ticker.
    return "IRR" if market.exchange.adapter_code == "nobitex" and unit in {"IRT", "RLS"} else unit


def merge_live_candle(rows, quote, interval, now, previous=None):
    """Aggregate display-only quotes by UTC bucket; don't overwrite provider OHLCV."""
    if not quote or quote.get("stale") or not quote.get("price"):
        return rows
    try:
        price = Decimal(str(quote["price"]))
        seen = datetime.fromisoformat(quote["observed_at"])
        if not price.is_finite() or price <= 0 or timezone.is_naive(seen):
            return rows
        if not -5 <= (now - seen).total_seconds() <= 90:
            return rows
    except (KeyError, ValueError, TypeError, InvalidOperation):
        return rows
    step = INTERVAL_MS[interval] // 1000
    bucket = int(min(seen, now).timestamp()) // step * step
    if rows and bucket < rows[-1]["time"]:
        return rows
    if rows and rows[-1]["time"] == bucket:
        current = dict(rows[-1])
    else:
        current = dict(
            time=bucket,
            open=float(price),
            high=float(price),
            low=float(price),
            close=float(price),
            volume=None,
        )
    if previous and previous["time"] == bucket:
        current["high"] = max(current["high"], previous["high"])
        current["low"] = min(current["low"], previous["low"])
        if not rows or rows[-1]["time"] != bucket:
            current["open"] = previous["open"]
    current["high"] = max(current["high"], float(price))
    current["low"] = min(current["low"], float(price))
    current["close"] = float(price)
    current["live"] = True
    return (rows[:-1] if rows and rows[-1]["time"] == bucket else rows) + [current]


def _number(value):
    return float(value) if value is not None else None


def _candle_payload(row):
    return {
        "time": int(row.open_time.timestamp()),
        "open": _number(row.open_price),
        "high": _number(row.high_price),
        "low": _number(row.low_price),
        "close": _number(row.close_price),
        "volume": _number(row.volume),
    }


def _touch(candles, price, side, *, after=None):
    if price is None:
        return None
    for row in candles:
        if after and row.open_time < after:
            continue
        if side == "short":
            hit = row.low_price <= price <= row.high_price
        else:
            hit = row.low_price <= price <= row.high_price
        if hit:
            return row.open_time
    return None


def _signal_overlay(user, signal_id, candles, market_id=None):
    signal = (
        Signal.objects.filter(owner=user, pk=signal_id)
        .select_related("market")
        .prefetch_related("targets")
        .first()
    )
    if not signal or (market_id is not None and signal.market_id != market_id):
        return None
    levels = []
    if signal.entry_price is not None:
        levels.append({"kind": "entry", "label": "Entry", "price": _number(signal.entry_price)})
    for target in signal.targets.order_by("position"):
        levels.append(
            {
                "kind": f"tp{target.position}",
                "label": f"TP{target.position}",
                "price": _number(target.price),
            }
        )
    if signal.stop_loss is not None:
        levels.append({"kind": "sl", "label": "SL", "price": _number(signal.stop_loss)})

    markers = []
    outcome = SignalOutcome.objects.filter(signal=signal).first()
    start = signal.created_at
    entry_at = outcome.entry_hit_at if outcome else _touch(candles, signal.entry_price, signal.side)
    if entry_at:
        markers.append({"kind": "entry", "time": int(entry_at.timestamp()), "label": "Entry"})
        start = entry_at
    for target in signal.targets.order_by("position"):
        at = _touch(candles, target.price, signal.side, after=start)
        if at:
            markers.append(
                {
                    "kind": f"tp{target.position}",
                    "time": int(at.timestamp()),
                    "label": f"TP{target.position}",
                }
            )
    stop_at = (
        outcome.stop_hit_at
        if outcome
        else _touch(candles, signal.stop_loss, signal.side, after=start)
    )
    if stop_at:
        markers.append({"kind": "sl", "time": int(stop_at.timestamp()), "label": "SL"})
    if outcome and outcome.status == SignalOutcome.Status.EXPIRED and outcome.evaluated_until:
        markers.append(
            {
                "kind": "expired",
                "time": int(outcome.evaluated_until.timestamp()),
                "label": "Expired",
            }
        )
    return {
        "type": "signal",
        "id": signal.pk,
        "side": signal.side,
        "levels": levels,
        "markers": markers,
        "archived": signal.archived_at is not None,
    }


def _trade_overlay(user, trade_id, market_id=None):
    trade = (
        Trade.objects.filter(owner=user, pk=trade_id)
        .select_related("market", "protection")
        .prefetch_related("targets")
        .first()
    )
    if not trade:
        return None
    if market_id is not None and trade.market_id != market_id:
        return None
    levels = [{"kind": "entry", "label": "Entry", "price": _number(trade.entry_price)}]
    for target in trade.targets.order_by("position"):
        levels.append(
            {
                "kind": f"tp{target.position}",
                "label": f"TP{target.position}",
                "price": _number(target.price),
            }
        )
    protection = getattr(trade, "protection", None)
    if protection:
        levels.append(
            {
                "kind": "sl",
                "label": "SL",
                "price": _number(protection.effective_stop),
            }
        )
    markers = [
        {
            "kind": "entry",
            "time": int(trade.created_at.timestamp()),
            "label": "Entry",
        }
    ]
    for fill in PaperExitFill.objects.filter(trade=trade).order_by("occurred_at"):
        kind = "sl" if fill.reason == "stop" else fill.reason
        markers.append(
            {
                "kind": kind,
                "time": int(fill.occurred_at.timestamp()),
                "label": str(fill.reason).upper(),
            }
        )
    return {
        "type": "internal_trade",
        "id": trade.pk,
        "side": trade.side,
        "levels": levels,
        "markers": markers,
        "state": trade.state,
        "archived": trade.archived_at is not None,
    }


def _external_overlay(user, observation_id, market_id=None, market=None):
    observation = (
        real_accounts(
            ExternalObservation.objects.filter(account__owner=user, pk=observation_id),
            "account__",
        )
        .select_related("account__exchange")
        .first()
    )
    if not observation:
        return None
    policy = ExternalTradePolicy.objects.filter(observation=observation).first()
    if policy and market_id is not None and policy.market_id != market_id:
        return None
    payload = observation.payload if isinstance(observation.payload, dict) else {}
    if market is not None and not policy:
        if observation.account.exchange_id != market.exchange_id:
            return None
        symbol = str(payload.get("symbol", "")).upper().replace("/", "").replace("_", "")
        if not symbol or symbol != market.symbol.upper().replace("/", "").replace("_", ""):
            return None
    levels = []
    markers = [
        {
            "kind": "external",
            "time": int(observation.observed_at.timestamp()),
            "label": "Exchange",
        }
    ]
    if policy:
        levels.append({"kind": "entry", "label": "Entry", "price": _number(policy.entry_price)})
        for pos, value in ((1, policy.tp1), (2, policy.tp2), (3, policy.tp3), (4, policy.tp4)):
            if value is not None:
                levels.append({"kind": f"tp{pos}", "label": f"TP{pos}", "price": _number(value)})
        levels.append({"kind": "sl", "label": "SL", "price": _number(policy.effective_stop)})
    elif payload.get("price"):
        levels.append({"kind": "entry", "label": "Price", "price": float(payload["price"])})
    return {
        "type": "external_trade",
        "id": observation.pk,
        "levels": levels,
        "markers": markers,
        "state": policy.state if policy else str(payload.get("status", "observed")).lower(),
        "archived": observation.archived_at is not None,
    }


@session_api_required
@never_cache
@require_GET
def api_chart(request):
    try:
        market_id = int(request.GET.get("market", "0"))
        bars = min(max(int(request.GET.get("bars", "300")), 30), MAX_BARS)
    except ValueError:
        return JsonResponse({"error": "invalid_chart_parameters"}, status=400)
    interval = request.GET.get("interval", "5m")
    if interval not in CHART_INTERVALS:
        return JsonResponse({"error": "invalid_interval"}, status=400)
    market = (
        eligible_markets(request.user)
        .select_related("exchange")
        .filter(pk=market_id, active=True)
        .first()
    )
    if not market:
        return JsonResponse({"error": "market_not_found"}, status=404)

    now = timezone.now()
    step_ms = INTERVAL_MS[interval]
    try:
        before_raw = request.GET.get("before")
        before = datetime.fromtimestamp(int(before_raw), tz=UTC) if before_raw else None
        after_raw = request.GET.get("after")
        after = datetime.fromtimestamp(int(after_raw), tz=UTC) if after_raw else None
        if after and (before or after > now):
            raise ValueError
        if before and before > now:
            raise ValueError
    except (ValueError, TypeError, OSError, OverflowError):
        return JsonResponse({"error": "invalid_before"}, status=400)
    end = before - timedelta(milliseconds=1) if before else now
    code = market.exchange.adapter_code
    fetch_limit = bars + (50 if code in {"bitunix", "lbank"} else 10)
    start = end - timedelta(milliseconds=step_ms * fetch_limit)
    fetchers = {
        "binance": fetch_binance_history,
        "bitunix": fetch_bitunix_history,
        "nobitex": fetch_nobitex_history,
        "lbank": fetch_lbank_history,
        "weex": fetch_weex_history,
        "ourbit": fetch_ourbit_history,
    }
    candle_provider = "binance_public" if code == "simulator" else f"{code}_public"
    history_key = (
        f"chart:v3:{code}:{market.symbol}:{market.pk}:{interval}:{bars}:"
        f"{int(end.timestamp()) if before else 'latest'}"
    )
    history_state = cache.get(history_key)
    if code == "simulator":
        history_state = {"status": "paper_reference", "error": None}
    elif code not in fetchers:
        history_state = {"status": "unsupported", "error": "unsupported_provider"}
    elif getattr(settings, "MARKETDATA_REMOTE_HISTORY_ENABLED", True) and not history_state:
        if cache.add(history_key + ":lock", 1, timeout=60):
            try:
                if code == "binance":
                    count = fetchers[code](
                        market.symbol, start, end, interval=interval, max_pages=2
                    )
                else:
                    count = fetchers[code](
                        market.symbol, start, end, interval=interval, limit=fetch_limit
                    )
                invalid_rows = getattr(count, "invalid_rows", 0)
                history_state = {
                    "status": "partial" if invalid_rows else ("fresh" if count else "empty"),
                    "error": f"invalid_ohlc_rows:{invalid_rows}" if invalid_rows else None,
                }
                cache.set(history_key, history_state, HISTORY_REFRESH_SECONDS)
            except ValidationError as error:
                reason = getattr(error, "history_code", "invalid_provider_response")
                history_state = {"status": "stale", "error": reason}
                cache.set(history_key, history_state, 60)
                logger.warning(
                    "Market history failed: %s %s %s %s", code, market.symbol, interval, reason
                )
            finally:
                cache.delete(history_key + ":lock")
        else:
            history_state = {"status": "refreshing", "error": None}
    if not history_state:
        history_state = {"status": "cached", "error": None}
    if history_state.get("error") and cache.add(
        f"{history_key}:audit:{request.user.pk}", 1, timeout=300
    ):
        record_audit(
            "marketdata.history_failed",
            user=request.user,
            metadata={
                "provider": code,
                "market": market.symbol,
                "interval": interval,
                "reason": history_state["error"],
            },
        )

    candle_query = HistoricalCandle.objects.filter(
        provider=candle_provider,
        symbol=market.symbol.upper(),
        interval=interval,
        open_time__lte=end,
        open_price__gt=0,
        low_price__gt=0,
    )
    # Clients keep history and only ask for revised/new candles; keep signal overlays
    # on full history because their outcomes depend on all candles.
    if after and not request.GET.get("signal"):
        candle_query = candle_query.filter(open_time__gte=after)
    candles = list(candle_query.order_by("-open_time")[:bars])
    candles.reverse()
    quote = None
    if not before:
        quote = get_quote(market)
        if (not quote or quote.get("stale") or quote.get("age_seconds", 0) >= 2) and cache.add(
            f"chart:display-refresh:{market.pk}", 1, timeout=2
        ):
            outcome = refresh_quote(market)
            if isinstance(outcome, dict) and outcome.get("status") == "unavailable":
                cache.set(f"chart:display-refresh:{market.pk}", 1, timeout=10)
            quote = get_quote(market)

    candle_payloads = [_candle_payload(row) for row in candles]
    if not before and code != "simulator":
        live_key = f"chart:live:v2:{market.pk}:{interval}"
        candle_payloads = merge_live_candle(
            candle_payloads, quote, interval, now, cache.get(live_key)
        )
        if candle_payloads and candle_payloads[-1].get("live"):
            cache.set(live_key, candle_payloads[-1], max(90, step_ms // 1000))
    candle_payloads = candle_payloads[-bars:]
    provider_label = f"{market.exchange.code} · {history_state['status']}"
    if quote and quote.get("stale"):
        provider_label += " · quote stale (display only)"
    if not candles:
        provider_label += " · history unavailable"

    overlay = None
    if request.GET.get("signal"):
        overlay = _signal_overlay(request.user, request.GET["signal"], candles, market.pk)
    elif request.GET.get("trade"):
        overlay = _trade_overlay(request.user, request.GET["trade"], market.pk)
    elif request.GET.get("external"):
        overlay = _external_overlay(request.user, request.GET["external"], market.pk, market)

    return JsonResponse(
        {
            "market": {
                "id": market.pk,
                "symbol": market.symbol,
                "exchange": market.exchange.code,
                "price_unit": _unit(market),
                "type": market.market_type,
            },
            "interval": interval,
            "provider": str(quote.get("source")) if quote else candle_provider,
            "candle_provider": candle_provider,
            "history": {
                **history_state,
                "last_fetched_at": max((row.fetched_at for row in candles), default=None),
            },
            "next_before": candle_payloads[0]["time"] if candle_payloads else None,
            "provider_label": provider_label,
            "quote": {
                "price": quote.get("price") if quote else None,
                "observed_at": quote.get("observed_at") if quote else None,
                "source": quote.get("source") if quote else None,
                "stale": bool(quote.get("stale")) if quote else True,
            },
            "candles": candle_payloads,
            "overlay": overlay,
            "as_of": now.isoformat(),
            "display_only": True,
        }
    )
