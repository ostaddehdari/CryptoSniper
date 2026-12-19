(() => {
  "use strict";
  function init(scope = document) {
    for (const root of scope.querySelectorAll("[data-external-chart-url]")) {
      if (root.dataset.chartReady) continue;
      root.dataset.chartReady = "1";
      const canvas = root.querySelector("canvas"), status = root.querySelector("[data-chart-status]");
      const interval = root.querySelector("[data-chart-interval]");
      if (!canvas || !status || !interval) continue;
      let requestId = 0;
      async function refresh() {
        const current = ++requestId;
        const url = new URL(root.dataset.externalChartUrl, window.location.origin);
        url.searchParams.set("market", root.dataset.marketId);
        if (root.dataset.observationId) url.searchParams.set("external", root.dataset.observationId);
        if (root.dataset.tradeId) url.searchParams.set("trade", root.dataset.tradeId);
        url.searchParams.set("interval", interval.value);
        url.searchParams.set("bars", "300");
        status.textContent = "در حال دریافت نمودار صرافی…";
        try {
          const response = await fetch(url, {headers: {Accept: "application/json"}});
          if (!response.ok) throw new Error("chart_unavailable");
          const payload = await response.json();
          if (current === requestId && root.isConnected) {
            window.CryptoSniperChart.render(canvas, status, payload);
            window.CryptoSniperChart.setHistoryLoader(canvas, async before => {
              const older=new URL(url);older.searchParams.set("before",before);
              const result=await fetch(older,{headers:{Accept:"application/json"}});
              if(!result.ok)throw new Error("history_unavailable");
              return result.json();
            });
          }
        } catch (_) {
          if (current === requestId && root.isConnected) status.textContent = "کندل این جفت‌ارز اکنون در دسترس نیست.";
        }
      }
      interval.addEventListener("change", () => {window.CryptoSniperChart.reset(canvas,status);refresh();});
      refresh();
      const timer = window.setInterval(() => {
        if (!root.isConnected) { window.clearInterval(timer); return; }
        if (!document.hidden) refresh();
      }, 10000);
    }
  }
  window.CryptoSniperExternalCharts = Object.freeze({init});
  init();
})();
