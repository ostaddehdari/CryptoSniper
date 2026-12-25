"""Stage 33 workspace verification: exact capital and compatibility routes."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from apps.exchanges.models import BalanceSnapshot, UserExchangeAccount
from apps.portfolio.balances import balances_for, capital_by_environment, spot_usdt_valuation
from django.urls import reverse
from django.utils import timezone
from test_portfolio_stage13 import quote
from test_stages09_exits import paper_trade


def test_usdt_capital_separation_and_oldest_timestamp():
    now = timezone.now()
    old = now - timedelta(seconds=12)

    def row(free, locked, time=now):
        return {
            "wallet": "spot",
            "usdt_free_value": Decimal(free) if free is not None else None,
            "usdt_locked_value": Decimal(locked) if locked is not None else None,
            "captured_at": time,
            "usdt_rate": {"observed_at": old},
        }

    groups = [
        {
            "account": SimpleNamespace(environment="live"),
            "rows": [row("2.36638138", "0.00000001"), row(None, None)],
        },
        {
            "account": SimpleNamespace(environment="live"),
            "rows": [row("0.1", "3")],
        },
        {
            "account": SimpleNamespace(environment="paper"),
            "rows": [row("1000", "0")],
        },
    ]
    capital = capital_by_environment(groups)
    live = capital["live"]
    assert live["known_total"] == Decimal("5.46638139")
    assert live["known_free"] == Decimal("2.46638138")
    assert live["known_locked"] == Decimal("3.00000001")
    assert live["known_total"] == sum(g["spot_usdt_valuation"]["known_total"] for g in groups[:2])
    assert live["complete"] is False and live["unknown_rows"] == 1
    assert live["unknown_accounts"] == 1 and live["as_of"] == old
    assert capital["paper"]["known_total"] == Decimal("1000")
    assert spot_usdt_valuation({"rows": []})["known_rows"] == 0


@pytest.mark.django_db
def test_usdt_capital_independent_of_display_currency_and_stale_quote(django_user_model):
    user = django_user_model.objects.create_user(username="capital33", base_currency="USD")
    trade = paper_trade(user)
    account = UserExchangeAccount.objects.select_related("exchange").get(pk=trade.account_id)
    quote(trade.market)
    cards, _ = balances_for([account], "USD")
    usdt = next(r for r in cards[0]["rows"] if r["asset"] == "USDT")
    assert usdt["usdt_rate"]["price"] == Decimal("1")
    assert usdt["usdt_free_value"] == usdt["free"]
    asset = next(r for r in cards[0]["rows"] if r["asset"] == "BTC")
    assert asset["usdt_free_value"] == asset["free"] * Decimal("65000")
    assert asset["usdt_locked_value"] == asset["locked"] * Decimal("65000")
    quote(trade.market, age=40)
    cards, _ = balances_for([account], "USD")
    assert spot_usdt_valuation(cards[0])["complete"] is False
    assert next(r for r in cards[0]["rows"] if r["asset"] == "BTC")["usdt_rate"] is None
    BalanceSnapshot.objects.filter(exchange_account=account).update(
        captured_at=timezone.now() - timedelta(hours=1)
    )
    cards, _ = balances_for([account], "USD")
    assert spot_usdt_valuation(cards[0])["known_rows"] == 0


@pytest.mark.django_db
def test_workspace_routes_and_owner_scoped_capital(client, django_user_model):
    owner = django_user_model.objects.create_user(username="workspace33")
    other = django_user_model.objects.create_user(username="other33")
    paper_trade(other)
    client.force_login(owner)
    redirect = client.get(reverse("portfolio-compat"))
    assert redirect.status_code == 302
    assert redirect["Location"] == reverse("app-shell") + "#/overview"
    body = client.get(reverse("app-shell")).content.decode()
    assert "data-shell-nav-toggle" in body and 'aria-controls="cs-sidebar"' in body
    assert "data-shell-theme" in body and "data-overview-capital" in body
    assert "data-overview-capital-free" in body and "data-overview-capital-locked" in body
    assert body.count("data-shell-market=") == 6
    data = client.get(reverse("api-dashboard")).json()
    assert data["capital_usdt"] == {}
    assert data["accounts"] == []
