"""Owner-scoped watchlist ordering, names and display-only market filtering."""

import pytest
from apps.exchanges.models import Asset, Exchange, ExchangeMarket, UserExchangeAccount
from apps.marketdata.models import Watchlist, WatchlistItem
from apps.marketdata.search import eligible_markets, search_markets
from django.urls import reverse
from test_marketdata_stage04 import simulator_account


@pytest.mark.django_db
def test_watchlist_rename_move_remove_preserves_market(client, django_user_model):
    user = django_user_model.objects.create_user(username="s32-watch-owner")
    other = django_user_model.objects.create_user(username="s32-watch-other")
    account = simulator_account(user)
    btc = ExchangeMarket.objects.get(
        exchange=account.exchange, symbol="BTC/USDT", market_type="spot"
    )
    eth = ExchangeMarket.objects.get(
        exchange=account.exchange, symbol="ETH/USDT", market_type="spot"
    )
    watch = Watchlist.objects.create(owner=user, name="قدیم")
    client.force_login(user)
    for market in (btc, eth):
        response = client.post(reverse("watchlist-add", args=[watch.pk]), {"market_id": market.pk})
        assert response.status_code == 302
    assert watch.items.count() == 2
    entry = watch.items.get(market=eth)
    response = client.post(reverse("watchlist-rename", args=[watch.pk]), {"name": "جدید"})
    assert response.status_code == 302
    watch.refresh_from_db()
    assert watch.name == "جدید"
    response = client.post(
        reverse("watchlist-move", args=[watch.pk, entry.pk]), {"direction": "up"}
    )
    assert response.status_code == 302
    rows = client.get(reverse("api-watchlist", args=[watch.pk])).json()["items"]
    assert [row["symbol"] for row in rows] == ["ETH/USDT", "BTC/USDT"]
    assert rows[0]["display_symbol"] == "ETH"
    client.force_login(other)
    response = client.post(reverse("watchlist-rename", args=[watch.pk]), {"name": "نادرست"})
    assert response.status_code == 404
    response = client.post(
        reverse("watchlist-move", args=[watch.pk, entry.pk]), {"direction": "down"}
    )
    assert response.status_code == 404
    client.force_login(user)
    assert client.post(reverse("watchlist-remove", args=[watch.pk, entry.pk])).status_code == 302
    assert not WatchlistItem.objects.filter(pk=entry.pk).exists()
    assert ExchangeMarket.objects.filter(pk=eth.pk).exists()


@pytest.mark.django_db
def test_nobitex_list_only_usdt_spot_but_historical_market_remains(django_user_model):
    user = django_user_model.objects.create_user(username="s32-nobitex-list")
    exchange = Exchange.objects.get(code="nobitex")
    UserExchangeAccount.objects.create(
        owner=user,
        exchange=exchange,
        environment="live",
        label="fixture",
        status="restricted",
        permissions={"can_read": True},
    )
    base, _ = Asset.objects.get_or_create(symbol="BTC")
    usd, _ = Asset.objects.get_or_create(symbol="USDT")
    irt, _ = Asset.objects.get_or_create(symbol="IRT")
    for quote in (usd, irt):
        ExchangeMarket.objects.get_or_create(
            exchange=exchange,
            symbol=f"BTC/{quote.symbol}",
            market_type="spot",
            defaults={"base_asset": base, "quote_asset": quote},
        )
    assert {row["symbol"] for row in search_markets(user, "BTC")} == {"BTC/USDT"}
    assert eligible_markets(user).filter(symbol="BTC/IRT").exists()
