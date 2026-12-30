"""Durable, explicitly-confirmed Spot writes for verified no-withdrawal keys."""

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

from apps.trading.boundary import (
    require_approved_live_market_provider,
    require_approved_live_spot_provider,
)

from .adapters import (
    AdapterError,
    AuthenticationError,
    InvalidProviderResponse,
    OrderStatus,
    UnsupportedOperationError,
    get_adapter,
)
from .fees import SCOPED_PROVIDERS, require_fee
from .market_wire import MarketIntent
from .models import LiveSpotOrder, UserExchangeAccount
from .security import get_account_credentials


def _number(value, label):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValidationError(f"{label} معتبر نیست.") from error
    if not number.is_finite() or number <= 0:
        raise ValidationError(f"{label} باید مثبت باشد.")
    return number


def validate_live_spot_intent(account, market, *, side, amount, price):
    """Re-check every invariant at the durable boundary, not only in HTML forms."""
    amount = _number(amount, "مقدار")
    price = _number(price, "قیمت")
    if (
        account.environment != UserExchangeAccount.Environment.LIVE
        or account.status != UserExchangeAccount.Status.CONNECTED
        or not account.trading_enabled
        or account.permissions.get("can_read") is not True
        or account.permissions.get("can_trade_spot") is not True
        or account.permissions.get("can_withdraw") is not False
    ):
        raise ValidationError("حساب Live با Read+Spot و Withdrawal خاموش لازم است.")
    if side not in {"buy", "sell"}:
        raise ValidationError("جهت سفارش Spot معتبر نیست.")
    if (
        market.exchange_id != account.exchange_id
        or market.market_type != "spot"
        or not market.active
    ):
        raise ValidationError("بازار Spot فعال متعلق به همین اتصال لازم است.")
    if not market.amount_step or market.amount_step <= 0:
        raise ValidationError("Lot Step بازار همگام نشده است.")
    if not market.price_step or market.price_step <= 0:
        raise ValidationError("Tick Size بازار همگام نشده است.")
    if not market.min_notional or market.min_notional <= 0:
        raise ValidationError("Min Notional بازار همگام نشده است.")
    fee_rate = require_fee(account, market, for_execution=True).taker_fee
    now = timezone.now()
    if not market.synced_at or not (
        now - timedelta(minutes=15) <= market.synced_at <= now + timedelta(seconds=5)
    ):
        raise ValidationError("قواعد بازار تازه نیست؛ ابتدا حساب را همگام‌سازی کنید.")
    if amount % market.amount_step:
        raise ValidationError("مقدار سفارش با Lot Step صرافی سازگار نیست.")
    if market.price_step and price % market.price_step:
        raise ValidationError("قیمت سفارش با Tick Size صرافی سازگار نیست.")
    if market.min_amount and amount < market.min_amount:
        raise ValidationError("مقدار سفارش از حداقل بازار کمتر است.")
    if market.max_amount and amount > market.max_amount:
        raise ValidationError("مقدار سفارش از سقف بازار بیشتر است.")
    notional = amount * price
    if market.min_notional and notional < market.min_notional:
        raise ValidationError("ارزش سفارش از Min Notional صرافی کمتر است.")

    asset_id = market.quote_asset_id if side == "buy" else market.base_asset_id
    balance = (
        account.balance_snapshots.filter(asset_id=asset_id, wallet_scope="spot")
        .order_by("-captured_at")
        .first()
    )
    if not balance or not (
        now - timedelta(minutes=15) <= balance.captured_at <= now + timedelta(seconds=5)
    ):
        raise ValidationError("موجودی تازه نیست؛ ابتدا حساب صرافی را همگام‌سازی کنید.")
    if side == "buy":
        required = notional * (Decimal("1") + fee_rate)
    else:
        required = amount
    if balance.free_balance < required:
        raise ValidationError("موجودی آزاد برای این سفارش کافی نیست.")
    return amount, price


def validate_market_reference(account, market, *, side, amount, price):
    """Validate an explicit base quantity with a reference price; no synthetic fill."""
    require_approved_live_market_provider(account)
    if account.exchange.adapter_code != "nobitex" or market.quote_asset.symbol != "USDT":
        raise ValidationError("قرارداد حجم خرید و فروش Market این صرافی هنوز پذیرفته نشده است.")
    amount, price = validate_live_spot_intent(
        account, market, side=side, amount=amount, price=price
    )
    # Compare the approved reference with a cached display quote at queue time.
    # Worker independently checks a fresh provider book and wallet immediately before submit.
    from apps.marketdata.feeds import get_quote

    quote = get_quote(market)
    if not quote or quote.get("stale") or quote.get("age_seconds", 999) > 15:
        raise ValidationError("قیمت مرجع Market تازه نیست.")
    current = _number(quote["price"], "قیمت بازار")
    if abs(current - price) / price > Decimal("0.005"):
        raise ValidationError("قیمت مرجع Market تغییر کرده است؛ دوباره تأیید کنید.")
    return amount, price


def _market_worker_preflight(adapter, order):
    # A public book is not a fill. Require enough visible depth within the documented
    # reference range and reserve worst-case quote cost plus estimated fee.
    book = adapter.fetch_orderbook(order.market.symbol)
    seen = book.get("observed_at")
    now = timezone.now()
    if (
        book.get("provider_timestamp_verified") is not True
        or book.get("symbol") != order.market.symbol
        or not seen
        or timezone.is_naive(seen)
        or not now - timedelta(seconds=10) <= seen <= now + timedelta(seconds=5)
    ):
        raise ValidationError("market_book_stale")
    side = order.side
    ceiling = order.price * Decimal("1.01")
    floor = order.price * Decimal("0.99")
    remaining = order.amount
    for level_price, level_amount in book.get("asks" if side == "buy" else "bids", []):
        level_price = _number(level_price, "قیمت")
        level_amount = _number(level_amount, "حجم")
        if not floor <= level_price <= ceiling:
            continue
        remaining -= min(remaining, level_amount)
        if remaining == 0:
            break
    if remaining > 0:
        raise ValidationError("market_depth_insufficient")
    asset = order.market.quote_asset.symbol if side == "buy" else order.market.base_asset.symbol
    fee_rate = require_fee(order.account, order.market, for_execution=True).taker_fee
    required = order.amount * ceiling * (Decimal("1") + fee_rate) if side == "buy" else order.amount
    balances = {balance.asset: balance.free for balance in adapter.fetch_balance()}
    if balances.get(asset, Decimal("0")) < required:
        raise ValidationError("market_free_balance_insufficient")


def _validate_order_intent(account, market, order_type, **kwargs):
    if order_type == "market":
        return validate_market_reference(account, market, **kwargs)
    if order_type != "limit":
        raise ValidationError("نوع سفارش معتبر نیست.")
    return validate_live_spot_intent(account, market, **kwargs)


@transaction.atomic
def queue_live_spot_order(owner, account, cleaned):
    account = (
        UserExchangeAccount.objects.select_for_update()
        .select_related("exchange")
        .get(pk=account.pk, owner=owner)
    )
    request_key = cleaned["request_key"]
    order_type = cleaned.get("order_type", "limit")
    existing = LiveSpotOrder.objects.filter(owner=owner, request_key=request_key).first()
    if existing:
        if (
            existing.account_id != account.pk
            or existing.market_id != cleaned["market"].pk
            or existing.order_type != order_type
            or existing.side != cleaned["side"]
            or existing.amount != cleaned["amount"]
            or existing.price != cleaned["price"]
            or existing.close_source_id != getattr(cleaned.get("close_source"), "pk", None)
            or existing.scheduled_due_at != cleaned.get("scheduled_due_at")
        ):
            raise ValidationError("شناسهٔ درخواست قبلی با سفارش Limit یا Market جدید یکسان نیست.")
        return existing, False
    if not settings.LIVE_TRADING_ENABLED:
        raise ValidationError("Live trading روی سرور خاموش است.")
    require_approved_live_spot_provider(account)
    market = cleaned["market"]
    amount, price = _validate_order_intent(
        account,
        market,
        order_type,
        side=cleaned["side"],
        amount=cleaned["amount"],
        price=cleaned["price"],
    )
    approved_fee = require_fee(account, market, for_execution=True)
    if LiveSpotOrder.objects.filter(
        account=account, state__in=("submitting", "uncertain")
    ).exists():
        raise ValidationError("ابتدا نتیجهٔ سفارش در حال ارسال یا نامعلوم حساب را تطبیق دهید.")
    if LiveSpotOrder.objects.filter(
        account=account,
        order_type="market",
        state__in=("pending", "submitting", "open", "partial", "uncertain"),
    ).exists():
        raise ValidationError("ابتدا نتیجه سفارش Market فعال یا نامعلوم حساب را تطبیق دهید.")
    if order_type == "market":
        if (
            cleaned.get("scheduled_due_at")
            or cleaned.get("external_policy")
            or cleaned.get("close_source")
        ):
            raise ValidationError("Market واقعی فعلاً فقط با تأیید مستقیم و بدون اجرای خودکار است.")
        if LiveSpotOrder.objects.filter(
            account=account,
            state__in=("pending", "submitting", "open", "partial", "uncertain"),
        ).exists():
            raise ValidationError("ابتدا نتیجه سفارش فعال یا نامعلوم حساب را تطبیق دهید.")
    source = cleaned.get("close_source")
    external_policy = cleaned.get("external_policy")
    if external_policy is not None:
        from apps.operations.models import ExternalTradePolicy

        external_policy = ExternalTradePolicy.objects.select_for_update().get(
            pk=external_policy.pk, observation__account=account
        )
        if (
            source is not None
            or cleaned["side"] != "sell"
            or external_policy.state != ExternalTradePolicy.State.ACTIVE
            or external_policy.market_id != market.pk
            or external_policy.remaining_amount != amount
            or external_policy.exit_order_id is not None
        ):
            raise ValidationError("سفارش خروج با سیاست این معامله هم‌خوان نیست.")
    if source is not None:
        source = LiveSpotOrder.objects.select_for_update().get(pk=source.pk, owner=owner)
        if (
            cleaned["side"] != "sell"
            or source.account_id != account.pk
            or source.market_id != market.pk
            or source.side != "buy"
            or source.state != LiveSpotOrder.State.FILLED
            or not source.filled_amount
            or source.filled_amount < amount
            or LiveSpotOrder.objects.filter(close_source=source)
            .exclude(state=LiveSpotOrder.State.FAILED, filled_amount=0)
            .exists()
        ):
            raise ValidationError("خرید تأییدشده برای بستن دستی در دسترس نیست.")
    if cleaned["side"] == "buy":
        reserved = Decimal("0")
        for pending in LiveSpotOrder.objects.filter(
            account=account,
            market__quote_asset_id=market.quote_asset_id,
            side="buy",
            state__in=("pending", "submitting", "open", "partial", "uncertain"),
        ).select_related("market"):
            fee = require_fee(account, pending.market, for_execution=True).taker_fee
            if not pending.price:
                raise ValidationError("رزرو سفارش خرید قبلی نامشخص است؛ تطبیق لازم است.")
            if pending.approved_fee_rate is not None:
                fee = max(fee, pending.approved_fee_rate)
            reserved += (pending.amount - pending.filled_amount) * pending.price * (1 + fee)
        balance = (
            account.balance_snapshots.filter(asset_id=market.quote_asset_id, wallet_scope="spot")
            .order_by("-captured_at")
            .first()
        )
        if balance.free_balance < amount * price * (1 + approved_fee.taker_fee) + reserved:
            raise ValidationError("موجودی آزاد پس از رزرو سفارش‌های خرید کافی نیست.")
    if cleaned["side"] == "sell":
        # The snapshot may not yet reflect durable but unsubmitted sell intents.
        pending = LiveSpotOrder.objects.filter(
            account=account,
            market__base_asset_id=market.base_asset_id,
            side="sell",
            state__in=("pending", "submitting", "open", "partial", "uncertain"),
        ).aggregate(total=Sum(F("amount") - F("filled_amount")))["total"] or Decimal("0")
        from apps.operations.models import ExternalTradePolicy

        managed = sum(
            ExternalTradePolicy.objects.filter(
                observation__account=account,
                market__base_asset_id=market.base_asset_id,
                state=ExternalTradePolicy.State.ACTIVE,
            )
            .exclude(pk=external_policy.pk if external_policy else None)
            .values_list("remaining_amount", flat=True),
            Decimal("0"),
        )
        balance = (
            account.balance_snapshots.filter(asset_id=market.base_asset_id, wallet_scope="spot")
            .order_by("-captured_at")
            .first()
        )
        if balance.free_balance < amount + pending + managed:
            raise ValidationError("حجم فروش پس از رزرو سفارش‌ها و معاملات فعال کافی نیست.")
    order = LiveSpotOrder.objects.create(
        owner=owner,
        account=account,
        market=market,
        close_source=source,
        scheduled_due_at=cleaned.get("scheduled_due_at"),
        request_key=request_key,
        # Nobitex documents a 32-character maximum; 28 random hex characters
        # retain 112 bits of the UUID and keep the provider ID at 31 chars.
        client_order_id=f"cs-{request_key.hex[:28]}",
        side=cleaned["side"],
        order_type=order_type,
        amount=amount,
        price=price,
        approved_fee_rate=approved_fee.taker_fee,
        approved_fee_source=approved_fee.source,
    )
    return order, True


def _validate_receipt(order, receipt):
    if receipt.status not in {
        OrderStatus.OPEN,
        OrderStatus.PARTIAL,
        OrderStatus.FILLED,
        OrderStatus.CANCELLED,
    }:
        raise InvalidProviderResponse("provider_unknown_order_status")
    if receipt.order_type.lower() != order.order_type:
        raise InvalidProviderResponse("provider_order_type_mismatch")
    if order.external_order_id and receipt.order_id != order.external_order_id:
        raise InvalidProviderResponse("provider_order_id_mismatch")
    if receipt.symbol.upper() != order.market.symbol.upper():
        raise InvalidProviderResponse("provider_order_symbol_mismatch")
    if receipt.side.lower() != order.side:
        raise InvalidProviderResponse("provider_order_side_mismatch")
    if receipt.amount != order.amount:
        raise InvalidProviderResponse("provider_order_amount_mismatch")
    if not receipt.filled_amount.is_finite() or not 0 <= receipt.filled_amount <= order.amount:
        raise InvalidProviderResponse("provider_order_fill_invalid")
    if receipt.client_order_id and receipt.client_order_id != order.client_order_id:
        raise InvalidProviderResponse("provider_client_order_id_mismatch")
    if not receipt.order_id:
        raise InvalidProviderResponse("provider_order_id_missing")
    if receipt.status == OrderStatus.FILLED and receipt.filled_amount != order.amount:
        code = (
            "provider_market_fill_incomplete"
            if order.order_type == "market"
            else "provider_order_fill_incomplete"
        )
        raise InvalidProviderResponse(code)
    if order.order_type == "limit" and receipt.price != order.price:
        raise InvalidProviderResponse("provider_order_limit_price_mismatch")
    if receipt.average_price is not None and (
        not receipt.average_price.is_finite() or receipt.average_price <= 0
    ):
        raise InvalidProviderResponse("provider_order_average_invalid")
    if order.order_type == "market" and receipt.filled_amount > 0 and not receipt.average_price:
        raise InvalidProviderResponse("provider_market_average_missing")
    for value in (receipt.fee_amount, receipt.filled_quote):
        if value is not None and (not value.is_finite() or value < 0):
            raise InvalidProviderResponse(
                "provider_market_receipt_value_invalid"
                if order.order_type == "market"
                else "provider_receipt_value_invalid"
            )
    if receipt.fee_asset and (
        not receipt.fee_asset.isascii()
        or not receipt.fee_asset.replace("_", "").isalnum()
        or len(receipt.fee_asset) > 32
    ):
        raise InvalidProviderResponse("provider_fee_asset_invalid")


def _save_provider_money(order, receipt):
    order.provider_fee_amount = receipt.fee_amount
    order.provider_fee_asset = receipt.fee_asset or ""
    order.filled_quote = receipt.filled_quote


def _check_approved_fee(account, order):
    if account.exchange.adapter_code in SCOPED_PROVIDERS:
        fee = require_fee(account, order.market, for_execution=True)
        if order.approved_fee_rate != fee.taker_fee or order.approved_fee_source != fee.source:
            raise ValidationError("fee_confirmation_changed")


def execute_live_spot_order(order_id):
    with transaction.atomic():
        order = (
            LiveSpotOrder.objects.select_for_update()
            .select_related(
                "account__exchange",
                "market__base_asset",
                "market__quote_asset",
            )
            .get(pk=order_id)
        )
        if order.state != LiveSpotOrder.State.PENDING:
            return {"status": order.state}
        if order.scheduled_due_at and timezone.now() > order.scheduled_due_at + timedelta(
            seconds=45
        ):
            order.state, order.error_code = LiveSpotOrder.State.FAILED, "schedule_window_elapsed"
            order.save(update_fields=("state", "error_code", "updated_at"))
            return {"status": "failed"}
        if not settings.LIVE_TRADING_ENABLED:
            order.state, order.error_code = LiveSpotOrder.State.FAILED, "live_disabled"
            order.save(update_fields=("state", "error_code", "updated_at"))
            return {"status": "failed"}
        try:
            require_approved_live_spot_provider(order.account)
            _check_approved_fee(order.account, order)
            if order.order_type == "market" and timezone.now() > order.created_at + timedelta(
                seconds=120
            ):
                raise ValidationError("market_confirmation_expired")
            _validate_order_intent(
                order.account,
                order.market,
                order.order_type,
                side=order.side,
                amount=order.amount,
                price=order.price,
            )
        except ValidationError:
            order.state, order.error_code = LiveSpotOrder.State.FAILED, "safety_gate_closed"
            order.save(update_fields=("state", "error_code", "updated_at"))
            return {"status": "failed"}
        order.state = LiveSpotOrder.State.SUBMITTING
        order.save(update_fields=("state", "updated_at"))

    submitted = False
    try:
        adapter = get_adapter(
            order.account.exchange.adapter_code,
            credentials=get_account_credentials(order.account),
            environment=order.account.environment,
        )
        permission = adapter.validate_credentials()
        if (
            permission.can_read is not True
            or permission.can_trade_spot is not True
            or permission.can_withdraw is not False
        ):
            raise ValidationError("مجوز Read+Spot بدون برداشت دیگر تأیید نمی‌شود.")
        # Re-read the account after the provider permission check and immediately
        # before the irreversible request. A concurrent disable closes the gate.
        with transaction.atomic():
            current = (
                UserExchangeAccount.objects.select_for_update()
                .select_related("exchange")
                .get(pk=order.account_id)
            )
            require_approved_live_spot_provider(current)
            if order.scheduled_due_at and timezone.now() > order.scheduled_due_at + timedelta(
                seconds=45
            ):
                raise ValidationError("زمان مجاز سفارش زمان‌بندی‌شده گذشته است.")
            if (
                current.credentials_encrypted != order.account.credentials_encrypted
                or current.credential_key_version != order.account.credential_key_version
            ):
                raise ValidationError("credential_changed")
            _check_approved_fee(current, order)
            _validate_order_intent(
                current,
                order.market,
                order.order_type,
                side=order.side,
                amount=order.amount,
                price=order.price,
            )
            if order.order_type == "market":
                if timezone.now() > order.created_at + timedelta(seconds=120):
                    raise ValidationError("market_confirmation_expired")
                _market_worker_preflight(adapter, order)
                require_approved_live_market_provider(current)
                submitted = True
                external_id = adapter.submit_live_market(
                    MarketIntent(
                        order.market.symbol,
                        order.side,
                        order.amount,
                        "base",
                        order.client_order_id,
                        order.price,
                    )
                )
                # Persist the provider ID before readback. No second POST after uncertainty.
                if (
                    not external_id
                    or LiveSpotOrder.objects.filter(account=current, external_order_id=external_id)
                    .exclude(pk=order.pk)
                    .exists()
                ):
                    raise InvalidProviderResponse("provider_order_identity_conflict")
                order.external_order_id = external_id
                order.save(update_fields=("external_order_id", "updated_at"))
            else:
                submitted = True
                receipt = adapter.place_order(
                    client_order_id=order.client_order_id,
                    symbol=order.market.symbol,
                    side=order.side,
                    order_type=order.order_type,
                    amount=order.amount,
                    price=order.price,
                )
                _validate_receipt(order, receipt)
                if (
                    LiveSpotOrder.objects.filter(
                        account=current, external_order_id=receipt.order_id
                    )
                    .exclude(pk=order.pk)
                    .exists()
                ):
                    raise InvalidProviderResponse("provider_order_identity_conflict")
                order.external_order_id = receipt.order_id
                order.save(update_fields=("external_order_id", "updated_at"))
        # The durable acknowledgement is committed before external readback.
        if order.order_type == "market":
            receipt = adapter.recover_market_order(
                client_order_id=order.client_order_id,
                symbol=order.market.symbol,
                created_at=order.created_at,
                external_order_id=order.external_order_id,
            )
        else:
            receipt = adapter.fetch_order(order.external_order_id)
        _validate_receipt(order, receipt)
    except (
        AuthenticationError,
        InvalidProviderResponse,
        UnsupportedOperationError,
        ValidationError,
        ValueError,
        TypeError,
    ) as error:
        with transaction.atomic():
            locked = LiveSpotOrder.objects.select_for_update().get(pk=order_id)
            locked.state = (
                LiveSpotOrder.State.UNCERTAIN if submitted else LiveSpotOrder.State.FAILED
            )
            locked.error_code = (
                "unknown_outcome"
                if submitted
                else (getattr(error, "code", None) or "permanent_validation")
            )
            locked.save(update_fields=("state", "error_code", "updated_at"))
        return {"status": "uncertain" if submitted else "failed"}
    except (AdapterError, TimeoutError, OSError):
        # Provider may have accepted the request. Never submit a second copy automatically.
        with transaction.atomic():
            locked = LiveSpotOrder.objects.select_for_update().get(pk=order_id)
            locked.state = (
                LiveSpotOrder.State.UNCERTAIN if submitted else LiveSpotOrder.State.FAILED
            )
            locked.error_code = "unknown_outcome" if submitted else "provider_preflight_failed"
            locked.save(update_fields=("state", "error_code", "updated_at"))
        return {"status": "uncertain" if submitted else "failed"}

    mapped = {
        OrderStatus.OPEN: LiveSpotOrder.State.OPEN,
        OrderStatus.PARTIAL: LiveSpotOrder.State.PARTIAL,
        OrderStatus.FILLED: LiveSpotOrder.State.FILLED,
        OrderStatus.CANCELLED: LiveSpotOrder.State.CANCELLED,
    }
    with transaction.atomic():
        locked = LiveSpotOrder.objects.select_for_update().get(pk=order_id)
        locked.external_order_id = receipt.order_id
        locked.filled_amount = receipt.filled_amount
        locked.average_price = receipt.average_price
        _save_provider_money(locked, receipt)
        locked.state = mapped[receipt.status]
        locked.error_code = ""
        locked.save()
    return {"status": locked.state, "external_order_id": locked.external_order_id}


def reconcile_live_spot_order(order_id):
    """Observe a durable order without ever submitting or cancelling it.

    A missing order in the open-order list is not proof that it was rejected:
    it may have filled or been cancelled while the worker was down.
    """
    from apps.operations.models import RecoveryIssue
    from apps.operations.recovery import raise_issue

    order = LiveSpotOrder.objects.select_related("account__exchange", "market").get(pk=order_id)
    observable = {
        LiveSpotOrder.State.UNCERTAIN,
        LiveSpotOrder.State.SUBMITTING,
        LiveSpotOrder.State.OPEN,
        LiveSpotOrder.State.PARTIAL,
    }
    if order.state not in observable:
        return "unchanged"
    # Do not race an in-flight worker before its durable acknowledgement.
    if (
        order.state == LiveSpotOrder.State.SUBMITTING
        and timezone.now() < order.updated_at + timedelta(seconds=120)
    ):
        return "unchanged"
    key = f"live-order:{order.pk}"
    try:
        adapter = get_adapter(
            order.account.exchange.adapter_code,
            credentials=get_account_credentials(order.account),
            environment=order.account.environment,
        )
        if order.order_type == "market" and order.account.exchange.adapter_code == "nobitex":
            receipt = adapter.recover_market_order(
                client_order_id=order.client_order_id,
                symbol=order.market.symbol,
                created_at=order.created_at,
                external_order_id=order.external_order_id,
            )
        elif order.external_order_id:
            receipt = adapter.fetch_order(order.external_order_id)
        elif order.account.exchange.adapter_code == "bitunix":
            # No documented client ID on Bitunix Spot submit. Never bind a
            # likely match or issue another POST after a lost acknowledgement.
            raise_issue(order.account_id, key, "provider_outcome_unknown")
            return "unknown"
        else:
            if order.account.exchange.adapter_code in {"weex", "nobitex"}:
                receipt = adapter.fetch_order_by_client_id(order.client_order_id)
            else:
                matches = [
                    row
                    for row in adapter.fetch_open_orders()
                    if row.client_order_id == order.client_order_id
                ]
                if len(matches) != 1:
                    raise_issue(order.account_id, key, "provider_outcome_unknown")
                    return "unknown"
                receipt = matches[0]
        if not order.external_order_id and receipt.client_order_id != order.client_order_id:
            raise InvalidProviderResponse("provider_recovery_client_id_missing")
        _validate_receipt(order, receipt)
        if receipt.filled_amount < order.filled_amount:
            raise InvalidProviderResponse("provider_fill_decreased")
    except (AdapterError, ValidationError, ValueError, TypeError):
        raise_issue(order.account_id, key, "provider_receipt_unverified")
        return "discrepancy"
    mapping = {
        OrderStatus.OPEN: LiveSpotOrder.State.OPEN,
        OrderStatus.PARTIAL: LiveSpotOrder.State.PARTIAL,
        OrderStatus.FILLED: LiveSpotOrder.State.FILLED,
        OrderStatus.CANCELLED: LiveSpotOrder.State.CANCELLED,
    }
    with transaction.atomic():
        # Serialize recovery-to-ID binding on this account. Never attach one
        # exchange order to two internal requests, even across worker retries.
        account = UserExchangeAccount.objects.select_for_update().get(pk=order.account_id)
        if (
            account.credentials_encrypted != order.account.credentials_encrypted
            or account.credential_key_version != order.account.credential_key_version
        ):
            raise_issue(order.account_id, key, "credential_changed_during_reconciliation")
            return "discrepancy"
        locked = LiveSpotOrder.objects.select_for_update().get(pk=order_id)
        if locked.state not in observable:
            return "unchanged"
        if (locked.external_order_id and locked.external_order_id != receipt.order_id) or (
            LiveSpotOrder.objects.filter(
                account_id=locked.account_id, external_order_id=receipt.order_id
            )
            .exclude(pk=locked.pk)
            .exists()
        ):
            raise_issue(order.account_id, key, "provider_order_identity_conflict")
            return "discrepancy"
        if receipt.filled_amount < locked.filled_amount:
            raise_issue(order.account_id, key, "provider_fill_decreased")
            return "discrepancy"
        locked.external_order_id = receipt.order_id
        locked.filled_amount = receipt.filled_amount
        locked.average_price = receipt.average_price
        _save_provider_money(locked, receipt)
        locked.state = mapping[receipt.status]
        locked.error_code = ""
        locked.save(
            update_fields=(
                "external_order_id",
                "filled_amount",
                "average_price",
                "provider_fee_amount",
                "provider_fee_asset",
                "filled_quote",
                "state",
                "error_code",
                "updated_at",
            )
        )
        RecoveryIssue.objects.filter(account=locked.account, key=key).update(resolved=True)
    return "recovered"
