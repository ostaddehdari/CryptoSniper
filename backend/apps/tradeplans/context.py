"""Authenticated, owner-scoped input context; market prices are display-only."""

import json
from datetime import timedelta
from decimal import Decimal

from django import forms
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.security import session_api_required
from apps.core.public_scope import real_accounts
from apps.exchanges.adapters import AdapterError
from apps.exchanges.fees import (
    OWNER_SOURCE,
    FeeUnavailable,
    fee_status,
    refresh_cache_key,
    refresh_provider_fee,
    store_fee,
)
from apps.exchanges.models import BalanceSnapshot, ExchangeMarket, UserExchangeAccount
from apps.exchanges.preview_balance import BalanceUnavailable, ensure_preview_balance
from apps.marketdata.feeds import get_quote


@session_api_required
@never_cache
@require_GET
def manual_context(request):
    try:
        account_id, market_id = (
            int(request.GET.get("account", "")),
            int(request.GET.get("market", "")),
        )
    except (TypeError, ValueError):
        return JsonResponse({"error": "شناسه حساب و بازار لازم است."}, status=400)
    account = (
        real_accounts(UserExchangeAccount.objects.for_user(request.user))
        .filter(pk=account_id, status__in=("connected", "restricted"), permissions__can_read=True)
        .select_related("exchange")
        .first()
    )
    if account is None:
        return JsonResponse({"error": "حساب مجاز پیدا نشد."}, status=404)
    market = (
        ExchangeMarket.objects.filter(pk=market_id, exchange=account.exchange, active=True)
        .select_related("quote_asset")
        .first()
    )
    if market is None:
        return JsonResponse({"error": "بازار حساب مجاز نیست."}, status=404)
    fee = fee_status(account, market)
    quote = get_quote(market)
    balance = (
        BalanceSnapshot.objects.filter(
            exchange_account=account, asset=market.quote_asset, wallet_scope="spot"
        )
        .order_by("-captured_at")
        .first()
    )
    current_price = Decimal(quote["price"]) if quote and not quote["stale"] else None
    entry = request.GET.get("entry", "")
    distances = {}
    if current_price is not None:
        try:
            requested_entry = Decimal(entry)
            if requested_entry > 0 and requested_entry.is_finite():
                distances["price_to_entry_percent"] = str(
                    ((current_price - requested_entry) / requested_entry) * Decimal("100")
                )
        except (TypeError, ValueError, ArithmeticError):
            pass
    return JsonResponse(
        {
            "account": {
                "id": account.pk,
                "exchange": account.exchange.name,
                "adapter": account.exchange.adapter_code,
                "status": account.status,
            },
            "market": {
                "id": market.pk,
                "symbol": market.symbol,
                "quote_asset": market.quote_asset.symbol,
                "market_type": market.market_type,
                "tick_size": str(market.price_step) if market.price_step else None,
                "lot_step": str(market.amount_step) if market.amount_step else None,
                "max_leverage": str(market.max_leverage),
                "maker_fee": fee.get("maker_fee"),
                "taker_fee": fee.get("taker_fee"),
                "min_notional": str(market.min_notional) if market.min_notional else None,
            },
            "fee": fee,
            "quote": quote,
            "price_stale": quote is None or quote["stale"],
            "balance": (
                {
                    "free": str(balance.free_balance),
                    "locked": str(balance.locked_balance),
                    "total": str(balance.total_balance),
                    "asset": market.quote_asset.symbol,
                    "captured_at": balance.captured_at.isoformat(),
                    "stale": not (
                        timezone.now() - timedelta(minutes=15)
                        <= balance.captured_at
                        <= timezone.now() + timedelta(seconds=5)
                    ),
                }
                if balance
                else None
            ),
            "distances": distances,
            "execution_enabled": False,
        }
    )


@session_api_required
@never_cache
@require_POST
def manual_balance(request):
    """Owner-scoped authenticated quote wallet read; never place an order."""
    if request.content_type != "application/json":
        return JsonResponse({"error": "application/json لازم است."}, status=415)
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError
        account_id, market_id = int(data["account"]), int(data["market"])
        if not 0 < account_id <= 9223372036854775807 or not 0 < market_id <= 9223372036854775807:
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        return JsonResponse({"error": "شناسه حساب و بازار معتبر نیست."}, status=400)
    account = (
        real_accounts(UserExchangeAccount.objects.for_user(request.user))
        .filter(pk=account_id, status__in=("connected", "restricted"), permissions__can_read=True)
        .select_related("exchange")
        .first()
    )
    if account is None:
        return JsonResponse({"error": "حساب مجاز پیدا نشد."}, status=404)
    market = (
        ExchangeMarket.objects.filter(
            pk=market_id, exchange=account.exchange, active=True, market_type="spot"
        )
        .select_related("quote_asset")
        .first()
    )
    if market is None:
        return JsonResponse({"error": "بازار Spot همان حساب لازم است."}, status=404)
    try:
        balance = ensure_preview_balance(account, market, force=data.get("force") is True)
    except BalanceUnavailable as error:
        return JsonResponse({"error": error.messages[0], "code": error.code}, status=422)
    return JsonResponse(
        {
            "balance": {
                "free": str(balance.free_balance),
                "locked": str(balance.locked_balance),
                "total": str(balance.total_balance),
                "asset": market.quote_asset.symbol,
                "captured_at": balance.captured_at.isoformat(),
                "stale": False,
            },
            "execution_enabled": False,
        }
    )


class OwnerFeeForm(forms.Form):
    maker_percent = forms.DecimalField(
        min_value=Decimal("0"), max_value=Decimal("99.9999999999"), max_digits=12, decimal_places=10
    )
    taker_percent = forms.DecimalField(
        min_value=Decimal("0.0000000001"),
        max_value=Decimal("99.9999999999"),
        max_digits=12,
        decimal_places=10,
    )


@session_api_required
@never_cache
@require_POST
def manual_fee(request):
    """Owner-scoped fee refresh or explicit dashboard-rate estimate; no order writes."""
    if request.content_type != "application/json":
        return JsonResponse({"error": "application/json لازم است."}, status=415)
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError
        account_id, market_id = int(data["account"]), int(data["market"])
        if not 0 < account_id <= 9223372036854775807 or not 0 < market_id <= 9223372036854775807:
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        return JsonResponse({"error": "شناسه حساب و بازار معتبر نیست."}, status=400)
    account = (
        real_accounts(UserExchangeAccount.objects.for_user(request.user))
        .filter(pk=account_id, status__in=("connected", "restricted"), permissions__can_read=True)
        .select_related("exchange")
        .first()
    )
    if not account:
        return JsonResponse({"error": "حساب مجاز پیدا نشد."}, status=404)
    market = ExchangeMarket.objects.filter(
        pk=market_id, exchange=account.exchange, active=True, market_type="spot"
    ).first()
    if not market:
        return JsonResponse({"error": "بازار Spot همان حساب لازم است."}, status=404)
    try:
        action = data.get("action")
        if action == "owner_observed":
            if data.get("confirmed") is not True:
                raise FeeUnavailable(
                    "مشاهده نرخ واقعی حساب در صرافی را تأیید کنید.", code="fee_confirmation"
                )
            form = OwnerFeeForm(data)
            if not form.is_valid():
                raise FeeUnavailable("درصد Maker/Taker معتبر وارد کنید.", code="fee_invalid")
            store_fee(
                account,
                market,
                maker=form.cleaned_data["maker_percent"] / Decimal("100"),
                taker=form.cleaned_data["taker_percent"] / Decimal("100"),
                source=OWNER_SOURCE,
            )
        elif action == "refresh":
            key = refresh_cache_key(account, market)
            if not cache.add(key, 1, timeout=30):
                return JsonResponse({"error": "کمی صبر کنید و دوباره تلاش کنید."}, status=429)
            refresh_provider_fee(
                account, market, confirm_v3=data.get("confirm_v3_read_only") is True
            )
        else:
            return JsonResponse({"error": "عملیات کارمزد نامعتبر است."}, status=400)
    except FeeUnavailable as error:
        clean = fee_status(account, market)
        return JsonResponse(
            {"error": error.messages[0], "code": error.code, "fee": clean}, status=422
        )
    except (AdapterError, ValidationError, ImproperlyConfigured):
        return JsonResponse(
            {
                "error": "API کارمزد حساب پاسخ معتبر نداد؛ نرخ جدید ذخیره نشد.",
                "code": "fee_provider_unavailable",
            },
            status=422,
        )
    return JsonResponse({"fee": fee_status(account, market), "execution_enabled": False})
