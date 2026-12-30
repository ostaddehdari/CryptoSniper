"""Bounded authenticated quotes, polling, and optional ASGI-only SSE."""

import asyncio
import json
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.accounts.security import session_api_required
from apps.core.public_scope import real_accounts
from apps.exchanges.adapters import AdapterError, get_adapter
from apps.exchanges.models import UserExchangeAccount
from apps.exchanges.spot_base import JsonHttpTransport

from .feeds import get_quote
from .search import eligible_markets, search_markets

HEADER_TICKER_CACHE_KEY = "marketdata:v2:header-usdt"
HEADER_TICKER_FRESH_SECONDS = 2
HEADER_TICKER_STALE_SECONDS = 300


def _kraken_usdt_usd(transport=None):
    """Read a bounded public USDT/USD last trade as a display-only fallback."""
    transport = transport or JsonHttpTransport()
    payload = transport.request(
        "GET",
        "https://api.kraken.com/0/public/Ticker?pair=USDTUSD",
        headers={"Accept": "application/json", "User-Agent": "CryptoSniper/0.22"},
        timeout=8,
    )
    if not isinstance(payload, dict) or payload.get("error") != []:
        raise ValueError("Invalid public USD reference")
    result = payload.get("result")
    if not isinstance(result, dict) or len(result) != 1:
        raise ValueError("Invalid public USD reference")
    try:
        price = Decimal(str(next(iter(result.values()))["c"][0]))
    except (KeyError, IndexError, TypeError, InvalidOperation) as error:
        raise ValueError("Invalid public USD reference") from error
    if not price.is_finite() or price <= 0:
        raise ValueError("Invalid public USD reference")
    return price


def _header_ticker_value():
    cached = cache.get(HEADER_TICKER_CACHE_KEY)
    if cached:
        return cached
    # One shared upstream refresh. Concurrent browsers get an explicitly old snapshot.
    lock = HEADER_TICKER_CACHE_KEY + ":refresh"
    if not cache.add(lock, 1, timeout=30):
        stale = cache.get(HEADER_TICKER_CACHE_KEY + ":stale") or {}
        return {**stale, "stale": True, "unavailable": not bool(stale)}
    try:
        return _fetch_header_ticker()
    finally:
        cache.delete(lock)


def _fetch_header_ticker():
    cached = cache.get(HEADER_TICKER_CACHE_KEY)
    if cached:
        return cached

    stale = cache.get(HEADER_TICKER_CACHE_KEY + ":stale")
    payload = {
        "usdt_usd": None,
        "usdt_toman": None,
        "sources": {},
        "source_times": {},
        "units": {"usdt_usd": "USD", "usdt_toman": "IRT (تومان)"},
        "observed_at": timezone.now().isoformat(),
        "stale": False,
        "unavailable": False,
    }
    now = timezone.now()

    def fresh(ticker):
        age = (now - ticker.observed_at).total_seconds()
        return -5 <= age <= 90 and ticker.price.is_finite() and ticker.price > 0

    try:
        adapter = get_adapter("binance", credentials={}, environment="paper")
        ticker = adapter.fetch_ticker("USDT/USDC")
        if fresh(ticker):
            payload["usdt_usd"] = str(ticker.price)
            payload["sources"]["usdt_usd"] = "binance_public_usdt_usdc_reference"
            payload["source_times"]["usdt_usd"] = ticker.observed_at.isoformat()
    except (AdapterError, ValueError, TypeError, KeyError):
        pass

    if payload["usdt_usd"] is None:
        try:
            payload["usdt_usd"] = str(_kraken_usdt_usd())
            payload["sources"]["usdt_usd"] = "kraken_public_usdt_usd"
            payload["source_times"]["usdt_usd"] = timezone.now().isoformat()
        except (AdapterError, ValueError, TypeError, KeyError):
            pass

    try:
        adapter = get_adapter("nobitex", credentials={}, environment="paper")
        ticker = adapter.fetch_ticker("USDT/IRT")
        if fresh(ticker):
            payload["usdt_toman"] = str(ticker.price / Decimal("10"))
            payload["sources"]["usdt_toman"] = "nobitex_public_usdt_irt_rial_to_toman"
            payload["source_times"]["usdt_toman"] = ticker.observed_at.isoformat()
    except (AdapterError, ValueError, TypeError, KeyError):
        pass

    for field in ("usdt_usd", "usdt_toman"):
        if payload[field] is None:
            if stale:
                payload[field] = stale.get(field)
                payload["sources"][field] = stale.get("sources", {}).get(field)
                payload["source_times"][field] = stale.get("source_times", {}).get(field)
                payload["stale"] = payload["stale"] or payload[field] is not None
            if payload[field] is None:
                payload["unavailable"] = True

    if payload["usdt_usd"] is None and payload["usdt_toman"] is None:
        cache.set(HEADER_TICKER_CACHE_KEY, payload, timeout=10)
        return payload

    cache.set(
        HEADER_TICKER_CACHE_KEY,
        payload,
        timeout=10 if payload["stale"] or payload["unavailable"] else HEADER_TICKER_FRESH_SECONDS,
    )
    cache.set(HEADER_TICKER_CACHE_KEY + ":stale", payload, timeout=HEADER_TICKER_STALE_SECONDS)
    return payload


@session_api_required
@never_cache
@require_GET
def api_header_ticker(request):
    if request.GET.get("layout") == "exchanges":
        from .header_markets import header_snapshot

        return JsonResponse(header_snapshot())
    return JsonResponse({**_header_ticker_value(), "display_only": True})


def _market_ids(request):
    raw = request.GET.getlist("market")
    if len(raw) > 20 or any(not value.isascii() or not value.isdecimal() for value in raw):
        return None
    return [int(v) for v in raw if len(v) < 15]


def _visible(request):
    ids = _market_ids(request)
    if ids is None:
        return None
    return list(eligible_markets(request.user).filter(pk__in=ids)[:20])


def _state(markets):
    return [
        {
            "market_id": market.pk,
            "symbol": market.symbol,
            "exchange": market.exchange.code,
            "quote": get_quote(market),
        }
        for market in markets
    ]


@session_api_required
@never_cache
@require_GET
def api_search(request):
    account_id = request.GET.get("account")
    exchange_id = None
    if account_id:
        if not account_id.isascii() or not account_id.isdecimal():
            return JsonResponse({"error": "invalid_account"}, status=400)
        account = (
            real_accounts(UserExchangeAccount.objects.for_user(request.user))
            .select_related("exchange")
            .filter(
                pk=int(account_id),
                status__in=(
                    UserExchangeAccount.Status.CONNECTED,
                    UserExchangeAccount.Status.RESTRICTED,
                ),
            )
            .first()
        )
        if not account:
            return JsonResponse({"error": "account_not_found"}, status=404)
        if account.permissions.get("can_read") is not True:
            return JsonResponse({"error": "market_read_permission_required"}, status=403)
        exchange_id = account.exchange_id

    results = search_markets(
        request.user,
        request.GET.get("q", ""),
        limit=100 if account_id else 30,
        exchange_id=exchange_id,
    )
    return JsonResponse(
        {
            "results": results,
            "mode": "display_only",
            "account": int(account_id) if account_id else None,
        }
    )


@session_api_required
@never_cache
@require_GET
def api_quotes(request):
    markets = _visible(request)
    if markets is None:
        return JsonResponse({"error": "invalid_market_ids"}, status=400)
    rows = _state(markets)
    payload = {"markets": rows, "display_only": True, "as_of": timezone.now().isoformat()}
    if not settings.REAL_SPOT_ONLY and request.GET.get("paper_pnl") == "1":
        from apps.trading.models import Trade

        marks = {row["market_id"]: row["quote"] for row in rows}
        pnl = {}
        for trade in Trade.objects.filter(
            owner=request.user,
            market_id__in=marks,
            state__in=["open", "partially_filled"],
            position__quantity__gt=0,
        ).select_related("position")[:300]:
            quote = marks[trade.market_id]
            if not quote or quote.get("stale") or not quote.get("price"):
                continue
            try:
                price = Decimal(str(quote["price"]))
                if not price.is_finite() or price <= 0:
                    continue
                position = trade.position
                signed = Decimal("-1") if trade.side == "sell" else Decimal("1")
                pnl[str(trade.pk)] = str(
                    (price - position.average_entry) * position.quantity * signed
                )
            except (InvalidOperation, ValueError, TypeError):
                continue
        payload["paper_gross_pnl"] = pnl
    return JsonResponse(payload)


@session_api_required
@never_cache
@require_GET
def api_stream(request):
    # WSGI workers must NEVER block in an SSE loop: polling is the production fallback.
    if not getattr(settings, "MARKETDATA_SSE_ENABLED", False):
        return JsonResponse({"error": "sse_disabled", "fallback": "polling"}, status=409)
    markets = _visible(request)
    if markets is None:
        return JsonResponse({"error": "invalid_market_ids"}, status=400)
    if len(markets) > 10:
        return JsonResponse({"error": "stream_limit"}, status=429)

    async def stream():
        deadline = timezone.now() + timedelta(seconds=65)
        while timezone.now() < deadline:
            quotes = await sync_to_async(_state, thread_sensitive=True)(markets)
            payload = json.dumps({"markets": quotes, "display_only": True}, ensure_ascii=False)
            yield f"event: quotes\ndata: {payload}\n\n"
            await asyncio.sleep(10)
        yield "event: reconnect\ndata: {}\n\n"

    response = StreamingHttpResponse(stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-store, no-transform"
    response["X-Accel-Buffering"] = "no"
    return response
