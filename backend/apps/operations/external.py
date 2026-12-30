"""Read-only external Spot snapshots for connected accounts.

Observation never infers a position. Management is a separate explicit user-confirmed policy.
"""

import hashlib
import json
from dataclasses import asdict, is_dataclass
from datetime import datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from apps.accounts.audit import record_audit
from apps.exchanges.adapters import UnsupportedOperationError, get_adapter
from apps.exchanges.models import Asset, BalanceSnapshot, LiveSpotOrder, UserExchangeAccount
from apps.exchanges.security import get_account_credentials

from .models import AccountControl, ExternalObservation


def _rows(payload, required):
    if not isinstance(payload, list) or len(payload) > 5000:
        raise ValidationError("پاسخ مشاهدهٔ صرافی معتبر یا محدود نیست.")
    if any(not isinstance(row, dict) or required - row.keys() for row in payload):
        raise ValidationError("پاسخ مشاهدهٔ صرافی ناقص است.")
    return payload


def _mark_missing_open_orders(account, observed_ids, *, scanned_symbols=None):
    """An absent open order is unknown, not proof of a fill or cancellation."""
    stale = ExternalObservation.objects.filter(account=account, kind="order")
    if observed_ids:
        stale = stale.exclude(external_id__in=observed_ids)
    for item in stale.iterator(chunk_size=200):
        if (
            scanned_symbols is not None
            and str(item.payload.get("symbol", "")).replace("/", "").upper() not in scanned_symbols
        ):
            continue
        if item.payload.get("observed_open") is False:
            continue
        item.payload = {**item.payload, "observed_open": False}
        item.save(update_fields=("payload",))


def _observe_binance(account):
    if (
        account.exchange.adapter_code != "binance"
        or account.status not in {"connected", "restricted"}
        or not account.permissions.get("can_read")
    ):
        return "provider_read_unavailable"
    adapter = get_adapter(
        "binance", credentials=get_account_credentials(account), environment=account.environment
    )
    permission = adapter.validate_credentials()
    if not permission.can_read or permission.can_withdraw is not False:
        raise ValidationError("مجوز امن خواندن تأیید نشد.")
    balances = adapter.fetch_balance()
    orders = _rows(
        adapter._request("/api/v3/openOrders", signed=True),
        {"symbol", "orderId", "clientOrderId", "status", "origQty", "executedQty"},
    )
    # History scope is explicit and bounded, not a claim of full account history.
    symbols = list(
        account.exchange.markets.filter(
            market_type="spot", watchlist_items__watchlist__owner=account.owner
        )
        .values_list("symbol", flat=True)
        .distinct()[:4]
    )
    fills = []
    for symbol in symbols:
        rows = _rows(
            adapter._request(
                "/api/v3/myTrades",
                params={"symbol": symbol.replace("/", ""), "limit": 100},
                signed=True,
            ),
            {"symbol", "id", "orderId", "price", "qty", "commission", "commissionAsset"},
        )
        fills.extend(rows)
    allowed_order = {
        "symbol",
        "orderId",
        "clientOrderId",
        "status",
        "origQty",
        "executedQty",
        "price",
        "side",
        "type",
        "time",
        "updateTime",
    }
    allowed_fill = {
        "symbol",
        "id",
        "orderId",
        "price",
        "qty",
        "commission",
        "commissionAsset",
        "time",
        "isBuyer",
    }
    now = timezone.now()
    with transaction.atomic():
        for balance in balances:
            if (
                not balance.free.is_finite()
                or not balance.locked.is_finite()
                or balance.free < Decimal(0)
                or balance.locked < Decimal(0)
            ):
                raise ValidationError("موجودی نامعتبر است.")
            asset, _ = Asset.objects.get_or_create(symbol=balance.asset)
            BalanceSnapshot.objects.create(
                exchange_account=account,
                asset=asset,
                free_balance=balance.free,
                locked_balance=balance.locked,
                total_balance=balance.total,
                captured_at=now,
            )
            ExternalObservation.objects.update_or_create(
                account=account,
                kind="asset",
                external_id=balance.asset,
                defaults={
                    "payload": {
                        "free": str(balance.free),
                        "locked": str(balance.locked),
                        "managed": False,
                    }
                },
            )
        observed_order_ids = set()
        for kind, rows, keys, id_field in [
            ("order", orders, allowed_order, "orderId"),
            ("fill", fills, allowed_fill, "id"),
        ]:
            for row in rows:
                external_id = f"{row['symbol']}:{row[id_field]}"
                if kind == "order":
                    observed_order_ids.add(external_id)
                if len(external_id) > 120:
                    raise ValidationError("شناسه خارجی بیش از حد طولانی است.")
                observation, created = ExternalObservation.objects.update_or_create(
                    account=account,
                    kind=kind,
                    external_id=external_id,
                    defaults={
                        "payload": {
                            **{k: v for k, v in row.items() if k in keys},
                            "managed": False,
                            **({"observed_open": True} if kind == "order" else {}),
                        }
                    },
                )
                if created:
                    record_audit(
                        "operations.external_observed",
                        user=account.owner,
                        metadata={
                            "account_id": account.pk,
                            "observation_id": observation.pk,
                            "kind": kind,
                        },
                    )
        _mark_missing_open_orders(account, observed_order_ids)
        AccountControl.objects.update_or_create(
            account=account, defaults={"last_reconciled_at": now}
        )
    return "read_only_snapshot"


_SAFE_HISTORY_KEYS = {
    "symbol",
    "orderId",
    "id",
    "tradeId",
    "clientOrderId",
    "status",
    "side",
    "type",
    "price",
    "avgPrice",
    "averagePrice",
    "amount",
    "origQty",
    "quantity",
    "qty",
    "executedQty",
    "filledAmount",
    "matchedAmount",
    "dealVolume",
    "time",
    "ctime",
    "create_time",
    "transactTime",
    "updateTime",
    "isBuyer",
    "commission",
    "commissionAsset",
}


def _plain(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)[:200]


def _order_payload(order):
    if not is_dataclass(order):
        raise ValidationError("ساختار سفارش خارجی معتبر نیست.")
    row = asdict(order)
    return {key: _plain(value) for key, value in row.items()}


def _history_payload(row):
    if is_dataclass(row):
        return _order_payload(row)
    if not isinstance(row, dict):
        raise ValidationError("ردیف تاریخچه صرافی معتبر نیست.")
    return {key: _plain(value) for key, value in row.items() if key in _SAFE_HISTORY_KEYS}


def _external_id(payload, kind="history"):
    symbol = str(payload.get("symbol", "")).upper()
    if kind == "order":
        identity = payload.get("order_id")
        if not symbol or not identity:
            raise ValidationError("شناسهٔ پایدار سفارش خارجی در پاسخ صرافی وجود ندارد.")
        value = f"{symbol}:{identity}"
        if len(value) > 120:
            raise ValidationError("شناسهٔ سفارش خارجی بیش از حد طولانی است.")
        return value
    identity = next(
        (
            payload.get(key)
            for key in ("tradeId", "id", "orderId", "client_order_id", "clientOrderId", "order_id")
            if payload.get(key) not in {None, ""}
        ),
        None,
    )
    if identity is None:
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
        ).hexdigest()[:24]
        identity = digest
    value = f"{symbol}:{identity}" if symbol else str(identity)
    if len(value) > 120:
        value = hashlib.sha256(value.encode()).hexdigest()
    return value


def _save_generic(account, kind, payload):
    if kind == "order":
        payload = {**payload, "observed_open": True}
    external_id = _external_id(payload, kind)
    if kind == "order":
        # Legacy generic rows sometimes used a client ID instead of the actual
        # provider ID. Retain their observation PK and management links.
        prior = list(
            ExternalObservation.objects.filter(
                account=account,
                kind="order",
                payload__order_id=payload["order_id"],
                payload__symbol=payload["symbol"],
            )[:2]
        )
        if len(prior) > 1:
            raise ValidationError("چند مشاهده با یک شناسه سفارش وجود دارد؛ تطبیق دستی لازم است.")
        if prior:
            external_id = prior[0].external_id
    observation, created = ExternalObservation.objects.update_or_create(
        account=account,
        kind=kind,
        external_id=external_id,
        defaults={"payload": {**payload, "managed": False}},
    )
    if created:
        record_audit(
            "operations.external_observed",
            user=account.owner,
            metadata={
                "account_id": account.pk,
                "observation_id": observation.pk,
                "kind": kind,
            },
        )
    return observation


def observe_external_account(account):
    """Refresh bounded read-only observations for every supported real Spot adapter."""
    account = UserExchangeAccount.objects.select_related("exchange").get(pk=account.pk)
    if account.environment == "sandbox":
        return "sandbox_probes_isolated"
    if account.exchange.adapter_code == "binance":
        return _observe_binance(account)
    if (
        account.environment == "paper"
        or account.status not in {"connected", "restricted"}
        or not account.permissions.get("can_read")
    ):
        return "provider_read_unavailable"
    adapter = get_adapter(
        account.exchange.adapter_code,
        credentials=get_account_credentials(account),
        environment=account.environment,
    )
    permission = adapter.validate_credentials()
    if not permission.can_read or permission.can_withdraw is True:
        raise ValidationError("مجوز امن خواندن تأیید نشد.")
    credential_marker = (account.credential_key_version, account.credentials_encrypted)
    balances = adapter.fetch_balance()
    orders_supported = True
    scanned_symbols = None
    try:
        if account.exchange.adapter_code in {"bitunix", "lbank"}:
            # Symbol-specific endpoints: only mark missing orders for markets
            # actually scanned, never for unobserved or truncated pages.
            held = [row.asset.upper() for row in balances if row.total > 0]
            preferred = list(
                LiveSpotOrder.objects.filter(
                    account=account, state__in=("open", "partial", "uncertain", "submitting")
                )
                .order_by("market__symbol")
                .values_list("market__symbol", flat=True)
                .distinct()[:8]
            )
            other = list(
                account.exchange.markets.filter(market_type="spot", active=True)
                .filter(
                    models.Q(watchlist_items__watchlist__owner=account.owner)
                    | models.Q(base_asset__symbol__in=held, quote_asset__symbol="USDT")
                )
                .order_by("symbol")
                .values_list("symbol", flat=True)
                .distinct()[:8]
            )
            symbols = list(dict.fromkeys(preferred + other))[:8]
            if not symbols:
                raise UnsupportedOperationError("no_scanned_spot_market")
            orders = []
            scanned_symbols = set()
            for symbol in symbols:
                batch = adapter.fetch_open_orders(symbol)
                if len(orders) + len(batch) > 200:
                    break
                orders.extend(batch)
                if len(batch) < 200:
                    scanned_symbols.add(symbol.replace("/", "").upper())
        else:
            rows = list(adapter.fetch_open_orders())
            orders = rows[:200]
            orders_supported = len(rows) < 200
    except UnsupportedOperationError:
        orders = []
        orders_supported = False
    try:
        history = list(adapter.fetch_trade_history())[:200]
    except UnsupportedOperationError:
        history = []
    now = timezone.now()
    with transaction.atomic():
        current = UserExchangeAccount.objects.select_for_update().get(pk=account.pk)
        if (
            current.status not in {"connected", "restricted"}
            or (current.credential_key_version, current.credentials_encrypted) != credential_marker
        ):
            return "provider_connection_changed"
        for balance in balances:
            if (
                not balance.free.is_finite()
                or not balance.locked.is_finite()
                or balance.free < Decimal(0)
                or balance.locked < Decimal(0)
            ):
                raise ValidationError("موجودی نامعتبر است.")
            asset, _ = Asset.objects.get_or_create(symbol=balance.asset)
            BalanceSnapshot.objects.create(
                exchange_account=account,
                asset=asset,
                free_balance=balance.free,
                locked_balance=balance.locked,
                total_balance=balance.total,
                captured_at=now,
            )
            ExternalObservation.objects.update_or_create(
                account=account,
                kind="asset",
                external_id=balance.asset,
                defaults={
                    "payload": {
                        "free": str(balance.free),
                        "locked": str(balance.locked),
                        "managed": False,
                    }
                },
            )
        observed_order_ids = set()
        for order in orders:
            observation = _save_generic(account, "order", _order_payload(order))
            observed_order_ids.add(observation.external_id)
        if orders_supported:
            _mark_missing_open_orders(account, observed_order_ids, scanned_symbols=scanned_symbols)
        for row in history:
            _save_generic(account, "history", _history_payload(row))
        AccountControl.objects.update_or_create(
            account=account, defaults={"last_reconciled_at": now}
        )
    return "read_only_snapshot"


def observe_binance(account):
    """Backward-compatible entry point used by older callers."""
    return observe_external_account(account)
