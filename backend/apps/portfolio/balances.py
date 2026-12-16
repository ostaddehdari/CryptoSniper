"""Balance valuation by account/wallet; never add unlike units or unknown liabilities."""

from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db.models import Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from redis.exceptions import RedisError

from apps.exchanges.models import BalanceSnapshot, ExchangeMarket
from apps.trading.models import CapitalReservation, OrderFill, PaperExitFill

from .quotes import quotes_for

ZERO = Decimal(0)


def balances_for(accounts, base_currency):
    accounts = list(accounts)
    ids = [a.pk for a in accounts]
    latest = list(
        BalanceSnapshot.objects.filter(exchange_account_id__in=ids)
        .select_related("asset")
        .order_by("exchange_account_id", "asset_id", "wallet_scope", "-captured_at", "-pk")
        .distinct("exchange_account_id", "asset_id", "wallet_scope")
    )
    markets = list(
        ExchangeMarket.objects.filter(
            exchange_id__in={a.exchange_id for a in accounts}, active=True, market_type="spot"
        ).select_related("base_asset", "quote_asset")
    )
    quotes, cache_ok = quotes_for(markets)
    graph = {}
    for market in markets:
        quote = quotes.get(market.pk)
        if not quote:
            continue
        edges = graph.setdefault(market.exchange_id, {})
        base, counter = market.base_asset.symbol, market.quote_asset.symbol
        edges.setdefault(base, []).append((counter, quote["price"], quote))
        edges.setdefault(counter, []).append((base, 1 / quote["price"], quote))

    # Only an exact, fresh USD reference can bridge USDT to USD; USDC is not USD.
    try:
        reference = cache.get("marketdata:v2:header-usdt")
    except RedisError:
        reference = None
        cache_ok = False
    usd_bridge = None
    if reference and reference.get("sources", {}).get("usdt_usd") == "kraken_public_usdt_usd":
        try:
            observed = parse_datetime(reference.get("source_times", {}).get("usdt_usd", ""))
            if observed and timedelta(seconds=-5) <= timezone.now() - observed <= timedelta(
                seconds=25
            ):
                usd_bridge = Decimal(reference["usdt_usd"])
        except (TypeError, ValueError, ArithmeticError):
            pass
    if usd_bridge and usd_bridge > 0:
        for edges in graph.values():
            source = {"source": "kraken_public_usdt_usd", "observed_at": timezone.now()}
            edges.setdefault("USDT", []).append(("USD", usd_bridge, source))
            edges.setdefault("USD", []).append(("USDT", 1 / usd_bridge, source))

    def rate_for(exchange_id, symbol):
        if symbol == base_currency:
            return {"price": Decimal(1), "source": "identity", "path": symbol}
        queue = [(symbol, Decimal(1), [symbol], [])]
        while queue:
            current, factor, path, sources = queue.pop(0)
            if len(path) > 3:
                continue
            for next_symbol, multiplier, quote in graph.get(exchange_id, {}).get(current, []):
                if next_symbol in path:
                    continue
                next_factor = factor * multiplier
                next_path = [*path, next_symbol]
                next_sources = [*sources, quote["source"]]
                if next_symbol == base_currency:
                    return {
                        "price": next_factor,
                        "source": " + ".join(next_sources),
                        "path": " → ".join(next_path),
                    }
                queue.append((next_symbol, next_factor, next_path, next_sources))
        return None

    paper_ids = [
        a.pk
        for a in accounts
        if a.environment == "paper" and a.exchange.adapter_code == "simulator"
    ]
    deltas = {}

    def add(account_id, symbol, amount):
        key = (account_id, symbol)
        deltas[key] = deltas.get(key, ZERO) + amount

    entries = OrderFill.objects.filter(account_id__in=paper_ids).select_related(
        "order__trade__market__base_asset", "order__trade__market__quote_asset"
    )
    for fill in entries:
        market = fill.order.trade.market
        add(fill.account_id, market.base_asset.symbol, fill.quantity)
        add(fill.account_id, market.quote_asset.symbol, -(fill.quantity * fill.price + fill.fee))
    for fill in PaperExitFill.objects.filter(trade__account_id__in=paper_ids).select_related(
        "trade__market__base_asset", "trade__market__quote_asset"
    ):
        add(fill.trade.account_id, fill.trade.market.base_asset.symbol, -fill.quantity)
        add(
            fill.trade.account_id,
            fill.trade.market.quote_asset.symbol,
            fill.quantity * fill.price - fill.fee,
        )
    reserved = {
        (r["account_id"], r["quote_asset__symbol"]): r["n"]
        for r in CapitalReservation.objects.filter(
            account_id__in=paper_ids, active=True, spent=False
        )
        .values("account_id", "quote_asset__symbol")
        .annotate(n=Sum("amount"))
    }
    groups = {
        a.pk: {
            "account": a,
            "rows": [],
            "valuation": ZERO,
            "available_valuation": ZERO,
            "complete": True,
            "base_currency": base_currency,
            "unknown": 0,
        }
        for a in accounts
    }
    seen = set()
    for snapshot in latest:
        account_id, symbol = snapshot.exchange_account_id, snapshot.asset.symbol
        group = groups[account_id]
        seen.add((account_id, symbol))
        free = snapshot.free_balance
        locked = snapshot.locked_balance
        if snapshot.wallet_scope == "spot":
            free += deltas.get((account_id, symbol), ZERO)
            reserve = reserved.get((account_id, symbol), ZERO)
        else:
            reserve = ZERO
        available = max(ZERO, free - reserve)
        rate = rate_for(group["account"].exchange_id, symbol)
        stale = snapshot.captured_at < timezone.now() - timedelta(minutes=15)
        known = rate is not None and not stale and snapshot.wallet_scope == "spot" and free >= 0
        value = (free + locked) * rate["price"] if known else None
        group["rows"].append(
            {
                "asset": symbol,
                "wallet": snapshot.wallet_scope,
                "total": free + locked,
                "free": free,
                "locked": locked,
                "reserved": reserve,
                "available": available,
                "captured_at": snapshot.captured_at,
                "stale": stale,
                "rate": rate,
                "value": value,
            }
        )
        if known:
            group["valuation"] += value
            group["available_valuation"] += available * rate["price"]
        else:
            group["complete"], group["unknown"] = False, group["unknown"] + 1
    for (account_id, symbol), delta in deltas.items():
        if (account_id, symbol) not in seen and delta:
            groups[account_id]["complete"] = False
            groups[account_id]["unknown"] += 1
    for group in groups.values():
        if not group["rows"]:
            group["complete"] = False
    return list(groups.values()), cache_ok
