/* Owner-scoped, display-only market lists; never call an exchange from the browser. */
(() => {
  "use strict";
  const watchlist = document.querySelector("#market-watchlist");
  const directory = document.querySelector("#market-directory");
  const views = [watchlist, directory].filter(Boolean).map(table => ({
    table, rows: [...table.querySelectorAll("tr[data-market-id]")],
    snapshots: new Map(), controller: null, timer: null, delay: 2000
  })).filter(view => view.rows.length);
  if (!views.length) return;
  const favorites = views.find(view => view.table === watchlist);
  const discover = views.find(view => view.table === directory);
  let selected = favorites?.rows[0]?.dataset.marketId;
  let stopped = false;
  const title = document.querySelector("[data-selected-market]");
  const price = document.querySelector("[data-selected-price]");
  const freshness = document.querySelector("[data-selected-freshness]");
  const sort = document.querySelector("[data-market-sort]");
  const numeric = value => value !== undefined && value !== null && value !== "" &&
    Number.isFinite(Number(value)) ? Number(value) : null;
  function validQuote(item) {
    const quote = item?.quote;
    return quote && numeric(quote.price) > 0 ? quote : null;
  }
  function renderSelected() {
    const row = favorites?.snapshots.get(selected);
    if (!title || !price || !freshness) return;
    const quote = validQuote(row);
    title.textContent = row ? row.exchange + " · " + row.symbol : "بازار انتخاب‌شده";
    price.textContent = quote ? quote.price + " " + (row.price_unit || "") : "—";
    freshness.textContent = !quote ? "ناموجود" : (quote.stale ? "قدیمی" : "تازه") +
      " · " + (quote.source || "منبع نامعلوم") + " · " + (quote.observed_at || "");
  }
  function renderRow(row, item) {
    const cell = row.querySelector(".quote-price"), status = row.querySelector(".quote-status");
    const delta = row.querySelector(".quote-change");
    if (!cell || !status) return;
    const quote = validQuote(item);
    cell.textContent = quote ? quote.price : "—";
    status.textContent = !quote ? "ناموجود" : (quote.stale ? "قدیمی" : "تازه") +
      " · " + (quote.source || "منبع نامعلوم");
    status.title = quote?.observed_at || "";
    status.classList.toggle("is-stale", !!quote?.stale);
    status.classList.toggle("is-unavailable", !quote);
    const change = quote && !quote.stale && quote.change_basis === "previous_observation"
      ? numeric(quote.change_percent) : null;
    if (delta) delta.textContent = change === null ? "—" : (change > 0 ? "+" : "") + change.toFixed(2) + "%";
    row.dataset.sortPrice = quote && !quote.stale ? quote.price : "";
    row.dataset.sortChange = change === null ? "" : String(change);
  }
  function sortRows() {
    if (!discover || !sort) return;
    const mode = sort.value;
    const ordered = [...discover.rows].sort((a, b) => {
      if (mode === "price") {
        const group = a.dataset.quoteUnit.localeCompare(b.dataset.quoteUnit);
        if (group) return group; // Never compare values in different quote currencies.
      }
      if (mode === "price" || mode === "change") {
        const x = numeric(mode === "price" ? a.dataset.sortPrice : a.dataset.sortChange);
        const y = numeric(mode === "price" ? b.dataset.sortPrice : b.dataset.sortChange);
        if (x !== y) return x === null ? 1 : y === null ? -1 : y - x;
      }
      return a.cells[0].textContent.trim().localeCompare(b.cells[0].textContent.trim());
    });
    const body = discover.table.tBodies[0];
    // Avoid detach/reinsert on every poll: preserve focused controls and stable nodes.
    if (ordered.some((row, index) => body.rows[index] !== row)) {
      ordered.forEach((row, index) => {
        if (body.rows[index] !== row) body.insertBefore(row, body.rows[index] || null);
      });
    }
  }
  sort?.addEventListener("change", sortRows);
  watchlist?.addEventListener("click", event => {
    const button = event.target.closest("[data-select-market]");
    if (!button) return;
    selected = button.dataset.selectMarket;
    renderSelected();
  });
  function schedule(view) {
    clearTimeout(view.timer);
    if (!stopped && !document.hidden) view.timer = setTimeout(() => poll(view), view.delay);
  }
  async function poll(view) {
    if (stopped || document.hidden || view.controller) return;
    const controller = new AbortController();
    view.controller = controller;
    try {
      const url = new URL(view.table.dataset.quotesUrl, location.href);
      if (view === discover) view.rows.forEach(row => url.searchParams.append("market", row.dataset.marketId));
      const response = await fetch(url, {credentials:"same-origin",cache:"no-store",
        headers:{Accept:"application/json"}, signal:controller.signal});
      if (!response.ok) throw new Error("feed status");
      const payload = await response.json();
      const items = view === favorites ? payload.items : payload.markets;
      if (!Array.isArray(items)) throw new Error("invalid feed");
      if (controller.signal.aborted || stopped || document.hidden) return;
      view.snapshots.clear();
      items.forEach(item => view.snapshots.set(String(item.market_id), item));
      view.rows.forEach(row => renderRow(row, view.snapshots.get(row.dataset.marketId)));
      if (view === favorites) renderSelected();
      else sortRows();
      view.delay = 2000;
    } catch (_) {
      if (controller.signal.aborted) return;
      view.rows.forEach(row => {
        const state = row.querySelector(".quote-status");
        if (state) { state.textContent = "ارتباط قطع است · داده قدیمی"; state.classList.add("is-stale"); }
        const change = row.querySelector(".quote-change");
        if (change) change.textContent = "—";
        row.dataset.sortPrice = "";
        row.dataset.sortChange = "";
      });
      if (view === favorites && freshness) freshness.textContent = "ارتباط قطع است · قیمت قبلی قدیمی است";
      view.delay = Math.min(view.delay * 2, 60000);
    } finally {
      if (view.controller === controller) view.controller = null;
      schedule(view);
    }
  }
  function pause() {
    views.forEach(view => {
      clearTimeout(view.timer);
      view.controller?.abort();
      view.snapshots.clear();
      view.rows.forEach(row => renderRow(row, null));
    });
    renderSelected();
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) pause();
    else views.forEach(view => { clearTimeout(view.timer); void poll(view); });
  });
  window.addEventListener("pagehide", () => { stopped = true; pause(); });
  window.addEventListener("pageshow", () => {
    if (stopped) { stopped = false; views.forEach(view => void poll(view)); }
  });
  views.forEach(view => void poll(view));
})();
