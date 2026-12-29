"""Read-only Spot base or quote balance refresh for owner-scoped trade previews."""

from datetime import timedelta

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.utils import timezone

from .adapters import AdapterError, get_adapter
from .models import BalanceSnapshot, ExchangeMarket, UserExchangeAccount
from .services import _credentials_for

BALANCE_TTL = timedelta(minutes=15)
SUPPORTED = frozenset({"nobitex", "bitunix", "lbank"})


class BalanceUnavailable(ValidationError):
    pass


def require_spot_balance(account, market, now=None, *, side="buy"):
    now = now or timezone.now()
    asset = market.base_asset if side == "sell" else market.quote_asset
    latest = (
        BalanceSnapshot.objects.filter(
            exchange_account=account, asset=asset, wallet_scope="spot"
        )
        .order_by("-captured_at", "-pk")
        .first()
    )
    if not latest or not now - BALANCE_TTL <= latest.captured_at <= now + timedelta(seconds=5):
        raise BalanceUnavailable(
            f"موجودی آزاد {asset.symbol} تازه نیست؛ ابتدا حساب را همگام کنید.",
            code="balance_stale",
        )
    return latest


def require_quote_balance(account, market, now=None):
    return require_spot_balance(account, market, now)


def _readable_account(account):
    return (
        account.exchange.enabled
        and account.exchange.adapter_code in SUPPORTED
        and account.environment == "live"
        and account.status in {"connected", "restricted"}
        and account.permissions.get("can_read") is True
        and bool(account.credentials_encrypted)
    )


def _can_refresh(account, market):
    return (
        _readable_account(account)
        and account.exchange_id == market.exchange_id
        and market.active
        and market.market_type == "spot"
    )


def ensure_preview_balance(account, market, *, force=False, side="buy"):
    """One authenticated read, never an order or a change to execution permissions."""
    asset = market.base_asset if side == "sell" else market.quote_asset
    if not force:
        try:
            return require_spot_balance(account, market, side=side)
        except BalanceUnavailable:
            pass
    if not _can_refresh(account, market):
        raise BalanceUnavailable("حساب قابل همگام‌سازی نیست.", code="balance_scope")
    key = f"preview-balance:{account.pk}:{asset.pk}"
    if not cache.add(key, 1, timeout=20):
        if not force:
            try:
                return require_spot_balance(account, market, side=side)
            except BalanceUnavailable:
                pass
        raise BalanceUnavailable(
            "همگام‌سازی موجودی در جریان است؛ چند لحظه دیگر دوباره تلاش کنید.",
            code="balance_refresh_busy",
        )
    current = UserExchangeAccount.objects.select_related("exchange").filter(pk=account.pk).first()
    if current is None:
        raise BalanceUnavailable("حساب پیدا نشد.", code="balance_scope")
    marker = (current.credential_key_version, current.credentials_encrypted)
    if current.owner_id != account.owner_id or not _can_refresh(current, market):
        raise BalanceUnavailable("اتصال حساب تغییر کرده است.", code="balance_scope")
    try:
        adapter = get_adapter(
            current.exchange.adapter_code,
            credentials=_credentials_for(current),
            environment=current.environment,
        )
        rows = [
            balance
            for balance in adapter.fetch_balance()
            if balance.asset == asset.symbol
        ]
    except (AdapterError, ImproperlyConfigured, ValidationError) as error:
        raise BalanceUnavailable(
            "صرافی پاسخ معتبر برای موجودی حساب نداد؛ دوباره همگام کنید.",
            code="balance_provider_unavailable",
        ) from error
    if len(rows) != 1:
        raise BalanceUnavailable(
            f"صرافی موجودی آزاد {asset.symbol} را در کیف پول Spot گزارش نکرد.",
            code="balance_base_unreported" if side == "sell" else "balance_quote_unreported",
        )
    row = rows[0]
    observed_at = timezone.now()
    with transaction.atomic():
        locked = (
            UserExchangeAccount.objects.select_for_update()
            .select_related("exchange")
            .filter(pk=current.pk)
            .first()
        )
        if (
            locked is None
            or locked.owner_id != current.owner_id
            or not _can_refresh(locked, market)
            or (locked.credential_key_version, locked.credentials_encrypted) != marker
        ):
            raise BalanceUnavailable("اتصال حساب تغییر کرده است.", code="balance_scope")
        try:
            latest = require_spot_balance(locked, market, side=side)
            if not force or latest.captured_at >= observed_at:
                return latest
        except BalanceUnavailable:
            pass
        try:
            return BalanceSnapshot.objects.create(
                exchange_account=locked,
                asset=asset,
                wallet_scope="spot",
                free_balance=row.free,
                locked_balance=row.locked,
                total_balance=row.total,
                captured_at=observed_at,
            )
        except (ValidationError, ArithmeticError) as error:
            raise BalanceUnavailable(
                "موجودی گزارش‌شده صرافی معتبر نیست.", code="balance_provider_unavailable"
            ) from error


def refresh_account_quote_balances(account_id):
    """Periodic authenticated read of only actual Spot quote rows, with no gate changes."""
    account = UserExchangeAccount.objects.select_related("exchange").filter(pk=account_id).first()
    if account is None or not _readable_account(account):
        return "inactive"
    marker = (account.credential_key_version, account.credentials_encrypted)
    assets = dict(
        ExchangeMarket.objects.filter(exchange=account.exchange, active=True, market_type="spot")
        .values_list("quote_asset__symbol", "quote_asset_id")
        .distinct()
    )
    if not assets:
        return "unreported"
    adapter = get_adapter(
        account.exchange.adapter_code,
        credentials=_credentials_for(account),
        environment=account.environment,
    )
    matched = {}
    for row in adapter.fetch_balance():
        if row.asset not in assets:
            continue
        if row.asset in matched:
            raise AdapterError("duplicate_quote_balance")
        matched[row.asset] = row
    if not matched:
        return "unreported"
    observed_at = timezone.now()
    with transaction.atomic():
        locked = (
            UserExchangeAccount.objects.select_for_update()
            .select_related("exchange")
            .filter(pk=account.pk)
            .first()
        )
        if (
            locked is None
            or locked.owner_id != account.owner_id
            or locked.exchange_id != account.exchange_id
            or not _readable_account(locked)
            or (locked.credential_key_version, locked.credentials_encrypted) != marker
        ):
            return "changed"
        for symbol, row in matched.items():
            asset_id = assets[symbol]
            if BalanceSnapshot.objects.filter(
                exchange_account=locked,
                asset_id=asset_id,
                wallet_scope="spot",
                captured_at__gte=observed_at,
            ).exists():
                continue
            BalanceSnapshot.objects.create(
                exchange_account=locked,
                asset_id=asset_id,
                wallet_scope="spot",
                free_balance=row.free,
                locked_balance=row.locked,
                total_balance=row.total,
                captured_at=observed_at,
            )
    return "refreshed"
