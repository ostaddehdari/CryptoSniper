"""USDT presentation helpers; no changes to stored or computed values."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

from django import template

register = template.Library()


@register.filter
def money_display(value, currency):
    if value is None or value == "":
        return "—"
    if currency != "USDT":
        return value
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or abs(amount.adjusted()) > 100:
            return "—"
        with localcontext() as ctx:
            ctx.prec = max(32, len(amount.as_tuple().digits) + 2, amount.adjusted() + 3)
            return format(amount.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP), "f")
    except (InvalidOperation, ValueError, TypeError):
        return "—"


@register.filter
def common_currency(rows):
    """Only label a total if every displayed row has the same known currency."""
    currencies = {row.currency for row in rows}
    return next(iter(currencies)) if len(currencies) == 1 else ""
