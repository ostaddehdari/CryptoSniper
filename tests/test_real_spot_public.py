import json

import pytest
from apps.tradeplans.forms import ManualTradeForm
from django.test import override_settings
from django.urls import reverse
from test_stages09_exits import paper_trade


@pytest.mark.django_db
def test_real_spot_public_routes_preserve_but_hide_simulation(client, django_user_model):
    user = django_user_model.objects.create_user(username="real-spot-public")
    trade = paper_trade(user)
    client.force_login(user)
    with override_settings(REAL_SPOT_ONLY=True):
        accounts = client.get(reverse("api-exchanges")).json()
        assert accounts["accounts"] == []
        assert not any(row["code"] == "simulator" for row in accounts["exchanges"])
        assert not ManualTradeForm(user).fields["account"].queryset.exists()
        response = client.get(reverse("api-exchange-account", args=[trade.account_id]))
        assert response.status_code == 404
        assert client.get(reverse("api-paper-trades")).status_code == 404
        assert client.get(reverse("paper-trade-detail", args=[trade.pk])).status_code == 404
        assert client.get(reverse("api-stage24-trades")).json()["trades"] == []
        assert client.get(reverse("api-open-cards")).json()["cards"] == []
        result = client.post(
            reverse("api-stage24-trades-archive"),
            data=json.dumps({"kind": "paper", "id": trade.pk}),
            content_type="application/json",
        )
        assert result.status_code == 400
        page = client.get(reverse("app-shell"))
        assert b"data-real-spot-review" in page.content
        assert b"data-overview-paper-capital" not in page.content
    trade.refresh_from_db()
    assert trade.archived_at is None
    assert client.get(reverse("api-paper-trades")).status_code == 200
