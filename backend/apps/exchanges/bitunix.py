"""Bitunix Spot V1 adapter using the official double-SHA256 signature."""

import hashlib
import json
import secrets
from decimal import Decimal

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .adapters import (
    Balance,
    InvalidProviderResponse,
    Market,
    Order,
    OrderStatus,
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
        if not isinstance(payload, list):
            raise InvalidProviderResponse("bitunix_invalid_account")
        result, seen = [], set()
        for item in payload:
            if not isinstance(item, dict):
                raise InvalidProviderResponse("bitunix_wallet_invalid")
            asset = str(item.get("coin") or item.get("asset") or "").upper()
            if (
                not asset
                or not asset.isascii()
                or not asset.replace("_", "").isalnum()
                or asset in seen
            ):
                raise InvalidProviderResponse("bitunix_wallet_currency_invalid")
            seen.add(asset)
            # Official balance is available; balanceLocked is separately in use.
            free = decimal(item.get("balance", item.get("free")), allow_zero=True)
            locked = decimal(item.get("balanceLocked", item.get("locked")), allow_zero=True)
            result.append(Balance(asset, free, locked))
        return result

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

    def submit_live_quote_market(self, intent):
        """Explicit quote-valued Market protocol; not a base-quantity sell.

        This adapter does not open the product's Live acceptance gate. The caller
        must separately establish the order's sizing/recovery and provider scope.
        """
        from django.conf import settings

        from apps.operations.acceptance import market_provider_acceptance

        from .market_wire import bitunix_quote_market_wire

        if (
            self.environment != "live"
            or not settings.LIVE_TRADING_ENABLED
            or not market_provider_acceptance(self.code)["accepted"]
        ):
            raise UnsupportedOperationError("bitunix_live_market_gate_closed")
        if not self.validate_credentials().safe_for_trading:
            raise UnsupportedOperationError("bitunix_market_scope_unverified")
        body = bitunix_quote_market_wire(intent)
        row = self._request("POST", "/api/spot/v1/order/place_order", body, signed=True)
        if (
            not isinstance(row, dict)
            or not row.get("orderId")
            or str(row.get("placeStatus")) != "1"
            or str(row.get("side")) != str(body["side"])
            or str(row.get("type")) != "2"
            or provider_symbol(row.get("symbol")) != body["symbol"]
            or decimal(row.get("volume")) != intent.amount
        ):
            raise InvalidProviderResponse("bitunix_market_ack_unverified")
        return str(row["orderId"])

    def read_market_deals(self, receipt):
        """Cross-check matching fills and fee currencies by known provider ID.

        Preserve unknown executed quote in the order-detail receipt: the deal
        quantity unit is not explicit in the docs. Only publish a calculated
        subtotal when the sum of match volumes equals the detail's base fill.
        """
        rows = self._request(
            "POST",
            "/api/spot/v1/order/deal/list",
            {"orderId": receipt["order_id"], "symbol": provider_symbol(receipt["symbol"])},
            signed=True,
        )
        if not isinstance(rows, list) or len(rows) > 1000:
            raise InvalidProviderResponse("bitunix_market_deals_invalid")
        seen, fees = set(), {}
        amount = subtotal = Decimal("0")
        for row in rows:
            if not isinstance(row, dict) or not row.get("id") or str(row["id"]) in seen:
                raise InvalidProviderResponse("bitunix_market_deal_identity_invalid")
            seen.add(str(row["id"]))
            if row.get("orderId") is not None and str(row["orderId"]) != receipt["order_id"]:
                raise InvalidProviderResponse("bitunix_market_deal_order_mismatch")
            volume, price = decimal(row.get("volume")), decimal(row.get("price"))
            fee = decimal(row.get("fee"), allow_zero=True)
            unit = str(row.get("feeCoin") or "").upper()
            if (
                not unit
                or not unit.isascii()
                or not unit.replace("_", "").isalnum()
                or len(unit) > 32
            ):
                raise InvalidProviderResponse("bitunix_market_deal_fee_asset_invalid")
            fees[unit] = fees.get(unit, Decimal("0")) + fee
            amount += volume
            subtotal += volume * price
        if amount != receipt["filled_base"]:
            raise InvalidProviderResponse("bitunix_market_deal_base_mismatch")
        if receipt["fee_asset"] and receipt["fee_amount"] is not None:
            if len(fees) != 1 or fees.get(receipt["fee_asset"]) != receipt["fee_amount"]:
                raise InvalidProviderResponse("bitunix_market_deal_fee_mismatch")
        return {
            "filled_base": amount,
            "calculated_quote_subtotal": subtotal,
            "fees_by_asset": fees,
            "match_count": len(seen),
        }

    def find_market_recovery_candidates(self, intent, start, end):
        """List possible provider IDs for operator inspection, never bind an order.

        Bitunix does not document a submitted client ID. Pair, time, direction
        and size are only search filters, not proof of identity, even for one hit.
        """
        from datetime import timedelta

        from .market_wire import bitunix_quote_market_wire

        body = bitunix_quote_market_wire(intent)
        if (
            timezone.is_naive(start)
            or timezone.is_naive(end)
            or not start < end <= start + timedelta(minutes=5)
        ):
            raise InvalidProviderResponse("bitunix_market_recovery_window_invalid")
        params = {
            "symbol": body["symbol"],
            "side": str(body["side"]),
            "type": "2",
            "startTime": start.isoformat(),
            "endTime": end.isoformat(),
            "pageSize": 100,
        }
        candidates = set()
        for page in range(1, 3):
            payload = self._request(
                "POST", "/api/spot/v1/order/history/page", dict(params, page=page), signed=True
            )
            rows = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(rows, list) or len(rows) > 100:
                raise InvalidProviderResponse("bitunix_market_history_invalid")
            for row in rows:
                if not isinstance(row, dict):
                    raise InvalidProviderResponse("bitunix_market_history_invalid")
                stamp = (
                    parse_datetime(row.get("ctime", ""))
                    if isinstance(row.get("ctime"), str)
                    else None
                )
                if stamp is None or timezone.is_naive(stamp):
                    continue
                if (
                    start <= stamp <= end
                    and str(row.get("side")) == params["side"]
                    and str(row.get("type", row.get("orderType"))) == "2"
                    and provider_symbol(row.get("symbol")) == body["symbol"]
                    and row.get("orderId")
                    and decimal(row.get("amount")) == intent.amount
                ):
                    candidates.add(str(row["orderId"]))
            if len(rows) < 100:
                break
        return {"candidate_order_ids": tuple(sorted(candidates)), "identity_verified": False}

    def recover_known_market_quote(self, intent, order_id):
        """Read and validate a known exchange ID, never submit or infer missing ID."""
        from .market_wire import bitunix_quote_market_wire

        bitunix_quote_market_wire(intent)
        if not order_id:
            raise InvalidProviderResponse("bitunix_market_order_id_required")
        receipt = self.read_market_detail(order_id)
        if (
            receipt["symbol"] != intent.symbol
            or receipt["side"] != intent.side
            or receipt["requested_quote"] != intent.amount
        ):
            raise InvalidProviderResponse("bitunix_market_recovery_mismatch")
        return {
            **receipt,
            "deals": self.read_market_deals(receipt) if receipt["filled_base"] else None,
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

    @staticmethod
    def _limit_identity(row):
        if not isinstance(row, dict):
            raise InvalidProviderResponse("bitunix_limit_row_invalid")
        if str(row.get("type", row.get("orderType"))) == "2":
            raise UnsupportedOperationError("bitunix_market_detail_requires_explicit_units")
        if (
            not isinstance(row.get("orderId"), (str, int))
            or not str(row["orderId"]).strip()
            or len(str(row["orderId"])) > 120
            or str(row.get("type", row.get("orderType"))) != "1"
            or ("type" in row and "orderType" in row and str(row["type"]) != str(row["orderType"]))
            or str(row.get("side")) not in {"1", "2"}
            or not row.get("symbol")
        ):
            raise InvalidProviderResponse("bitunix_limit_identity_invalid")
        symbol = canonical_symbol(row["symbol"], row.get("base"), row.get("quote"))
        if provider_symbol(symbol) != provider_symbol(row["symbol"]):
            raise InvalidProviderResponse("bitunix_limit_symbol_mismatch")
        return str(row["orderId"]), symbol, "buy" if str(row["side"]) == "2" else "sell"

    def _bitunix_order(self, item):
        order_id, symbol, side = self._limit_identity(item)
        # The provider's detail table repeats "volume" for base and quote.
        # Cross-check the documented base fill/remainder before using it.
        filled = decimal(item.get("dealVolume"), allow_zero=True)
        remaining = decimal(item.get("leftVolume"), allow_zero=True)
        amount = decimal(item.get("volume"))
        if filled + remaining != amount:
            raise InvalidProviderResponse("bitunix_limit_base_amount_unverified")
        status = order_status(item.get("status"))
        if (
            (status == OrderStatus.OPEN and filled)
            or (status == OrderStatus.FILLED and filled != amount)
            or (status == OrderStatus.PARTIAL and not 0 < filled < amount)
        ):
            raise InvalidProviderResponse("bitunix_limit_fill_mismatch")
        average = decimal(item["avgPrice"], allow_zero=True) if item.get("avgPrice") else None
        if filled and not average:
            raise InvalidProviderResponse("bitunix_limit_average_missing")
        stamp = item.get("ctime")
        if not stamp:
            raise InvalidProviderResponse("bitunix_limit_timestamp_missing")
        stamp = parse_datetime(stamp) if isinstance(stamp, str) else observed_at(stamp)
        if stamp is None or timezone.is_naive(stamp):
            raise InvalidProviderResponse("bitunix_limit_timestamp_invalid")
        fee = decimal(item["fee"], allow_zero=True) if item.get("fee") is not None else None
        fee_asset = str(item.get("feeCoin") or "").upper()
        if fee is not None and not fee_asset:
            raise InvalidProviderResponse("bitunix_limit_fee_asset_missing")
        return Order(
            order_id=order_id,
            client_order_id="",
            symbol=symbol,
            side=side,
            order_type="limit",
            amount=amount,
            price=decimal(item.get("price")),
            filled_amount=filled,
            average_price=average or None,
            status=status,
            created_at=stamp,
            fee_amount=fee,
            fee_asset=fee_asset or None,
        )

    def place_order(self, **intent):
        if str(intent["order_type"]).lower() != "limit":
            raise UnsupportedOperationError("bitunix_market_receipt_unit_unverified")
        side = str(intent["side"]).lower()
        if side not in {"buy", "sell"}:
            raise InvalidProviderResponse("bitunix_limit_side_invalid")
        amount, price = decimal(intent["amount"]), decimal(intent.get("price"))
        body = {
            "side": 2 if side == "buy" else 1,
            "type": 1,
            "volume": format(amount, "f"),
            "price": format(price, "f"),
            "symbol": provider_symbol(intent["symbol"]),
        }
        row = self._request("POST", "/api/spot/v1/order/place_order", body, signed=True)
        order_id, symbol, ack_side = self._limit_identity(row)
        if (
            str(row.get("placeStatus")) != "1"
            or ack_side != side
            or provider_symbol(symbol) != body["symbol"]
            or decimal(row.get("volume")) != amount
            or decimal(row.get("price")) != price
        ):
            raise InvalidProviderResponse("bitunix_limit_ack_unverified")
        # Acknowledgement is not execution evidence; worker persists this ID
        # before independent detail readback. Never manufacture a client ID.
        return Order(
            order_id=order_id,
            client_order_id="",
            symbol=symbol,
            side=side,
            order_type="limit",
            amount=amount,
            price=price,
            filled_amount=Decimal("0"),
            average_price=None,
            status=OrderStatus.OPEN,
            created_at=timezone.now(),
        )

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
        order = self._bitunix_order(
            self._request(
                "GET", "/api/spot/v1/order/detail", {"orderId": str(order_id)}, signed=True
            )
        )
        if order.order_id != str(order_id):
            raise InvalidProviderResponse("bitunix_limit_detail_id_mismatch")
        return order

    def fetch_open_orders(self, symbol=None):
        if not symbol:
            raise UnsupportedOperationError("Bitunix برای سفارش‌های باز به بازار مشخص نیاز دارد.")
        payload = self._request(
            "POST",
            "/api/spot/v1/order/pending/list",
            {"symbol": provider_symbol(symbol)},
            signed=True,
        )
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(rows, list) or len(rows) > 200:
            raise InvalidProviderResponse("bitunix_pending_rows_invalid")
        orders = [self._bitunix_order(item) for item in rows]
        if any(order.symbol != symbol.upper() or not order.order_id for order in orders):
            raise InvalidProviderResponse("bitunix_pending_identity_mismatch")
        return orders

    def fetch_trade_history(self):
        payload = self._request(
            "POST", "/api/spot/v1/order/history/page", {"page": 1, "pageSize": 100}, signed=True
        )
        return payload if isinstance(payload, list) else payload.get("data", [])
