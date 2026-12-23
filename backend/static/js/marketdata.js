/* Owner-scoped shared-cache watchlist polling; no provider or trade writes. */
(() => {
  "use strict";
  const table = document.querySelector("#market-watchlist");
  if (!table) return;
  const rows = [...table.querySelectorAll("tr[data-market-id]")];
  if (!rows.length) return;
  const snapshots = new Map();
  let selected = rows[0].dataset.marketId;
  let delay = 2000, stopped = false, inFlight = false, timer;
  const title = document.querySelector("[data-selected-market]");
  const price = document.querySelector("[data-selected-price]");
  const freshness = document.querySelector("[data-selected-freshness]");
  function renderSelected() {
    const row = snapshots.get(selected);
    if (!title || !price || !freshness) return;
    title.textContent = row ? `${row.exchange} · ${row.symbol}` : "بازار انتخاب‌شده";
    price.textContent = row?.quote?.price ? `${row.quote.price} ${row.price_unit || ""}` : "—";
    freshness.textContent = !row?.quote ? "ناموجود" : row.quote.stale ? "قدیمی" : `تازه · ${row.quote.observed_at || ""}`;
  }
  function renderRow(row, item) {
    const cell = row.querySelector(".quote-price"), status = row.querySelector(".quote-status");
    if (!cell || !status) return;
    const quote = item?.quote;
    cell.textContent = quote?.price ?? "—";
    status.textContent = !quote ? "ناموجود" : quote.stale ? "قدیمی" : "تازه";
    status.classList.toggle("is-stale", !!quote?.stale);
    status.classList.toggle("is-unavailable", !quote);
  }
  table.addEventListener("click", event => {
    const button = event.target.closest("[data-select-market]");
    if (!button) return;
    selected = button.dataset.selectMarket;
    renderSelected();
  });
  async function poll() {
    if (stopped || document.hidden || inFlight) return;
    inFlight = true;
    try {
      const response = await fetch(table.dataset.quotesUrl, {credentials:"same-origin",cache:"no-store",headers:{Accept:"application/json"}});
      if (!response.ok) throw new Error("feed status");
      const payload = await response.json();
      if (!Array.isArray(payload.items)) throw new Error("invalid feed");
      snapshots.clear();
      payload.items.forEach(item => snapshots.set(String(item.market_id), item));
      rows.forEach(row => renderRow(row, snapshots.get(row.dataset.marketId)));
      renderSelected();
      delay = 2000;
    } catch (_) {
      rows.forEach(row => {
        const state = row.querySelector(".quote-status");
        if (state) { state.textContent="ارتباط قطع است"; state.classList.add("is-stale"); }
      });
      if (freshness) freshness.textContent = "ارتباط قطع است · قیمت قبلی قدیمی است";
      delay = Math.min(delay * 2, 60000);
    } finally { inFlight = false; }
  }
  async function loop() {
    await poll();
    if (!stopped) timer = window.setTimeout(loop, delay);
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) void poll(); });
  window.addEventListener("pagehide", () => { stopped = true; window.clearTimeout(timer); }, {once:true});
  void loop();
})();
