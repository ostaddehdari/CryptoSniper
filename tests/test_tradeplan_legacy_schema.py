"""Reproduce an upgraded PostgreSQL schema and the Nobitex Market draft error."""

import importlib

import pytest
from apps.tradeplans.models import TradePlan
from django.apps import apps
from django.db import connection
from django.urls import reverse
from test_live_market_w07 import _live_account
from test_tradeplans_stage05 import payload

migration = importlib.import_module("apps.tradeplans.migrations.0006_legacy_percentage_trigger")
order_migration = importlib.import_module("apps.tradeplans.migrations.0007_legacy_order_type")


@pytest.mark.django_db
def test_market_draft_on_legacy_percentage_trigger(client, django_user_model, monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL legacy schema regression")
    owner = django_user_model.objects.create_user(username="legacy-trigger-owner")
    account, market = _live_account(owner)
    client.force_login(owner)
    monkeypatch.setattr(
        "apps.marketdata.feeds.get_quote",
        lambda market: {"price": "65000", "stale": False, "age_seconds": 1},
    )
    url = reverse("api-manual-create")

    def draft():
        return client.post(
            url,
            payload(
                account,
                market,
                entry_mode="market",
                tp2="72000",
                trailing_sl=True,
                percentage_trailing=True,
                trailing_trigger="tp2",
            ),
            content_type="application/json",
        )

    # Fresh database: repair is a no-op, and the current model saves a draft.
    with connection.schema_editor(atomic=False) as editor:
        migration.repair_legacy_trigger(apps, editor)
        order_migration.repair_legacy_order_type(apps, editor)
    previous = draft()
    assert previous.status_code == 201, previous.content
    previous_id = previous.json()["plan"]["id"]
    with connection.cursor() as cursor:
        # Flush deferred foreign-key trigger events before the fixture DDL.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(
            "ALTER TABLE tradeplans_tradeplan ADD COLUMN "
            "percentage_trigger varchar(3) NOT NULL DEFAULT 'tp3'"
        )
        cursor.execute(
            "ALTER TABLE tradeplans_tradeplan ALTER COLUMN percentage_trigger DROP DEFAULT"
        )
        cursor.execute(
            "ALTER TABLE tradeplans_tradeplan ADD COLUMN "
            "order_type varchar(8) NOT NULL DEFAULT 'limit'"
        )
        cursor.execute("ALTER TABLE tradeplans_tradeplan ALTER COLUMN order_type DROP DEFAULT")
    # Old databases reject INSERT because the current model omits the legacy field.
    denied = draft()
    assert denied.status_code == 503
    assert denied.json()["code"] == "draft_storage_error"
    assert b"percentage_trigger" not in denied.content
    assert b"Failing row" not in denied.content
    # The first repair alone must not conceal the second legacy fault.
    with connection.schema_editor(atomic=False) as editor:
        migration.repair_legacy_trigger(apps, editor)
        migration.repair_legacy_trigger(apps, editor)
    assert draft().status_code == 503
    with connection.schema_editor(atomic=False) as editor:
        order_migration.repair_legacy_order_type(apps, editor)
        order_migration.repair_legacy_order_type(apps, editor)
    result = draft()
    assert result.status_code == 201, result.content
    plan_id = result.json()["plan"]["id"]
    assert result.json()["plan"]["orders_submitted"] == 0
    assert result.json()["plan"]["snapshot"]["entry_mode"] == "market"
    assert TradePlan.objects.get(pk=plan_id).trailing_trigger == "tp2"
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT percentage_trigger, order_type FROM tradeplans_tradeplan WHERE id = %s",
            [previous_id],
        )
        assert cursor.fetchone() == ("tp3", "limit")
        cursor.execute(
            "SELECT percentage_trigger, order_type FROM tradeplans_tradeplan WHERE id = %s",
            [plan_id],
        )
        assert cursor.fetchone() == (None, None)
        columns = {
            col.name: col.null_ok
            for col in connection.introspection.get_table_description(
                cursor, "tradeplans_tradeplan"
            )
        }
        assert columns["percentage_trigger"] is True
        assert columns["order_type"] is True
        assert columns["trailing_trigger"] is False
