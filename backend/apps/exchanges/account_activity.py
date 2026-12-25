"""Owner-scoped authenticated account evidence; no trading or raw profile storage."""

import hashlib
from datetime import timedelta

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils import timezone

from .adapters import get_adapter
from .bitunix_activity import fetch_activity
from .models import UserExchangeAccount
from .services import _credentials_for


def _key(account, market):
    fingerprint = hashlib.sha256(account.credentials_encrypted.encode()).hexdigest()
    return f"spot-activity:{account.pk}:{market.pk}:{fingerprint}"


def _readable(account):
    return (
        account.environment == "live"
        and account.exchange.enabled
        and account.status in {"connected", "restricted"}
        and account.permissions.get("can_read") is True
        and bool(account.credentials_encrypted)
        and account.exchange.adapter_code in {"bitunix", "nobitex"}
    )


def _current(account):
    current = (
        UserExchangeAccount.objects.select_related("exchange")
        .filter(pk=account.pk, owner_id=account.owner_id)
        .first()
    )
    if (
        current is None
        or not _readable(current)
        or current.credentials_encrypted != account.credentials_encrypted
        or current.credential_key_version != account.credential_key_version
        or current.exchange_id != account.exchange_id
    ):
        raise ValidationError("اتصال حساب تغییر کرده یا خواندنی نیست.")
    return current


def read_profile_summary(account):
    current = _current(account)
    if current.exchange.adapter_code != "nobitex":
        raise ValidationError("پروفایل این صرافی در دسترس نیست.")
    adapter = get_adapter(
        "nobitex", credentials=_credentials_for(current), environment=current.environment
    )
    result = adapter.fetch_spot_profile_summary()
    _current(current)
    return result


def read_bitunix_activity(account, market):
    current = _current(account)
    if (
        current.exchange.adapter_code != "bitunix"
        or market.exchange_id != current.exchange_id
        or not market.active
        or market.market_type != "spot"
    ):
        raise ValidationError("بازار Spot همین حساب لازم است.")
    adapter = get_adapter(
        "bitunix", credentials=_credentials_for(current), environment=current.environment
    )
    data = fetch_activity(adapter, market.symbol)
    _current(current)
    cache.set(_key(current, market), data, timeout=900)
    return data


def historical_rates(account, market, now=None):
    """Only a cached owner/account/pair/credential-bound observation, for preview."""
    now = now or timezone.now()
    if (
        not _readable(account)
        or account.exchange.adapter_code != "bitunix"
        or market.exchange_id != account.exchange_id
        or not market.active
        or market.market_type != "spot"
    ):
        return None
    data = cache.get(_key(account, market))
    if not data or not now - timedelta(minutes=15) <= data["read_at"] <= now + timedelta(seconds=5):
        return None
    candidates = [
        sample
        for sample in data["samples"]
        if now - timedelta(hours=24) <= sample["observed_at"] <= now + timedelta(seconds=5)
    ]
    takers = [sample for sample in candidates if sample["role"] == "taker" and sample["rate"] > 0]
    if not takers:
        return None
    taker = max(takers, key=lambda sample: (sample["rate"], sample["observed_at"]))
    makers = [sample["rate"] for sample in candidates if sample["role"] == "maker"]
    return {
        "taker": taker["rate"],
        "maker": max(makers) if makers else None,
        "observed_at": taker["observed_at"],
        "count": len(candidates),
    }
