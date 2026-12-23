"""Read-only, owner-scoped open trade cards; no fabricated holdings or prices."""

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.accounts.security import session_api_required
from apps.exchanges.models import ExchangeMarket, LiveSpotOrder
from apps.marketdata.feeds import get_quote
from apps.marketdata.models import HistoricalCandle
from apps.operations.models import ExternalObservation
from apps.trading.models import Trade

from .api_stage24 import _external_row, _live_row, _paper_row

LIMIT = 12


def positive(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() and number > 0 else None


def _sparkline(market):
    code = market.exchange.adapter_code
    provider = "binance_public" if code == "simulator" else f"{code}_public"
    for interval in ("1m", "5m", "1h"):
        points = list(
            HistoricalCandle.objects.filter(
                provider=provider,
                symbol=market.symbol.upper(),
                interval=interval,
                open_time__lte=timezone.now(),
                close_price__gt=0,
            )
            .order_by("-open_time")
            .values_list("open_time", "close_price")[:24]
        )
        if len(points) >= 2:
            return {
                "interval": interval,
                "points": [
                    {"time": time.isoformat(), "price": str(price)}
                    for time, price in reversed(points)
                ],
            }
    return None


def _decorate(row, market, position_entry=None, quantity=None):
    quote = get_quote(market) if market else None
    price = positive(quote.get("price")) if quote and not quote.get("stale") else None
    entry = positive(position_entry)
    amount = positive(quantity)
    stop = positive(row["stop_loss"])
    pnl = None
    distance = None
    if price and entry and amount and row["side"] in {"buy", "long"}:
        pnl = (price - entry) * amount
        if stop:
            distance = (price - stop) / price * 100
    elif price and entry and amount and row["side"] in {"sell", "short"}:
        if row["kind"] == "paper":
            pnl = (entry - price) * amount
            if stop:
                distance = (stop - price) / price * 100
    fee = None
    if (
        pnl is not None
        and market.synced_at
        and timedelta(seconds=0) <= timezone.now() - market.synced_at <= timedelta(minutes=15)
        and market.taker_fee is not None
        and 0 <= market.taker_fee < 1
    ):
        fee = price * amount * market.taker_fee
    row.update(
        {
            "unit": market.quote_asset.symbol if market else None,
            "quote": quote,
            "position_entry": str(entry) if entry else None,
            "gross_pnl": str(pnl) if pnl is not None else None,
            "fee_status": "estimated_exit" if fee is not None else "unknown",
            "estimated_exit_fee": str(fee) if fee is not None else None,
            "stop_distance_percent": str(distance) if distance is not None else None,
            "sparkline": _sparkline(market) if market else None,
        }
    )
    return row


def _cards(owner):
    paper = (
        Trade.objects.filter(
            owner=owner,
            archived_at__isnull=True,
            state__in=("queued", "submitting", "partially_filled", "open", "uncertain"),
        )
        .select_related(
            "account__exchange",
            "market__exchange",
            "market__quote_asset",
            "position",
            "protection",
        )
        .prefetch_related("targets")
        .order_by("-updated_at")[:LIMIT]
    )
    live = (
        LiveSpotOrder.objects.filter(
            owner=owner,
            archived_at__isnull=True,
            state__in=("pending", "submitting", "open", "partial", "uncertain"),
        )
        .select_related("account__exchange", "market__exchange", "market__quote_asset")
        .order_by("-updated_at")[:LIMIT]
    )
    external = (
        ExternalObservation.objects.filter(
            account__owner=owner,
            archived_at__isnull=True,
            kind__in=("order", "fill", "history"),
        )
        .select_related(
            "account__exchange",
            "management_policy__market__exchange",
            "management_policy__market__quote_asset",
        )
        .order_by("-observed_at")[: LIMIT * 2]
    )
    rows = []
    for trade in paper:
        row = _paper_row(trade)
        row.update(account_label=trade.account.label, account_id=trade.account_id)
        position = getattr(trade, "position", None)
        protection = getattr(trade, "protection", None)
        row["targets"] = [
            {"slot": item.position, "price": str(item.price), "state": item.state}
            for item in trade.targets.all()
        ]
        row["protection"] = protection.get_coverage_display() if protection else None
        row["trailing"] = None
        if protection:
            row["trailing"] = "off"
            if protection.percentage_active:
                row["trailing"] = "active"
            elif protection.percentage_enabled or protection.step_enabled:
                row["trailing"] = "configured"
        rows.append(
            _decorate(
                row,
                trade.market,
                position.average_entry if position else None,
                position.quantity if position else None,
            )
        )
    for order in live:
        # An order or execution receipt is not evidence of a current holding.
        rows.append(_decorate(_live_row(order), order.market))
    receipts = {
        (row["account_id"], row["symbol"], row["provider_id"])
        for row in rows
        if row["kind"] == "live" and row["provider_id"]
    }
    for item in external:
        row = _external_row(item)
        if not row["open"]:
            continue
        payload = item.payload if isinstance(item.payload, dict) else {}
        provider_id = payload.get("order_id") or payload.get("orderId")
        receipt = (row["account_id"], row["symbol"], str(provider_id or item.external_id))
        if row["category"] == "open_order" and receipt in receipts:
            continue
        policy = getattr(item, "management_policy", None)
        market = (
            policy.market
            if policy
            else ExchangeMarket.objects.filter(pk=row["market_id"])
            .select_related("exchange", "quote_asset")
            .first()
        )
        if policy:
            row["entry"] = str(policy.entry_price)
            row["side"] = "buy"
            row["symbol"] = market.symbol
            row["market_id"] = market.pk
            row["targets"] = [
                {"slot": slot, "price": str(value), "state": "unverified"}
                for slot, value in enumerate((policy.tp1, policy.tp2, policy.tp3, policy.tp4), 1)
                if value is not None
            ]
            row["protection"] = "سیاست داخلی؛ اجرای صرافی تأیید نشده"
            row["trailing"] = "off"
            if policy.trailing_active:
                row["trailing"] = "active"
            elif policy.trailing_enabled:
                row["trailing"] = "configured"
        rows.append(
            _decorate(
                row,
                market,
                policy.entry_price if policy else None,
                policy.remaining_amount if policy else None,
            )
        )
    rows.sort(key=lambda row: row["updated_at"], reverse=True)
    return rows[:LIMIT]


@session_api_required
@never_cache
@require_GET
def api_open_cards(request):
    return JsonResponse({"cards": _cards(request.user), "as_of": timezone.now().isoformat()})
