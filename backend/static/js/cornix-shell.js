(() => {
  "use strict";
  const root = document.querySelector("[data-cornix-shell]");
  if (!root) return;

  const apiRoot = (root.dataset.apiRoot || "/").replace(/\/$/, "");
  const path = (value) => apiRoot + (value.startsWith("/") ? value : "/" + value);
  const quotes = [...document.querySelectorAll("[data-shell-market]")];
  const toman = document.querySelector("[data-shell-usdt-toman]");
  const clock = document.querySelector("[data-shell-live-time]");
  const status = document.querySelector("[data-shell-price-status]");
  const providerButtons = [...document.querySelectorAll("[data-provider-freshness]")];
  const labels = { nobitex: "نوبیتکس", bitunix: "Bitunix", lbank: "LBank" };
  const paintFreshness = (button, rows) => {
    const fresh = rows.length > 0 && rows.every(row =>
      row && !row.stale && Number.isFinite(Number(row.price)) && Number(row.price) > 0);
    button.dataset.fresh = String(fresh);
    button.querySelector("span").textContent = fresh ? "به‌روز" : "ناقص";
    const label = labels[button.dataset.providerFreshness] || button.dataset.providerFreshness;
    button.title = label + " · " + (fresh ? "قیمت تازه" : "داده قدیمی یا ناموجود") +
      " · برای بازخوانی وضعیت کلیک کنید";
    button.setAttribute("aria-label", button.title);
    return fresh;
  };
  const setGlobalStatus = (label, fresh) => {
    if (!status) return;
    status.textContent = label;
    status.closest(".s24-live-pill")?.setAttribute("data-shell-fresh", String(fresh));
  };
  const navToggle = root.querySelector("[data-shell-nav-toggle]");
  const themeToggle = root.querySelector("[data-shell-theme]");
  const mobile = window.matchMedia("(max-width: 760px)");
  let collapsed = false;
  try { collapsed = localStorage.getItem("cs-nav-collapsed") === "1"; } catch (_) {}
  let mobileClosed = false;
  const renderNav = () => {
    const closed = mobile.matches ? mobileClosed : collapsed;
    root.dataset.navCollapsed = String(closed);
    navToggle?.setAttribute("aria-expanded", String(!closed));
    const label = closed ? "باز کردن منو" : "جمع کردن منو";
    navToggle?.setAttribute("aria-label", label);
    if (navToggle) navToggle.title = label;
  };
  navToggle?.addEventListener("click", () => {
    if (mobile.matches) mobileClosed = !mobileClosed;
    else {
      collapsed = !collapsed;
      try { localStorage.setItem("cs-nav-collapsed", collapsed ? "1" : "0"); } catch (_) {}
    }
    renderNav();
  });
  mobile.addEventListener("change", renderNav);
  renderNav();
  const renderTheme = () => {
    const dark = document.documentElement.dataset.theme === "dark";
    if (!themeToggle) return;
    themeToggle.setAttribute("aria-pressed", String(dark));
    themeToggle.setAttribute("aria-label", dark ? "تم روشن" : "تم تاریک");
    themeToggle.title = dark ? "تم روشن" : "تم تاریک";
  };
  themeToggle?.addEventListener("click", () => {
    const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem("cs-theme", theme); } catch (_) {}
    renderTheme();
  });
  new MutationObserver(renderTheme).observe(document.documentElement, {
    attributes: true, attributeFilter: ["data-theme"]
  });
  renderTheme();
  const renderRoute = () => {
    const unified = document.querySelector("[data-stage24-root]");
    const route = (location.hash || "#/overview").replace(/^#\/?/, "").split("?")[0];
    root.querySelectorAll(".s24-nav a").forEach(link => {
      const active = unified ? link.dataset.shellRoute === route : link.classList.contains("active");
      if (unified) link.classList.toggle("active", active);
      if (active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
  };
  window.addEventListener("hashchange", renderRoute);
  renderRoute();
  const previousPrices = new Map();
  let inFlight = false;
  let controller = null;
  let timer = null;
  let lastFetch = 0;

  const fmt = (value) => {
    if (value === null || value === undefined || value === "") return "—";
    const number = Number(value);
    if (!Number.isFinite(number)) return String(value);
    return new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 }).format(number);
  };

  async function refreshTicker(force = false) {
    const now = Date.now();
    if (clock) {
      clock.textContent = new Date().toLocaleTimeString("fa-IR", {
        hour: "2-digit", minute: "2-digit", second: "2-digit"
      });
    }
    if (document.hidden || inFlight || (!force && now - lastFetch < 1750)) return;
    inFlight = true;
    const request = new AbortController();
    controller = request;
    lastFetch = now;
    const timeout = setTimeout(() => request.abort(), 4500);
    try {
      const response = await fetch(path("/api/v1/markets/header-ticker/?layout=exchanges"), {
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
        signal: request.signal
      });
      if (!response.ok) throw new Error("ticker unavailable");
      const payload = await response.json();
      if (request.signal.aborted || document.hidden) return;
      const paint = (el, row, delta) => {
        const has = row?.price !== null && row?.price !== undefined;
        const identity = el.dataset.shellMarket || "toman";
        const next = has ? Number(row.price) : NaN;
        const fresh = has && !row.stale && Number.isFinite(next) && next > 0;
        const prior = previousPrices.get(identity);
        el.textContent = has ? fmt(row.price) : "—";
        if (!fresh) {
          previousPrices.delete(identity);
          el.classList.remove("s33-price-rise", "s33-price-fall");
        } else {
          if (prior !== undefined && next !== prior) {
            el.classList.remove("s33-price-rise", "s33-price-fall");
            void el.offsetWidth;
            el.classList.add(next > prior ? "s33-price-rise" : "s33-price-fall");
          }
          previousPrices.set(identity, next);
        }
        el.classList.toggle("s32-quote-stale", !has || !!row.stale);
        el.title = has ? `${row.provider || identity.split(":")[0]} · ${row.observed_at || "زمان نامعلوم"} · ${row.timestamp_source === "provider" ? "زمان صرافی" : "زمان دریافت"}${row.stale ? " · قدیمی" : ""}` : "ناموجود";
        el.setAttribute("aria-label", `${el.textContent} · ${el.title}`);
        if (delta) {
          const value = row?.change_percent;
          const num = Number(value);
          const valid = has && !row.stale && value !== null && value !== undefined && Number.isFinite(num);
          delta.textContent = valid ? `${num > 0 ? "+" : ""}${num.toFixed(2)}%` : "";
          delta.classList.toggle("s32-up", valid && num > 0);
          delta.classList.toggle("s32-down", valid && num < 0);
          delta.title = "تغییر نسبت به دریافت قبلی";
        }
      };
      quotes.forEach(el => {
        const [provider, symbol] = el.dataset.shellMarket.split(":");
        const delta = document.querySelector(`[data-shell-change="${el.dataset.shellMarket}"]`);
        paint(el, payload.markets?.[provider]?.[symbol], delta);
      });
      if (toman) paint(toman, payload.toman, null);
      const bad = providerButtons.filter(button => {
        const code = button.dataset.providerFreshness;
        const rows = ["BTC/USDT", "ETH/USDT"].map(symbol => payload.markets?.[code]?.[symbol]);
        if (code === "nobitex") rows.push(payload.toman);
        return !paintFreshness(button, rows);
      }).map(button => labels[button.dataset.providerFreshness]);
      const fresh = !payload.unavailable && !payload.stale && !bad.length;
      setGlobalStatus(fresh ? "قیمت عمومی" : (payload.unavailable ? "قیمت ناقص" : "داده قدیمی") +
        (bad.length ? " · " + bad.join("، ") : ""), fresh);
    } catch (_) {
      if (document.hidden) return;
      // Shell remains usable if public price references are temporarily unavailable.
      setGlobalStatus("قیمت در دسترس نیست", false);
      providerButtons.forEach(button => paintFreshness(button, []));
      previousPrices.clear();
      [...quotes, toman].filter(Boolean).forEach(el => {
        el.classList.add("s32-quote-stale");
        el.classList.remove("s33-price-rise", "s33-price-fall");
        el.title = "تازه‌سازی ناموفق؛ قیمت قبلی معتبر نیست";
        el.setAttribute("aria-label", `${el.textContent} · ${el.title}`);
      });
      document.querySelectorAll("[data-shell-change]").forEach(el => { el.textContent = ""; });
    } finally {
      clearTimeout(timeout);
      controller = null;
      inFlight = false;
    }
  }

  const stopTicker = () => {
    clearInterval(timer);
    timer = null;
    controller?.abort();
  };
  const startTicker = () => {
    if (document.hidden || timer !== null) return;
    void refreshTicker(true);
    timer = setInterval(() => refreshTicker(false), 2000);
  };
  providerButtons.forEach(button => button.addEventListener("click", () => {
    void refreshTicker(true);
  }));
  window.addEventListener("offline", () => {
    providerButtons.forEach(button => paintFreshness(button, []));
    setGlobalStatus("ارتباط قطع است", false);
  });
  window.addEventListener("online", () => void refreshTicker(true));
  startTicker();
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopTicker();
    else startTicker();
  });
  window.addEventListener("pagehide", stopTicker);
  window.addEventListener("pageshow", startTicker);
})();
