"""Read-only browser regression for the shared S31-W06 chart renderer."""

import os
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def main():
    with sync_playwright() as playwright:
        options = {"headless": True}
        if os.environ.get("CHROMIUM_EXECUTABLE"):
            options["executable_path"] = os.environ["CHROMIUM_EXECUTABLE"]
        browser = playwright.chromium.launch(**options)
        for width in (375, 1280):
            page = browser.new_page(viewport={"width": width, "height": 720})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
            page.set_content(
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<canvas style="width:100%;height:290px"></canvas><p id="status"></p>'
            )
            page.add_script_tag(path=str(ROOT / "backend/static/js/spot-chart.js"))
            page.evaluate(
                """() => {
                const rows=Array.from({length:300},(_,i)=>({time:1700000000+i*300,
                   open:.00001,high:.000012,low:.000009,close:.000011,volume:i}));
                const canvas=document.querySelector('canvas');
                const status=document.querySelector('#status');
                const p={market:{id:1,symbol:'TEST/USDT',exchange:'bitunix',price_unit:'USDT'},
                   interval:'5m',candles:rows,quote:{price:'.000011'},overlay:{levels:[
                   {kind:'entry',label:'Entry',price:.00001},
                   {kind:'tp4',label:'TP4',price:10000},{kind:'sl',label:'SL',price:.000008}]}};
                window.CryptoSniperChart.render(canvas,status,p);
                window.CryptoSniperChart.setHistoryLoader(canvas, async before=>({candles:[
                    {...rows[0],time:before-300}]}));
                const b=window.CryptoSniperChart.bounds(rows);
                if (!(b[0]>=0&&b[1]<.00002)) throw new Error('incorrect scale');
                }"""
            )
            page.get_by_role("button", name="زوم +", exact=True).click()
            page.get_by_role("button", name="نمای کامل", exact=True).click()
            page.locator("canvas").hover(position={"x": 30, "y": 50})
            assert "O " in page.locator("output").inner_text()
            page.get_by_role("button", name="دریافت تاریخچه قبل", exact=True).click()
            page.wait_for_function("document.querySelector('#status').textContent.includes('301')")
            page.evaluate(
                """() => window.CryptoSniperChart.render(document.querySelector('canvas'),
                 document.querySelector('#status'),{market:{id:2,symbol:'OTHER/USDT',
                 exchange:'weex'},interval:'1m',candles:[],history:{error:'http_403'}})"""
            )
            assert "کندل در دسترس نیست" in page.locator("#status").inner_text()
            assert "OTHER/USDT" in page.locator("#status").inner_text()
            assert not errors, errors
            page.close()
            print(f"PASS chart interaction at width {width}")
        browser.close()


if __name__ == "__main__":
    main()
