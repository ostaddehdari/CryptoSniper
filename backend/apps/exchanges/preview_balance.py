"""Read-only Spot quote balance refresh for owner-scoped trade previews."""

from datetime import timedelta

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.utils import timezone

from .adapters import AdapterError, get_adapter
from .models import BalanceSnapshot, UserExchangeAccount
from .services import _credentials_for

BALANCE_TTL = timedelta(minutes=15)
SUPPORTED = frozenset({"nobitex", "bitunix", "lbank"})


class BalanceUnavailable(ValidationError):
    pass


def require_quote_balance(account, market, now=None):
    now = now or timezone.now()
    latest = (
        BalanceSnapshot.objects.filter(
            exchange_account=account, asset=market.quote_asset, wallet_scope="spot"
        )
        .order_by("-captured_at", "-pk")
        .first()
    )
    if not latest or not now - BALANCE_TTL <= latest.captured_at <= now + timedelta(seconds=5):
        raise BalanceUnavailable(
            f"موجودی آزاد {market.quote_asset.symbol} تازه نیست؛ ابتدا حساب را همگام کنید.",
            code="balance_stale",
        )
    return latest


def _can_refresh(account, market):
    return (
        account.exchange_id == market.exchange_id
        and account.exchange.adapter_code in SUPPORTED
        and account.environment == "live"
        and account.status in {"connected", "restricted"}
        and account.permissions.get("can_read") is True
        and bool(account.credentials_encrypted)
        and market.active
        and market.market_type == "spot"
    )


def ensure_preview_balance(account, market):
    """One authenticated read, never an order or a change to execution permissions."""
    try:
        return require_quote_balance(account, market)
    except BalanceUnavailable:
        if not _can_refresh(account, market):
            raise
    key = f"preview-balance:{account.pk}:{market.quote_asset_id}"
    if not cache.add(key, 1, timeout=20):
        try:
            return require_quote_balance(account, market)
        except BalanceUnavailable as error:
            raise BalanceUnavailable(
                "همگام‌سازی موجودی در جریان است؛ چند لحظه دیگر دوباره تلاش کنید.",
                code="balance_refresh_busy",
            ) from error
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
            if balance.asset == market.quote_asset.symbol
        ]
    except (AdapterError, ImproperlyConfigured, ValidationError) as error:
        raise BalanceUnavailable(
            "صرافی پاسخ معتبر برای موجودی حساب نداد؛ دوباره همگام کنید.",
            code="balance_provider_unavailable",
        ) from error
    if len(rows) != 1:
        raise BalanceUnavailable(
            f"صرافی موجودی آزاد {market.quote_asset.symbol} را در کیف پول Spot گزارش نکرد.",
            code="balance_quote_unreported",
        )
    row = rows[0]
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
            return require_quote_balance(locked, market)
        except BalanceUnavailable:
            pass
        try:
            return BalanceSnapshot.objects.create(
                exchange_account=locked,
                asset=market.quote_asset,
                wallet_scope="spot",
                free_balance=row.free,
                locked_balance=row.locked,
                total_balance=row.total,
                captured_at=timezone.now(),
            )
        except (ValidationError, ArithmeticError) as error:
            raise BalanceUnavailable(
                "موجودی گزارش‌شده صرافی معتبر نیست.", code="balance_provider_unavailable"
            ) from error
