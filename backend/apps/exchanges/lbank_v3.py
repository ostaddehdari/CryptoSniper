"""Independent LBank V3 Spot wire contract.

Only documented read-only routes are dispatched by this module.  The mutation
builders and acknowledgement validator are pure, for future admission integration
after independent endpoint entitlement and no-withdrawal evidence.  Never fall
back to V2 or retry a write after an ambiguous result.
"""

import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from decimal import Decimal
from urllib.parse import urlencode

from .adapters import (
    AuthenticationError,
    Balance,
    InvalidProviderResponse,
    Market,
    Order,
    OrderStatus,
)
from .spot_base import JsonHttpTransport, canonical_symbol, decimal, observed_at

HOST = "https://openapi.lbank.com"
CREATE = "/api/v3/order/create"
CANCEL = "/api/v3/order/cancel"
DETAIL = "/api/v3/order/user/his/detail"
CURRENT = "/api/v3/order/realtime"
FEE = "/api/v3/account/fee-rate"
WALLET = "/api/v3/account/wallet-balance"
SYMBOLS = "/api/v3/market/symbols"
READ_ROUTES = frozenset({("GET", CURRENT), ("GET", FEE), ("GET", WALLET), ("POST", DETAIL)})
SYMBOL = re.compile(r"[A-Z0-9]{1,24}/[A-Z0-9]{1,12}")
IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]+")
V3_ERRORS = {
    "1710004": "lbank_v3_permission_denied",
    "1710005": "lbank_v3_timestamp_missing",
    "1710006": "lbank_v3_timestamp_invalid",
    "1710007": "lbank_v3_timestamp_expired",
    "1710008": "lbank_v3_signature_invalid",
    "1710010": "lbank_v3_nonce_replay",
    "1710011": "lbank_v3_duplicate_request",
    "1710012": "lbank_v3_rate_limited",
    "1710015": "lbank_v3_key_not_enabled",
    "1710016": "lbank_v3_ip_not_authorized",
    "1710017": "lbank_v3_symbol_not_enabled",
    "1710018": "lbank_v3_endpoint_not_enabled",
    "1710019": "lbank_v3_category_mismatch",
    "1710022": "lbank_v3_signature_invalid",
    "1710023": "lbank_v3_key_permission_denied",
}


class LbankV3Rejected(InvalidProviderResponse):
    """A sanitized machine code, never a response body or signed request."""

    def __init__(self, code):
        self.code = V3_ERRORS.get(str(code), "lbank_v3_request_rejected")
        super().__init__(self.code)


@dataclass(frozen=True)
class PreparedV3Request:
    method: str
    url: str
    headers: dict = field(repr=False)
    body: bytes | None = field(repr=False)


def canonical_query(raw):
    # Sort the already-encoded components without decoding or re-encoding them.
    parts = raw.split("#", 1)[0].split("&") if raw else []
    return "&".join(sorted(parts, key=lambda part: tuple(part.partition("=")[::2])))


def build_signature(secret, method, path, query, body, timestamp, nonce):
    if method not in {"GET", "POST"}:
        raise ValueError("lbank_v3_invalid_method")
    if method == "GET" and body is not None:
        raise ValueError("lbank_v3_get_body")
    if method == "POST" and (query or body is None):
        raise ValueError("lbank_v3_post_query_or_missing_body")
    body_hash = hashlib.sha256(body).hexdigest() if body is not None else ""
    material = "\n".join((method, path, canonical_query(query), body_hash, timestamp, nonce))
    return hmac.new(secret.encode("utf-8"), material.encode("utf-8"), hashlib.sha256).hexdigest()


def _symbol(value):
    if not isinstance(value, str) or not SYMBOL.fullmatch(value.upper()):
        raise InvalidProviderResponse("lbank_v3_symbol_invalid")
    return value.upper()


def _provider_symbol(value):
    return _symbol(value).replace("/", "_").lower()


def _received_symbol(value):
    if not isinstance(value, str):
        raise InvalidProviderResponse("lbank_v3_symbol_invalid")
    normalized = value.replace("_", "/").replace("-", "/")
    return _symbol(normalized if "/" in normalized else canonical_symbol(normalized))


def _id(value, *, max_length=120):
    if not isinstance(value, str) or len(value) > max_length or not IDENTIFIER.fullmatch(value):
        raise InvalidProviderResponse("lbank_v3_identity_invalid")
    return value


def _positive(value):
    if not isinstance(value, (str, Decimal)):
        raise InvalidProviderResponse("lbank_v3_decimal_requires_exact_text")
    return decimal(value)


def _nonnegative(value):
    if not isinstance(value, (str, Decimal)):
        raise InvalidProviderResponse("lbank_v3_decimal_requires_exact_text")
    return decimal(value, allow_zero=True)


def limit_payload(*, symbol, side, amount, price, client_order_id):
    """Pure Spot Limit contract: qty is base asset; no market-buy conversion."""
    if side not in {"buy", "sell"}:
        raise InvalidProviderResponse("lbank_v3_side_invalid")
    return {
        "category": "spot",
        "symbol": _provider_symbol(symbol),
        "side": side.upper(),
        "orderType": "Limit",
        "qty": format(_positive(amount), "f"),
        "price": format(_positive(price), "f"),
        "timeInForce": "GTC",
        "orderLinkId": _id(client_order_id, max_length=36),
    }


def cancel_payload(*, symbol, order_id):
    return {
        "category": "spot",
        "symbol": _provider_symbol(symbol),
        "orderId": _id(order_id),
        "orderFilter": "Order",
    }


def unwrap(payload):
    if not isinstance(payload, dict):
        raise InvalidProviderResponse("lbank_v3_envelope_invalid")
    if type(payload.get("code")) is not int or payload["code"] != 200:
        raise LbankV3Rejected(payload.get("code"))
    data = payload.get("data")
    if not isinstance(data, dict):
        raise InvalidProviderResponse("lbank_v3_data_invalid")
    return data


def limit_ack(payload, expected_client_id):
    """An acknowledgement is only an ID pair, never proof of a fill."""
    data = unwrap(payload)
    order_id = _id(data.get("orderId"))
    client_id = _id(data.get("orderLinkId"), max_length=36)
    if client_id != _id(expected_client_id, max_length=36):
        raise InvalidProviderResponse("lbank_v3_ack_identity_mismatch")
    return order_id, client_id


def read_order(item):
    """Strict plain Limit readback; conditional and Market units stay unsupported."""
    if not isinstance(item, dict) or item.get("category") != "spot":
        raise InvalidProviderResponse("lbank_v3_order_category_invalid")
    kind = item.get("businessOrderType") or item.get("orderType")
    if kind != "LIMIT":
        raise InvalidProviderResponse("lbank_v3_order_type_unsupported")
    side = item.get("side")
    if side not in {"BUY", "SELL"}:
        raise InvalidProviderResponse("lbank_v3_side_invalid")
    order_id = _id(item.get("orderId"))
    client_id = item.get("orderLinkId") or ""
    if client_id:
        _id(client_id, max_length=36)
    amount = _positive(item.get("orderQty"))
    price = _positive(item.get("orderPrice") or item.get("price"))
    filled = _nonnegative(item.get("cumExecQty"))
    if filled > amount:
        raise InvalidProviderResponse("lbank_v3_fill_exceeds_amount")
    status_text = item.get("orderStatus")
    states = {
        "NEW": OrderStatus.OPEN,
        "PARTIALLY_FILLED": OrderStatus.PARTIAL,
        "PARTIALLYFILLED": OrderStatus.PARTIAL,
        "FILLED": OrderStatus.FILLED,
        "CANCELED": OrderStatus.CANCELLED,
        "CANCELLED": OrderStatus.CANCELLED,
        "PARTIALLYFILLEDCANCELED": OrderStatus.CANCELLED,
    }
    status = states.get(status_text)
    if (
        status is None
        or (status == OrderStatus.OPEN and filled != 0)
        or (status == OrderStatus.PARTIAL and not 0 < filled < amount)
        or (status == OrderStatus.FILLED and filled != amount)
        or (status == OrderStatus.CANCELLED and filled == amount)
    ):
        raise InvalidProviderResponse("lbank_v3_order_status_or_fill_invalid")
    if status in {OrderStatus.OPEN, OrderStatus.PARTIAL} and "leavesQty" in item:
        if _nonnegative(item["leavesQty"]) != amount - filled:
            raise InvalidProviderResponse("lbank_v3_remaining_mismatch")
    avg = item.get("avgPrice") or item.get("averagePrice") or item.get("orderAvgPrice")
    average = _positive(avg) if filled else None
    filled_quote = _nonnegative(item["executedAmount"]) if "executedAmount" in item else None
    if filled_quote is not None and ((filled == 0) != (filled_quote == 0)):
        raise InvalidProviderResponse("lbank_v3_quote_fill_invalid")
    raw_time = item.get("createdTime")
    if not re.fullmatch(r"[0-9]{13}", str(raw_time)):
        raise InvalidProviderResponse("lbank_v3_created_time_invalid")
    # cumExecFee alone does not establish its asset. Never infer fee denomination.
    return Order(
        order_id=order_id,
        client_order_id=client_id,
        symbol=_received_symbol(item.get("symbol")),
        side=side.lower(),
        order_type="limit",
        amount=amount,
        price=price,
        filled_amount=filled,
        average_price=average,
        status=status,
        created_at=observed_at(raw_time),
        filled_quote=filled_quote,
    )


def _optional_market_positive(value):
    if value is None or value == "" or value == "0":
        return None
    return _positive(value)


def read_spot_markets(transport, *, clock=time.time_ns):
    """Public V3 Spot catalog, with no API key or signed V2 fallback."""
    payload = transport.request(
        "POST",
        HOST + SYMBOLS,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "ex-timestamp": str(clock()),
        },
        body=json.dumps({"category": "spot"}, separators=(",", ":")).encode(),
        timeout=10,
    )
    rows = unwrap(payload).get("list")
    if not isinstance(rows, list) or not rows:
        raise InvalidProviderResponse("lbank_v3_markets_invalid")
    markets, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or row.get("category") != "spot":
            raise InvalidProviderResponse("lbank_v3_market_category_invalid")
        symbol = _received_symbol(row.get("symbol"))
        base, quote = symbol.split("/")
        if (
            symbol in seen
            or str(row.get("baseCoin", "")).upper() != base
            or str(row.get("quoteCoin", "")).upper() != quote
            or row.get("status") not in {"online", "offline"}
        ):
            raise InvalidProviderResponse("lbank_v3_market_identity_invalid")
        seen.add(symbol)
        markets.append(
            Market(
                symbol=symbol,
                base_asset=base,
                quote_asset=quote,
                market_type="spot",
                min_amount=_optional_market_positive(row.get("minOrderQty")),
                max_amount=_optional_market_positive(row.get("maxOrderQty")),
                min_notional=_optional_market_positive(row.get("minOrderAmount")),
                amount_step=_optional_market_positive(row.get("quantityPrecision")),
                price_step=_optional_market_positive(row.get("pricePrecision")),
                active=row["status"] == "online",
                metadata={"provider_symbol": row["symbol"], "api_version": "v3"},
            )
        )
    return markets


class LbankV3Client:
    def __init__(self, credentials, *, transport=None, clock=None, nonce=None):
        self._key = credentials.get("api_key", "")
        self._secret = credentials.get("api_secret", "")
        if not self._key or not self._secret:
            raise AuthenticationError("lbank_v3_credentials_missing")
        self.transport = transport or JsonHttpTransport()
        self.clock = clock or time.time_ns
        self.nonce = nonce or (lambda: secrets.token_hex(16))

    def prepare(self, method, path, values):
        if (method, path) not in READ_ROUTES | {("POST", CREATE), ("POST", CANCEL)}:
            raise InvalidProviderResponse("lbank_v3_route_not_allowed")
        query = urlencode(sorted(values.items())) if method == "GET" else ""
        body = (
            json.dumps(values, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
            if method == "POST"
            else None
        )
        stamp, nonce = str(self.clock()), self.nonce()
        if not re.fullmatch(r"[0-9]{19}", stamp) or not re.fullmatch(r"[a-f0-9]{32}", nonce):
            raise InvalidProviderResponse("lbank_v3_timestamp_or_nonce_invalid")
        headers = {
            "Accept": "application/json",
            "ex-api-key": self._key,
            "ex-timestamp": stamp,
            "ex-nonce": nonce,
            "ex-signature": build_signature(self._secret, method, path, query, body, stamp, nonce),
            "ex-client-type": "API",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        return PreparedV3Request(
            method, HOST + path + ("?" + query if query else ""), headers, body
        )

    def _read(self, method, path, values):
        if (method, path) not in READ_ROUTES:
            raise InvalidProviderResponse("lbank_v3_write_dispatch_disabled")
        req = self.prepare(method, path, values)
        return unwrap(
            self.transport.request(
                req.method, req.url, headers=req.headers, body=req.body, timeout=10
            )
        )

    def fee_rate(self, symbol):
        data = self._read("GET", FEE, {"category": "spot", "symbol": _provider_symbol(symbol)})
        rows = data.get("list")
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise InvalidProviderResponse("lbank_v3_fee_rows_invalid")
        row = rows[0]
        if row.get("category") != "spot" or _received_symbol(row.get("symbol")) != _symbol(symbol):
            raise InvalidProviderResponse("lbank_v3_fee_identity_mismatch")
        maker, taker = _nonnegative(row.get("makerFeeRate")), _nonnegative(row.get("takerFeeRate"))
        if maker >= 1 or taker >= 1:
            raise InvalidProviderResponse("lbank_v3_fee_rate_invalid")
        return maker, taker

    def fetch_order(self, symbol, *, order_id=None, client_id=None):
        if (order_id is None) == (client_id is None):
            raise InvalidProviderResponse("lbank_v3_exactly_one_lookup_id_required")
        values = {"category": "spot", "symbol": _provider_symbol(symbol)}
        if order_id is not None:
            values["orderId"] = _id(order_id)
        else:
            values["orderLinkId"] = _id(client_id, max_length=36)
        data = self._read("POST", DETAIL, values)
        order = read_order(data.get("item"))
        if (
            order.symbol != _symbol(symbol)
            or (order_id is not None and order.order_id != order_id)
            or (client_id is not None and order.client_order_id != client_id)
        ):
            raise InvalidProviderResponse("lbank_v3_lookup_identity_mismatch")
        return order

    def fetch_open_orders(self, symbol):
        """All-or-error bounded cursor pagination; never return a partial snapshot."""
        cursor, seen_cursors, seen_ids, orders = "", set(), set(), []
        for _ in range(10):
            data = self._read(
                "GET",
                CURRENT,
                {
                    "category": "spot",
                    "symbol": _provider_symbol(symbol),
                    "orderFilter": "LIMIT",
                    "limit": 100,
                    "cursor": cursor,
                },
            )
            rows, next_cursor = data.get("orders"), data.get("cursor")
            if (
                not isinstance(rows, list)
                or len(rows) > 100
                or not isinstance(next_cursor, str)
                or len(next_cursor) > 2048
            ):
                raise InvalidProviderResponse("lbank_v3_page_invalid")
            for item in rows:
                order = read_order(item)
                if (
                    order.symbol != _symbol(symbol)
                    or order.order_id in seen_ids
                    or order.status not in {OrderStatus.OPEN, OrderStatus.PARTIAL}
                ):
                    raise InvalidProviderResponse("lbank_v3_page_identity_or_status_invalid")
                seen_ids.add(order.order_id)
                orders.append(order)
            if not next_cursor:
                return orders
            if not rows or next_cursor in seen_cursors:
                raise InvalidProviderResponse("lbank_v3_cursor_loop")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        raise InvalidProviderResponse("lbank_v3_page_limit_exceeded")

    def wallet_rows(self):
        wallet = self._read("GET", WALLET, {"category": "spot"})
        rows = wallet.get("currencyWalletList")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("currency"), str) for row in rows
        ):
            raise InvalidProviderResponse("lbank_v3_wallet_schema_invalid")
        return rows

    def spot_balances(self, rows=None):
        """Accept only cash-consistent per-asset rows, not cross-margin contributions."""
        balances, seen = [], set()
        for row in self.wallet_rows() if rows is None else rows:
            asset = row["currency"].upper()
            if not re.fullmatch(r"[A-Z0-9]{1,24}", asset) or asset in seen:
                raise InvalidProviderResponse("lbank_v3_balance_identity_invalid")
            seen.add(asset)
            try:
                cash = _nonnegative(row.get("walletBalance"))
                free = _nonnegative(row.get("availableBalance"))
                locked = _nonnegative(row.get("assetFrozenAmount"))
                equity = _nonnegative(row.get("equity"))
            except InvalidProviderResponse:
                continue
            # V3 availableBalance may include other assets' margin contributions.
            # Do not manufacture Spot inventory if cash/equity do not reconcile.
            if cash == equity == free + locked:
                balances.append(Balance(asset, free, locked))
        return balances

    def probe_read_only(self, symbol):
        """Authenticated reads; no scopes inferred or balance/order details exposed."""
        self.wallet_rows()
        self.fee_rate(symbol)
        self.fetch_open_orders(symbol)
        return {
            "wallet_read": True,
            "fee_read": True,
            "open_limit_orders_read": True,
            "placement_entitlement": "unverified",
            "withdrawal_scope": "unverified",
            "live_acceptance": False,
        }
