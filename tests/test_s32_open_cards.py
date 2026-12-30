from datetime import timedelta
from decimal import Decimal

import pytest
from apps.marketdata.feeds import _key
from apps.marketdata.models import HistoricalCandle
from apps.trading.models import Order, OrderFill, PaperExitFill, Position, Trade, TradeTarget
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from test_s29_live_guards import _pending_live_order


@pytest.mark.django_db
def test_open_cards_owner_and_honest_position(client, django_user_model):
    owner = django_user_model.objects.create_user(username="cards-owner")
    stranger = django_user_model.objects.create_user(username="cards-stranger")
    account, order = _pending_live_order(owner)
    trade = Trade.objects.create(
        owner=owner,
        account=account,
        market=order.market,
        state="open",
        request_hash="x",
        quantity=Decimal("2"),
        entry_price=Decimal("100"),
        capital_reserved=Decimal("200"),
    )
    Position.objects.create(
        account=account, trade=trade, quantity=Decimal("2"), average_entry=Decimal("100")
    )
    target = TradeTarget.objects.create(
        trade=trade,
        position=4,
        price=Decimal("130"),
        share_percent=Decimal("100"),
        allocated_quantity=Decimal("2"),
    )
    cache.set(
        _key(order.market_id),
        {"price": "110", "observed_at": timezone.now().isoformat(), "source": "fixture"},
        timeout=30,
    )
    client.force_login(owner)
    response = client.get(reverse("api-open-cards"))
    assert response.status_code == 200
    cards = {row["kind"]: row for row in response.json()["cards"]}
    assert Decimal(cards["paper"]["gross_pnl"]) == 20
    assert cards["paper"]["targets"][0]["slot"] == 4
    assert cards["paper"]["sparkline"] is None
    assert Decimal(cards["paper"]["gross_pnl_percent"]) == 10
    assert cards["live"]["category"] == "live_order"
    assert client.get(reverse("api-open-cards"), {"account": account.pk}).status_code == 200
    assert client.get(reverse("api-open-cards"), {"account": "invalid"}).status_code == 400
    now = timezone.now()
    entry_at = now - timedelta(minutes=10)
    paper_order = Order.objects.create(
        trade=trade,
        account=account,
        client_order_id="paper-cards",
        quantity=Decimal("2"),
        price=Decimal("100"),
    )
    OrderFill.objects.create(
        order=paper_order,
        account=account,
        exchange_fill_id="entry-cards",
        quantity=Decimal("2"),
        price=Decimal("100"),
        occurred_at=entry_at,
    )
    provider = (
        "binance_public"
        if order.market.exchange.adapter_code == "simulator"
        else f"{order.market.exchange.adapter_code}_public"
    )
    for i in range(3):
        at = entry_at + timedelta(minutes=i + 1)
        HistoricalCandle.objects.create(
            provider=provider,
            symbol=order.market.symbol.upper(),
            interval="1m",
            open_time=at,
            close_time=at + timedelta(minutes=1),
            open_price=100,
            close_price=101 + i,
            high_price=105,
            low_price=99,
        )
    PaperExitFill.objects.create(
        trade=trade,
        target=target,
        tick_key="target-cards",
        reason="tp",
        quantity=Decimal("0.1"),
        price=Decimal("103"),
        occurred_at=entry_at + timedelta(minutes=3),
    )
    cards = {
        row["kind"]: row
        for row in client.get(reverse("api-open-cards"), {"account": account.pk}).json()["cards"]
    }
    history = cards["paper"]["sparkline"]
    assert history["fresh_last"] is True
    assert len(history["points"]) == 4
    assert history["markers"][0]["slot"] == 4
    assert cards["live"]["sparkline"] is None
    assert cards["live"]["gross_pnl"] is None
    cache.delete(_key(order.market_id))
    response = client.get(reverse("api-open-cards"))
    assert all(row["gross_pnl"] is None for row in response.json()["cards"])
    client.force_login(stranger)
    assert client.get(reverse("api-open-cards")).json()["cards"] == []
    assert client.get(reverse("api-open-cards"), {"account": account.pk}).status_code == 404
