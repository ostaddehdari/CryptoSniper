from decimal import Decimal

import pytest
from apps.marketdata.feeds import _key
from apps.trading.models import Position, Trade, TradeTarget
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
    TradeTarget.objects.create(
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
    assert cards["live"]["gross_pnl"] is None
    cache.delete(_key(order.market_id))
    response = client.get(reverse("api-open-cards"))
    assert all(row["gross_pnl"] is None for row in response.json()["cards"])
    client.force_login(stranger)
    assert client.get(reverse("api-open-cards")).json()["cards"] == []
