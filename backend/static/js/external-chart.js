(() => {
  "use strict";
  const root = document.querySelector("[data-external-chart-url]");
  if (!root) return;
  const canvas = root.querySelector("canvas"), status = root.querySelector("[data-chart-status]");
  const interval = root.querySelector("[data-chart-interval]");
  let requestId = 0;
  async function refresh() {
    const current = ++requestId;
    const url = new URL(root.dataset.externalChartUrl, window.location.origin);
    url.searchParams.set("market", root.dataset.marketId);
    url.searchParams.set("external", root.dataset.observationId);
    url.searchParams.set("interval", interval.value);
    url.searchParams.set("bars", "180");
    status.textContent = "در حال دریافت نمودار صرافی…";
    try {
      const response = await fetch(url, {headers: {Accept: "application/json"}});
      if (!response.ok) throw new Error("chart_unavailable");
      const payload = await response.json();
      if (current === requestId) window.CryptoSniperChart.render(canvas, status, payload);
    } catch (_) {
      if (current === requestId) status.textContent = "کندل این جفت‌ارز اکنون در دسترس نیست.";
    }
  }
  interval.addEventListener("change", refresh);
  refresh();
  window.setInterval(() => { if (!document.hidden) refresh(); }, 30000);
})();
