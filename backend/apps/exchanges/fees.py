"""Account-specific Spot fee estimates and authenticated provider evidence.

No order requests are made here. Owner-observed rates support drafts only;
Live admission requires a fresh authenticated provider rate.
"""

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.utils import timezone

from .models import AccountMarketFee, UserExchangeAccount

SCOPED_PROVIDERS = frozenset({"nobitex", "bitunix", "lbank"})
PROVIDER_SOURCES = {
    "lbank": "lbank_v3",
    "nobitex": "nobitex_api",
    "bitunix": "bitunix_spot_api",
}
OWNER_SOURCE = "owner_observed"
HISTORY_SOURCE = "bitunix_paid_history"
FEE_TTL = timedelta(minutes=15)


class FeeUnavailable(ValidationError):
    pass


@dataclass(frozen=True)
class FeeQuote:
    maker_fee: Decimal | None
    taker_fee: Decimal
    source: str
    observed_at: datetime | None
    verified: bool

    def payload(self):
        return {
            "maker_fee": str(self.maker_fee) if self.maker_fee is not None else None,
            "taker_fee": str(self.taker_fee),
            "fee_source": self.source,
            "fee_observed_at": self.observed_at.isoformat() if self.observed_at else None,
            "fee_verified": self.verified,
        }


def _fingerprint(account):
    return hashlib.sha256(account.credentials_encrypted.encode()).hexdigest()


def _validate_scope(account, market):
    if (
        account.exchange_id != market.exchange_id
        or market.market_type != "spot"
        or not market.active
        or account.status not in {"connected", "restricted"}
        or account.permissions.get("can_read") is not True
        or not account.credentials_encrypted
    ):
        raise FeeUnavailable("حساب خواندنی و بازار Spot همان صرافی لازم است.", code="fee_scope")


def _rate(value, *, taker):
    try:
        number = Decimal(str(value))
        if (
            not number.is_finite()
            or number < 0
            or number >= 1
            or (taker and not number)
            or number != number.quantize(Decimal("0.000000000001"))
        ):
            raise InvalidOperation
    except (InvalidOperation, TypeError, ValueError) as error:
        raise FeeUnavailable(
            "نرخ کارمزد معتبر نیست؛ Taker باید مثبت و نرخ‌ها کمتر از ۱۰۰٪ باشند.",
            code="fee_invalid",
        ) from error
    return number


def _fresh(row, account, now):
    return row.credential_fingerprint == _fingerprint(
        account
    ) and now - FEE_TTL <= row.observed_at <= now + timedelta(seconds=5)


def _nobitex_family(market):
    symbol = market.quote_asset.symbol
    if symbol == "USDT":
        return ("USDT",)
    if symbol in {"IRT", "RLS", "IRR"}:
        return ("IRT", "RLS", "IRR")
    return ()


def _nobitex_family_fee(account, market, now):
    """An authenticated profile rate is scoped to account and quote family."""
    family = _nobitex_family(market)
    if not family or account.environment == "sandbox":
        return None
    row = (
        AccountMarketFee.objects.filter(
            account=account,
            source="nobitex_api",
            market__exchange_id=account.exchange_id,
            market__market_type="spot",
            market__active=True,
            market__quote_asset__symbol__in=family,
            credential_fingerprint=_fingerprint(account),
            observed_at__gte=now - FEE_TTL,
            observed_at__lte=now + timedelta(seconds=5),
        )
        .exclude(market=market)
        .order_by("-observed_at", "-pk")
        .first()
    )
    if row:
        return FeeQuote(
            _rate(row.maker_fee, taker=False),
            _rate(row.taker_fee, taker=True),
            row.source,
            row.observed_at,
            True,
        )
    return None


def require_fee(account, market, *, for_execution=False, now=None):
    now = now or timezone.now()
    if account.exchange.adapter_code not in SCOPED_PROVIDERS:
        # Existing simulator and other provider contracts remain unchanged.
        rate = market.taker_fee
        if rate is None or not rate.is_finite() or not Decimal("0") <= rate < Decimal("1"):
            raise FeeUnavailable("نرخ کارمزد این بازار نامشخص است.", code="fee_missing")
        return FeeQuote(market.maker_fee, rate, "market_catalog", market.synced_at, False)
    _validate_scope(account, market)
    provider_source = PROVIDER_SOURCES[account.exchange.adapter_code]
    rows = {
        row.source: row
        for row in AccountMarketFee.objects.filter(
            account=account, market=market, source__in=(provider_source, OWNER_SOURCE)
        )
    }
    provider = rows.get(provider_source)
    owner = rows.get(OWNER_SOURCE)
    for source, verified in ((provider_source, True), (OWNER_SOURCE, False)):
        row = rows.get(source)
        if (
            verified
            and account.exchange.adapter_code == "nobitex"
            and (row is None or not _fresh(row, account, now))
        ):
            family_fee = _nobitex_family_fee(account, market, now)
            if family_fee:
                return family_fee
        if (row is None or not _fresh(row, account, now)) or (for_execution and not verified):
            continue
        return FeeQuote(
            _rate(row.maker_fee, taker=False),
            _rate(row.taker_fee, taker=True),
            row.source,
            row.observed_at,
            verified,
        )
    if for_execution and owner and _fresh(owner, account, now):
        raise FeeUnavailable(
            "نرخ ثبت‌شده توسط شما فقط برای پیش‌نمایش است؛ ارسال واقعی نیازمند نرخ تأییدشده API است.",
            code="fee_owner_preview_only",
        )
    if account.exchange.adapter_code == "bitunix":
        if not for_execution:
            from .account_activity import historical_rates

            history = historical_rates(account, market, now)
            if history:
                return FeeQuote(
                    history["maker"],
                    history["taker"],
                    HISTORY_SOURCE,
                    history["observed_at"],
                    False,
                )
        raise FeeUnavailable(
            "نرخ فعلی Spot بیت‌یونیکس از API تأیید نشده است؛ "
            "برای پیش‌نمایش کارمزد پرداخت‌شده اخیر را همگام کنید یا نرخ واقعی پنل را ثبت کنید.",
            code="fee_contract_unavailable",
        )
    if provider or owner:
        raise FeeUnavailable(
            "نرخ کارمزد حساب منقضی یا اتصال تغییر کرده است؛ دوباره همگام کنید.",
            code="fee_stale",
        )
    raise FeeUnavailable(
        "نرخ Maker/Taker حساب و بازار منتخب دریافت نشده است؛ کارمزد را همگام کنید.",
        code="fee_missing",
    )


def refresh_authorized(account, market):
    if market.market_type != "spot":
        return False
    if account.exchange.adapter_code == "nobitex":
        return account.environment != "sandbox" and bool(_nobitex_family(market))
    if account.exchange.adapter_code == "bitunix":
        return account.environment == "live"
    return account.exchange.adapter_code == "lbank" and (
        "lbank_v3_read_only" in account.permissions.get("notes", [])
        or AccountMarketFee.objects.filter(
            account=account,
            market=market,
            source="lbank_v3",
            credential_fingerprint=_fingerprint(account),
        ).exists()
    )


def refresh_cache_key(account, market):
    # Nobitex profile covers both quote families, not individual trading pairs.
    scope = _nobitex_family(market) if account.exchange.adapter_code == "nobitex" else ()
    bucket = scope[0] if scope else market.pk
    return f"account-fee-refresh:{account.pk}:{bucket}"


def ensure_preview_fee(account, market):
    """One authorized provider read on missing/stale preview; never dispatch orders."""
    try:
        return require_fee(account, market)
    except FeeUnavailable as error:
        if error.code not in {
            "fee_missing",
            "fee_stale",
            "fee_contract_unavailable",
        } or not refresh_authorized(account, market):
            raise
    from .adapters import AdapterError

    if not cache.add(refresh_cache_key(account, market), 1, timeout=30):
        # A concurrent request may have populated the same family while we waited.
        try:
            return require_fee(account, market)
        except FeeUnavailable as error:
            raise FeeUnavailable(
                "همگام‌سازی کارمزد در جریان است؛ چند لحظه صبر کنید.",
                code="fee_refresh_busy",
            ) from error
    try:
        refresh_provider_fee(account, market)
    except FeeUnavailable:
        raise
    except (AdapterError, ImproperlyConfigured, ValidationError) as error:
        raise FeeUnavailable(
            "API کارمزد حساب پاسخ معتبر نداد؛ نرخ جدید ذخیره نشد.",
            code="fee_provider_unavailable",
        ) from error
    return require_fee(account, market)


def fee_status(account, market):
    authorized = refresh_authorized(account, market)
    try:
        quote = require_fee(account, market)
    except FeeUnavailable as error:
        return {
            "status": error.code,
            "message": error.messages[0],
            "fee_verified": False,
            "refresh_authorized": authorized,
        }
    return {
        "refresh_authorized": authorized,
        **quote.payload(),
        "status": "provider_verified" if quote.verified else "estimate",
        "message": (
            "کارمزد اختصاصی حساب از API دریافت شده است."
            if quote.verified
            else "کارمزد برآوردی است؛ نرخ ثبت‌شده دستی مجوز ارسال سفارش واقعی نیست."
            if quote.source == OWNER_SOURCE
            else "نرخ مؤثر پرداخت‌شده در معامله اخیر همین حساب و بازار؛ فقط برآورد، نه نرخ فعلی."
            if quote.source == HISTORY_SOURCE
            else "نرخ کارمزد کاتالوگ بازار."
        ),
    }


@transaction.atomic
def store_fee(account, market, *, maker, taker, source):
    """Only trusted server-side callers select a source. Guard credential races."""
    if source not in {OWNER_SOURCE, PROVIDER_SOURCES.get(account.exchange.adapter_code)}:
        raise FeeUnavailable("منبع کارمزد معتبر نیست.", code="fee_source")
    if account.exchange.adapter_code not in SCOPED_PROVIDERS:
        raise FeeUnavailable("مسیر کارمزد حساب پشتیبانی نمی‌شود.", code="fee_source")
    current = (
        UserExchangeAccount.objects.select_for_update()
        .select_related("exchange")
        .get(pk=account.pk)
    )
    _validate_scope(current, market)
    if _fingerprint(current) != _fingerprint(account):
        raise FeeUnavailable("اتصال حساب تغییر کرده است؛ دوباره تلاش کنید.", code="fee_changed")
    maker, taker = _rate(maker, taker=False), _rate(taker, taker=True)
    AccountMarketFee.objects.update_or_create(
        account=current,
        market=market,
        source=source,
        defaults={
            "maker_fee": maker,
            "taker_fee": taker,
            "credential_fingerprint": _fingerprint(current),
            "observed_at": timezone.now(),
        },
    )


def refresh_provider_fee(account, market, *, confirm_v3=False):
    """Refresh the selected Spot account/market using a read-only provider contract."""
    _validate_scope(account, market)
    from .adapters import InvalidProviderResponse, get_adapter
    from .security import get_account_credentials

    provider = account.exchange.adapter_code
    if provider == "nobitex":
        adapter = get_adapter(
            provider,
            credentials=get_account_credentials(account),
            environment=account.environment,
        )
        try:
            maker, taker = adapter.fetch_account_fee(market.quote_asset.symbol)
        except InvalidProviderResponse as error:
            raise FeeUnavailable(
                "پاسخ کارمزد نوبیتکس با قرارداد مستند Maker/Taker تطبیق نداشت؛ نرخ جدید ذخیره نشد.",
                code="fee_contract_unmatched",
            ) from error
        store_fee(account, market, maker=maker, taker=taker, source="nobitex_api")
        return
    if provider == "bitunix":
        from .account_activity import historical_rates, read_bitunix_activity

        read_bitunix_activity(account, market)
        if historical_rates(account, market) is None:
            raise FeeUnavailable(
                "معامله اخیر با کارمزد Taker قابل محاسبه گزارش نشد؛ نرخ واقعی پنل را ثبت کنید.",
                code="fee_history_unavailable",
            )
        return
    if provider != "lbank":
        raise FeeUnavailable(
            "مسیر رسمی نرخ Maker/Taker اختصاصی Spot این صرافی هنوز تأیید نشده است؛ "
            "نرخ حدسی ذخیره نمی‌شود.",
            code="fee_contract_unavailable",
        )
    credentials = get_account_credentials(account)
    v3_connected = credentials.get(
        "api_version"
    ) == "v3" and "lbank_v3_read_only" in account.permissions.get("notes", [])
    if (
        not confirm_v3
        and not v3_connected
        and not AccountMarketFee.objects.filter(
            account=account,
            market=market,
            source="lbank_v3",
            credential_fingerprint=_fingerprint(account),
        ).exists()
    ):
        raise FeeUnavailable(
            "برای دریافت کارمزد LBank ابتدا استفاده از کلید V3 فقط‌خواندنی را تأیید کنید.",
            code="fee_v3_confirmation_required",
        )
    from .lbank_v3 import LbankV3Client

    maker, taker = LbankV3Client(credentials).fee_rate(market.symbol)
    store_fee(account, market, maker=maker, taker=taker, source="lbank_v3")
