"""Read-only Bitunix Spot order history and fee observations.

References: official Spot order/deal/list and history/page; ideas from
0xCherryBlueZu/bitunix and JKorf/Bitunix.Net (MIT). No third-party code imported.
A historical effective fee is never evidence of a current account fee.
"""

from datetime import timedelta
from decimal import ROUND_CEILING, Decimal, localcontext

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .adapters import InvalidProviderResponse
from .spot_base import decimal, provider_symbol

ZERO = Decimal("0")


def _timestamp(value):
    stamp = parse_datetime(value) if isinstance(value, str) else None
    if stamp is None or timezone.is_naive(stamp):
        raise InvalidProviderResponse("bitunix_history_timestamp_invalid")
    return stamp


def _asset(value):
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not value.replace("_", "").isalnum()
        or len(value) > 32
    ):
        raise InvalidProviderResponse("bitunix_history_fee_asset_invalid")
    return value.upper()


def _order_row(row, symbol):
    if not isinstance(row, dict):
        raise InvalidProviderResponse("bitunix_history_row_invalid")
    order_id = row.get("orderId")
    kind = str(row.get("type", row.get("orderType")))
    side = str(row.get("side"))
    if (
        not isinstance(order_id, (str, int))
        or not str(order_id).strip()
        or len(str(order_id)) > 120
        or (row.get("symbol") is None or provider_symbol(row["symbol"]) != provider_symbol(symbol))
        or kind not in {"1", "2"}
        or side not in {"1", "2"}
    ):
        raise InvalidProviderResponse("bitunix_history_identity_invalid")
    return {
        "order_id": str(order_id),
        "kind": "market" if kind == "2" else "limit",
        "side": "buy" if side == "2" else "sell",
        "filled_base": decimal(row.get("dealVolume"), allow_zero=True),
        "fee": decimal(row["fee"], allow_zero=True) if row.get("fee") is not None else None,
        "fee_asset": _asset(row["feeCoin"]) if row.get("feeCoin") else None,
        "created_at": _timestamp(row.get("ctime")),
    }


def _match_rates(matches, order, symbol, now):
    """Require the independent order base-fill total before interpreting deal volume."""
    if not isinstance(matches, list) or not matches or len(matches) > 1000:
        raise InvalidProviderResponse("bitunix_history_deals_invalid")
    base, quote = symbol.split("/")
    seen, samples, fees = set(), [], {}
    amount = ZERO
    for row in matches:
        if not isinstance(row, dict) or not row.get("id"):
            raise InvalidProviderResponse("bitunix_history_deal_identity_invalid")
        identity = str(row["id"])
        if identity in seen or (
            row.get("orderId") is not None and str(row["orderId"]) != order["order_id"]
        ):
            raise InvalidProviderResponse("bitunix_history_deal_identity_invalid")
        seen.add(identity)
        volume = decimal(row.get("volume"))
        price = decimal(row.get("price"))
        fee = decimal(row.get("fee"), allow_zero=True)
        asset = _asset(row.get("feeCoin"))
        stamp = _timestamp(row.get("ctime"))
        role = {"1": "maker", "2": "taker"}.get(str(row.get("role")))
        amount += volume
        fees[asset] = fees.get(asset, ZERO) + fee
        if (
            role
            and asset in {base, quote}
            and now - timedelta(hours=24) <= stamp <= now + timedelta(seconds=5)
        ):
            with localcontext() as context:
                context.prec = 60
                denominator = volume if asset == base else volume * price
                rate = (fee / denominator).quantize(
                    Decimal("0.000000000001"), rounding=ROUND_CEILING
                )
            if ZERO <= rate < 1:
                samples.append({"role": role, "rate": rate, "observed_at": stamp})
    if amount != order["filled_base"]:
        raise InvalidProviderResponse("bitunix_history_base_mismatch")
    if order["fee"] is not None and (
        len(fees) != 1 or fees.get(order["fee_asset"]) != order["fee"]
    ):
        raise InvalidProviderResponse("bitunix_history_fee_mismatch")
    return samples


def fetch_activity(adapter, symbol, now=None):
    """One bounded history page and at most one matching-order detail request."""
    now = now or timezone.now()
    data = adapter._request(
        "POST",
        "/api/spot/v1/order/history/page",
        {
            "symbol": provider_symbol(symbol),
            "page": 1,
            "pageSize": 10,
            "startTime": (now - timedelta(days=7)).isoformat(),
            "endTime": now.isoformat(),
        },
        signed=True,
    )
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) > 10:
        raise InvalidProviderResponse("bitunix_history_invalid")
    orders = [_order_row(row, symbol) for row in rows]
    if len({row["order_id"] for row in orders}) != len(orders):
        raise InvalidProviderResponse("bitunix_history_duplicate")
    candidates = [
        row
        for row in orders
        if row["filled_base"] > ZERO
        and now - timedelta(hours=24) <= row["created_at"] <= now + timedelta(seconds=5)
    ]
    # A market order tends to have a Taker match, but the rate is derived only
    # from explicit role, actual fee currency and cross-checked executed volume.
    candidates.sort(key=lambda row: (row["kind"] == "market", row["created_at"]), reverse=True)
    samples = []
    if candidates:
        selected = candidates[0]
        matches = adapter._request(
            "POST",
            "/api/spot/v1/order/deal/list",
            {"orderId": selected["order_id"], "symbol": provider_symbol(symbol)},
            signed=True,
        )
        samples = _match_rates(matches, selected, symbol, now)
    return {"orders": orders, "samples": samples, "read_at": now}
