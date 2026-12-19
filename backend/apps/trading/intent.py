"""Stage08 atomic Paper intents. All irreversible decisions stay in PostgreSQL."""

import hashlib
import json
import uuid
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.exchanges.models import BalanceSnapshot, UserExchangeAccount
from apps.tradeplans.models import TradePlan

from .models import CapitalReservation, ExecutionOutbox, Order, PaperRiskPolicy, Trade, TradeEvent


class IdempotencyConflict(ValidationError):
    """The same owner/operation key was already committed for a different intent."""


def _d(value):
    try:
        val = Decimal(str(value))
    except (ValueError, TypeError, ArithmeticError) as error:
        raise ValidationError("مبلغ یا حجم معتبر نیست.") from error
    if not val.is_finite() or val <= 0:
        raise ValidationError("مبلغ یا حجم باید مثبت و محدود باشد.")
    return val


def _hash(plan):
    blob = json.dumps(plan.approved_snapshot, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


@transaction.atomic
def queue_paper_trade(owner, plan_id, *, request_key):
    """Plan owner, account lock, quote reservation, order/outbox are atomic."""
    if not isinstance(request_key, uuid.UUID):
        raise ValidationError("شناسه یکتای درخواست UUID معتبر نیست.")
    plan = (
        TradePlan.objects.select_for_update()
        .select_related("exchange_account", "market", "market__quote_asset")
        .get(owner=owner, pk=plan_id, status=TradePlan.Status.READY)
    )
    account = (
        UserExchangeAccount.objects.select_for_update()
        .select_related("exchange")
        .get(pk=plan.exchange_account_id, owner=owner)
    )
    from apps.operations.models import AccountControl

    control, _ = AccountControl.objects.get_or_create(account=account)
    control = AccountControl.objects.select_for_update().get(pk=control.pk)
    digest = _hash(plan)
    previous = Trade.objects.filter(owner=owner, request_key=request_key).first()
    if previous:
        if previous.request_hash != digest or previous.plan_id != plan.pk:
            raise IdempotencyConflict("کلید تکراری برای برنامه یا Snapshot دیگری استفاده شده است.")
        return previous, False
    if control.paused:
        raise ValidationError("اجرای جدید این حساب متوقف است؛ مرکز عملیات را بررسی کنید.")
    if account.environment != "paper" or account.exchange.adapter_code != "simulator":
        raise ValidationError("این مرحله فقط برای حساب شبیه‌ساز Paper مجاز است.")
    if account.status != "connected" or not account.permissions.get("can_read"):
        raise ValidationError("حساب Paper فعال و تأییدشده نیست.")
    market = plan.market
    if not market.active or market.market_type not in {"spot", "margin"}:
        raise ValidationError("بازار Paper فعال Spot یا Margin لازم است.")
    if market.market_type == "spot" and (plan.side != "long" or plan.leverage != Decimal("1")):
        raise ValidationError("Spot Paper فقط Long با اهرم ۱ است.")
    if market.market_type == "margin" and (
        plan.side not in {"long", "short"}
        or not account.permissions.get("can_trade_margin")
        or plan.leverage <= Decimal("1")
        or plan.leverage > market.max_leverage
    ):
        raise ValidationError("جهت، مجوز یا اهرم Margin Paper معتبر نیست.")
    snap = plan.approved_snapshot
    if snap.get("entry_mode", "limit") == "market":
        if (
            Trade.objects.filter(owner=owner, plan=plan)
            .exclude(state__in=[Trade.State.FAILED, Trade.State.CANCELLED])
            .exists()
        ):
            raise ValidationError("برای این طرح قبلاً معامله Paper Market ثبت شده است.")
        # This is an internal simulated execution, never an exchange-market order.
        # Confirm the simulator's own execution reference, not a public display cache.
        from apps.exchanges.adapters import get_adapter

        ticker = get_adapter("simulator", credentials={}, environment="paper").fetch_ticker(
            market.symbol
        )
        if (
            market.market_type != "spot"
            or ticker.symbol != market.symbol
            or ticker.price != _d(snap.get("entry_price"))
            or abs((timezone.now() - ticker.observed_at).total_seconds()) > 5
        ):
            raise ValidationError("قیمت اجرای Paper Market تغییر کرده؛ طرح تازه بسازید.")
    if snap.get("execution_enabled") is not False or snap.get("market_id") != market.pk:
        raise ValidationError("Snapshot معتبر نیست.")
    quantity = _d(snap.get("quantity"))
    capital = _d(snap.get("estimated_collateral_and_entry_fee"))
    entry_price = _d(snap.get("entry_price"))
    if quantity * entry_price < (market.min_notional or Decimal("1e50")):
        raise ValidationError("حداقل ارزش سفارش رعایت نشده است.")
    policy, _ = PaperRiskPolicy.objects.get_or_create(owner=owner)
    if (
        Trade.objects.filter(
            account=account,
            state__in=(
                Trade.State.QUEUED,
                Trade.State.SUBMITTING,
                Trade.State.PARTIAL,
                Trade.State.OPEN,
                Trade.State.UNCERTAIN,
            ),
        ).count()
        >= policy.max_active_trades
    ):
        raise ValidationError("سقف تعداد معاملات فعال Paper تکمیل شده است.")
    if capital > policy.max_capital_per_trade:
        raise ValidationError("مبلغ معامله از سقف سرمایه Paper بیشتر است.")
    latest = (
        BalanceSnapshot.objects.filter(
            exchange_account=account, asset=market.quote_asset, wallet_scope="spot"
        )
        .order_by("-captured_at")
        .first()
    )
    if latest is None or latest.captured_at < timezone.now() - timedelta(minutes=15):
        raise ValidationError("موجودی جدید و معتبر لازم است.")
    committed = CapitalReservation.objects.filter(
        account=account, quote_asset=market.quote_asset, active=True
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    # Includes spent allocations until explicit paper reset; no false double spending.
    if committed + capital > policy.max_total_allocated:
        raise ValidationError("سقف سرمایه تخصیص‌یافته در حساب Paper تکمیل شده است.")
    if latest.free_balance - committed < capital:
        raise ValidationError("موجودی آزاد بعد از رزروهای هم‌زمان کافی نیست.")
    trade = Trade.objects.create(
        owner=owner,
        account=account,
        market=market,
        plan=plan,
        signal=plan.origin_signal,
        request_key=request_key,
        request_hash=digest,
        quantity=quantity,
        entry_price=entry_price,
        capital_reserved=capital,
        snapshot=dict(snap),
        side="buy" if plan.side == "long" else "sell",
    )
    CapitalReservation.objects.create(
        trade=trade,
        account=account,
        quote_asset=market.quote_asset,
        amount=capital,
    )
    order = Order.objects.create(
        trade=trade,
        account=account,
        client_order_id=f"cs-paper-{trade.pk}",
        quantity=quantity,
        price=entry_price,
    )
    ExecutionOutbox.objects.create(order=order)
    TradeEvent.objects.create(
        trade=trade, event_type="QUEUED", payload={"mode": "paper", "order_id": order.pk}
    )
    if market.market_type == "margin":
        from .margin import create_margin_loan

        create_margin_loan(trade.pk)
    return trade, True
