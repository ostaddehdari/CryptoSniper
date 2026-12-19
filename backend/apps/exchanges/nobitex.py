"""Nobitex Spot adapter with token or Ed25519 API-key authentication."""

import base64
import binascii
import json
from decimal import Decimal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .adapters import (
    AuthenticationError,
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
from .spot_base import SpotAdapterBase, canonical_symbol, decimal, observed_at


class NobitexPrivateKeyRequired(AuthenticationError):
    code = "nobitex_private_key_required"


class NobitexKeyPairInvalid(AuthenticationError):
    code = "nobitex_key_pair_invalid"


@register_adapter
class NobitexAdapter(SpotAdapterBase):
    code = "nobitex"
    base_url = "https://apiv2.nobitex.ir"
    sandbox_url = "https://testnetapiv2.nobitex.ir"

    def _auth_headers(self, method, full_path, body):
        key = self.credentials.get("api_key", "")
        secret = self.credentials.get("api_secret", "")
        mode = self.credentials.get("auth_method") or ("api_key" if secret else "token")
        if not key or mode not in {"token", "api_key"}:
            raise AuthenticationError("اطلاعات احراز هویت نوبیتکس کامل نیست.")
        if mode == "token":
            # Older records may have saved an Ed25519 public key as a token.
            if not self.credentials.get("auth_method"):
                try:
                    self._decode_key(key)
                except NobitexKeyPairInvalid:
                    pass
                else:
                    raise NobitexPrivateKeyRequired("کلید خصوصی API Key نوبیتکس لازم است.")
            return {"Authorization": "Token " + key}
        if not secret:
            raise NobitexPrivateKeyRequired("کلید خصوصی API Key نوبیتکس لازم است.")
        private_key = Ed25519PrivateKey.from_private_bytes(self._decode_key(secret))
        public = self._decode_key(key)
        if private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw) != public:
            raise NobitexKeyPairInvalid("کلید عمومی و خصوصی نوبیتکس با هم سازگار نیستند.")
        raw_clock = int(self.clock())
        timestamp = str(raw_clock // 1000 if raw_clock > 10_000_000_000 else raw_clock)
        message = (timestamp + method.upper() + full_path + (body or "")).encode()
        signature = base64.urlsafe_b64encode(private_key.sign(message)).decode("ascii")
        return {
            "Nobitex-Key": key,
            "Nobitex-Timestamp": timestamp,
            "Nobitex-Signature": signature,
        }

    @staticmethod
    def _decode_key(value):
        try:
            raw = base64.b64decode(
                value.encode("ascii") + b"=" * (-len(value) % 4), altchars=b"-_", validate=True
            )
        except (UnicodeEncodeError, binascii.Error, ValueError) as error:
            raise NobitexKeyPairInvalid("فرمت جفت کلید API نوبیتکس معتبر نیست.") from error
        if len(raw) != 32:
            raise NobitexKeyPairInvalid("فرمت جفت کلید API نوبیتکس معتبر نیست.")
        return raw

    def _request(self, method, path, params=None, signed=False):
        headers = {"Accept": "application/json", "User-Agent": "CryptoSniper/0.21"}
        body = None
        query = ""
        if method in {"GET", "DELETE"}:
            query = self._query(params)
        elif params is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(params, separators=(",", ":"))
        full_path = path + (("?" + query) if query else "")
        if signed:
            headers.update(self._auth_headers(method, full_path, body))
        if self.environment not in {"sandbox", "paper", "live"}:
            raise UnsupportedOperationError("محیط نوبیتکس نامعتبر است؛ درخواست خارجی ارسال نشد.")
        base = self.sandbox_url if self.environment == "sandbox" else self.base_url
        payload = self.transport.request(
            method,
            base + full_path,
            headers=headers,
            body=body,
            timeout=10,
        )
        if not isinstance(payload, dict) or payload.get("status") == "failed":
            raise InvalidProviderResponse("nobitex_rejected_request")
        return payload

    def validate_credentials(self):
        payload = self._request("GET", "/users/wallets/list", signed=True)
        if not isinstance(payload.get("wallets"), list):
            raise InvalidProviderResponse("nobitex_invalid_wallets")
        return PermissionReport(
            can_read=True,
            # Wallet access proves READ only; the API does not expose a trusted
            # withdrawal/Spot permission report for this connection.
            can_trade_spot=False,
            can_trade_margin=False,
            can_withdraw=None,
            ip_restricted=None,
            account_reference=str(payload.get("profile", "nobitex")),
            notes=("nobitex_permissions_unverified",),
        )

    def fetch_balance(self):
        payload = self._request("GET", "/users/wallets/list", signed=True)
        rows = payload.get("wallets", [])
        result = []
        for item in rows:
            total = decimal(item.get("balance", 0), allow_zero=True)
            blocked = decimal(item.get("blockedBalance", 0), allow_zero=True)
            free = decimal(item.get("activeBalance", total - blocked), allow_zero=True)
            balance = Balance(str(item.get("currency", "")).upper(), free, blocked)
            if balance.asset and balance.total:
                result.append(balance)
        return result

    def fetch_markets(self):
        payload = self._request("GET", "/v3/orderbook/all")
        options = self._request("GET", "/v2/options").get("nobitex")
        if not isinstance(options, dict) or not all(
            isinstance(options.get(key), dict)
            for key in ("amountPrecisions", "pricePrecisions", "minOrders")
        ):
            raise InvalidProviderResponse("nobitex_invalid_market_options")
        markets = []
        for raw_symbol, item in payload.items():
            if raw_symbol == "status" or not isinstance(item, dict):
                continue
            try:
                symbol = canonical_symbol(raw_symbol)
            except InvalidProviderResponse:
                continue
            base, quote = symbol.split("/", 1)
            amount_step = options["amountPrecisions"].get(raw_symbol.upper())
            price_step = options["pricePrecisions"].get(raw_symbol.upper())
            min_notional = options["minOrders"].get(
                "rls" if quote in {"IRT", "RLS"} else quote.lower()
            )
            markets.append(
                Market(
                    symbol=symbol,
                    base_asset=base,
                    quote_asset=quote,
                    market_type="spot",
                    amount_step=decimal(amount_step) if amount_step is not None else None,
                    price_step=decimal(price_step) if price_step is not None else None,
                    min_notional=decimal(min_notional) if min_notional is not None else None,
                    max_leverage=Decimal("1"),
                    active=True,
                    metadata={
                        "provider_symbol": raw_symbol,
                        "precision_status": "options_verified"
                        if amount_step is not None and price_step is not None
                        else "not_reported_by_options",
                    },
                )
            )
        return markets

    def fetch_ticker(self, symbol):
        payload = self._request("GET", "/v3/orderbook/" + self._market_symbol(symbol))
        return Ticker(
            symbol.upper(),
            decimal(payload["lastTradePrice"]),
            observed_at(payload.get("lastUpdate")),
        )

    def fetch_orderbook(self, symbol):
        payload = self._request("GET", "/v3/orderbook/" + self._market_symbol(symbol))
        try:
            return {
                "symbol": symbol.upper(),
                "bids": [(decimal(p), decimal(q)) for p, q in payload["bids"][:5]],
                "asks": [(decimal(p), decimal(q)) for p, q in payload["asks"][:5]],
                "observed_at": observed_at(payload.get("lastUpdate")),
                "provider_timestamp_verified": payload.get("lastUpdate") not in (None, ""),
            }
        except (KeyError, TypeError, ValueError) as error:
            raise InvalidProviderResponse("nobitex_invalid_orderbook") from error

    @staticmethod
    def _market_symbol(symbol):
        # Nobitex base assets such as 100K_FLOKI retain the underscore.
        return symbol.upper().replace("/", "")

    @staticmethod
    def _nobitex_order(item, fallback=None):
        fallback = fallback or {}
        # Current receipts identify the pair in market (e.g. BTC-USDT).
        # Currency display names are not machine-readable asset codes.
        raw_market = str(item.get("market") or "").upper()
        if "-" in raw_market or "/" in raw_market:
            base, quote = raw_market.replace("-", "/").split("/", 1)
            if quote == "RLS":
                quote = "IRT"
            symbol = canonical_symbol("", base, quote)
            if fallback.get("symbol") and symbol != fallback["symbol"].upper():
                raise InvalidProviderResponse("nobitex_order_symbol_mismatch")
        elif fallback.get("symbol"):
            symbol = fallback["symbol"]
        else:
            symbol = canonical_symbol(
                str(item.get("srcCurrency", "")) + str(item.get("dstCurrency", ""))
            )
        status = str(item.get("status", "Active")).lower()
        if status not in {
            "active",
            "open",
            "new",
            "inactive",
            "done",
            "filled",
            "canceled",
            "cancelled",
        }:
            raise InvalidProviderResponse("nobitex_unknown_order_status")
        mapped = (
            OrderStatus.FILLED
            if status in {"done", "filled"}
            else OrderStatus.CANCELLED
            if status in {"canceled", "cancelled"}
            else OrderStatus.PARTIAL
            if decimal(item.get("matchedAmount", 0), allow_zero=True) > 0
            else OrderStatus.OPEN
        )
        amount = decimal(item.get("amount", fallback.get("amount")))
        filled = decimal(item.get("matchedAmount", 0), allow_zero=True)
        if filled > amount:
            raise InvalidProviderResponse("nobitex_order_fill_invalid")
        execution = str(item.get("execution", fallback.get("order_type", "limit"))).lower()
        raw_price = item.get("price", fallback.get("price"))
        if str(raw_price).lower() == "market" and execution in {
            "market",
            "stopmarket",
            "stop_market",
        }:
            price = None  # Not a Limit price, not zero, and not a fabricated fill.
        else:
            price = decimal(raw_price)
        timestamp = item.get("created_at")
        parsed = (
            parse_datetime(timestamp) if isinstance(timestamp, str) and "T" in timestamp else None
        )
        if parsed is not None and timezone.is_naive(parsed):
            raise InvalidProviderResponse("nobitex_order_timestamp_naive")
        return Order(
            order_id=str(item.get("id", item.get("order", ""))),
            client_order_id=str(item.get("clientOrderId", fallback.get("client_order_id", ""))),
            symbol=symbol.upper(),
            side=str(item.get("type", fallback.get("side", "buy"))).lower(),
            order_type=execution,
            amount=amount,
            price=price,
            filled_amount=filled,
            average_price=decimal(item.get("averagePrice", 0), allow_zero=True) or None,
            status=mapped,
            created_at=parsed if parsed is not None else observed_at(timestamp),
            fee_amount=decimal(item["fee"], allow_zero=True)
            if item.get("fee") is not None
            else None,
            # Do not infer fee currency from side or display name.
            fee_asset=str(item["feeCurrency"]).upper() if item.get("feeCurrency") else None,
            filled_quote=None,  # totalPrice is not necessarily an executed quote amount.
        )

    def place_order(self, **intent):
        base, quote = intent["symbol"].split("/", 1)
        if str(intent["order_type"]).lower() != "limit":
            raise UnsupportedOperationError("Nobitex در این اتصال فقط Limit ایمن می‌پذیرد.")
        payload = self._request(
            "POST",
            "/market/orders/add",
            {
                "type": str(intent["side"]).lower(),
                "srcCurrency": base.lower(),
                "dstCurrency": quote.lower(),
                "amount": str(intent["amount"]),
                "price": str(intent["price"]),
                "execution": "limit",
                "clientOrderId": str(intent["client_order_id"]),
            },
            signed=True,
        )
        return self._nobitex_order(payload.get("order", payload), intent)

    def submit_live_market(self, intent):
        """Mainnet Market POST. Durable worker performs acceptance/balance checks first."""
        from django.conf import settings

        from apps.operations.acceptance import market_provider_acceptance

        from .market_wire import market_wire

        if (
            self.environment != "live"
            or not settings.LIVE_TRADING_ENABLED
            or not market_provider_acceptance(self.code)["accepted"]
        ):
            raise UnsupportedOperationError("nobitex_live_market_gate_closed")
        if self.credentials.get("auth_method") != "api_key":
            raise AuthenticationError("nobitex_live_market_scoped_key_required")
        payload = self._request(
            "POST", "/market/orders/add", market_wire(self.code, intent), signed=True
        )
        row = payload.get("order", {})
        if not isinstance(row, dict) or not row.get("id"):
            raise InvalidProviderResponse("nobitex_missing_market_order_id")
        return str(row["id"])

    def fetch_order_by_client_id(self, client_order_id):
        # Official contract only finds active orders; not-found is never proof of rejection.
        payload = self._request(
            "POST", "/market/orders/status", {"clientOrderId": client_order_id}, signed=True
        )
        receipt = self._nobitex_order(payload.get("order", payload))
        if receipt.client_order_id != client_order_id:
            raise InvalidProviderResponse("nobitex_client_id_mismatch")
        return receipt

    def submit_sandbox_market(self, intent):
        from .market_wire import sandbox_market_intent

        if self.environment != "sandbox":
            raise UnsupportedOperationError("nobitex_market_probe_requires_sandbox")
        body = sandbox_market_intent(self.code, intent)
        payload = self._request("POST", "/market/orders/add", body, signed=True)
        row = payload.get("order", {})
        if not isinstance(row, dict) or not row.get("id"):
            raise InvalidProviderResponse("nobitex_missing_market_order_id")
        return str(row["id"])

    def read_sandbox_market(self, intent, order_id):
        from .market_wire import sandbox_market_intent

        if self.environment != "sandbox":
            raise UnsupportedOperationError("nobitex_market_probe_requires_sandbox")
        sandbox_market_intent(self.code, intent)
        # Explicit provider id readback; no re-submit after unknown result.
        receipt = self.fetch_order(order_id)
        if (
            receipt.order_id != str(order_id)
            or receipt.symbol != intent.symbol
            or receipt.side != intent.side
            or receipt.order_type != "market"
            or receipt.amount != intent.amount
            or (receipt.client_order_id and receipt.client_order_id != intent.client_order_id)
        ):
            raise InvalidProviderResponse("nobitex_market_receipt_mismatch")
        return {
            "status": str(receipt.status),
            "filled_base": str(receipt.filled_amount),
            "filled_quote": None,
            "average_price": str(receipt.average_price) if receipt.average_price else None,
        }

    def cancel_order(self, order_id):
        payload = self._request(
            "POST",
            "/market/orders/update-status",
            {"order": order_id, "status": "canceled"},
            signed=True,
        )
        return self._nobitex_order(payload.get("order", payload))

    def fetch_order(self, order_id):
        payload = self._request("POST", "/market/orders/status", {"id": order_id}, signed=True)
        return self._nobitex_order(payload.get("order", payload))

    def fetch_open_orders(self):
        payload = self._request(
            "GET",
            "/market/orders/list",
            {"status": "open", "tradeType": "spot", "details": 2},
            signed=True,
        )
        return [self._nobitex_order(item) for item in payload.get("orders", [])]

    def fetch_trade_history(self):
        payload = self._request("GET", "/market/trades/list", signed=True)
        return payload.get("trades", [])
