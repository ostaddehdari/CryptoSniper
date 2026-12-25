from decimal import Decimal
from types import SimpleNamespace

from apps.core.templatetags.money_display import common_currency, money_display


def test_usdt_amount_is_display_only():
    amount = Decimal("2.36638138")
    assert money_display(amount, "USDT") == "2.4"
    assert amount == Decimal("2.36638138")
    assert money_display("10", "USDT") == "10.0"
    assert money_display("-2.35", "USDT") == "-2.4"
    assert money_display("0.000001", "USDT") == "0.0"
    assert money_display(None, "USDT") == "—"
    assert money_display("NaN", "USDT") == "—"
    assert money_display(amount, "BTC") == amount


def test_report_total_requires_one_currency():
    usdt = SimpleNamespace(currency="USDT")
    assert common_currency([usdt, usdt]) == "USDT"
    assert common_currency([usdt, SimpleNamespace(currency="IRT")]) == ""
    assert common_currency([]) == ""
