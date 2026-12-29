"""Durable future Spot intent. A missed time window is never traded late."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.accounts.audit import record_audit
from apps.exchanges.adapters import AdapterError
from apps.exchanges.live_orders import queue_live_spot_order
from apps.exchanges.manual_close import close_intent
from apps.exchanges.tasks import live_spot_order
from apps.operations.models import WorkerHeartbeat

from .live_entry import entry_intent
from .models import ScheduledSpotAction, TradePlan


def parse_owner_time(owner, raw):
    try:
        naive = datetime.fromisoformat(raw)
        zone = ZoneInfo(owner.timezone)
    except (TypeError, ValueError, KeyError) as error:
        raise ValidationError("تاریخ و ساعت محلی معتبر وارد کنید.") from error
    if naive.tzinfo is not None:
        raise ValidationError("زمان را بدون پسوند، مطابق منطقهٔ زمانی حساب وارد کنید.")
    aware = naive.replace(tzinfo=zone)
    if (
        aware.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != naive
        or aware.replace(fold=1).utcoffset() != aware.utcoffset()
    ):
        raise ValidationError("این زمان در منطقهٔ زمانی حساب مبهم یا ناموجود است.")
    now = timezone.now()
    if not now + timedelta(minutes=1) <= aware <= now + timedelta(days=7):
        raise ValidationError("زمان باید از یک دقیقه تا هفت روز آینده باشد.")
    return aware


@transaction.atomic
def schedule_open(owner, plan, due_at):
    plan = (
        TradePlan.objects.select_for_update()
        .select_related("exchange_account__exchange", "market")
        .get(pk=plan.pk, owner=owner)
    )
    if plan.side != TradePlan.Side.LONG or plan.approved_snapshot.get("entry_mode") != "limit":
        raise ValidationError("زمان‌بندی خودکار فقط برای Limit مجاز است.")
    entry_intent(plan)
    if ScheduledSpotAction.objects.filter(plan=plan, state="pending").exists():
        raise ValidationError("برای این برنامه زمان‌بندی فعال وجود دارد.")
    action = ScheduledSpotAction.objects.create(owner=owner, plan=plan, due_at=due_at)
    record_audit("live_schedule.open_created", user=owner, metadata={"action_id": action.pk})
    return action


@transaction.atomic
def schedule_close(owner, buy, due_at, min_price):
    from apps.exchanges.models import LiveSpotOrder

    buy = LiveSpotOrder.objects.select_related("account__exchange", "market").get(
        pk=buy.pk, owner=owner
    )
    current = close_intent(buy)
    try:
        minimum = Decimal(str(min_price))
    except (ValueError, InvalidOperation, TypeError) as error:
        raise ValidationError("حداقل قیمت فروش معتبر نیست.") from error
    if (
        not minimum.is_finite()
        or minimum <= 0
        or minimum % buy.market.price_step
        or minimum > current["price"]
    ):
        raise ValidationError("حداقل قیمت فروش باید مثبت، مطابق گام بازار و حداکثر قیمت فعلی باشد.")
    if ScheduledSpotAction.objects.filter(close_source=buy, state="pending").exists():
        raise ValidationError("برای بستن این خرید زمان‌بندی فعال وجود دارد.")
    action = ScheduledSpotAction.objects.create(
        owner=owner, close_source=buy, due_at=due_at, min_sell_price=minimum
    )
    record_audit("live_schedule.close_created", user=owner, metadata={"action_id": action.pk})
    return action


@transaction.atomic
def cancel_schedule(owner, action_id):
    action = ScheduledSpotAction.objects.select_for_update().get(pk=action_id, owner=owner)
    if action.state != ScheduledSpotAction.State.PENDING:
        raise ValidationError("این زمان‌بندی دیگر قابل لغو نیست.")
    action.state = ScheduledSpotAction.State.CANCELLED
    action.save(update_fields=("state", "updated_at"))
    record_audit("live_schedule.cancelled", user=owner, metadata={"action_id": action.pk})
    return action


def _dispatch(order_id):
    try:
        live_spot_order.apply_async(args=[order_id], queue="orders")
    except OperationalError:
        # The periodic pending-order dispatcher will pick up the durable row.
        pass


def process_due_action(action_id):
    with transaction.atomic():
        action = (
            ScheduledSpotAction.objects.select_for_update(of=("self",))
            .select_related(
                "plan__exchange_account__exchange",
                "plan__market",
                "close_source__account__exchange",
                "close_source__market",
            )
            .get(pk=action_id)
        )
        if action.state != ScheduledSpotAction.State.PENDING or action.due_at > timezone.now():
            return "unchanged"
        now = timezone.now()
        if (
            not settings.LIVE_TRADING_ENABLED
            or now - action.due_at > timedelta(seconds=45)
            or not WorkerHeartbeat.objects.filter(
                queue="orders", seen_at__gte=now - timedelta(seconds=95)
            ).exists()
        ):
            action.state, action.error_code = ScheduledSpotAction.State.SKIPPED, "safety_window"
            action.save(update_fields=("state", "error_code", "updated_at"))
            return "skipped"
        try:
            if action.plan_id:
                if action.plan.owner_id != action.owner_id:
                    raise ValidationError("مالک برنامه با زمان‌بندی هم‌خوان نیست.")
                if action.plan.side != TradePlan.Side.LONG:
                    raise ValidationError("زمان‌بندی فروش از این مسیر مجاز نیست.")
                intent = entry_intent(action.plan)
                account = action.plan.exchange_account
            else:
                if action.close_source.owner_id != action.owner_id:
                    raise ValidationError("مالک خرید با زمان‌بندی هم‌خوان نیست.")
                intent = close_intent(action.close_source)
                account = action.close_source.account
                if action.min_sell_price is None or intent["price"] < action.min_sell_price:
                    raise ValidationError("قیمت فعلی پایین‌تر از حداقل فروش زمان‌بندی است.")
            order, created = queue_live_spot_order(
                action.owner, account, {**intent, "scheduled_due_at": action.due_at}
            )
        except (ValidationError, AdapterError, ValueError, ArithmeticError):
            action.state, action.error_code = ScheduledSpotAction.State.SKIPPED, "preflight_failed"
            action.save(update_fields=("state", "error_code", "updated_at"))
            return "skipped"
        action.order = order
        action.state = (
            ScheduledSpotAction.State.QUEUED if created else ScheduledSpotAction.State.SKIPPED
        )
        action.error_code = "" if created else "already_submitted"
        action.save(update_fields=("order", "state", "error_code", "updated_at"))
        record_audit(
            "live_schedule.order_queued",
            user=action.owner,
            metadata={"action_id": action.pk, "order_id": order.pk},
        )
        if created:
            transaction.on_commit(lambda pk=order.pk: _dispatch(pk))
        return "queued" if created else "already_submitted"


def dispatch_due_actions():
    ids = list(
        ScheduledSpotAction.objects.filter(state="pending", due_at__lte=timezone.now())
        .order_by("due_at")
        .values_list("pk", flat=True)[:5]
    )
    return {"outcomes": [process_due_action(pk) for pk in ids]}
