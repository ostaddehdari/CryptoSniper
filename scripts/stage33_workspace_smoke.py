"""Focused browser test using the real Django template and isolated read-only fixtures."""

import mimetypes
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import django
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")
django.setup()

from apps.exchanges.models import Exchange, UserExchangeAccount  # noqa: E402
from apps.exchanges.security import set_account_credentials  # noqa: E402
from apps.exchanges.services import sync_exchange_account  # noqa: E402
from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.contrib.staticfiles import finders  # noqa: E402
from django.test import Client  # noqa: E402
from django.urls import reverse  # noqa: E402


def run():
    user, _ = get_user_model().objects.get_or_create(username="stage33-ui-fixture")
    client = Client()
    client.force_login(user)
    rendered = client.get(reverse("app-shell")).content.decode()
    exchange = Exchange.objects.get(code="simulator")
    account, _ = UserExchangeAccount.objects.get_or_create(
        owner=user,
        exchange=exchange,
        label="Stage33 directory fixture",
        defaults={"environment": "paper"},
    )
    set_account_credentials(account, {})
    account.save()
    sync_exchange_account(account)
    directory_html = client.get(reverse("watchlists")).content.decode()
    calls = 0
    fx = {"failure": False, "rise": False}

    with sync_playwright() as browser_api:
        browser = browser_api.chromium.launch()
        page = browser.new_page(
            viewport={"width": 1440, "height": 950}, reduced_motion="no-preference"
        )

        def respond(route):
            nonlocal calls
            path = urlsplit(route.request.url).path
            if path.endswith("/app/"):
                return route.fulfill(content_type="text/html", body=rendered)
            if path.endswith("/watchlist/"):
                return route.fulfill(content_type="text/html", body=directory_html)
            if path.endswith("/markets/quotes/"):
                ids = parse_qs(urlsplit(route.request.url).query).get("market", [])
                return route.fulfill(
                    json={
                        "markets": [
                            {
                                "market_id": int(item),
                                "quote": {
                                    "price": item,
                                    "source": "simulator",
                                    "stale": False,
                                    "change_percent": item,
                                    "change_basis": "previous_observation",
                                },
                            }
                            for item in ids
                        ]
                    }
                )
            if "/static/" in path:
                rel = path.split("/static/", 1)[1]
                file = Path(settings.STATIC_ROOT) / rel
                if not file.is_file():
                    found = finders.find(rel)
                    if not found:
                        return route.fulfill(status=404)
                    file = Path(found)
                return route.fulfill(
                    body=file.read_bytes(),
                    content_type=mimetypes.guess_type(file)[0] or "application/octet-stream",
                )
            if "header-ticker" in path:
                calls += 1
                if fx["failure"]:
                    return route.fulfill(status=503, json={"error": "fixture"})
                pairs = {}
                for i, provider in enumerate(("nobitex", "bitunix", "lbank")):
                    pairs[provider] = {
                        "BTC/USDT": {
                            "provider": provider,
                            "price": str(65000 + i * 100 + int(fx["rise"])),
                            "stale": False,
                            "observed_at": "2026-01-01T00:00:00Z",
                            "change_percent": "0.1",
                        },
                        "ETH/USDT": {
                            "provider": provider,
                            "price": str(3500 + i * 100 - int(fx["rise"])),
                            "stale": provider == "lbank",
                            "observed_at": "2026-01-01T00:00:00Z",
                            "change_percent": "-0.1",
                        },
                    }
                return route.fulfill(
                    json={
                        "markets": pairs,
                        "toman": {"price": "90000", "provider": "nobitex", "stale": False},
                        "stale": True,
                    }
                )
            if "open-cards" in path:
                query = parse_qs(urlsplit(route.request.url).query)
                account = query.get("account", [""])[0]
                cards = [
                    {
                        "key": "paper:1",
                        "kind": "paper",
                        "category": "paper_position",
                        "symbol": "BTC/USDT",
                        "account_label": "Fixture One",
                        "exchange": "paper",
                        "unit": "USDT",
                        "gross_pnl": "2.36638138",
                        "gross_pnl_percent": "2.2",
                        "sparkline": {
                            "interval": "1m",
                            "fresh_last": True,
                            "points": [
                                {"time": "2026-01-01T00:00:00Z", "price": "100"},
                                {"time": "2026-01-01T00:01:00Z", "price": "101"},
                            ],
                            "markers": [
                                {"time": "2026-01-01T00:01:00Z", "price": "101", "slot": 1}
                            ],
                        },
                    }
                ]
                return route.fulfill(json={"cards": [] if account == "2" else cards})
            if "/api/v1/dashboard/" in path:
                return route.fulfill(
                    json={
                        "open_trades": 0,
                        "active_signals": 0,
                        "capital_usdt": {
                            "live": {
                                "known_rows": 2,
                                "known_total": "2.36638138",
                                "known_free": "1.36638138",
                                "known_locked": "1",
                                "complete": False,
                                "unknown_accounts": 1,
                                "as_of": "2026-01-01T00:00:00Z",
                            },
                            "paper": {
                                "known_rows": 1,
                                "known_total": "10000",
                                "complete": True,
                            },
                        },
                        "live_usdt_total_known": "1.36638138",
                        "live_usdt_unknown": 0,
                        "accounts": [
                            {
                                "id": 1,
                                "label": "Fixture One",
                                "exchange": "paper",
                                "environment": "paper",
                                "connection_status": "connected",
                                "spot_free_usdt": "2.36638138",
                                "spot_usdt_valuation": {
                                    "known_rows": 1,
                                    "known_total": "2.36638138",
                                    "complete": True,
                                    "as_of": "2026-01-01T00:00:00Z",
                                },
                            },
                            {
                                "id": 2,
                                "label": "Fixture Two",
                                "exchange": "lbank",
                                "environment": "live",
                                "connection_status": "restricted",
                                "spot_free_usdt": None,
                            },
                        ],
                    }
                )
            return route.fulfill(status=404)

        page.route("http://stage33.test/**", respond)
        page.goto("http://stage33.test/app/#/overview")
        page.locator("[data-overview-capital]").wait_for()
        page.wait_for_function(
            "document.querySelector('[data-overview-capital]').textContent === '2.4 USDT'"
        )
        card = page.locator('[data-card-key="paper:1"]')
        card.wait_for()
        assert "2.4 USDT" in card.inner_text()
        assert card.locator("svg circle").count() == 2
        assert page.evaluate("window.gsap.version") == "3.13.0"
        card.evaluate("el => window.originalCard = el")
        page.wait_for_timeout(2300)
        assert card.evaluate("el => el === window.originalCard")
        page.locator("[data-overview-account-filter]").select_option("2")
        page.wait_for_function(
            "document.querySelector('[data-overview-trade-cards]').textContent.includes('ثبت نشده')"
        )
        page.locator("[data-overview-account-filter]").select_option("")
        card.wait_for()
        page.locator("[data-overview-compact-accounts]").locator("xpath=..").evaluate(
            "el => el.open = true"
        )
        assert "2.4 USDT" in page.locator('[data-overview-account="1"]').inner_text()
        assert "نامعلوم" in page.locator('[data-overview-account="2"]').inner_text()
        page.locator('[data-overview-account="2"]').click()
        assert page.locator("[data-overview-account-filter]").input_value() == "2"
        page.locator("[data-overview-account-filter]").select_option("")
        card.wait_for()
        assert page.locator("[data-overview-capital-free]").inner_text() == "1.4 USDT"
        assert page.locator("[data-overview-capital-locked]").inner_text() == "1.0 USDT"
        assert "پوشش ناقص" in page.locator("[data-overview-capital-status]").inner_text()
        assert "10,000.0 USDT" in page.locator("[data-overview-paper-capital]").inner_text()
        assert page.locator("[data-shell-market]").count() == 6
        page.wait_for_function("document.querySelector('[data-shell-market]').textContent !== '—'")
        assert page.locator('[data-shell-market="bitunix:BTC/USDT"]').inner_text() == "65,100"
        assert page.locator('[data-shell-market="lbank:ETH/USDT"]').evaluate(
            "el => el.classList.contains('s32-quote-stale')"
        )
        assert page.locator("[data-shell-usdt-toman]").inner_text() == "90,000"
        assert page.locator("[data-provider-freshness]").count() == 3
        for provider, expected in (("nobitex", "true"), ("bitunix", "true"), ("lbank", "false")):
            indicator = page.locator(f'[data-provider-freshness="{provider}"]')
            assert indicator.get_attribute("data-fresh") == expected
        page.locator('[data-provider-freshness="lbank"]').click()
        assert page.locator('[data-shell-route="overview"]').get_attribute("aria-current") == "page"
        assert page.locator("html").get_attribute("data-theme") == "light"
        # Real chart front-end with bounded, ordered OHLCV fixture candles.
        page.evaluate(
            """() => {
                const panel=document.createElement('article');
                panel.id='chart33-fixture';panel.className='s24-panel s24-chart-panel';
                panel.innerHTML='<div class="s24-chart-wrap"><canvas></canvas></div><p></p>';
                document.querySelector('.s24-workspace').append(panel);
                const canvas=panel.querySelector('canvas'),status=panel.querySelector('p');
                const rows=Array.from({length:300},(_,i)=>({
                    time:1767225600+i*60,open:100+i/10,high:101+i/10,
                    low:99+i/10,close:100.5+i/10,volume:i+1
                }));
                window.chartFixture={canvas,status,payload:{
                    market:{id:99,symbol:'BTC/USDT',price_unit:'USDT'},
                    interval:'1m',candles:rows,overlay:{levels:[
                        {kind:'entry',label:'Entry',price:101},
                        {kind:'tp4',label:'TP4',price:145},
                        {kind:'sl',label:'SL',price:95}
                    ]}
                }};
                const f=window.chartFixture;
                window.CryptoSniperChart.render(f.canvas,f.status,f.payload);
                window.CryptoSniperChart.setHistoryLoader(f.canvas,async before=>({
                    candles:[{time:before-60,open:100,high:101,low:99,close:100,volume:1}]
                }));
            }"""
        )
        chart = page.locator("#chart33-fixture")
        chart.scroll_into_view_if_needed()
        page.wait_for_function(
            "document.querySelector('#chart33-fixture p').textContent.includes('300')"
        )
        chart.get_by_role("button", name="قدیمی‌تر").click()
        canvas = chart.locator("canvas")
        canvas.hover(position={"x": 40, "y": 45})
        page.wait_for_function(
            "document.querySelector('#chart33-fixture output').textContent.includes(' | O ')"
        )
        anchor = chart.locator("output").inner_text()
        page.evaluate(
            """() => {
                const f=window.chartFixture,previous=f.payload.candles.at(-1);
                f.payload.candles=[{...previous,time:previous.time+60}];
                window.CryptoSniperChart.render(f.canvas,f.status,f.payload);
            }"""
        )
        page.wait_for_function(
            "document.querySelector('#chart33-fixture p').textContent.includes('301')"
        )
        assert chart.locator("output").inner_text() == anchor
        chart.get_by_role("button", name="دریافت تاریخچه قبل").click()
        page.wait_for_function(
            "document.querySelector('#chart33-fixture p').textContent.includes('302')"
        )
        chart.get_by_role("button", name="تمام‌صفحه").click()
        page.wait_for_function("document.fullscreenElement?.id === 'chart33-fixture'")
        chart.get_by_role("button", name="خروج از تمام‌صفحه").click()
        page.wait_for_function("!document.fullscreenElement")
        page.evaluate(
            """() => {
                window.CryptoSniperChart.destroy(window.chartFixture.canvas);
                document.querySelector('#chart33-fixture').remove();
            }"""
        )

        def contrast():
            return page.evaluate(
                """() => {
                    function lum(c) {
                      const n = c.match(/[\\d.]+/g).map(Number).slice(0,3).map(x => {
                        x /= 255; return x <= .04045 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4;
                      });
                      return .2126*n[0]+.7152*n[1]+.0722*n[2];
                    }
                    const card = document.querySelector('.s24-ticker');
                    const a = lum(getComputedStyle(card.querySelector('span')).color);
                    const b = lum(getComputedStyle(card).backgroundColor);
                    return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
                }"""
            )

        assert contrast() >= 4.5
        page.locator("[data-shell-theme]").click()
        assert page.locator("html").get_attribute("data-theme") == "dark"
        assert contrast() >= 4.5
        page.locator("[data-shell-nav-toggle]").click()
        assert page.locator("[data-shell-nav-toggle]").get_attribute("aria-expanded") == "false"
        assert page.locator(".s33-nav-label").first.is_hidden()
        page.reload()
        assert page.locator("html").get_attribute("data-theme") == "dark"
        assert page.locator("[data-shell-nav-toggle]").get_attribute("aria-expanded") == "false"
        page.locator("[data-shell-nav-toggle]").click()
        assert page.locator(".s33-nav-label").first.is_visible()
        page.locator("[data-shell-theme]").click()
        assert page.locator("html").get_attribute("data-theme") == "light"
        for width in (375, 768, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            geometry_ok = page.evaluate(
                """() => {
                    const aside = document.querySelector('.s24-sidebar').getBoundingClientRect();
                    const main = document.querySelector('.s24-workspace').getBoundingClientRect();
                    if (innerWidth <= 760) {
                        return Math.abs(aside.width - innerWidth) <= 1 &&
                            Math.abs(main.width - innerWidth) <= 1;
                    }
                    return Math.abs(aside.width - 232) <= 1 &&
                        Math.abs(aside.left - main.right) <= 1;
                }"""
            )
            assert geometry_ok, width
        # Paper details can contain full precision quantities and unbroken event IDs.
        page.set_viewport_size({"width": 375, "height": 900})
        page.evaluate(
            """() => {
                const grid = document.createElement('section');
                grid.id = 'detail-width-fixture';
                grid.className = 's24-page';
                grid.innerHTML = '<div class="s24-grid s24-trades-focus">' +
                    '<article class="s24-panel"><div class="s24-detail-facts">' +
                    '<div class="s24-fact"><strong>' + '1'.repeat(80) + '</strong></div>' +
                    '<div class="s24-fact"><small>' + 'x'.repeat(140) + '</small></div></div>' +
                    '<div class="s24-table-scroll"><table class="s24-table">' +
                    '<tbody><tr><td>Exact quantity</td><td>' + '9'.repeat(60) +
                    '</td></tr></tbody></table></div></article></div>';
                document.querySelector('.s24-workspace').appendChild(grid);
            }"""
        )
        for width in (320, 375):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        page.evaluate("document.querySelector('#detail-width-fixture').remove()")
        page.locator("[data-shell-nav-toggle]").click()
        assert page.locator(".s24-sidebar").is_hidden()
        page.locator("[data-shell-nav-toggle]").click()
        assert page.locator(".s24-sidebar").is_visible()
        page.set_viewport_size({"width": 1440, "height": 950})
        fx["rise"] = True
        page.wait_for_function(
            """() => document.querySelector('[data-shell-market="nobitex:BTC/USDT"]')
              .classList.contains('s33-price-rise')"""
        )
        assert page.locator('[data-shell-market="nobitex:ETH/USDT"]').evaluate(
            "el => el.classList.contains('s33-price-fall')"
        )
        page.emulate_media(reduced_motion="reduce")
        assert page.locator(".s24-nav a").first.evaluate(
            "el => parseFloat(getComputedStyle(el).transitionDuration) <= .001"
        )
        fx["failure"] = True
        page.wait_for_function(
            "document.querySelector('[data-shell-price-status]').textContent.includes('نیست')"
        )
        assert page.locator("[data-shell-market].s32-quote-stale").count() == 6
        assert page.locator('[data-provider-freshness][data-fresh="false"]').count() == 3
        assert calls >= 3
        page.goto("http://stage33.test/watchlist/")
        directory = page.locator("#market-directory")
        assert directory.locator("tr[data-market-id]").count() >= 2
        page.wait_for_function(
            """() => Boolean(document.querySelector("#market-directory tr[data-market-id]")
                ?.dataset.sortPrice)"""
        )
        assert "simulator" in directory.locator(".quote-status").first.inner_text()
        selector = page.locator("[data-market-sort]")
        selector.focus()
        selector.press("End")
        assert selector.input_value() == "change"
        values = directory.locator("tr[data-market-id]").evaluate_all(
            "rows => rows.map(row => Number(row.dataset.sortChange))"
        )
        assert values == sorted(values, reverse=True)
        for width in (375, 768, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        browser.close()
    print("PASS S33 workspace contrast, navigation, mobile, ticker, and capital display")


if __name__ == "__main__":
    run()
