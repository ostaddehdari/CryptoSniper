"""Owner-scoped read-only Fix Loss calculation for the unified new-trade screen."""

import json
from datetime import timedelta
from decimal import Decimal, localcontext

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.accounts.security import session_api_required
from apps.core.public_scope import real_accounts
from apps.exchanges.fees import require_fee
from apps.exchanges.models import (
    BalanceSnapshot,
    ExchangeMarket,
    LiveSpotOrder,
    UserExchangeAccount,
)
from apps.trading.models import CapitalReservation

from .fixed_loss_math import historical_notional, size_fixed_loss

ZERO = Decimal("0")


class FixLossForm(forms.Form):
    account = forms.IntegerField(min_value=1, max_value=9223372036854775807)
    market = forms.IntegerField(min_value=1, max_value=9223372036854775807)
    entry = forms.DecimalField(
        max_digits=32, decimal_places=16, min_value=Decimal("0.0000000000000001")
    )
    stop = forms.DecimalField(
        max_digits=32, decimal_places=16, min_value=Decimal("0.0000000000000001")
    )
    risk_mode = forms.ChoiceField(choices=(("usdt", "USDT"), ("percent", "Percent")))
    risk_value = forms.DecimalField(
        max_digits=32, decimal_places=16, min_value=Decimal("0.0000000000000001")
    )
    slippage_percent = forms.DecimalField(
        max_digits=7, decimal_places=4, min_value=ZERO, max_value=Decimal("99.9999"), required=False
    )
    entry_mode = forms.ChoiceField(choices=(("limit", "Limit"),))
    side = forms.ChoiceField(choices=(("long", "Long"),))


def _reserved(account, market):
    if account.environment == "paper":
        return (
            CapitalReservation.objects.filter(
                account=account, quote_asset=market.quote_asset, active=True
            ).aggregate(total=Sum("amount"))["total"]
            or ZERO
        )
    if account.environment != "live":
        raise ValidationError("محیط حساب برای Fix Loss پشتیبانی نمی‌شود.")
    # Align with the existing Live admission reservation policy. Unknown intents
    # fail closed; a conservative subtraction may include already locked funds.
    reserved = ZERO
    for order in LiveSpotOrder.objects.filter(
        account=account,
        market__quote_asset_id=market.quote_asset_id,
        side="buy",
        state__in=("pending", "submitting", "open", "partial", "uncertain"),
    ).select_related("market"):
        fee = require_fee(account, order.market, for_execution=True).taker_fee
        if order.approved_fee_rate is not None:
            fee = max(fee, order.approved_fee_rate)
        if (
            not order.price
            or fee is None
            or not ZERO <= fee < Decimal("1")
            or not ZERO <= order.filled_amount <= order.amount
        ):
            raise ValidationError("رزرو سفارش خرید قبلی نامشخص است؛ تطبیق لازم است.")
        factor = Decimal("1.01") if order.order_type == "market" else Decimal("1")
        reserved += (order.amount - order.filled_amount) * order.price * (1 + fee) * factor
    return reserved


@session_api_required
@never_cache
@require_POST
def api_fix_loss(request):
    if request.content_type != "application/json":
        return JsonResponse({"error": "application/json لازم است."}, status=415)
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError
    except (ValueError, TypeError):
        return JsonResponse({"error": "ورودی JSON معتبر نیست."}, status=400)
    form = FixLossForm(data)
    if not form.is_valid():
        return JsonResponse({"errors": form.errors.get_json_data()}, status=422)
    data = form.cleaned_data
    account = (
        real_accounts(UserExchangeAccount.objects.for_user(request.user))
        .filter(
            pk=data["account"], status__in=("connected", "restricted"), permissions__can_read=True
        )
        .first()
    )
    if not account:
        return JsonResponse({"error": "حساب مجاز پیدا نشد."}, status=404)
    market = (
        ExchangeMarket.objects.filter(
            pk=data["market"],
            exchange_id=account.exchange_id,
            active=True,
            market_type="spot",
            quote_asset__symbol="USDT",
        )
        .select_related("quote_asset")
        .first()
    )
    if not market:
        return JsonResponse(
            {"error": "Fix Loss فقط برای بازار Spot USDT همان حساب است."}, status=404
        )
    now = timezone.now()
    oldest, latest_time = now - timedelta(minutes=15), now + timedelta(seconds=5)
    balance = (
        BalanceSnapshot.objects.filter(
            exchange_account=account, asset=market.quote_asset, wallet_scope="spot"
        )
        .order_by("-captured_at", "-pk")
        .first()
    )
    try:
        if not market.synced_at or not oldest <= market.synced_at <= latest_time:
            raise ValidationError("قواعد بازار تازه نیست؛ ابتدا همگام‌سازی کنید.")
        if not balance or not oldest <= balance.captured_at <= latest_time:
            raise ValidationError("موجودی تتر آزاد تازه نیست؛ ابتدا همگام‌سازی کنید.")
        if (
            not market.price_step
            or market.price_step <= ZERO
            or not market.amount_step
            or market.amount_step <= ZERO
            or not market.min_notional
            or market.min_notional <= ZERO
        ):
            raise ValidationError("گام‌ها یا حداقل سفارش بازار نامعلوم است.")
        fee = require_fee(account, market, now=now)
        entry, stop = data["entry"], data["stop"]
        with localcontext() as ctx:
            ctx.prec = 60
            if entry % market.price_step or stop % market.price_step:
                raise ValidationError("ورود و SL باید با گام قیمت صرافی سازگار باشند.")
            if stop >= entry:
                raise ValidationError("برای Long، حد ضرر باید پایین‌تر از Entry باشد.")
            reserved = _reserved(account, market)
            available = max(ZERO, balance.free_balance - reserved)
            risk_value = data["risk_value"]
            if data["risk_mode"] == "percent":
                if risk_value > Decimal("20"):
                    raise ValidationError("در روش درصدی، حداکثر ورودی تاریخی ۲۰٪ است.")
                budget = available * risk_value / 100
                gross = historical_notional(available, risk_value, entry, stop)
            else:
                budget = risk_value
                gross = budget / ((entry - stop) / entry)
        result = size_fixed_loss(
            entry=entry,
            stop=stop,
            available=available,
            loss_budget=budget,
            taker_fee=fee.taker_fee,
            lot_step=market.amount_step,
            min_notional=market.min_notional,
            min_amount=market.min_amount,
            max_amount=market.max_amount,
            slippage_percent=data["slippage_percent"] or ZERO,
        )
        return JsonResponse(
            {
                **{
                    key: format(value, "f") if isinstance(value, Decimal) else value
                    for key, value in result.items()
                },
                "free_usdt": format(balance.free_balance, "f"),
                "reserved_usdt": format(reserved, "f"),
                "available_usdt": format(available, "f"),
                "historical_gross_notional": format(gross, "f"),
                "balance_captured_at": balance.captured_at.isoformat(),
                "fee_rate": format(fee.taker_fee, "f"),
                "fee_source": fee.source,
                "fee_verified": fee.verified,
                "advisory_only": True,
                "execution_enabled": False,
            }
        )
    except (ValidationError, ValueError, ArithmeticError) as error:
        return JsonResponse(
            {
                "error": "؛ ".join(error.messages)
                if isinstance(error, ValidationError)
                else str(error)
            },
            status=422,
        )
