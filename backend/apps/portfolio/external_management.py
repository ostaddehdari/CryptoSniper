import uuid
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.audit import record_audit
from apps.exchanges.adapters import AdapterError, OrderStatus, get_adapter
from apps.exchanges.live_orders import _validate_receipt, queue_live_spot_order
from apps.exchanges.security import get_account_credentials
from apps.exchanges.tasks import live_spot_order
from apps.operations.models import ExternalObservation, ExternalTradePolicy, WorkerHeartbeat
from apps.trading.boundary import require_approved_live_spot_provider

from .external_utils import normalized_external


@transaction.atomic
def apply_external_policy(owner, observation_id, data):
    account_id = ExternalObservation.objects.values_list("account_id", flat=True).get(
        pk=observation_id, account__owner=owner
    )
    if not settings.LIVE_TRADING_ENABLED:
        raise ValidationError("اجرای Live روی سرور خاموش است.")
    if data.get("confirmed") is not True:
        raise ValidationError("تأیید صریح مالک برای واگذاری مدیریت لازم است.")
    from apps.exchanges.models import UserExchangeAccount

    account = (
        UserExchangeAccount.objects.select_for_update()
        .select_related("exchange")
        .get(pk=account_id, owner=owner)
    )
    item = ExternalObservation.objects.select_for_update().get(pk=observation_id, account=account)
    if (
        account.environment != "live"
        or account.status != "connected"
        or not account.trading_enabled
        or account.permissions.get("can_trade_spot") is not True
        or account.permissions.get("can_withdraw") is not False
    ):
        raise ValidationError("حساب برای مدیریت Live ایمن و مجاز نیست.")
    require_approved_live_spot_provider(account)
    # Existing provider TP sells are not owned by this application. Never adopt
    # stock already reserved in a provider order or cancel an unrelated order.
    adapter = get_adapter(
        account.exchange.adapter_code,
        credentials=get_account_credentials(account),
        environment=account.environment,
    )
    observed = normalized_external(item)
    if not observed["manageable"] or item.kind not in {"fill", "history", "order"}:
        raise ValidationError("خرید اجراشده با Entry و حجم معتبر برای واگذاری لازم است.")
    market = data.get("market")
    amount = data.get("remaining_amount")
    if (
        not market
        or market.exchange_id != account.exchange_id
        or market.market_type != "spot"
        or not market.active
        or market.symbol != observed["symbol"]
        or data.get("entry_price") != observed["entry"]
        or amount is None
        or amount <= 0
        or amount > observed["amount"]
        or (market.amount_step and amount % market.amount_step)
    ):
        raise ValidationError("بازار، Entry یا حجم با اجرای تأییدشده سازگار نیست.")
    if any(
        row.symbol.upper() == market.symbol.upper() and row.side.lower() == "sell"
        for row in adapter.fetch_open_orders()
    ):
        raise ValidationError(
            "برای این بازار فروش باز در صرافی وجود دارد؛ پیش از واگذاری آن را دستی بررسی کنید."
        )
    entry = data["entry_price"]
    if (
        data.get("stop_loss") is None
        or not 0 < data["stop_loss"] < entry
        or data.get("tp1") is None
        or data["tp1"] <= entry
    ):
        raise ValidationError("SL و TP معاملهٔ موجود معتبر نیستند.")
    # Serialize reservations for all observations of this account. A separate
    # observed fill must not claim units already managed by another policy.
    balance = (
        account.balance_snapshots.filter(asset_id=market.base_asset_id, wallet_scope="spot")
        .order_by("-captured_at")
        .first()
    )
    if not balance or balance.captured_at < timezone.now() - timedelta(minutes=15):
        raise ValidationError("موجودی تازه برای پذیرش معامله موجود لازم است.")
    reserved = sum(
        ExternalTradePolicy.objects.filter(
            observation__account=account,
            market=market,
            state__in=(ExternalTradePolicy.State.ACTIVE, ExternalTradePolicy.State.EXIT_SUBMITTED),
        )
        .exclude(observation=item)
        .values_list("remaining_amount", flat=True),
        Decimal("0"),
    )
    if amount + reserved > balance.free_balance:
        raise ValidationError("حجم باقیمانده پس از کسر معاملات تحت مدیریت کافی نیست.")
    policy = ExternalTradePolicy.objects.select_for_update().filter(observation=item).first()
    if policy is None:
        policy = ExternalTradePolicy(observation=item)
    elif policy.exit_order_id and policy.exit_order.state not in {"failed", "cancelled"}:
        raise ValidationError("برای این معامله قبلاً سفارش خروج ثبت شده است.")
    policy.market = data["market"]
    for name in (
        "entry_price",
        "remaining_amount",
        "stop_loss",
        "tp1",
        "tp2",
        "tp3",
        "tp4",
        "trailing_enabled",
        "trailing_sl_enabled",
        "trailing_trigger",
        "trailing_distance_percent",
    ):
        setattr(policy, name, data.get(name))
    policy.effective_stop = data["stop_loss"]
    policy.trailing_active = False
    policy.high_water = None
    policy.last_feed_at = None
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
    return {1: policy.tp1, 2: policy.tp2, 3: policy.tp3, 4: policy.tp4}.get(policy.trailing_trigger)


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
    now = timezone.now()
    if (
        ticker.symbol.upper() != policy.market.symbol.upper()
        or price is None
        or not price.is_finite()
        or price <= 0
        or not ticker.observed_at
        or ticker.observed_at < now - timedelta(seconds=25)
        or ticker.observed_at > now + timedelta(seconds=5)
    ):
        return "stale_price"
    if not WorkerHeartbeat.objects.filter(
        queue="trailing", seen_at__gte=now - timedelta(seconds=95)
    ).exists():
        return "worker_unhealthy"
    with transaction.atomic():
        from apps.exchanges.models import UserExchangeAccount

        account = UserExchangeAccount.objects.select_for_update().get(pk=account.pk)
        policy = (
            ExternalTradePolicy.objects.select_for_update()
            .select_related("observation__account__exchange", "market")
            .get(pk=policy_id)
        )
        if policy.state != ExternalTradePolicy.State.ACTIVE:
            return policy.state
        if (
            account.status != "connected"
            or not account.trading_enabled
            or account.permissions.get("can_trade_spot") is not True
            or account.permissions.get("can_withdraw") is not False
        ):
            return "safety_gate_closed"
        policy.last_feed_at = ticker.observed_at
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
            policy.save(update_fields=("state", "last_feed_at", "updated_at"))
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
            else:
                policy.save(update_fields=("last_feed_at", "updated_at"))
            return "monitored"
        if any(
            row.symbol.upper() == policy.market.symbol.upper() and row.side.lower() == "sell"
            for row in adapter.fetch_open_orders()
        ):
            policy.state = ExternalTradePolicy.State.ERROR
            policy.version += 1
            policy.save(update_fields=("state", "version", "last_feed_at", "updated_at"))
            return "external_sell_conflict"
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
                "external_policy": policy,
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
    outcomes = {"monitored": 0, "submitted": 0, "reconciled": 0, "errors": 0}
    ids = list(
        ExternalTradePolicy.objects.filter(state=ExternalTradePolicy.State.ACTIVE)
        .order_by("updated_at")
        .values_list("pk", flat=True)[:10]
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
    for policy_id in (
        ExternalTradePolicy.objects.filter(state=ExternalTradePolicy.State.EXIT_SUBMITTED)
        .order_by("updated_at")
        .values_list("pk", flat=True)[:10]
    ):
        try:
            outcomes["reconciled"] += reconcile_external_exit(policy_id) == "reconciled"
        except (AdapterError, ValidationError, ValueError, ArithmeticError, OSError, TimeoutError):
            outcomes["errors"] += 1
    return outcomes


def reconcile_external_exit(policy_id):
    """Read back the single durable exit; never create another sell after ambiguity."""
    from apps.exchanges.live_orders import reconcile_live_spot_order
    from apps.exchanges.models import LiveSpotOrder, UserExchangeAccount
    from apps.operations.recovery import raise_issue

    policy = ExternalTradePolicy.objects.select_related(
        "observation__account__exchange", "market", "exit_order"
    ).get(pk=policy_id)
    if policy.state != ExternalTradePolicy.State.EXIT_SUBMITTED or not policy.exit_order_id:
        return "unchanged"
    order = policy.exit_order
    if order.state in (LiveSpotOrder.State.SUBMITTING, LiveSpotOrder.State.UNCERTAIN):
        reconcile_live_spot_order(order.pk)
        order.refresh_from_db()
    if order.state in (
        LiveSpotOrder.State.PENDING,
        LiveSpotOrder.State.SUBMITTING,
        LiveSpotOrder.State.UNCERTAIN,
    ):
        return "pending"
    if order.state in (
        LiveSpotOrder.State.OPEN,
        LiveSpotOrder.State.PARTIAL,
        LiveSpotOrder.State.FILLED,
    ):
        if not order.external_order_id:
            raise_issue(order.account_id, f"external-exit:{policy.pk}", "missing_exit_id")
            return "discrepancy"
        adapter = get_adapter(
            order.account.exchange.adapter_code,
            credentials=get_account_credentials(order.account),
            environment=order.account.environment,
        )
        receipt = adapter.fetch_order(order.external_order_id)
        _validate_receipt(order, receipt)
        mapped = {
            OrderStatus.OPEN: LiveSpotOrder.State.OPEN,
            OrderStatus.PARTIAL: LiveSpotOrder.State.PARTIAL,
            OrderStatus.FILLED: LiveSpotOrder.State.FILLED,
            OrderStatus.CANCELLED: LiveSpotOrder.State.CANCELLED,
        }[receipt.status]
    elif order.state in (LiveSpotOrder.State.FAILED, LiveSpotOrder.State.CANCELLED):
        receipt, mapped = None, order.state
    else:
        return "pending"
    with transaction.atomic():
        UserExchangeAccount.objects.select_for_update().get(pk=order.account_id)
        policy = ExternalTradePolicy.objects.select_for_update().get(pk=policy_id)
        locked = LiveSpotOrder.objects.select_for_update().get(pk=order.pk)
        if (
            policy.state != ExternalTradePolicy.State.EXIT_SUBMITTED
            or policy.exit_order_id != order.pk
        ):
            return "unchanged"
        if receipt:
            if receipt.filled_amount < locked.filled_amount:
                raise_issue(order.account_id, f"external-exit:{policy.pk}", "fill_decreased")
                return "discrepancy"
            locked.filled_amount = receipt.filled_amount
            locked.average_price = receipt.average_price
            locked.state = mapped
            locked.save(update_fields=("filled_amount", "average_price", "state", "updated_at"))
        if mapped == LiveSpotOrder.State.FILLED:
            policy.state = ExternalTradePolicy.State.CLOSED
        elif mapped in (LiveSpotOrder.State.FAILED, LiveSpotOrder.State.CANCELLED):
            # A cancelled order can be partially filled. Explicit re-adoption requires
            # a fresh balance and owner decision; no replacement sell is submitted.
            policy.state = ExternalTradePolicy.State.ERROR
            raise_issue(order.account_id, f"external-exit:{policy.pk}", "exit_incomplete")
        else:
            policy.save(update_fields=("updated_at",))
            return "pending"
        policy.version += 1
        policy.save(update_fields=("state", "version", "updated_at"))
    return "reconciled"
