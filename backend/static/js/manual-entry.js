(() => {
  "use strict";
  const root = document.querySelector("[data-manual-context-url]");
  if (!root) return;
  // Drop legacy unsaved values from this history entry before another user can see them.
  const oldDraftKey = `form:${window.location.pathname}`;
  if (window.history.state && Object.prototype.hasOwnProperty.call(window.history.state, oldDraftKey)) {
    const safeState = {...window.history.state};
    delete safeState[oldDraftKey];
    window.history.replaceState(safeState, "");
  }
  const account = root.querySelector("[name=account]");
  const market = root.querySelector("[name=market]");
  const search = root.querySelector("[data-market-search]");
  const results = root.querySelector("[data-market-results]");
  const hint = root.querySelector("[data-manual-hint]");
  const entry = root.querySelector("[name=entry_price]");
  const mode = root.querySelector("[name=entry_mode]");
  const form = root.querySelector("#manual-entry-form");
  const trailing = root.querySelector("[name=percentage_trailing]");
  const trigger = root.querySelector("[name=trailing_trigger]");
  const trailingDistance = root.querySelector("[name=trailing_distance]");
  const chart = document.querySelector("[data-manual-chart]");
  const chartStatus = document.querySelector("[data-manual-chart-status]");
  const chartInterval = document.querySelector("[data-manual-chart-interval]");
  let chartRequest = 0;
  let contextRequest = 0;
  let chartPayload = null;
  let context = null;
  const fixedLoss = root.querySelector("[data-fixed-loss]");
  const applyFixedLoss = root.querySelector("[data-apply-fixed-loss]");
  const feePreview = root.querySelector("[data-fee-preview]");
  const capital = form?.elements.namedItem("capital");
  if (!account || !market) return;

  const options = [...market.options].filter(o => o.value).map(o => ({
    value: o.value, text: o.textContent.trim(), exchange: o.dataset.exchange || ""
  }));
  const exchangeId = () => account.selectedOptions[0]?.dataset.exchange || "";
  const eligible = () => options.filter(o => !exchangeId() || o.exchange === exchangeId());

  function showDistances() {
    const base = Number(entry?.value);
    const side = form?.elements.namedItem("side")?.value || "long";
    for (const name of ["tp1", "tp2", "tp3", "tp4"]) {
      const output = root.querySelector(`[data-tp-distance="${name}"]`);
      const price = Number(form?.elements.namedItem(name)?.value);
      if (!output) continue;
      if (!base || !Number.isFinite(base) || !price || !Number.isFinite(price)) {
        output.textContent = "فاصله از ورود: —";
      } else {
        const distance = (price - base) / base * 100 * (side === "short" ? -1 : 1);
        output.textContent = `فاصله از ورود: ${new Intl.NumberFormat("fa-IR", {maximumFractionDigits: 3}).format(distance)}٪${distance <= 0 ? " · سمت سود را بررسی کنید" : ""}`;
      }
    }
  }

  function updateTrailing() {
    if (trigger) trigger.disabled = !trailing?.checked;
    if (trailingDistance) trailingDistance.readOnly = !trailing?.checked;
    const note = root.querySelector("[data-trailing-hint]");
    if (note) note.textContent = trailing?.checked ? "Trailing TP پس از هدف انتخاب‌شده فعال می‌شود." : "Trailing TP خاموش است؛ هدف‌ها مطابق سهم تعیین‌شده باقی می‌مانند.";
  }

  function updateMode() {
    const note = root.querySelector("[data-entry-mode-hint]");
    if (note) note.textContent = mode?.value === "market"
      ? "Market: قیمت ورود، برآوردی از قیمت تازه بازار است؛ ارسال سفارش واقعی انجام نمی‌شود."
      : "Limit: قیمت ورود مشخص را وارد کنید؛ این فرم ابتدا پیش‌نویس می‌سازد.";
    if (entry) entry.readOnly = mode?.value === "market";
    if (mode?.value === "market") refresh();
  }

  function renderResults() {
    if (!search || !results) return;
    const query = search.value.trim().toLowerCase();
    results.replaceChildren();
    if (!query) { results.hidden = true; return; }
    const matches = eligible().filter(o => o.text.toLowerCase().includes(query)).slice(0, 12);
    for (const item of matches) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "button button-soft button-full";
      button.style.marginTop = "6px";
      button.textContent = item.text;
      button.addEventListener("click", () => {
        market.value = item.value;
        search.value = item.text;
        results.hidden = true;
        market.dispatchEvent(new Event("change", {bubbles:true}));
      });
      results.append(button);
    }
    if (!matches.length) results.textContent = "بازار قابل معامله‌ای پیدا نشد.";
    results.hidden = false;
  }

  function updateMarkets() {
    const current = market.value;
    const rows = eligible();
    market.replaceChildren(new Option("انتخاب بازار", ""));
    for (const item of rows) {
      const option = new Option(item.text, item.value);
      option.dataset.exchange = item.exchange;
      market.add(option);
    }
    market.value = rows.some(o => o.value === current) ? current : "";
    if (!market.value && search) search.value = "";
    renderResults();
  }

  function drawChart(payload) {
    chartPayload = payload;
    const levels = [["Entry", entry?.value, "entry"], ["SL", form?.elements.namedItem("stop_loss")?.value, "sl"],
      ...["tp1", "tp2", "tp3", "tp4"].map(name => [name.toUpperCase(), form?.elements.namedItem(name)?.value, "tp"])]
      .filter(([, value]) => Number.isFinite(Number(value)) && Number(value) > 0)
      .map(([label, price, kind]) => ({label, price, kind}));
    window.CryptoSniperChart?.render(chart, chartStatus, payload, levels);
  }

  function previewFees() {
    if (!feePreview) return;
    const price = Number(entry?.value), stop = Number(form?.elements.namedItem("stop_loss")?.value);
    const cash = Number(capital?.value), fee = Number(context?.market?.taker_fee);
    const step = Number(context?.market?.lot_step);
    if (!Number.isFinite(price) || price <= 0 || !Number.isFinite(stop) || stop <= 0 ||
        context?.market?.taker_fee == null || !Number.isFinite(fee) || fee < 0 || !Number.isFinite(step) || step <= 0 ||
        !Number.isFinite(cash) || cash <= 0) {
      feePreview.textContent = "برای برآورد کارمزد و حجم، قیمت ورود، SL، سرمایه و بازار با نرخ کارمزد معلوم لازم است.";
      return;
    }
    const leverage = Number(form?.elements.namedItem("leverage")?.value) || 1;
    const units = Math.floor((cash / (1 / leverage + fee) / price) / step) * step;
    const entryFee = units * price * fee;
    const exitFee = units * stop * fee;
    const loss = units * Math.abs(price - stop) + entryFee + exitFee;
    const fmt = new Intl.NumberFormat("fa-IR", {maximumFractionDigits: 8});
    const money = value => context?.balance?.asset === "USDT" ? window.CryptoSniperMoney.usdt(value, "fa-IR") : fmt.format(value);
    const stale = context?.balance?.stale ? " · موجودی قدیمی؛ همگام‌سازی لازم است" : "";
    feePreview.textContent = `حجم تقریبی ${fmt.format(units)} · کارمزد ورود ${money(entryFee)} · خروج در SL ${money(exitFee)} · زیان در SL حدود ${money(loss)} ${context?.balance?.asset || ""}${stale}. مبلغ قطعی و گام بازار در پیش‌نمایش سرور محاسبه می‌شود.`;
  }

  function setCapitalForLoss() {
    const loss = Number(fixedLoss?.value), price = Number(entry?.value);
    const stop = Number(form?.elements.namedItem("stop_loss")?.value);
    const fee = Number(context?.market?.taker_fee);
    if (!capital || !Number.isFinite(loss) || loss <= 0 || !Number.isFinite(price) || price <= 0 ||
        !Number.isFinite(stop) || stop <= 0 || !Number.isFinite(fee) || fee < 0 ||
        context?.market?.taker_fee == null || context?.balance?.stale || !context?.balance) {
      feePreview.textContent = "برای محاسبه زیان، قیمت و موجودی تازه و نرخ کارمزد معلوم لازم است.";
      return;
    }
    const leverage = Number(form?.elements.namedItem("leverage")?.value) || 1;
    const riskPerNotional = Math.abs(price - stop) / price + fee * (1 + stop / price);
    if (riskPerNotional <= 0) return;
    const estimatedCapital = Math.floor(loss * (1 / leverage + fee) / riskPerNotional);
    if (!Number.isSafeInteger(estimatedCapital) || estimatedCapital < 1 ||
        estimatedCapital > Number(context.balance.free)) {
      feePreview.textContent = "حد زیان با موجودی آزاد یا حداقل سرمایهٔ این فرم سازگار نیست.";
      return;
    }
    capital.value = String(estimatedCapital);
    previewFees();
  }

  async function refreshChart() {
    if (!chart || !chartStatus) return;
    const requestId = ++chartRequest;
    if (!market.value) {
      chartPayload = null;
      const ctx = chart.getContext("2d");
      ctx.clearRect(0, 0, chart.width, chart.height);
      chartStatus.textContent = "برای نمایش نمودار، بازار را انتخاب کنید.";
      return;
    }
    chartStatus.textContent = "در حال دریافت نمودار…";
    try {
      const url = new URL(root.dataset.chartUrl, window.location.origin);
      url.searchParams.set("market", market.value);
      url.searchParams.set("interval", chartInterval?.value || "5m");
      url.searchParams.set("bars", "300");
      const response = await fetch(url, {headers: {"Accept": "application/json"}});
      if (!response.ok) throw new Error("chart_unavailable");
      const payload = await response.json();
      if (requestId === chartRequest) {
        drawChart(payload);
        window.CryptoSniperChart?.setHistoryLoader(chart, async before => {
          const older = new URL(url); older.searchParams.set("before", before);
          const result = await fetch(older, {headers:{Accept:"application/json"}});
          if (!result.ok) throw new Error("history_unavailable");
          return result.json();
        });
      }
    } catch (_) {
      if (requestId === chartRequest) chartStatus.textContent = "نمودار این بازار اکنون در دسترس نیست.";
    }
  }

  async function refresh() {
    const requestId = ++contextRequest;
    if (!account.value || !market.value) {
      context = null;
      hint.textContent = "ابتدا حساب و یک بازار قابل معامله را انتخاب کنید.";
      return;
    }
    hint.textContent = "در حال دریافت قیمت و محدودیت‌های بازار…";
    try {
      const url = new URL(root.dataset.manualContextUrl, window.location.origin);
      url.searchParams.set("account", account.value);
      url.searchParams.set("market", market.value);
      const response = await fetch(url, {headers: {"Accept":"application/json"}});
      const data = await response.json();
      if (requestId !== contextRequest) return;
      if (!response.ok) throw new Error(data.error || "context_failed");
      const price = data.quote && !data.price_stale ? data.quote.price : "ناموجود یا قدیمی";
      if (mode?.value === "market" && entry) entry.value = data.quote && !data.price_stale ? data.quote.price : "";
      context = data;
      const balance = data.balance?.asset === "USDT" ? window.CryptoSniperMoney.usdt(data.balance.free, "fa-IR") : data.balance?.free ?? "—";
      hint.textContent = `قیمت فعلی: ${price} · موجودی آزاد: ${balance} ${data.balance?.asset ?? ""}${data.balance?.stale ? " (قدیمی)" : ""} · سقف اهرم: ${data.market?.max_leverage ?? "—"}×`;
      previewFees();
      showDistances();
    } catch (_) {
      if (requestId === contextRequest) {
        context = null;
        hint.textContent = "دریافت اطلاعات بازار ناموفق بود؛ اتصال و همگام‌سازی حساب را بررسی کنید.";
      }
    }
  }

  account.addEventListener("change", () => {
    context = null; chartPayload = null; window.CryptoSniperChart?.reset(chart,chartStatus);
    if (entry) entry.value = "";
    updateMarkets();
    refresh();
    refreshChart();
  });
  market.addEventListener("change", () => {
    context = null; chartPayload = null; window.CryptoSniperChart?.reset(chart,chartStatus);
    if (entry) entry.value = "";
    const selected = market.selectedOptions[0];
    if (search && selected?.value) search.value = selected.textContent.trim();
    refresh();
    refreshChart();
  });
  search?.addEventListener("input", renderResults);
  search?.addEventListener("focus", renderResults);
  form?.addEventListener("input", showDistances);
  form?.addEventListener("input", previewFees);
  applyFixedLoss?.addEventListener("click", setCapitalForLoss);
  form?.addEventListener("change", showDistances);
  mode?.addEventListener("change", updateMode);
  chartInterval?.addEventListener("change", () => {chartPayload=null; window.CryptoSniperChart?.reset(chart,chartStatus); refreshChart();});
  form?.addEventListener("input", () => { if (chartPayload && String(chartPayload.market?.id)===String(market.value)) drawChart(chartPayload); });
  trailing?.addEventListener("change", updateTrailing);
  document.addEventListener("click", e => {
    if (results && search && !results.contains(e.target) && e.target !== search) results.hidden = true;
  });

  updateMarkets();
  const selected = market.selectedOptions[0];
  if (search && selected?.value) search.value = selected.textContent.trim();
  refresh();
  showDistances();
  updateTrailing();
  updateMode();
  refreshChart();
  window.setInterval(() => { if (!document.hidden) { refreshChart(); if (mode?.value === "market") refresh(); } }, 10000);
})();
