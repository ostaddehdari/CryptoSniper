"""Read-only status of software-managed Spot exits; never claim native protection."""

from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.operations.models import AccountControl, ExternalTradePolicy, WorkerHeartbeat


def coverage_for(policy, *, now=None, heartbeats=None):
    if policy is None:
        return {"code": "unmanaged", "label": "فقط مشاهده", "covered": False}
    if policy.state == ExternalTradePolicy.State.EXIT_SUBMITTED:
        order = policy.exit_order
        label = f"سفارش خروج: {order.get_state_display()}" if order else "نتیجهٔ خروج نامعلوم"
        return {"code": "exit_pending", "label": label, "covered": False}
    if policy.state != ExternalTradePolicy.State.ACTIVE:
        return {"code": "inactive", "label": policy.get_state_display(), "covered": False}
    now = now or timezone.now()
    account = policy.observation.account
    if (
        not settings.LIVE_TRADING_ENABLED
        or account.status != "connected"
        or not account.trading_enabled
    ):
        return {"code": "gate_closed", "label": "مراقبت متوقف؛ حساب/سرور غیرفعال", "covered": False}
    if AccountControl.objects.filter(account=account, paused=True).exists():
        return {"code": "paused", "label": "مراقبت متوقف؛ حساب در بازیابی", "covered": False}
    if not policy.last_feed_at or policy.last_feed_at < now - timedelta(seconds=25):
        return {"code": "stale_feed", "label": "مراقبت قطع؛ قیمت تازه نیست", "covered": False}
    if heartbeats is None:
        heartbeats = dict(
            WorkerHeartbeat.objects.filter(queue__in=("trailing", "orders")).values_list(
                "queue", "seen_at"
            )
        )
    if any(
        not heartbeats.get(queue) or heartbeats[queue] < now - timedelta(seconds=95)
        for queue in ("trailing", "orders")
    ):
        return {
            "code": "worker_down",
            "label": "مراقبت قطع؛ صف خروج در دسترس نیست",
            "covered": False,
        }
    return {"code": "software_monitor", "label": "پایش نرم‌افزاری فعال", "covered": True}
