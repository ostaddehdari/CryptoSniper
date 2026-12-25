"""One execution boundary shared by risk, state, executor and exit engines."""

from django.conf import settings
from django.core.exceptions import ValidationError

from apps.exchanges.adapters import SPOT_PROVIDER_CONTRACTS


def require_paper_simulator(order):
    """Fail closed before any provider transport can be selected."""

    account = order.account
    trade = order.trade
    if settings.TRADING_MODE != "paper":
        raise ValidationError("این build فقط با مرز Paper ایمن اجرا می‌شود.")
    if trade.mode != "paper" or account.environment != "paper":
        raise ValidationError("حساب و معامله باید هر دو Paper باشند.")
    if account.exchange.adapter_code != "simulator":
        raise ValidationError("Paper فقط از Simulator داخلی استفاده می‌کند.")
    if not account.credentials_encrypted:
        raise ValidationError("هویت Simulator این حساب ابطال شده است.")
    return account


def require_approved_live_spot_provider(account):
    """A server switch and account permission alone never approve a provider."""

    code = account.exchange.adapter_code
    contract = SPOT_PROVIDER_CONTRACTS.get(code)
    if not settings.LIVE_TRADING_ENABLED or contract is None:
        raise ValidationError("پذیرش مستقل Live Spot این صرافی ثبت نشده است.")
    from apps.operations.acceptance import spot_provider_acceptance

    if spot_provider_acceptance(code)["status"] != "accepted":
        raise ValidationError("شواهد مستقل Live Spot این صرافی کامل نیست.")
    if not contract.recoverable_after_unknown_submit:
        raise ValidationError("بازیابی سفارش نامعلوم این صرافی تأیید نشده است.")
    from apps.operations.models import AccountControl

    if AccountControl.objects.filter(account=account, paused=True).exists():
        raise ValidationError("ورود سفارش جدید این حساب متوقف شده است.")
    return contract


def require_approved_live_market_provider(account):
    from apps.operations.acceptance import market_provider_acceptance

    require_approved_live_spot_provider(account)
    if not market_provider_acceptance(account.exchange.adapter_code)["accepted"]:
        raise ValidationError("پذیرش مستقل خرید و فروش واقعی Market این صرافی تکمیل نشده است.")
