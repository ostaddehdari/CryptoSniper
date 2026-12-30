"""Periodic public-feed refresh, bounded and round-robin across watched markets."""

import logging
from concurrent.futures import ThreadPoolExecutor

from celery import shared_task
from django.core.cache import cache

from apps.exchanges.models import ExchangeMarket, UserExchangeAccount

from .feeds import get_quote, refresh_quote
from .models import WatchlistItem

logger = logging.getLogger(__name__)
BATCH_SIZE = 2


@shared_task(name="marketdata.refresh_market", acks_late=True, time_limit=40)
def refresh_market(market_id):
    market = ExchangeMarket.objects.select_related("exchange").get(pk=market_id)
    return refresh_quote(market)


@shared_task(name="marketdata.refresh_watchlists", acks_late=True, time_limit=40)
def refresh_watchlists():
    # Public data only; no API secret or account-specific provider request is made.
    allowed = set(
        UserExchangeAccount.objects.filter(
            status__in=("connected", "restricted"), permissions__can_read=True
        ).values_list("owner_id", "exchange_id")
    )
    rows = (
        WatchlistItem.objects.order_by("market_id")
        .values_list("market_id", "watchlist__owner_id", "market__exchange_id")
        .distinct()[:2000]
    )
    ids = sorted(
        {
            market_id
            for market_id, owner_id, exchange_id in rows
            if (owner_id, exchange_id) in allowed
        }
    )
    if not ids:
        return {"refreshed": 0, "available": 0}
    cursor = int(cache.get("marketdata:v1:cursor", 0)) % len(ids)
    chunk = [ids[(cursor + step) % len(ids)] for step in range(min(BATCH_SIZE, len(ids)))]
    cache.set("marketdata:v1:cursor", (cursor + len(chunk)) % len(ids), 3600)
    count = 0
    for market in ExchangeMarket.objects.select_related("exchange").filter(pk__in=chunk):
        if get_quote(market) and not get_quote(market)["stale"]:
            continue
        outcome = refresh_quote(market)
        if outcome["status"] == "ok":
            count += 1
    logger.info("Public market refresh complete", extra={"market_count": count})
    return {"refreshed": count, "available": len(ids)}


@shared_task(name="marketdata.refresh_portfolio", acks_late=True, time_limit=40)
def refresh_portfolio():
    """Bounded round-robin rates for reported holdings, independently of an open UI."""
    from apps.exchanges.models import BalanceSnapshot
    from apps.trading.models import Trade

    assets = (
        BalanceSnapshot.objects.filter(
            total_balance__gt=0, exchange_account__status__in=["connected", "restricted"]
        )
        .values_list("asset_id", flat=True)
        .distinct()
    )
    exchanges = UserExchangeAccount.objects.filter(
        status__in=["connected", "restricted"], permissions__can_read=True
    ).values_list("exchange_id", flat=True)
    ids = list(
        ExchangeMarket.objects.filter(
            exchange_id__in=exchanges, active=True, market_type="spot", base_asset_id__in=assets
        )
        .order_by("pk")
        .values_list("pk", flat=True)[:2000]
    )
    ids = sorted(
        set(ids)
        | set(
            Trade.objects.filter(state__in=["open", "partially_filled"]).values_list(
                "market_id", flat=True
            )
        )
    )
    if not ids:
        return {"refreshed": 0}
    cursor = int(cache.get("portfolio:quote-cursor", 0)) % len(ids)
    chunk = [ids[(cursor + i) % len(ids)] for i in range(min(2, len(ids)))]
    cache.set("portfolio:quote-cursor", (cursor + len(chunk)) % len(ids), 3600)
    count = 0
    for market in ExchangeMarket.objects.filter(pk__in=chunk).select_related("exchange"):
        quote = get_quote(market)
        if not quote or quote["stale"]:
            count += refresh_quote(market)["status"] == "ok"
    return {"refreshed": count}


@shared_task(name="marketdata.refresh_connected_btc", acks_late=True, time_limit=60)
def refresh_connected_btc():
    """Display-only BTC/USDT quote for each readable connected exchange."""
    exchanges = set(
        UserExchangeAccount.objects.filter(
            status__in=("connected", "restricted"), permissions__can_read=True
        ).values_list("exchange_id", flat=True)
    )
    markets = list(
        ExchangeMarket.objects.filter(
            exchange_id__in=exchanges, symbol="BTC/USDT", market_type="spot", active=True
        ).select_related("exchange")[:10]
    )

    def update(market):
        quote = get_quote(market)
        if quote is None or quote["stale"]:
            return refresh_quote(market)["status"] == "ok"
        return False

    with ThreadPoolExecutor(max_workers=5) as pool:
        refreshed = sum(pool.map(update, markets))
    return {"available": len(markets), "refreshed": refreshed}


@shared_task(name="marketdata.refresh_header_markets", acks_late=True, time_limit=35)
def refresh_public_header():
    from .header_markets import refresh_header_markets

    return {"refreshed": refresh_header_markets()}
