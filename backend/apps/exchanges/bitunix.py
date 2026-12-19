"""Bitunix Spot V1 adapter using the official double-SHA256 signature."""

import hashlib
import json
import secrets
from decimal import Decimal

from .adapters import (
    InvalidProviderResponse,
    Market,
    PermissionReport,
    Ticker,
    UnsupportedOperationError,
    register_adapter,
)
from .spot_base import (
    SpotAdapterBase,
    canonical_symbol,
    decimal,
    observed_at,
    order_status,
    provider_symbol,
)


@register_adapter
class BitunixAdapter(SpotAdapterBase):
    code = "bitunix"
    base_url = "https://openapi.bitunix.com"

    def _request(self, method, path, params=None, signed=False):
        self._endpoint()
        params = dict(params or {})
        headers = {"Accept": "application/json", "User-Agent": "CryptoSniper/0.21"}
        query = self._query(dict(sorted(params.items()))) if method == "GET" else ""
        body = (
            json.dumps(params, separators=(",", ":"), sort_keys=True)
            if method == "POST" and params
            else ""
        )
        if signed:
            key, secret, _ = self._credentials()
            nonce = secrets.token_hex(16)
            timestamp = str(self.clock())
            query_signature = (
                "".join(f"{k}={v}" for k, v in sorted(params.items())) if method == "GET" else ""
            )
            digest = hashlib.sha256(
                (nonce + timestamp + key + query_signature + body).encode()
            ).hexdigest()
            signature = hashlib.sha256((digest + secret).encode()).hexdigest()
            headers.update(
                {"api-key": key, "nonce": nonce, "timestamp": timestamp, "sign": signature}
            )
        if body:
            headers["Content-Type"] = "application/json"
        payload = self.transport.request(
            method,
            self._endpoint() + path + (("?" + query) if query else ""),
            headers=headers,
            body=body or None,
            timeout=10,
        )
        if not isinstance(payload, dict) or payload.get("code") not in {0, "0", None}:
            raise InvalidProviderResponse("bitunix_rejected_request")
        return payload.get("data", payload)

    def validate_credentials(self):
        payload = self._request("GET", "/api/spot/v1/user/account", signed=True)
        if not isinstance(payload, list):
            raise InvalidProviderResponse("bitunix_invalid_account")
        return PermissionReport(
            can_read=True,
            can_trade_spot=False,
            can_trade_margin=False,
            can_withdraw=None,
            ip_restricted=None,
            account_reference="bitunix-spot",
            notes=("bitunix_key_scope_unverified",),
        )

    def fetch_balance(self):
        payload = self._request("GET", "/api/spot/v1/user/account", signed=True)
        return self._balance_rows(payload)

    def fetch_markets(self):
        rows = self._request("GET", "/api/spot/v1/common/coin_pair/list")
        if not isinstance(rows, list):
            raise InvalidProviderResponse("bitunix_invalid_markets")
        result = []
        for item in rows:
            try:
                symbol = canonical_symbol(
                    item.get("symbol", ""), item.get("base"), item.get("quote")
                )
            except InvalidProviderResponse:
                continue
            base, quote = symbol.split("/", 1)
            result.append(
                Market(
                    symbol=symbol,
                    base_asset=base,
                    quote_asset=quote,
                    market_type="spot",
                    min_amount=self._optional(item.get("minVolume")),
                    amount_step=self._step(item.get("basePrecision")),
                    price_step=self._step(item.get("quotePrecision")),
                    min_notional=self._optional(item.get("minPrice")),
                    max_leverage=Decimal("1"),
                    active=str(item.get("isOpen", "1")) == "1",
                    metadata={"provider_symbol": item.get("symbol", "")},
                )
            )
        return result

    @staticmethod
    def _optional(value):
        return None if value in {None, ""} else decimal(value, allow_zero=True)

    @staticmethod
    def _step(value):
        if value in {None, ""}:
            return None
        return Decimal(1).scaleb(-int(value))

    def fetch_ticker(self, symbol):
        payload = self._request(
            "GET", "/api/spot/v1/market/last_price", {"symbol": provider_symbol(symbol)}
        )
        price = payload.get("price", payload) if isinstance(payload, dict) else payload
        return Ticker(symbol.upper(), decimal(price), observed_at())

    def fetch_orderbook(self, symbol):
        payload = self._request(
            "GET", "/api/spot/v1/market/depth", {"symbol": provider_symbol(symbol), "precision": 8}
        )
        return {
            "symbol": symbol.upper(),
            "bids": [
                (decimal(row["price"]), decimal(row["volume"]))
                for row in payload.get("bids", [])[:5]
            ],
            "asks": [
                (decimal(row["price"]), decimal(row["volume"]))
                for row in payload.get("asks", [])[:5]
            ],
            "observed_at": observed_at(payload.get("ts")),
        }

    def read_market_detail(self, order_id):
        """Read only; quote order value and executed base quantity are different units."""
        row = self._request(
            "GET", "/api/spot/v1/order/detail", {"orderId": str(order_id)}, signed=True
        )
        if (
            not isinstance(row, dict)
            or str(row.get("orderId")) != str(order_id)
            or str(row.get("type", row.get("orderType"))) != "2"
            or str(row.get("side")) not in {"1", "2"}
        ):
            raise InvalidProviderResponse("bitunix_market_detail_mismatch")
        filled_base = decimal(row.get("dealVolume"), allow_zero=True)
        avg_price = decimal(row.get("avgPrice", 0), allow_zero=True) or None
        if filled_base and avg_price is None:
            raise InvalidProviderResponse("bitunix_market_average_missing")
        return {
            "order_id": str(order_id),
            "symbol": canonical_symbol(row.get("symbol"), row.get("base"), row.get("quote")),
            "side": "buy" if str(row["side"]) == "2" else "sell",
            "status": str(order_status(row.get("status"))),
            "requested_quote": decimal(row.get("amount")),
            "filled_base": filled_base,
            "average_price": avg_price,
            # Documentation repeats volume with conflicting descriptions. Do not
            # manufacture executed quote from volume or multiply rounded average.
            "filled_quote": None,
            "fee_amount": decimal(row["fee"], allow_zero=True)
            if row.get("fee") is not None
            else None,
            "fee_asset": str(row["feeCoin"]).upper() if row.get("feeCoin") else None,
        }

    def _bitunix_order(self, item, fallback=None):
        fallback = fallback or {}
        if str(item.get("type", item.get("orderType", "1"))) == "2":
            # Generic Order.amount is a requested BASE amount. Do not pretend the
            # provider's ambiguous market volume can populate it.
            raise UnsupportedOperationError("bitunix_market_detail_requires_explicit_units")
        return self._order(
            {
                "orderId": item.get("orderId", ""),
                "clientOrderId": fallback.get("client_order_id", ""),
                "symbol": item.get("symbol", provider_symbol(fallback.get("symbol", ""))),
                "side": "buy" if str(item.get("side", "2")) == "2" else "sell",
                "type": "market"
                if str(item.get("type", item.get("orderType", "1"))) == "2"
                else "limit",
                "quantity": item.get("volume", fallback.get("amount")),
                "price": item.get("price", fallback.get("price")),
                "executedQty": item.get("dealVolume", 0),
                "avgPrice": item.get("avgPrice"),
                "status": item.get("status", "1"),
                "time": item.get("ctime"),
            },
            fallback,
        )

    def place_order(self, **intent):
        if str(intent["order_type"]).lower() != "limit":
            raise UnsupportedOperationError("bitunix_market_receipt_unit_unverified")
        payload = self._request(
            "POST",
            "/api/spot/v1/order/place_order",
            {
                "side": 2 if str(intent["side"]).lower() == "buy" else 1,
                "type": 2 if str(intent["order_type"]).lower() == "market" else 1,
                "volume": str(intent["amount"]),
                "price": str(intent.get("price") or "0"),
                "symbol": provider_symbol(intent["symbol"]),
            },
            signed=True,
        )
        return self._bitunix_order(payload, intent)

    def cancel_order(self, order_id):
        existing = self.fetch_order(order_id)
        self._request(
            "POST",
            "/api/spot/v1/order/cancel",
            {
                "orderIdList": [
                    {"orderId": str(order_id), "symbol": provider_symbol(existing.symbol)}
                ]
            },
            signed=True,
        )
        return self.fetch_order(order_id)

    def fetch_order(self, order_id):
        return self._bitunix_order(
            self._request(
                "GET", "/api/spot/v1/order/detail", {"orderId": str(order_id)}, signed=True
            )
        )

    def fetch_open_orders(self, symbol=None):
        if not symbol:
            raise UnsupportedOperationError("Bitunix برای سفارش‌های باز به بازار مشخص نیاز دارد.")
        payload = self._request(
            "POST",
            "/api/spot/v1/order/pending/list",
            {"symbol": provider_symbol(symbol)},
            signed=True,
        )
        rows = payload if isinstance(payload, list) else payload.get("data", [])
        return [self._bitunix_order(item) for item in rows]

    def fetch_trade_history(self):
        payload = self._request(
            "POST", "/api/spot/v1/order/history/page", {"page": 1, "pageSize": 100}, signed=True
        )
        return payload if isinstance(payload, list) else payload.get("data", [])
