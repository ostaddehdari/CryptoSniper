"""LBank Spot V2 adapter (HmacSHA256 signing)."""

import hashlib
import hmac
import secrets
from decimal import Decimal

from .adapters import (
    InvalidProviderResponse,
    Market,
    PermissionReport,
    Ticker,
    UnsafePermissionError,
    UnsupportedOperationError,
    register_adapter,
)
from .spot_base import SpotAdapterBase, canonical_symbol, decimal, observed_at


@register_adapter
class LbankAdapter(SpotAdapterBase):
    code = "lbank"
    base_url = "https://api.lbank.info"

    @property
    def uses_v3(self):
        return self.credentials.get("api_version") == "v3"

    def _v3_client(self):
        self._endpoint()  # Reject unsupported sandbox before any provider read.
        from .lbank_v3 import LbankV3Client

        return LbankV3Client(self.credentials, transport=self.transport)

    @staticmethod
    def _provider_symbol(symbol):
        return str(symbol).replace("/", "_").lower()

    def _request(self, method, path, params=None, signed=False):
        self._endpoint()
        if signed and self.uses_v3:
            raise UnsupportedOperationError("lbank_v3_no_v2_signed_fallback")
        params = dict(params or {})
        headers = {"Accept": "application/json", "User-Agent": "CryptoSniper/0.21"}
        if signed:
            key, secret, _ = self._credentials()
            params.update(
                {
                    "api_key": key,
                    "echostr": secrets.token_urlsafe(24)[:30],
                    "signature_method": "HmacSHA256",
                    "timestamp": str(self.clock()),
                }
            )
            prepared = self._query(dict(sorted(params.items())))
            digest = hashlib.md5(prepared.encode(), usedforsecurity=False).hexdigest().upper()
            params["sign"] = hmac.new(secret.encode(), digest.encode(), hashlib.sha256).hexdigest()
            headers.update(
                {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "timestamp": params["timestamp"],
                    "signature_method": params["signature_method"],
                    "echostr": params["echostr"],
                }
            )
        encoded = self._query(params)
        body = encoded if method == "POST" else None
        url = self._endpoint() + path + (("?" + encoded) if encoded and method == "GET" else "")
        payload = self.transport.request(method, url, headers=headers, body=body, timeout=10)
        if not isinstance(payload, (dict, list)):
            raise InvalidProviderResponse("lbank_invalid_response")
        if isinstance(payload, dict) and payload.get("result") is False:
            raise InvalidProviderResponse("lbank_rejected_request")
        return payload.get("data", payload) if isinstance(payload, dict) else payload

    def validate_credentials(self):
        if self.uses_v3:
            # Read authentication and wallet schema do not prove trade/withdraw scope.
            self._v3_client().wallet_rows()
            return PermissionReport(
                can_read=True,
                can_trade_spot=False,
                can_trade_margin=False,
                can_withdraw=None,
                ip_restricted=None,
                account_reference="lbank-v3-read-only",
                notes=("lbank_v3_read_only", "lbank_v3_cash_consistency_required"),
            )
        payload = self._request("POST", "/v2/supplement/api_Restrictions.do", signed=True)
        if not isinstance(payload, dict):
            raise InvalidProviderResponse("lbank_invalid_permissions")
        if payload.get("enableWithdrawals") is True:
            raise UnsafePermissionError("کلید LBank دارای مجوز برداشت است.")
        return PermissionReport(
            can_read=payload.get("enableReading") is True,
            can_trade_spot=payload.get("enableSpotTrading") is True,
            can_trade_margin=False,
            can_withdraw=False if payload.get("enableWithdrawals") is False else None,
            ip_restricted=payload.get("ipRestrict"),
            account_reference="lbank-api-key",
            notes=("LBank Spot V2؛ Futures غیرفعال است.",),
        )

    def fetch_balance(self):
        if self.uses_v3:
            return self._v3_client().spot_balances()
        payload = self._request("POST", "/v2/supplement/user_info_account.do", signed=True)
        return self._balance_rows(payload.get("balances", []))

    def fetch_markets(self):
        if self.uses_v3:
            self._endpoint()
            from .lbank_v3 import read_spot_markets

            return read_spot_markets(self.transport)
        payload = self._request("GET", "/v2/accuracy.do")
        rows = payload if isinstance(payload, list) else payload.get("data", [])
        markets = []
        for item in rows:
            raw, meta = item.get("symbol", ""), item
            try:
                symbol = canonical_symbol(str(raw).replace("_", ""))
            except InvalidProviderResponse:
                continue
            base, quote = symbol.split("/", 1)
            markets.append(
                Market(
                    symbol=symbol,
                    base_asset=base,
                    quote_asset=quote,
                    market_type="spot",
                    min_amount=self._optional(meta.get("minOrderAmount")),
                    amount_step=self._step(meta.get("quantityAccuracy")),
                    price_step=self._step(meta.get("priceAccuracy")),
                    min_notional=self._optional(meta.get("minOrderAmount")),
                    max_leverage=Decimal("1"),
                    active=meta.get("status", "1") not in {"0", 0},
                    metadata={"provider_symbol": raw},
                )
            )
        return markets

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
            "GET", "/v2/ticker/24hr.do", {"symbol": self._provider_symbol(symbol)}
        )
        item = payload[0] if isinstance(payload, list) else payload
        ticker = item.get("ticker", item)
        return Ticker(
            symbol.upper(),
            decimal(ticker.get("latest", ticker.get("last"))),
            observed_at(item.get("timestamp")),
        )

    def fetch_orderbook(self, symbol):
        payload = self._request(
            "GET", "/v2/depth.do", {"symbol": self._provider_symbol(symbol), "size": 5}
        )
        return {
            "symbol": symbol.upper(),
            "bids": [(decimal(p), decimal(q)) for p, q in payload.get("bids", [])[:5]],
            "asks": [(decimal(p), decimal(q)) for p, q in payload.get("asks", [])[:5]],
            "observed_at": observed_at(payload.get("timestamp")),
        }

    def _lbank_order(self, item, fallback=None):
        fallback = fallback or {}
        normalized = {
            "orderId": item.get("order_id", item.get("orderId", item.get("id", ""))),
            "clientOrderId": item.get(
                "custom_id", item.get("clientOrderId", fallback.get("client_order_id", ""))
            ),
            "symbol": str(
                item.get("symbol", self._provider_symbol(fallback.get("symbol", "")))
            ).replace("_", ""),
            "side": item.get("type", fallback.get("side", "buy")),
            "type": fallback.get("order_type", "limit"),
            "quantity": item.get("amount", item.get("origQty", fallback.get("amount"))),
            "price": item.get("price", fallback.get("price")),
            "executedQty": item.get("deal_amount", item.get("accAmt", 0)),
            "avgPrice": item.get("avg_price", item.get("avgPrice")),
            "status": item.get("status", "0"),
            "time": item.get("create_time", item.get("time")),
        }
        return self._order(normalized, fallback)

    def place_order(self, **intent):
        order_type = str(intent["order_type"]).lower()
        if order_type != "limit":
            raise UnsupportedOperationError("lbank_market_quote_receipt_unverified")
        payload = self._request(
            "POST",
            "/v2/supplement/create_order.do",
            {
                "symbol": self._provider_symbol(intent["symbol"]),
                "type": str(intent["side"]).lower()
                if order_type == "limit"
                else str(intent["side"]).lower() + "_market",
                "amount": str(intent["amount"]),
                "price": str(intent.get("price") or ""),
                "custom_id": str(intent["client_order_id"]),
            },
            signed=True,
        )
        item = payload.get("data", payload) if isinstance(payload, dict) else payload
        return self._lbank_order(item, intent)

    def validate_market_order(self, intent):
        from .market_wire import market_wire

        # The documented test endpoint does not send the order to matching.
        # It is deliberately separate from place_order and has no fallback.
        payload = self._request(
            "POST",
            "/v2/supplement/create_order_test.do",
            market_wire(self.code, intent),
            signed=True,
        )
        if not isinstance(payload, dict) or not payload.get("order_id"):
            raise InvalidProviderResponse("lbank_missing_test_receipt")
        return {"status": "validated_only", "matched": False}

    def cancel_order(self, order_id):
        payload = self._request("POST", "/v2/cancel_order.do", {"order_id": order_id}, signed=True)
        return self._lbank_order(payload)

    def fetch_order(self, order_id):
        payload = self._request("POST", "/v2/orders_info.do", {"order_id": order_id}, signed=True)
        rows = payload.get("orders", payload if isinstance(payload, list) else [])
        if not rows:
            raise InvalidProviderResponse("lbank_order_not_found")
        return self._lbank_order(rows[0])

    def fetch_open_orders(self, symbol=None):
        """Bounded legacy V2 observation; V3 requires a separate integration."""
        if not symbol:
            raise UnsupportedOperationError("LBank سفارش‌های باز را به تفکیک بازار می‌پذیرد.")
        orders = []
        for page in range(1, 3):
            payload = self._request(
                "POST",
                "/v2/orders_info_no_deal.do",
                {
                    "symbol": self._provider_symbol(symbol),
                    "current_page": page,
                    "page_length": 100,
                },
                signed=True,
            )
            rows = payload.get("orders") if isinstance(payload, dict) else payload
            if not isinstance(rows, list) or len(rows) > 100:
                raise InvalidProviderResponse("lbank_pending_rows_invalid")
            batch = [self._lbank_order(item) for item in rows]
            if any(order.symbol != symbol.upper() or not order.order_id for order in batch):
                raise InvalidProviderResponse("lbank_pending_identity_mismatch")
            orders.extend(batch)
            if len(rows) < 100:
                break
        return orders

    def fetch_trade_history(self):
        payload = self._request(
            "POST",
            "/v2/supplement/orders_info_history.do",
            {"current_page": 1, "page_length": 100},
            signed=True,
        )
        return payload.get("orders", payload if isinstance(payload, list) else [])
