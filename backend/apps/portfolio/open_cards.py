"""Read-only, owner-scoped open trade cards; no fabricated holdings or prices."""

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.accounts.security import session_api_required
from apps.core.public_scope import real_accounts, spot_markets
from apps.exchanges.models import ExchangeMarket, LiveSpotOrder, UserExchangeAccount
from apps.marketdata.feeds import get_quote
from apps.marketdata.models import HistoricalCandle
from apps.operations.models import ExternalObservation
from apps.trading.models import OrderFill, PaperExitFill, Trade

from .api_stage24 import _external_row, _live_row, _paper_row

LIMIT = 12


def positive(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() and number > 0 else None


def _sparkline(market, entry_at, quote, markers):
    if not entry_at:
        return None
    code = market.exchange.adapter_code
    provider = "binance_public" if code == "simulator" else f"{code}_public"
    fallback = None
    for interval in ("1m", "5m", "1h"):
        points = list(
            HistoricalCandle.objects.filter(
                provider=provider,
                symbol=market.symbol.upper(),
                interval=interval,
                open_time__gte=entry_at,
                close_time__lte=timezone.now(),
                close_price__gt=0,
            )
            .order_by("open_time")
            .values_list("close_time", "close_price")[:301]
        )
        if len(points) < 2:
            continue
        truncated = len(points) > 300
        points = points[:300]
        fresh = False
        if not truncated and quote and not quote.get("stale") and positive(quote.get("price")):
            observed = parse_datetime(quote.get("observed_at", ""))
            if observed and observed > points[-1][0]:
                points.append((observed, Decimal(str(quote["price"]))))
                fresh = True
        result = {
            "interval": interval,
            "entry_at": entry_at.isoformat(),
            "truncated": truncated,
            "fresh_last": fresh,
            "points": [{"time": time.isoformat(), "price": str(price)} for time, price in points],
            "markers": markers,
        }
        if not truncated:
            return result
        fallback = result
    return fallback


def _decorate(row, market, position_entry=None, quantity=None, entry_at=None, markers=None):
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
            "gross_pnl_percent": str(pnl / (entry * amount) * 100) if pnl is not None else None,
            "fee_status": "estimated_exit" if fee is not None else "unknown",
            "estimated_exit_fee": str(fee) if fee is not None else None,
            "stop_distance_percent": str(distance) if distance is not None else None,
            "sparkline": _sparkline(market, entry_at, quote, markers or []) if market else None,
        }
    )
    return row


def _cards(owner, account_id=None):
    account_filter = {"account_id": account_id} if account_id is not None else {}
    paper = (
        Trade.objects.filter(
            owner=owner,
            archived_at__isnull=True,
            **account_filter,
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
        spot_markets(
            real_accounts(
                LiveSpotOrder.objects.filter(
                    owner=owner,
                    archived_at__isnull=True,
                    **account_filter,
                    state__in=("pending", "submitting", "open", "partial", "uncertain"),
                ),
                "account__",
            ),
            "market__",
        )
        .select_related("account__exchange", "market__exchange", "market__quote_asset")
        .order_by("-updated_at")[:LIMIT]
    )
    external = (
        real_accounts(
            ExternalObservation.objects.filter(
                account__owner=owner,
                archived_at__isnull=True,
                **account_filter,
                kind__in=("order", "fill", "history"),
            ),
            "account__",
        )
        .select_related(
            "account__exchange",
            "management_policy__market__exchange",
            "management_policy__market__quote_asset",
        )
        .order_by("-observed_at")[: LIMIT * 2]
    )
    rows = []
    for trade in (() if settings.REAL_SPOT_ONLY else paper):
        row = _paper_row(trade)
        row.update(account_label=trade.account.label, account_id=trade.account_id)
        position = getattr(trade, "position", None)
        protection = getattr(trade, "protection", None)
        row["category"] = "paper_position" if position and position.quantity > 0 else "paper_order"
        entry_at = (
            OrderFill.objects.filter(order__trade=trade)
            .order_by("occurred_at")
            .values_list("occurred_at", flat=True)
            .first()
        )
        markers = [
            {
                "time": fill.occurred_at.isoformat(),
                "price": str(fill.price),
                "slot": fill.target.position,
            }
            for fill in PaperExitFill.objects.filter(trade=trade, target__isnull=False)
            .select_related("target")
            .order_by("occurred_at")[:100]
        ]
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
                entry_at,
                markers,
            )
        )
    for order in live:
        # An order or execution receipt is not evidence of a current holding.
        row = _live_row(order)
        row["category"] = "live_order"
        row["execution_amount"] = str(order.filled_amount) if row["receipt_verified"] else None
        rows.append(_decorate(row, order.market))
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
    selected = request.GET.get("account", "")
    if selected and (not selected.isascii() or not selected.isdecimal() or len(selected) > 18):
        return JsonResponse({"error": "invalid_account"}, status=400)
    if (
        selected
        and not real_accounts(
            UserExchangeAccount.objects.filter(owner=request.user, pk=int(selected))
        ).exists()
    ):
        return JsonResponse({"error": "account_not_found"}, status=404)
    return JsonResponse(
        {
            "cards": _cards(request.user, int(selected) if selected else None),
            "as_of": timezone.now().isoformat(),
        }
    )
