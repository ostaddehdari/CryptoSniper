import logging
from datetime import timedelta

from celery import shared_task
from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from .live_orders import execute_live_spot_order, reconcile_live_spot_order
from .models import Exchange, LiveSpotOrder, UserExchangeAccount
from .preview_balance import refresh_account_quote_balances
from .services import refresh_managed_balances, refresh_public_market_catalog
from .services import sync_exchange_account as run_sync

logger = logging.getLogger(__name__)


@shared_task(name="exchanges.sync_account", acks_late=True, reject_on_worker_lost=True)
def sync_exchange_account(account_id):
    account = UserExchangeAccount.objects.select_related("exchange").get(pk=account_id)
    result = run_sync(account)
    logger.info(
        "Exchange account synchronized",
        extra={
            "account_id": account_id,
            "exchange": account.exchange.code,
            "market_count": result["market_count"],
            "balance_count": result["balance_count"],
        },
    )
    return result


@shared_task(name="exchanges.live_spot_order", acks_late=True, reject_on_worker_lost=True)
def live_spot_order(order_id):
    return execute_live_spot_order(order_id)


@shared_task(name="exchanges.dispatch_pending_live_spot_orders", acks_late=True, time_limit=45)
def dispatch_pending_live_spot_orders():
    processed = 0
    for order_id in (
        LiveSpotOrder.objects.filter(state=LiveSpotOrder.State.PENDING)
        .order_by("created_at")
        .values_list("pk", flat=True)[:25]
    ):
        execute_live_spot_order(order_id)
        processed += 1
    return {"processed": processed}


@shared_task(name="exchanges.refresh_managed_balances", acks_late=True, time_limit=90)
def refresh_managed_account_balances():
    """Read inventory needed for software exits; a failure leaves the old data stale."""
    from apps.operations.models import ExternalTradePolicy

    candidates = list(
        ExternalTradePolicy.objects.filter(state=ExternalTradePolicy.State.ACTIVE)
        .order_by("updated_at")
        .values_list("observation__account_id", flat=True)[:100]
    )
    ids = list(dict.fromkeys(candidates))[:10]
    refreshed = 0
    for account_id in ids:
        try:
            old_market = (
                ExternalTradePolicy.objects.filter(
                    observation__account_id=account_id, state=ExternalTradePolicy.State.ACTIVE
                )
                .filter(
                    Q(market__synced_at__lt=timezone.now() - timedelta(minutes=10))
                    | Q(market__synced_at__isnull=True)
                )
                .exists()
            )
            if old_market:
                run_sync(UserExchangeAccount.objects.get(pk=account_id))
                refreshed += 1
            else:
                refreshed += refresh_managed_balances(account_id) == "refreshed"
        except Exception:
            # Never turn a failed read into a fresh balance or an automatic sell.
            logger.warning("Managed balance refresh failed", extra={"account_id": account_id})
    return {"accounts": len(ids), "refreshed": refreshed}


@shared_task(name="exchanges.reconcile_active_live_spot", acks_late=True, time_limit=45)
def reconcile_active_live_spot():
    """Read fills for open/partial/uncertain orders, never retry a provider write."""
    ids = list(
        LiveSpotOrder.objects.filter(state__in=("open", "partial", "uncertain", "submitting"))
        .order_by("updated_at")
        .values_list("pk", flat=True)[:10]
    )
    outcomes = {"observed": 0, "unresolved": 0}
    for order_id in ids:
        try:
            outcome = reconcile_live_spot_order(order_id)
            outcomes["observed" if outcome == "recovered" else "unresolved"] += 1
        except Exception:
            logger.warning("Live Spot receipt read failed", extra={"order_id": order_id})
            outcomes["unresolved"] += 1
    return outcomes


@shared_task(name="exchanges.refresh_public_catalogs", time_limit=30)
def refresh_public_catalogs():
    ids = (
        UserExchangeAccount.objects.filter(
            status__in=("connected", "restricted"),
            permissions__can_read=True,
            exchange__enabled=True,
            exchange__adapter_code__in=("nobitex", "bitunix", "lbank"),
        )
        .exclude(environment="sandbox")
        .values_list("exchange_id", flat=True)
        .distinct()[:3]
    )
    for exchange_id in ids:
        refresh_public_catalog.apply_async(args=[exchange_id], queue="maintenance", expires=100)
    return {"scheduled": len(ids)}


@shared_task(name="exchanges.refresh_public_catalog", soft_time_limit=80, time_limit=90)
def refresh_public_catalog(exchange_id):
    key = f"exchanges:public-catalog:{exchange_id}"
    if not cache.add(key, 1, timeout=100):
        return {"status": "busy"}
    try:
        exchange = Exchange.objects.get(pk=exchange_id, enabled=True)
        if exchange.adapter_code not in {"nobitex", "bitunix", "lbank"}:
            return {"status": "unsupported"}
        count = refresh_public_market_catalog(exchange)
        return {"status": "ok", "market_count": count}
    except Exception:
        logger.warning("Public market catalog read failed", extra={"exchange_id": exchange_id})
        return {"status": "unavailable"}
    finally:
        cache.delete(key)



@shared_task(name="exchanges.refresh_connected_quotes", time_limit=30)
def refresh_connected_quotes():
    """Schedule bounded round-robin reads even without an open trade."""
    accounts = UserExchangeAccount.objects.filter(
        environment="live",
        status__in=("connected", "restricted"),
        permissions__can_read=True,
        exchange__enabled=True,
        exchange__adapter_code__in=("nobitex", "bitunix", "lbank"),
    ).exclude(credentials_encrypted="")
    cursor_key = "exchanges:quote-refresh:cursor"
    cursor = cache.get(cursor_key, 0)
    ids = list(accounts.filter(pk__gt=cursor).order_by("pk").values_list("pk", flat=True)[:25])
    if not ids and cursor:
        ids = list(accounts.order_by("pk").values_list("pk", flat=True)[:25])
    cache.set(cursor_key, ids[-1] if len(ids) == 25 else 0, timeout=86400)
    for account_id in ids:
        refresh_connected_quote_account.apply_async(
            args=[account_id], queue="maintenance", expires=100
        )
    return {"scheduled": len(ids)}


@shared_task(name="exchanges.refresh_connected_quote_account", soft_time_limit=40, time_limit=45)
def refresh_connected_quote_account(account_id):
    key = f"exchanges:quote-refresh:{account_id}"
    if not cache.add(key, 1, timeout=100):
        return {"status": "busy"}
    try:
        return {"status": refresh_account_quote_balances(account_id)}
    except Exception:
        logger.warning("Connected quote balance read failed", extra={"account_id": account_id})
        return {"status": "unavailable"}
    finally:
        cache.delete(key)
