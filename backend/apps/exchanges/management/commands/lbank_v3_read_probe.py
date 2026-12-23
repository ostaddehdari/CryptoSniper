"""Explicit operator-selected read-only LBank V3 probe, with redacted output."""

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.exchanges.adapters import AdapterError
from apps.exchanges.lbank_v3 import LbankV3Client
from apps.exchanges.models import UserExchangeAccount
from apps.exchanges.security import get_account_credentials


class Command(BaseCommand):
    help = "Probe an explicitly selected V3 LBank Spot key; never submit or cancel orders."

    def add_arguments(self, parser):
        parser.add_argument("--account-id", type=int, required=True)
        parser.add_argument("--symbol", required=True)
        parser.add_argument("--confirm-v3-read-only", action="store_true", required=True)

    def handle(self, *args, **options):
        try:
            account = UserExchangeAccount.objects.select_related("exchange").get(
                pk=options["account_id"],
                exchange__adapter_code="lbank",
                environment="live",
            )
            if account.status == "disabled" or not account.credentials_encrypted:
                raise ValidationError("inactive_account")
            result = LbankV3Client(get_account_credentials(account)).probe_read_only(
                options["symbol"]
            )
        except (
            ValidationError,
            ImproperlyConfigured,
            AdapterError,
            UserExchangeAccount.DoesNotExist,
        ) as exc:
            code = getattr(exc, "code", "") or ""
            safe = (
                code
                if isinstance(code, str) and code.startswith("lbank_v3_") and code.isascii()
                else "blocked_or_unavailable"
            )
            raise CommandError(safe) from None
        for key in ("wallet_read", "fee_read", "open_limit_orders_read"):
            if result.get(key) is not True:
                raise CommandError("incomplete_read_only_probe")
        self.stdout.write("LBANK_V3_WALLET_READ=pass")
        self.stdout.write("LBANK_V3_FEE_READ=pass")
        self.stdout.write("LBANK_V3_OPEN_LIMIT_ORDERS_READ=pass")
        self.stdout.write("LBANK_V3_PLACEMENT_ENTITLEMENT=unverified")
        self.stdout.write("LBANK_V3_NO_WITHDRAWAL_SCOPE=unverified")
        self.stdout.write("LIVE_ACCEPTANCE=not_granted")
