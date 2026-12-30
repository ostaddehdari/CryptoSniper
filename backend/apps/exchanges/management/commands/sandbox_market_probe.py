"""Operator-only virtual market probe; explicit account and request UUID required."""

import uuid
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.exchanges.adapters import AdapterError
from apps.exchanges.models import SandboxMarketProbe, UserExchangeAccount
from apps.exchanges.sandbox_market import reconcile_sandbox_probe, submit_sandbox_probe


class Command(BaseCommand):
    help = "Explicitly submit or reconcile a market order on virtual Spot Testnet only."

    def add_arguments(self, parser):
        parser.add_argument("--account-id", type=int, required=True)
        parser.add_argument("--request-id", type=uuid.UUID, required=True)
        parser.add_argument("--side", choices=["buy", "sell"])
        parser.add_argument("--amount")
        parser.add_argument("--amount-unit", choices=["quote", "base"])
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--confirm-virtual-submit", action="store_true")
        action.add_argument("--reconcile-only", action="store_true")

    def handle(self, *args, **options):
        account_id, request_id = options["account_id"], options["request_id"]
        try:
            if options["reconcile_only"]:
                probe = reconcile_sandbox_probe(account_id, request_id)
            else:
                if not all(options[k] for k in ("side", "amount", "amount_unit")):
                    raise ValidationError("sandbox_explicit_side_amount_unit_required")
                probe = submit_sandbox_probe(
                    account_id,
                    request_id,
                    "BTC/USDT",
                    options["side"],
                    Decimal(options["amount"]),
                    options["amount_unit"],
                )
        except (
            ValidationError,
            InvalidOperation,
            AdapterError,
            ValueError,
            UserExchangeAccount.DoesNotExist,
            SandboxMarketProbe.DoesNotExist,
        ):
            # Do not report provider exceptions, payloads, credentials or account IDs.
            raise CommandError("sandbox_probe_blocked_or_unavailable") from None
        self.stdout.write(f"SANDBOX_PROBE_STATE={probe.state}")
        if probe.state != "observed":
            raise CommandError("sandbox_probe_unresolved_do_not_retry")
        self.stdout.write(f"SANDBOX_PROVIDER_STATUS={probe.result.get('status')}")
        self.stdout.write("LIVE_ACCEPTANCE=not_granted")
