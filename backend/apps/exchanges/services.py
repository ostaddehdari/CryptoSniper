import hashlib

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.utils import timezone

from .adapters import AdapterError, get_adapter
from .models import Asset, BalanceSnapshot, ExchangeMarket, UserExchangeAccount
from .security import get_account_credentials


def _credentials_for(account):
    if not account.credentials_encrypted:
        return {}
    return get_account_credentials(account)


def permission_payload(report):
    reference_hint = ""
    if report.account_reference:
        reference_hint = hashlib.sha256(report.account_reference.encode()).hexdigest()[:12]
    return {
        "can_read": report.can_read,
        "can_trade_spot": report.can_trade_spot,
        "can_trade_margin": report.can_trade_margin,
        "can_withdraw": report.can_withdraw,
        "ip_restricted": report.ip_restricted,
        "account_reference_hash": reference_hint,
        # Adapter diagnostic text may contain provider responses or credentials.
        # Only bounded machine codes may cross the API boundary.
        "notes": [
            note
            for note in report.notes[:10]
            if isinstance(note, str)
            and len(note) <= 48
            and note.isascii()
            and all(char.islower() or char.isdigit() or char == "_" for char in note)
        ],
    }


def sync_exchange_account(account):
    current = UserExchangeAccount.objects.select_related("exchange").get(pk=account.pk)
    if current.status == UserExchangeAccount.Status.DISABLED:
        raise AdapterError("اتصال غیرفعال است.")
    credential_marker = (current.credential_key_version, current.credentials_encrypted)
    try:
        adapter = get_adapter(
            current.exchange.adapter_code,
            credentials=_credentials_for(current),
            environment=current.environment,
        )
        permission = adapter.validate_credentials()
        # Testnet rules and symbols must never overwrite the shared Live market catalog.
        markets = (
            []
            if current.environment == UserExchangeAccount.Environment.SANDBOX
            else adapter.fetch_markets()
        )
        balances = adapter.fetch_balance()
    except (AdapterError, ValidationError, ImproperlyConfigured) as error:
        # Persist a bounded code in a separate transaction: raising from within
        # the original atomic block used to roll back the error status itself.
        with transaction.atomic():
            locked = UserExchangeAccount.objects.select_for_update().get(pk=current.pk)
            if (
                locked.status != UserExchangeAccount.Status.DISABLED
                and (locked.credential_key_version, locked.credentials_encrypted)
                == credential_marker
            ):
                locked.status = UserExchangeAccount.Status.ERROR
                locked.trading_enabled = False
                locked.permissions = {
                    "connection_error": getattr(error, "code", None) or "credential_unavailable"
                }
                locked.save(
                    update_fields=("status", "trading_enabled", "permissions", "updated_at")
                )
        raise
    return _persist_sync(current.pk, credential_marker, permission, markets, balances)


def _persist_markets(exchange, markets, now):
    synced_market_keys = set()
    for market in markets:
        if market.market_type not in {"spot", "margin"}:
            continue
        base, _ = Asset.objects.get_or_create(symbol=market.base_asset.upper())
        quote, _ = Asset.objects.get_or_create(symbol=market.quote_asset.upper())
        metadata = dict(market.metadata)
        if market.market_type == "margin" and market.max_leverage == 1:
            metadata.setdefault("leverage_status", "not_reported")
        ExchangeMarket.objects.update_or_create(
            exchange=exchange,
            symbol=market.symbol.upper(),
            market_type=market.market_type,
            defaults={
                "base_asset": base,
                "quote_asset": quote,
                "min_amount": market.min_amount,
                "max_amount": market.max_amount,
                "amount_step": market.amount_step,
                "price_step": market.price_step,
                "min_notional": market.min_notional,
                "max_leverage": market.max_leverage,
                "maker_fee": market.maker_fee,
                "taker_fee": market.taker_fee,
                "active": market.active,
                "metadata": metadata,
                "synced_at": now,
            },
        )
        synced_market_keys.add((market.symbol.upper(), market.market_type))
    return synced_market_keys


def refresh_public_market_catalog(exchange):
    """Read provider market rules without touching credentials, balances or trading gates."""
    adapter = get_adapter(exchange.adapter_code, credentials={}, environment="paper")
    markets = adapter.fetch_markets()
    if not markets:
        raise AdapterError("public_market_catalog_empty")
    with transaction.atomic():
        # Synchronize only rows actually supplied by the provider. A partial
        # response must not deactivate unreported markets or make them fresh.
        return len(_persist_markets(exchange, markets, timezone.now()))


@transaction.atomic
def _persist_sync(account_id, credential_marker, permission, markets, balances):
    locked = (
        UserExchangeAccount.objects.select_for_update()
        .select_related("exchange")
        .get(pk=account_id)
    )
    if (
        locked.status == UserExchangeAccount.Status.DISABLED
        or (locked.credential_key_version, locked.credentials_encrypted) != credential_marker
    ):
        raise AdapterError("اتصال هنگام همگام‌سازی تغییر کرده است؛ دوباره بررسی کنید.")

    now = timezone.now()
    locked.permissions = permission_payload(permission)
    # A background account refresh must never reopen an explicitly paused Live gate.
    if locked.environment == UserExchangeAccount.Environment.LIVE:
        from apps.operations.models import AccountControl

        live_allowed = (
            settings.LIVE_TRADING_ENABLED
            and not AccountControl.objects.filter(account=locked, paused=True).exists()
        )
    else:
        live_allowed = locked.environment == UserExchangeAccount.Environment.PAPER
    locked.trading_enabled = permission.safe_for_trading and live_allowed
    locked.status = (
        UserExchangeAccount.Status.CONNECTED
        if permission.can_read
        else UserExchangeAccount.Status.RESTRICTED
    )
    locked.last_verified_at = now

    synced_market_keys = _persist_markets(locked.exchange, markets, now)
    if synced_market_keys:
        locked.exchange.markets.filter(active=True).exclude(synced_at=now).update(active=False)

    for balance in balances:
        asset, _ = Asset.objects.get_or_create(symbol=balance.asset.upper())
        BalanceSnapshot.objects.create(
            exchange_account=locked,
            asset=asset,
            free_balance=balance.free,
            locked_balance=balance.locked,
            total_balance=balance.total,
            captured_at=now,
        )
    locked.last_sync_at = now
    locked.save(
        update_fields=(
            "permissions",
            "trading_enabled",
            "status",
            "last_verified_at",
            "last_sync_at",
            "updated_at",
        )
    )
    return {
        "account_id": locked.pk,
        "status": locked.status,
        "market_count": len(synced_market_keys),
        "balance_count": len(balances),
        "permissions": permission_payload(permission),
        "synced_at": now.isoformat(),
    }


def latest_balances(account):
    latest = {}
    queryset = account.balance_snapshots.select_related("asset").order_by("-captured_at", "asset")
    for snapshot in queryset:
        latest.setdefault((snapshot.asset_id, snapshot.wallet_scope), snapshot)
    return sorted(latest.values(), key=lambda item: (item.wallet_scope, item.asset.symbol))


def refresh_managed_balances(account_id):
    """Refresh only Spot exit inventory, with no provider write or gate reopening."""
    account = UserExchangeAccount.objects.select_related("exchange").get(pk=account_id)
    if account.status != UserExchangeAccount.Status.CONNECTED or account.environment != "live":
        return "inactive"
    marker = (account.credential_key_version, account.credentials_encrypted)
    adapter = get_adapter(
        account.exchange.adapter_code,
        credentials=_credentials_for(account),
        environment=account.environment,
    )
    balances = adapter.fetch_balance()
    with transaction.atomic():
        locked = UserExchangeAccount.objects.select_for_update().get(pk=account_id)
        if (
            locked.status != UserExchangeAccount.Status.CONNECTED
            or (locked.credential_key_version, locked.credentials_encrypted) != marker
        ):
            return "changed"
        now = timezone.now()
        for balance in balances:
            asset, _ = Asset.objects.get_or_create(symbol=balance.asset.upper())
            BalanceSnapshot.objects.create(
                exchange_account=locked,
                asset=asset,
                free_balance=balance.free,
                locked_balance=balance.locked,
                total_balance=balance.total,
                captured_at=now,
            )
        locked.last_sync_at = now
        locked.save(update_fields=("last_sync_at", "updated_at"))
    return "refreshed"
