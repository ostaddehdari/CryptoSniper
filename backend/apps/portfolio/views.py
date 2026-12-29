from decimal import Decimal
from time import perf_counter

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from redis.exceptions import RedisError

from apps.accounts.security import session_api_required
from apps.alerts.models import Notification, PriceAlert
from apps.core.public_scope import real_accounts
from apps.exchanges.models import ExchangeMarket, LiveSpotOrder, UserExchangeAccount
from apps.marketdata.feeds import get_quote
from apps.operations.models import ExternalObservation, ExternalTradePolicy
from apps.signals.models import Signal

from .balances import balances_for, capital_by_environment
from .coverage import coverage_for
from .external_utils import normalized_external
from .metrics import summarize, trade_queryset


def dashboard_context(user, params):
    start = perf_counter()
    all_accounts = list(
        real_accounts(UserExchangeAccount.objects.filter(owner=user))
        .select_related("exchange", "accountcontrol")
        .order_by("pk")
    )
    selected = str(params.get("account", ""))
    accounts = [a for a in all_accounts if a.environment != UserExchangeAccount.Environment.SANDBOX]
    if selected:
        account = get_object_or_404(
            real_accounts(UserExchangeAccount.objects.filter(owner=user)),
            pk=selected if selected.isdigit() else 0,
        )
        accounts = [a for a in all_accounts if a.pk == account.pk]
    summary = summarize(
        user,
        trade_queryset(user)
        .filter(account_id__in=[a.pk for a in accounts])
        .exclude(mode="paper" if settings.REAL_SPOT_ONLY else "")
        .order_by("-created_at"),
    )
    balances, cache_ok = balances_for(accounts, user.base_currency)
    capital = capital_by_environment(balances)
    usdt_rows = [
        row
        for card in balances
        for row in card["rows"]
        if row["asset"] == "USDT" and row["wallet"] == "spot" and not row["stale"]
    ]
    usdt_total_known = sum((row["available"] for row in usdt_rows), Decimal("0"))
    usdt_unknown = len(accounts) - len(usdt_rows)
    live_cards = [card for card in balances if card["account"].environment == "live"]
    live_usdt_rows = [
        row
        for card in live_cards
        for row in card["rows"]
        if row["asset"] == "USDT" and row["usdt_free_value"] is not None
    ]
    live_usdt_total_known = sum((row["available"] for row in live_usdt_rows), Decimal("0"))
    live_usdt_unknown = len(live_cards) - len(live_usdt_rows)
    btc_by_exchange = {
        market.exchange_id: market
        for market in ExchangeMarket.objects.filter(
            exchange_id__in=[a.exchange_id for a in accounts],
            symbol="BTC/USDT",
            market_type="spot",
            active=True,
        ).select_related("exchange")
    }
    btc_quotes = []
    for account in accounts:
        if account.status not in {"connected", "restricted"} or not account.permissions.get(
            "can_read"
        ):
            continue
        market = btc_by_exchange.get(account.exchange_id)
        try:
            quote = get_quote(market) if market else None
        except RedisError:
            quote = None
            cache_ok = False
        btc_quotes.append({"account": account, "market": market, "quote": quote})
    managed = list(
        ExternalTradePolicy.objects.filter(
            observation__account_id__in=[a.pk for a in accounts],
            state__in=(ExternalTradePolicy.State.ACTIVE, ExternalTradePolicy.State.EXIT_SUBMITTED),
        )
        .select_related("observation__account", "market", "exit_order")
        .order_by("-updated_at")[:8]
    )
    chart_rows = [
        {
            "market": policy.market,
            "external_id": policy.observation_id,
            "label": policy.observation.account.label,
            "coverage": coverage_for(policy),
        }
        for policy in managed[:4]
    ]
    chart_rows.extend(
        {
            "market": trade.market,
            "trade_id": trade.pk,
            "label": trade.account.label,
            "state": trade.get_state_display(),
        }
        for trade in summary["trades"][:12]
        if trade.state in {"open", "partially_filled", "uncertain"} and trade.stats["remaining"] > 0
    )
    chart_rows = chart_rows[:8]
    signals = Signal.objects.filter(owner=user).select_related("source")
    if selected:
        signals = signals.filter(exchange_account_id=selected)
    result = {
        **summary,
        "accounts": all_accounts,
        "account_cards": balances,
        "usdt_total_known": usdt_total_known,
        "capital_usdt": capital,
        "live_usdt_total_known": live_usdt_total_known,
        "live_usdt_unknown": live_usdt_unknown,
        "usdt_unknown": usdt_unknown,
        "btc_quotes": btc_quotes,
        "managed_positions": [
            {"policy": policy, "coverage": coverage_for(policy)} for policy in managed
        ],
        "chart_rows": chart_rows,
        "selected_account": selected,
        "recent_trades": summary["trades"][:6],
        "live_orders": list(
            LiveSpotOrder.objects.filter(owner=user, account_id__in=[a.pk for a in accounts])
            .select_related("account__exchange", "market")
            .order_by("-created_at")[:8]
        ),
        "active_signals": signals.filter(
            status__in=["new", "parsed", "needs_review", "approved"]
        ).count(),
        "recent_signals": list(signals.order_by("-created_at")[:5]),
        "recent_alerts": list(
            PriceAlert.objects.filter(owner=user)
            .select_related("market")
            .order_by("-updated_at")[:5]
        ),
        "important_notifications": list(
            Notification.objects.filter(owner=user, in_app=True, read_at__isnull=True).order_by(
                "-pk"
            )[:3]
        ),
        "external": [
            {"item": item, **normalized_external(item)}
            for item in ExternalObservation.objects.filter(
                account_id__in=[a.pk for a in accounts],
                kind__in=("order", "fill", "history"),
            )
            .select_related("account__exchange")
            .order_by("-observed_at")[:8]
        ],
        "cache_ok": cache_ok and summary["cache_ok"],
        "as_of": timezone.now(),
        "error": False,
    }
    result["build_ms"] = round((perf_counter() - start) * 1000, 2)
    return result


@login_required
@never_cache
@require_GET
def dashboard(request):
    return render(
        request,
        "core/dashboard.html",
        {
            "nav": "dashboard",
            "accounts": real_accounts(UserExchangeAccount.objects.filter(owner=request.user)),
            "selected_account": request.GET.get("account", ""),
        },
    )


@login_required
@never_cache
@require_GET
def fragment(request):
    try:
        context = dashboard_context(request.user, request.GET)
    except DatabaseError:
        return render(request, "portfolio/error.html", status=503)
    return render(request, "portfolio/panels.html", context)


@session_api_required
@never_cache
@require_GET
def api_dashboard(request):
    try:
        data = dashboard_context(request.user, request.GET)
    except DatabaseError:
        return JsonResponse({"error": "dependencies_unavailable"}, status=503)
    return JsonResponse(
        {
            "as_of": data["as_of"],
            "open_trades": data["open_count"],
            "today_trades": data["today_count"],
            "active_signals": data["active_signals"],
            "pnl": data["buckets"],
            "cache_ok": data["cache_ok"],
            "usdt_total_known": data["usdt_total_known"],
            "capital_usdt": data["capital_usdt"],
            "live_usdt_total_known": data["live_usdt_total_known"],
            "live_usdt_unknown": data["live_usdt_unknown"],
            "usdt_unknown": data["usdt_unknown"],
            "accounts": [
                {
                    "id": c["account"].pk,
                    "label": c["account"].label,
                    "exchange": c["account"].exchange.code,
                    "environment": c["account"].environment,
                    "connection_status": c["account"].status,
                    "can_read": bool(c["account"].permissions.get("can_read")),
                    "spot_free_usdt": next(
                        (
                            row["available"]
                            for row in c["rows"]
                            if row["asset"] == "USDT" and row["usdt_free_value"] is not None
                        ),
                        None,
                    ),
                    "base_currency": c["base_currency"],
                    "known_valuation": c["valuation"],
                    "spot_usdt_valuation": c["spot_usdt_valuation"],
                    "known_available_valuation": c["available_valuation"],
                    "complete": c["complete"],
                    "unvalued_assets": c["unknown"],
                    "balances": c["rows"],
                }
                for c in data["account_cards"]
            ],
            "btc_quotes": [
                {
                    "account_id": row["account"].pk,
                    "market_id": row["market"].pk if row["market"] else None,
                    "price": row["quote"]["price"] if row["quote"] else None,
                    "source": row["quote"]["source"] if row["quote"] else None,
                    "observed_at": row["quote"]["observed_at"] if row["quote"] else None,
                    "stale": row["quote"] is None or row["quote"]["stale"],
                }
                for row in data["btc_quotes"]
            ],
            "build_ms": data["build_ms"],
        }
    )
