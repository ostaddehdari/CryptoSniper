import uuid
from decimal import ROUND_DOWN, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.audit import record_audit
from apps.exchanges.adapters import AdapterError, get_adapter
from apps.exchanges.live_orders import queue_live_spot_order
from apps.exchanges.models import LiveSpotOrder, UserExchangeAccount
from apps.exchanges.security import get_account_credentials
from apps.exchanges.tasks import live_spot_order
from apps.operations.models import ExternalObservation, ExternalTradePolicy

from .external_utils import normalized_external

BALANCE_MAX_AGE_SECONDS = 120


def _validate_adoption(item, data, existing):
    """Recheck the submitted contract under the account lock before creating a policy."""
    account = item.account
    observed = normalized_external(item)
    if item.kind not in {"fill", "history"} or not observed["manageable"]:
        raise ValidationError(
            "فقط خرید اجراشده با رسید معتبر برای پذیرش مجاز است؛ سفارش باز موقعیت نیست."
        )
    if data.get("confirmed") is not True:
        raise ValidationError("تأیید صریح مالک برای حجم و مبنای ورود لازم است.")
    market = data.get("market")
    if (
        market is None
        or market.exchange_id != account.exchange_id
        or market.market_type != "spot"
        or not market.active
        or market.symbol.replace("/", "") != observed["symbol"].replace("/", "")
    ):
        raise ValidationError("بازار Spot این حساب با رسید اجرا تطبیق ندارد.")
    amount = data.get("remaining_amount")
    entry = data.get("entry_price")
    if not amount or amount <= 0 or not entry or entry <= 0:
        raise ValidationError("حجم باقی‌مانده و مبنای ورود معتبر لازم است.")
    if not market.amount_step or amount % market.amount_step:
        raise ValidationError("Lot Step بازار یا حجم پذیرفته‌شده معتبر نیست.")
    if (
        not data.get("stop_loss")
        or not data.get("tp1")
        or not (data["stop_loss"] < entry < data["tp1"])
    ):
        raise ValidationError("SL و TP باید با مبنای ورود Spot Long سازگار باشند.")
    if observed["executed_amount"] is None or amount > observed["executed_amount"]:
        raise ValidationError("حجم پذیرفته‌شده از مقدار اجراشدهٔ ثبت‌شده بیشتر است.")
    if existing and existing.state in {"active", "exit_submitted"}:
        raise ValidationError("سیاست فعال یا خروج در جریان را نمی‌توان دوباره پذیرفت.")
    if (
        existing
        and existing.exit_order_id
        and existing.exit_order.state not in {"failed", "cancelled"}
    ):
        raise ValidationError("تعهد خروج قبلی هنوز تعیین تکلیف نشده است.")
    latest = (
        account.balance_snapshots.select_for_update()
        .filter(asset=market.base_asset, wallet_scope="spot")
        .order_by("-captured_at")
        .first()
    )
    if (
        latest is None
        or latest.captured_at > timezone.now()
        or (timezone.now() - latest.captured_at).total_seconds() > BALANCE_MAX_AGE_SECONDS
    ):
        raise ValidationError("موجودی Spot تازه نیست؛ حساب را همگام کنید.")
    reserved = sum(
        ExternalTradePolicy.objects.filter(
            observation__account=account,
            market__base_asset=market.base_asset,
            state__in=("active", "exit_submitted"),
        )
        .exclude(pk=existing.pk if existing else None)
        .values_list("remaining_amount", flat=True),
        Decimal(0),
    )
    pending_sell = sum(
        (
            max(order.amount - order.filled_amount, Decimal(0))
            for order in LiveSpotOrder.objects.filter(
                account=account,
                market__base_asset=market.base_asset,
                side="sell",
                state__in=("pending", "submitting", "open", "partial", "uncertain"),
            )
        ),
        Decimal(0),
    )
    # A provider-side sell may reserve the same asset without a local LiveSpotOrder.
    # Its absence from a later open-order response is not proof of cancellation.
    for order in ExternalObservation.objects.filter(account=account, kind="order"):
        observed_order = normalized_external(order)
        if (
            observed_order["side"] == "sell"
            and observed_order["symbol"].replace("/", "") == market.symbol.replace("/", "")
            and observed_order["status"] not in {"filled", "cancelled", "canceled", "failed"}
        ):
            raise ValidationError("سفارش فروش صرافی هنوز تعیین تکلیف نشده است؛ ابتدا تطبیق کنید.")
    if amount + reserved + pending_sell > latest.free_balance:
        raise ValidationError("موجودی آزاد پس از تعهدهای خروج برای این حجم کافی نیست.")


@transaction.atomic
def apply_external_policy(owner, observation_id, data):
    item = (
        ExternalObservation.objects.select_for_update()
        .select_related("account__exchange")
        .get(pk=observation_id, account__owner=owner)
    )
    account = item.account
    if not settings.LIVE_TRADING_ENABLED:
        raise ValidationError("اجرای Live روی سرور خاموش است.")
    UserExchangeAccount.objects.select_for_update().get(pk=account.pk)
    account.refresh_from_db()
    if (
        account.environment != "live"
        or account.status != "connected"
        or not account.trading_enabled
        or account.permissions.get("can_read") is not True
        or account.permissions.get("can_trade_spot") is not True
        or account.permissions.get("can_withdraw") is not False
    ):
        raise ValidationError("حساب برای مدیریت Live ایمن و مجاز نیست.")
    policy = ExternalTradePolicy.objects.select_for_update().filter(observation=item).first()
    _validate_adoption(item, data, policy)
    if policy is None:
        policy = ExternalTradePolicy(observation=item)
    policy.market = data["market"]
    for name in (
        "entry_price",
        "remaining_amount",
        "stop_loss",
        "tp1",
        "tp2",
        "tp3",
        "trailing_enabled",
        "trailing_sl_enabled",
        "trailing_trigger",
        "trailing_distance_percent",
    ):
        setattr(policy, name, data.get(name))
    policy.effective_stop = data["stop_loss"]
    policy.trailing_active = False
    policy.high_water = None
    policy.state = ExternalTradePolicy.State.ACTIVE
    policy.exit_order = None
    policy.exit_request_key = uuid.uuid4()
    if policy.pk:
        policy.version += 1
    policy.save()
    record_audit(
        "external.management_enabled",
        user=owner,
        metadata={"observation_id": item.pk, "policy_id": policy.pk, "market_id": policy.market_id},
    )
    return policy


def _target_price(policy):
    return {1: policy.tp1, 2: policy.tp2, 3: policy.tp3}.get(policy.trailing_trigger)


def monitor_policy(policy_id):
    policy = ExternalTradePolicy.objects.select_related(
        "observation__account__exchange", "market"
    ).get(pk=policy_id)
    if policy.state != ExternalTradePolicy.State.ACTIVE:
        return policy.state
    account = policy.observation.account
    if (
        not settings.LIVE_TRADING_ENABLED
        or account.status != "connected"
        or not account.trading_enabled
        or account.permissions.get("can_trade_spot") is not True
        or account.permissions.get("can_withdraw") is not False
    ):
        return "safety_gate_closed"
    adapter = get_adapter(
        account.exchange.adapter_code,
        credentials=get_account_credentials(account),
        environment=account.environment,
    )
    ticker = adapter.fetch_ticker(policy.market.symbol)
    price = ticker.price
    with transaction.atomic():
        policy = (
            ExternalTradePolicy.objects.select_for_update()
            .select_related("observation__account__exchange", "market")
            .get(pk=policy_id)
        )
        if policy.state != ExternalTradePolicy.State.ACTIVE:
            return policy.state
        changed = False
        if (
            policy.trailing_sl_enabled
            and price >= policy.tp1
            and policy.effective_stop < policy.entry_price
        ):
            policy.effective_stop = policy.entry_price
            changed = True
        trigger_price = _target_price(policy)
        if policy.trailing_enabled and trigger_price is None:
            policy.state = ExternalTradePolicy.State.ERROR
            policy.save(update_fields=("state", "updated_at"))
            return "invalid_trigger"
        if policy.trailing_enabled and price >= trigger_price:
            if not policy.trailing_active:
                policy.trailing_active = True
                policy.high_water = price
                changed = True
            else:
                policy.high_water = max(policy.high_water or price, price)
            derived = (
                policy.high_water
                * (Decimal("100") - policy.trailing_distance_percent)
                / Decimal("100")
            )
            if derived > policy.effective_stop:
                policy.effective_stop = derived
                changed = True
        if price > policy.effective_stop:
            if changed:
                policy.version += 1
                policy.save()
            return "monitored"
        step = policy.market.price_step
        exit_price = price
        if step and step > 0:
            exit_price = (price / step).to_integral_value(rounding=ROUND_DOWN) * step
        order, created = queue_live_spot_order(
            policy.observation.account.owner,
            account,
            {
                "request_key": policy.exit_request_key,
                "market": policy.market,
                "side": "sell",
                "amount": policy.remaining_amount,
                "price": exit_price,
            },
        )
        policy.exit_order = order
        policy.state = ExternalTradePolicy.State.EXIT_SUBMITTED
        policy.version += 1
        policy.save()
        record_audit(
            "external.exit_queued",
            user=account.owner,
            metadata={"policy_id": policy.pk, "order_id": order.pk},
        )
        if created:
            transaction.on_commit(
                lambda order_id=order.pk: live_spot_order.apply_async(
                    args=[order_id], queue="orders"
                )
            )
        return "exit_submitted"


def monitor_active_external_trades():
    outcomes = {"monitored": 0, "submitted": 0, "errors": 0}
    ids = list(
        ExternalTradePolicy.objects.filter(state=ExternalTradePolicy.State.ACTIVE)
        .order_by("updated_at")
        .values_list("pk", flat=True)[:50]
    )
    for policy_id in ids:
        try:
            status = monitor_policy(policy_id)
            if status == "exit_submitted":
                outcomes["submitted"] += 1
            else:
                outcomes["monitored"] += 1
        except (AdapterError, ValidationError, ValueError, ArithmeticError, OSError, TimeoutError):
            outcomes["errors"] += 1
    return outcomes
