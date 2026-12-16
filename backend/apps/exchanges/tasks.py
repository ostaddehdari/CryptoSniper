import logging

from celery import shared_task

from .live_orders import execute_live_spot_order
from .models import LiveSpotOrder, UserExchangeAccount
from .services import refresh_managed_balances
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
            refreshed += refresh_managed_balances(account_id) == "refreshed"
        except Exception:
            # Never turn a failed read into a fresh balance or an automatic sell.
            logger.warning("Managed balance refresh failed", extra={"account_id": account_id})
    return {"accounts": len(ids), "refreshed": refreshed}
