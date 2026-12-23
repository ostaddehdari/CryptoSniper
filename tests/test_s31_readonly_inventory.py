"""Read-only provider inventory is stable across repeated syncs for five adapters."""

from unittest.mock import patch

import pytest
from apps.exchanges.adapters import get_adapter
from apps.exchanges.models import Asset, Exchange, ExchangeMarket, UserExchangeAccount
from apps.marketdata.models import Watchlist, WatchlistItem
from apps.operations.external import observe_external_account
from apps.operations.models import ExternalObservation
from test_s29_contracts import FixtureTransport, fixture_for


@pytest.mark.django_db
@pytest.mark.parametrize("code", ["bitunix", "lbank", "nobitex", "weex", "ourbit"])
def test_five_provider_readonly_inventory_is_deduplicated(code, django_user_model):
    user = django_user_model.objects.create_user(username=f"inventory-{code}")
    exchange, _ = Exchange.objects.get_or_create(
        code=code, defaults={"name": code, "adapter_code": code}
    )
    account = UserExchangeAccount.objects.create(
        owner=user,
        exchange=exchange,
        label=f"{code}-fixture",
        environment="live",
        status="restricted",
        permissions={"can_read": True, "can_trade_spot": False, "can_withdraw": False},
        trading_enabled=False,
    )
    if code in {"bitunix", "lbank"}:
        base, _ = Asset.objects.get_or_create(symbol="BTC")
        quote, _ = Asset.objects.get_or_create(symbol="USDT")
        market, _ = ExchangeMarket.objects.get_or_create(
            exchange=exchange,
            symbol="BTC/USDT",
            market_type="spot",
            defaults={"base_asset": base, "quote_asset": quote},
        )
        watchlist = Watchlist.objects.create(owner=user, name=f"{code} fixture")
        WatchlistItem.objects.create(watchlist=watchlist, market=market)
    if code == "bitunix":
        unrelated = ExternalObservation.objects.create(
            account=account,
            kind="order",
            external_id="ETHUSDT:older",
            payload={"symbol": "ETH/USDT", "observed_open": True},
        )
    responses, credentials = fixture_for(code)
    adapter = get_adapter(code, credentials=credentials)
    adapter.transport = FixtureTransport(responses)
    adapter.fetch_trade_history = lambda: []
    with (
        patch("apps.operations.external.get_adapter", return_value=adapter),
        patch("apps.operations.external.get_account_credentials", return_value=credentials),
    ):
        assert observe_external_account(account) == "read_only_snapshot"
        first = list(
            ExternalObservation.objects.filter(account=account, kind="order").values_list(
                "external_id", flat=True
            )
        )
        assert len(first) == (2 if code == "bitunix" else 1)
        assert observe_external_account(account) == "read_only_snapshot"
    assert (
        list(
            ExternalObservation.objects.filter(account=account, kind="order").values_list(
                "external_id", flat=True
            )
        )
        == first
    )
    assert ExternalObservation.objects.filter(account=account, kind="asset").count() == 1
    if code == "bitunix":
        assert ExternalObservation.objects.get(
            account=account, kind="order", external_id="BTC/USDT:s29-1"
        ).payload["observed_open"]
        unrelated.refresh_from_db()
        assert unrelated.payload["observed_open"] is True
