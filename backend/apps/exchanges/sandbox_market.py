"""Explicitly approved, durable, sandbox-only Market acceptance probes.

No automatic order creation, no fallback to live, no automatic resubmit.
Never treat a virtual fill or validation-only receipt as Live acceptance.
"""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .adapters import AdapterError, get_adapter
from .market_wire import MARKET_TEST_MODES, MarketIntent, sandbox_market_intent
from .models import SandboxMarketProbe, UserExchangeAccount
from .security import get_account_credentials


def _sandbox_adapter(account):
    provider = account.exchange.adapter_code
    if (
        settings.LIVE_TRADING_ENABLED
        or getattr(settings, "LIVE_EXIT_MANAGEMENT_ENABLED", False)
        or account.environment != UserExchangeAccount.Environment.SANDBOX
        or account.status != UserExchangeAccount.Status.CONNECTED
        or not account.credentials_encrypted
        or MARKET_TEST_MODES.get(provider) != "sandbox_matching"
    ):
        raise ValidationError("sandbox_market_gate_closed")
    credentials = get_account_credentials(account)
    if credentials.get("no_withdrawal_confirmed") != "true":
        raise ValidationError("sandbox_no_withdraw_attestation_required")
    if provider == "nobitex" and credentials.get("auth_method") != "api_key":
        raise ValidationError("nobitex_sandbox_scoped_api_key_required")
    adapter = get_adapter(provider, credentials=credentials, environment="sandbox")
    if not adapter.validate_credentials().can_read:
        raise ValidationError("sandbox_credentials_not_verified")
    return adapter


def _intent(probe):
    return MarketIntent(
        probe.symbol,
        probe.side,
        probe.amount,
        probe.amount_unit,
        f"cs-{probe.request_id.hex[:28]}",
        probe.reference_price,
    )


def _preflight(adapter, provider, intent):
    sandbox_market_intent(provider, intent)
    # Fetch market rules and balances directly from the dedicated testnet;
    # do not write sandbox rules to the shared Live market catalog.
    market = next(
        (
            m
            for m in adapter.fetch_markets()
            if m.active and m.market_type == "spot" and m.symbol == intent.symbol
        ),
        None,
    )
    if market is None or not market.amount_step or not market.min_notional:
        raise ValidationError("sandbox_market_rules_unavailable")
    estimated = (
        intent.amount if intent.amount_unit == "quote" else intent.amount * intent.reference_price
    )
    if estimated < market.min_notional:
        raise ValidationError("sandbox_below_min_notional")
    if intent.amount_unit == "base":
        if intent.amount % market.amount_step:
            raise ValidationError("sandbox_invalid_lot_step")
        if market.min_amount and intent.amount < market.min_amount:
            raise ValidationError("sandbox_below_min_amount")
        if market.max_amount and intent.amount > market.max_amount:
            raise ValidationError("sandbox_above_max_amount")
    if provider == "nobitex" and (
        not market.price_step or intent.reference_price % market.price_step
    ):
        raise ValidationError("sandbox_invalid_reference_tick")
    balances = {b.asset: b.free for b in adapter.fetch_balance()}
    asset = market.quote_asset if intent.side == "buy" else market.base_asset
    needed = estimated if intent.side == "buy" else intent.amount
    if balances.get(asset, Decimal("0")) < needed:
        raise ValidationError("sandbox_insufficient_virtual_balance")


def submit_sandbox_probe(account_id, request_id, symbol, side, amount, amount_unit):
    # A repeated request ID always returns its recorded state, never places another order.
    existing = SandboxMarketProbe.objects.filter(request_id=request_id).first()
    if existing:
        if (
            existing.account_id != account_id
            or existing.symbol != symbol
            or existing.side != side
            or existing.amount != amount
            or existing.amount_unit != amount_unit
        ):
            raise ValidationError("sandbox_request_intent_mismatch")
        return existing
    account = UserExchangeAccount.objects.select_related("exchange").get(pk=account_id)
    adapter = _sandbox_adapter(account)
    provider = account.exchange.adapter_code
    ticker = adapter.fetch_ticker(symbol)
    if ticker.symbol != symbol or not (
        timezone.now() - timedelta(seconds=15)
        <= ticker.observed_at
        <= timezone.now() + timedelta(seconds=5)
    ):
        raise ValidationError("sandbox_reference_not_fresh")
    intent = MarketIntent(
        symbol, side, amount, amount_unit, f"cs-{request_id.hex[:28]}", ticker.price
    )
    _preflight(adapter, provider, intent)
    with transaction.atomic():
        locked = UserExchangeAccount.objects.select_for_update().get(pk=account.pk)
        if (
            locked.environment != "sandbox"
            or locked.status != "connected"
            or locked.credentials_encrypted != account.credentials_encrypted
            or locked.credential_key_version != account.credential_key_version
        ):
            raise ValidationError("sandbox_account_changed")
        # Serialize against all probe submissions in this account. A prior unknown
        # outcome is a blocker even if a different request ID is supplied.
        if SandboxMarketProbe.objects.filter(
            account=locked, state__in=("submitting", "uncertain", "pending_readback")
        ).exists():
            raise ValidationError("sandbox_unresolved_previous_order")
        probe, created = SandboxMarketProbe.objects.get_or_create(
            request_id=request_id,
            defaults={
                "account": locked,
                "symbol": symbol,
                "side": side,
                "amount": amount,
                "amount_unit": amount_unit,
                "reference_price": intent.reference_price,
            },
        )
        if not created:
            if probe.account_id != account_id:
                raise ValidationError("sandbox_request_account_mismatch")
            return probe
    # The record is committed before the irreversible virtual order request.
    try:
        if provider == "binance":
            adapter.validate_market_order(intent)
        order_id = adapter.submit_sandbox_market(intent)
        probe.external_order_id = order_id
        probe.save(update_fields=("external_order_id", "updated_at"))
        probe.result = adapter.read_sandbox_market(intent, order_id)
        probe.state = _observed_state(probe.result)
    except (AdapterError, ValueError, TypeError, KeyError, OSError, TimeoutError):
        probe.state = "uncertain"
        probe.result = {"status": "unknown_outcome", "retry_allowed": False}
    probe.save(update_fields=("result", "state", "updated_at"))
    return probe


def _observed_state(result):
    # An acknowledged/open order is not a completed Market fill.
    status = str(result["status"]).lower()
    if status in {"filled", "cancelled", "canceled", "expired", "expired_in_match", "rejected"}:
        return "observed"
    return "pending_readback"


def reconcile_sandbox_probe(account_id, request_id):
    probe = SandboxMarketProbe.objects.select_related("account__exchange").get(
        account_id=account_id,
        request_id=request_id,
    )
    if not probe.external_order_id:
        raise ValidationError("sandbox_external_id_missing_no_resubmit")
    adapter = _sandbox_adapter(probe.account)
    probe.result = adapter.read_sandbox_market(_intent(probe), probe.external_order_id)
    probe.state = _observed_state(probe.result)
    probe.save(update_fields=("result", "state", "updated_at"))
    return probe
