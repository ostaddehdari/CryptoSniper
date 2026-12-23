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
    if usd_bridge and usd_bridge.is_finite() and usd_bridge > 0:
        for edges in graph.values():
            source = {"source": "kraken_public_usdt_usd", "observed_at": observed}
            edges.setdefault("USDT", []).append(("USD", usd_bridge, source))
            edges.setdefault("USD", []).append(("USDT", 1 / usd_bridge, source))

    def rate_for(exchange_id, symbol, target_currency=base_currency):
        if symbol == target_currency:
            return {"price": Decimal(1), "source": "identity", "path": symbol, "observed_at": None}
        queue = [(symbol, Decimal(1), [symbol], [], [])]
        while queue:
            current, factor, path, sources, times = queue.pop(0)
            if len(path) > 3:
                continue
            for next_symbol, multiplier, quote in graph.get(exchange_id, {}).get(current, []):
                if next_symbol in path:
                    continue
                next_factor = factor * multiplier
                next_path = [*path, next_symbol]
                next_sources = [*sources, quote["source"]]
                next_times = [*times, quote["observed_at"]]
                if next_symbol == target_currency:
                    return {
                        "price": next_factor,
                        "source": " + ".join(next_sources),
                        "path": " → ".join(next_path),
                        "observed_at": min(next_times),
                    }
                queue.append((next_symbol, next_factor, next_path, next_sources, next_times))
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
            "missing_spot_assets": 0,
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
        usdt_rate = (
            rate
            if base_currency == "USDT"
            else rate_for(group["account"].exchange_id, symbol, "USDT")
        )
        stale = snapshot.captured_at < timezone.now() - timedelta(minutes=15)
        account = group["account"]
        readable = account.environment != "live" or (
            account.status in {"connected", "restricted"} and account.permissions.get("can_read")
        )
        eligible = (
            readable and not stale and snapshot.wallet_scope == "spot" and free >= 0 and locked >= 0
        )
        known = rate is not None and eligible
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
                "usdt_rate": usdt_rate,
                "usdt_free_value": free * usdt_rate["price"] if eligible and usdt_rate else None,
                "usdt_locked_value": locked * usdt_rate["price"]
                if eligible and usdt_rate
                else None,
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
            groups[account_id]["missing_spot_assets"] += 1
    for group in groups.values():
        if not group["rows"]:
            group["complete"] = False
    return list(groups.values()), cache_ok


def spot_usdt_valuation(group):
    """Known Spot amounts only; a missing rate or stale balance is never a zero."""
    free = locked = ZERO
    unknown = group.get("missing_spot_assets", 0)
    known_rows = 0
    times = []
    spot_rows = 0
    for row in group["rows"]:
        if row["wallet"] != "spot":
            continue
        spot_rows += 1
        if row["usdt_free_value"] is None or row["usdt_locked_value"] is None:
            unknown += 1
            continue
        known_rows += 1
        free += row["usdt_free_value"]
        locked += row["usdt_locked_value"]
        times.append(row["captured_at"])
        if row["usdt_rate"]["observed_at"] is not None:
            times.append(row["usdt_rate"]["observed_at"])
    if not spot_rows:
        unknown += 1
    return {
        "known_total": free + locked,
        "known_free": free,
        "known_locked": locked,
        "known_rows": known_rows,
        "unknown_rows": unknown,
        "complete": unknown == 0,
        "as_of": min(times) if times else None,
    }


def capital_by_environment(groups):
    """Do not mix Paper or sandbox balances into real account capital."""
    result = {}
    for group in groups:
        value = spot_usdt_valuation(group)
        group["spot_usdt_valuation"] = value
        environment = group["account"].environment
        total = result.setdefault(
            environment,
            {
                "account_count": 0,
                "unknown_accounts": 0,
                "known_total": ZERO,
                "known_free": ZERO,
                "known_locked": ZERO,
                "known_rows": 0,
                "unknown_rows": 0,
                "complete": True,
                "as_of": None,
            },
        )
        total["account_count"] += 1
        total["unknown_accounts"] += int(not value["complete"])
        for key in ("known_total", "known_free", "known_locked", "known_rows", "unknown_rows"):
            total[key] += value[key]
        total["complete"] = total["complete"] and value["complete"]
        if value["as_of"] is not None:
            total["as_of"] = (
                min(total["as_of"], value["as_of"]) if total["as_of"] else value["as_of"]
            )
    return result
