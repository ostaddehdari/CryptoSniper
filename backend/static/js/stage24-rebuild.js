(() => {
  "use strict";

  const root = document.querySelector("[data-stage24-root]");
  if (!root) return;

  const qs = (s, p = document) => p.querySelector(s);
  const qsa = (s, p = document) => Array.from(p.querySelectorAll(s));
  const appRoot = (root.dataset.apiRoot || "/").replace(/\/$/, "");
  const appPath = (path) => `${appRoot}${path.startsWith("/") ? path : "/" + path}`;
  const csrf = qs(".s24-csrf input[name=csrfmiddlewaretoken]")?.value || "";
  const state = {
    route: "overview",
    signalView: "active",
    signalLayout: "cards",
    signals: [],
    selectedSignal: null,
    selectedSignalDetail: null,
    tradeView: "active",
    trades: [],
    selectedTrade: null,
    market: null,
    interval: "5m",
    accounts: [],
    poller: null,
  };


  const colors = {
    entry: "#2563eb",
    tp1: "#1fa86f",
    tp2: "#19a76f",
    tp3: "#10855a",
    tp: "#19a76f",
    sl: "#e05260",
    stop: "#e05260",
    expired: "#f59e0b",
    external: "#7c5ce7",
    default: "#64748b",
  };

  function esc(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;").replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;").replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  }

  function n(value, fallback = "—") {
    if (value === null || value === undefined || value === "") return fallback;
    const num = Number(value);
    if (!Number.isFinite(num)) return esc(value);
    return new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 }).format(num);
  }

  function money(value, unit) {
    return unit === "USDT" ? window.CryptoSniperMoney.usdt(value) : n(value);
  }

  function faDate(value) {
    if (!value) return "—";
    try {
      return new Intl.DateTimeFormat("fa-IR", {
        dateStyle: "short", timeStyle: "short"
      }).format(new Date(value));
    } catch (_) { return "—"; }
  }

  function toast(message, error = false) {
    const node = document.createElement("div");
    node.className = "s24-toast" + (error ? " error" : "");
    node.textContent = message;
    document.body.appendChild(node);
    setTimeout(() => node.remove(), 3600);
  }

  async function api(url, options = {}) {
    const headers = { Accept: "application/json", ...(options.headers || {}) };
    if (options.method && options.method !== "GET") {
      headers["X-CSRFToken"] = csrf;
      if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
    }
    const response = await fetch(url, {
      credentials: "same-origin",
      cache: "no-store",
      ...options,
      headers,
    });
    let payload = {};
    try { payload = await response.json(); } catch (_) {}
    if (!response.ok) {
      const fieldErrors = Object.entries(payload.errors || {}).flatMap(([field, errors]) =>
        errors.map(error => `${field === "__all__" ? "فرم" : field}: ${error.message || error}`));
      const msg = fieldErrors.length ? fieldErrors.join("؛ ") : payload.error || payload.detail || ("HTTP " + response.status);
      throw new Error(Array.isArray(msg) ? msg.join("؛ ") : String(msg));
    }
    return payload;
  }

  async function loadAccounts() {
    if (state.accounts.length) return;
    const select = qs("[data-account-select]");
    if (!select) return;
    try {
      const payload = await api(appPath("/api/v1/exchanges/"));
      state.accounts = (payload.accounts || []).filter((a) => ["connected", "restricted"].includes(a.status));
      select.innerHTML = '<option value="">انتخاب حساب</option>' + state.accounts.map((a) =>
        `<option value="${a.id}" data-exchange="${esc(a.exchange)}">${esc(a.label)} · ${esc(a.exchange)}</option>`
      ).join("");
    } catch (error) {
      toast(error.message, true);
    }
  }


  let openCardsRequest = null;
  let lastOpenCards = 0;
  let selectedOverviewAccount = "";
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  function sparkline(history) {
    const points = (history?.points || []).map(p => ({time:Date.parse(p.time),price:Number(p.price)}));
    if (points.length < 2 || points.some(p => !Number.isFinite(p.time) || !Number.isFinite(p.price) || p.price <= 0))
      return '<small class="s24-muted">تاریخچه معتبر از ورود موجود نیست</small>';
    const first = points[0], last = points.at(-1), spanTime=last.time-first.time;
    if (spanTime <= 0) return '<small class="s24-muted">تاریخچه معتبر از ورود موجود نیست</small>';
    const markers=(history.markers||[]).map(m=>({time:Date.parse(m.time),price:Number(m.price),slot:m.slot}))
      .filter(m=>m.time>=first.time&&m.time<=last.time&&Number.isFinite(m.price)&&m.price>0);
    const values=points.concat(markers).map(p=>p.price);
    const low=Math.min(...values), high=Math.max(...values), span=high-low;
    const pos=p=>[2+156*(p.time-first.time)/spanTime,span?42-38*(p.price-low)/span:23];
    const line=points.map(p=>pos(p).map(x=>x.toFixed(2)).join(",")).join(" ");
    const dot=p=>pos(p).map(x=>x.toFixed(2));
    const [x,y]=dot(last);
    const color=last.price>=first.price?"s32-up":"s32-down";
    const targetDots=markers.map(m=>{const [cx,cy]=dot(m);return '<circle cx="'+cx+'" cy="'+cy+'" r="3" fill="currentColor"><title>TP'+esc(m.slot)+' · اجرای ثبت‌شده</title></circle>';}).join("");
    return '<svg viewBox="0 0 160 46" role="img" aria-label="تاریخچه واقعی '+esc(history.interval)+' از ورود" class="s32-sparkline '+color+'"><polyline points="'+line+'" fill="none" stroke="currentColor" stroke-width="1.8"/>'+targetDots+
      (history.fresh_last?'<circle cx="'+x+'" cy="'+y+'" r="2.8" fill="currentColor"><title>آخرین قیمت تازه</title></circle>':'')+'</svg><small class="s24-muted">'+(history.truncated?"بخش آغازین تاریخچه؛ محدود به ۳۰۰ کندل":history.fresh_last?"قیمت تازه · داده بازار":"تاریخچه بازار؛ قیمت تازه موجود نیست")+'</small>';
  }
  function renderOpenCard(card) {
    const quote = card.quote, unit = esc(card.unit || ""), pnl = card.gross_pnl;
    const label = card.kind === "paper" ? "Paper · داخل سایت" : card.origin_label;
    const category=({paper_position:"موقعیت شبیه‌سازی‌شده",paper_order:"سفارش Paper",live_order:"سفارش واقعی؛ نه موجودی",managed_position:"موقعیت مدیریت‌شده",open_order:"سفارش صرافی"})[card.category]||"وضعیت نامشخص";
    const tp = (card.targets || []).map(t => '<span class="s32-target">TP'+esc(t.slot)+(t.slot===4?' (قدیمی)':'')+' · '+n(t.price)+' · '+esc(({waiting:"منتظر",partial:"بخشی اجرا شد",filled:"تکمیل",cancelled:"لغو",unverified:"تأیید نشده"})[t.state] || t.state)+'</span>').join("");
    const pct=card.gross_pnl_percent;
    return '<header><strong dir="ltr">'+esc(card.symbol)+'</strong><small>'+esc(card.account_label)+' · '+esc(card.exchange)+'</small></header><small>'+esc(label)+' · '+esc(card.state_label || card.state)+'</small><small>'+esc(category)+(card.execution_amount!=null?' · مقدار اجرای ثبت‌شده: '+n(card.execution_amount):'')+'</small>'+
      sparkline(card.sparkline)+'<dl><div><dt>ورود / قیمت سفارش</dt><dd>'+n(card.position_entry || card.entry)+' '+unit+'</dd></div><div><dt>قیمت '+(quote?.stale?"قدیمی":quote?.price==null?"ناموجود":"فعلی")+'</dt><dd>'+n(quote?.price)+' '+unit+'</dd></div><div><dt>برآورد سود و زیان ناخالص</dt><dd class="'+(pnl!=null?(Number(pnl)>=0?"s32-up":"s32-down"):"")+'">'+(pnl==null?"—":money(pnl, card.unit)+" "+unit)+(pct!=null?" · "+Number(pct).toFixed(2)+"%":"")+'</dd></div><div><dt>برآورد کارمزد خروج</dt><dd>'+(card.estimated_exit_fee==null?"نامعلوم":money(card.estimated_exit_fee, card.unit)+" "+unit)+'</dd></div><div><dt>SL</dt><dd>'+n(card.stop_loss)+' '+unit+'</dd></div><div><dt>فاصله SL</dt><dd>'+ (card.stop_distance_percent==null?"—":n(card.stop_distance_percent)+"%")+'</dd></div></dl>'+
      '<div class="s32-targets">'+(tp || '<small>اهداف ثبت‌شده ندارد</small>')+'</div><small>'+esc(card.protection || "حفاظت تأیید نشده")+' · Trailing: '+esc(({active:"فعال در موتور",configured:"تنظیم‌شده",off:"خاموش"})[card.trailing] || "نامعلوم")+'</small><small>'+esc(quote?.observed_at ? faDate(quote.observed_at) : "بدون قیمت")+'</small>';
  }
  function clearCards(node, message) {
    for(const card of qsa("[data-card-key]",node)) window.gsap?.killTweensOf(card);
    node.textContent=message;
  }
  function reconcileCards(node,cards) {
    if(!cards.length){clearCards(node,"معامله باز ثبت نشده است.");return;}
    const old=new Map(qsa("[data-card-key]",node).map(el=>[el.dataset.cardKey,el]));
    if(!old.size)node.replaceChildren();
    cards.forEach((card,index)=>{
      const key=String(card.key);
      let el=old.get(key);
      const html=renderOpenCard(card);
      if(!el){
        el=document.createElement("article");
        el.className="s32-trade-card";
        el.dataset.cardKey=key;
        el.innerHTML=html;el._html=html;
        node.insertBefore(el,node.children[index]||null);
        if(!document.hidden&&!reducedMotion.matches)window.gsap?.from(el,{opacity:0,y:6,duration:.22,clearProps:"opacity,transform",overwrite:true});
      }else{
        if(el._html!==html){
          el.innerHTML=html;el._html=html;
          const price=card.quote?.stale?null:card.quote?.price;
          if(price!=null&&el._price!=null&&price!==el._price&&!document.hidden&&!reducedMotion.matches)
            window.gsap?.fromTo(el,{opacity:.78},{opacity:1,duration:.18,clearProps:"opacity",overwrite:true});
        }
        if(node.children[index]!==el)node.insertBefore(el,node.children[index]||null);
        old.delete(key);
      }
      el._price=card.quote?.stale?null:card.quote?.price;
    });
    for(const el of old.values()){window.gsap?.killTweensOf(el);el.remove();}
  }
  async function loadOpenCards(force=false) {
    if (!force && (document.hidden || openCardsRequest || Date.now() - lastOpenCards < 2000)) return;
    const node = qs("[data-overview-trade-cards]");
    if (!node) return;
    openCardsRequest?.abort();
    const controller=new AbortController();openCardsRequest=controller;
    const account=selectedOverviewAccount;
    lastOpenCards=Date.now();
    try {
      const query=account?"?"+new URLSearchParams({account}):"";
      const payload = await api(appPath("/api/v1/dashboard/open-cards/")+query,{signal:controller.signal});
      if(openCardsRequest!==controller||account!==selectedOverviewAccount)return;
      reconcileCards(node,payload.cards||[]);
    } catch (error) {
      if(openCardsRequest===controller && error.name!=="AbortError")clearCards(node,"اطلاعات معاملات باز در دسترس نیست.");
    } finally { if(openCardsRequest===controller)openCardsRequest=null; }
  }
  function selectOverviewAccount(account) {
    if(account===selectedOverviewAccount)return;
    selectedOverviewAccount=account;
    const select=qs("[data-overview-account-filter]");if(select)select.value=account;
    for(const row of qsa("[data-overview-account]"))row.setAttribute("aria-pressed",String(row.dataset.overviewAccount===account));
    const node=qs("[data-overview-trade-cards]");
    if(node)clearCards(node,"در حال دریافت معاملات حساب…");
    loadOpenCards(true);
  }
  qs("[data-overview-account-filter]")?.addEventListener("change",e=>selectOverviewAccount(e.target.value));
  qs("[data-overview-compact-accounts]")?.addEventListener("click",e=>{
    const row=e.target.closest("[data-overview-account]");if(row)selectOverviewAccount(row.dataset.overviewAccount);
  });
  document.addEventListener("visibilitychange",()=>{
    if(document.hidden){openCardsRequest?.abort();for(const el of qsa("[data-card-key]")){window.gsap?.killTweensOf(el);el.style.removeProperty("opacity");el.style.removeProperty("transform");}}
  });
  function renderCapital(capital, failed = false) {
    const node = qs("[data-overview-capital]");
    if (!node) return;
    const live = capital?.live;
    const known = !failed && !!live?.known_rows;
    const amount = key => known ? money(live[key], "USDT") + " USDT" : "—";
    node.textContent = amount("known_total");
    qs("[data-overview-capital-free]").textContent = amount("known_free");
    qs("[data-overview-capital-locked]").textContent = amount("known_locked");
    const status = qs("[data-overview-capital-status]");
    status.dataset.status = failed ? "error" : !live || !live.complete ? "partial" : "complete";
    status.textContent = failed ? "خواندن دارایی ناموفق بود" : !live ? "حساب واقعی ثبت نشده" :
      live.complete ? "پوشش کامل دارایی Spot" : `پوشش ناقص؛ ${live.unknown_accounts} حساب با دارایی نامعلوم یا قدیمی`;
    qs("[data-overview-capital-time]").textContent = known && live.as_of ?
      "قدیمی‌ترین زمان داده معتبر: " + faDate(live.as_of) : "زمان داده معتبر: —";
    const paper = qs("[data-overview-paper-capital]");
    if (!paper) return;
    paper.hidden = failed || !capital?.paper;
    paper.textContent = paper.hidden ? "" : "دارایی Paper (جدا از واقعی): " +
      (capital.paper.known_rows ? money(capital.paper.known_total,"USDT") + " USDT" : "—") +
      (capital.paper.complete ? "" : " · پوشش ناقص");
  }
  function renderCompactAccounts(accounts) {
    const node = qs("[data-overview-compact-accounts]"), select=qs("[data-overview-account-filter]");
    if (!node || !select) return;
    const list=accounts||[];
    const options='<option value="">همه حساب‌ها</option>'+list.map(a=>'<option value="'+esc(a.id)+'">'+esc(a.label||a.id)+'</option>').join("");
    if(select._options!==options){select.innerHTML=options;select._options=options;}
    if(selectedOverviewAccount&&!list.some(a=>String(a.id)===selectedOverviewAccount))selectOverviewAccount("");
    select.value=selectedOverviewAccount;
    const html=list.map(account => {
      const valuation = account.spot_usdt_valuation;
      const status=({connected:"متصل",restricted:"محدود",disconnected:"قطع",error:"خطا",pending:"در انتظار"})[account.connection_status]||account.connection_status||"نامعلوم";
      return '<button type="button" class="s32-account-row" data-overview-account="'+esc(account.id)+'" aria-pressed="'+(String(account.id)===selectedOverviewAccount)+'"><span><strong>'+esc(account.label || account.id)+'</strong><small>'+esc(account.exchange)+' · '+esc(account.environment)+' · '+esc(status)+'</small><small>'+esc(valuation?.as_of?faDate(valuation.as_of):"زمان معتبر ناموجود")+'</small></span><span><strong dir="ltr">'+(valuation?.known_rows?money(valuation.known_total,"USDT")+" USDT":"—")+'</strong><small>آزاد: '+(account.spot_free_usdt==null?"نامعلوم":money(account.spot_free_usdt,"USDT")+" USDT")+'</small><small>'+(valuation?.complete?"ارزش Spot":"پوشش ناقص یا قدیمی")+'</small></span></button>';
    }).join("") || '<p class="s24-muted">حسابی موجود نیست.</p>';
    if(node._html!==html){node.innerHTML=html;node._html=html;}
  }
  let overviewBusy = false;
  async function loadOverview() {
    loadOpenCards();
    if (overviewBusy) return;
    overviewBusy = true;
    try {
      const payload = await api(appPath("/api/v1/dashboard/"));
      renderCapital(payload.capital_usdt);
      renderCompactAccounts(payload.accounts);
      const openNode = qs("[data-overview-open]");
      const todayNode = qs("[data-overview-today]");
      const signalsNode = qs("[data-overview-signals]");
      const asofNode = qs("[data-overview-asof]");
      if (openNode) openNode.textContent = n(payload.open_trades, "0");
      if (todayNode) todayNode.textContent = n(payload.today_trades, "0");
      if (signalsNode) signalsNode.textContent = n(payload.active_signals, "0");
      if (asofNode) asofNode.textContent = "آخرین بروزرسانی: " + faDate(payload.as_of);
      qs("[data-overview-usdt]").textContent = !payload.capital_usdt?.live || (payload.live_usdt_unknown && Number(payload.live_usdt_total_known) === 0)
        ? "—" : money(payload.live_usdt_total_known, "USDT") + " USDT";
      qs("[data-overview-usdt-status]").textContent = !payload.capital_usdt?.live ? "حساب واقعی ثبت نشده" : payload.live_usdt_unknown
        ? `${payload.live_usdt_unknown} حساب با موجودی نامعلوم یا قدیمی` : "موجودی آزاد حساب‌های واقعی Spot";
    } catch (error) {
      renderCapital(null, true);
      qs("[data-overview-usdt]").textContent = "—";
      qs("[data-overview-usdt-status]").textContent = error.message;
      const accounts = qs("[data-overview-compact-accounts]");
      if (accounts) {accounts.textContent = "موجودی در دسترس نیست.";accounts._html=null;}
    } finally { overviewBusy = false; }
  }

  let balanceGeneration = 0;
  let selectedCapabilities=null;
  let balanceInFlight=null;
  let lastBalanceRequest=0;
  async function loadBalance(polling=false) {
    const select = qs("[data-account-select]");
    const account = select?.value;
    const output = qs("[data-spot-usdt]");
    const meta = qs("[data-spot-usdt-meta]");
    if (!output || !meta) return;
    if (polling && (!account || balanceInFlight?.account===account || Date.now()-lastBalanceRequest<10000)) return;
    const generation = ++balanceGeneration;
    if (!polling) {
      selectedCapabilities=null;
      output.textContent="—";
      meta.textContent=account ? "در حال دریافت موجودی Spot…" : "ابتدا حساب را انتخاب کنید.";
      updateEntryNote();
    }
    if (!account) { balanceInFlight=null; return; }
    balanceInFlight={account,generation};
    lastBalanceRequest=Date.now();
    try {
      const payload = await api(appPath(`/api/v1/exchange-accounts/${account}/`));
      if (generation !== balanceGeneration || select.value !== account) return;
      selectedCapabilities=payload;
      updateEntryNote();
      const balance = payload.spot_usdt;
      if (polling && fixedLossApplied && (balance?.stale || balance?.free !== fixedLossApplied.free_usdt)) {
        invalidateFixedLoss("موجودی حساب تغییر کرد؛ Fix Loss را دوباره محاسبه کنید.");
      }
      output.textContent=balance ? `${money(balance.free, "USDT")} USDT` : "—";
      meta.textContent=balance
        ? `مسدود: ${money(balance.locked, "USDT")} · کل: ${money(balance.total, "USDT")} · ${balance.stale ? "موجودی قدیمی؛ " : ""}${faDate(balance.captured_at)}`
        : "موجودی تتر نامعلوم؛ حساب را همگام‌سازی کنید.";
    } catch (error) {
      if (generation === balanceGeneration && select.value === account) {
        selectedCapabilities=null;
        output.textContent="—";
        meta.textContent="موجودی در دسترس نیست؛ "+error.message;
        updateEntryNote();
      }
    } finally {
      if(balanceInFlight?.generation===generation) balanceInFlight=null;
    }
  }

  function setActive(group, attr, value) {
    qsa("button", group).forEach((button) => {
      button.classList.toggle("active", button.dataset[attr] === value);
    });
  }

  function route() {
    const value = (location.hash || "#/overview").replace(/^#\/?/, "").split("?")[0];
    state.route = ["overview", "inbox", "newtrade", "trades"].includes(value) ? value : "overview";
    qsa("[data-page]").forEach((page) => { page.hidden = page.dataset.page !== state.route; });
    qsa("[data-route-link]").forEach((link) => link.classList.toggle("active", link.dataset.routeLink === state.route));
    if (state.route === "overview") loadOverview();
    if (state.route === "inbox") loadSignals();
    if (state.route === "trades") loadTrades();
    if (state.route === "newtrade") { loadAccounts(); if (qs("[data-account-select]")?.value)loadBalance(); if (state.market) loadNewTradeChart(); }
    restartPolling();
  }

  function resizeCanvas(canvas) {
    const ratio = Math.max(1, window.devicePixelRatio || 1);
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(320, Math.floor(rect.width));
    const height = Math.max(220, Math.floor(rect.height));
    canvas.width = Math.floor(width * ratio);
    canvas.height = Math.floor(height * ratio);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    return { ctx, width, height };
  }

  const chartRequests = new WeakMap();
  const chartInFlight = new WeakMap();
  const chartPayloads = new WeakMap();
  const chartStatuses = new WeakMap();
  function manualLevels() {
    const form=qs("[data-newtrade-form]");
    return [["entry_price","Entry","entry"],["tp1","TP1","tp1"],["tp2","TP2","tp2"],
      ["tp3","TP3","tp3"],["tp4","TP4","tp4"],["stop_loss","SL","sl"]]
      .map(([name,label,kind])=>({label,kind,price:form?.elements.namedItem(name)?.value}))
      .filter(row=>Number.isFinite(Number(row.price))&&Number(row.price)>0);
  }
  function drawChart(canvas,payload,emptyNode) {
    if(!canvas)return;
    let status=chartStatuses.get(canvas);
    if(!status){status=document.createElement("p");status.className="s24-muted";status.setAttribute("role","status");
      canvas.closest(".s24-chart-wrap").after(status);chartStatuses.set(canvas,status);}
    if(emptyNode)emptyNode.hidden=Boolean(payload.candles?.length);
    chartPayloads.set(canvas,payload);
    window.CryptoSniperChart.render(canvas,status,payload,canvas.hasAttribute("data-newtrade-chart")?manualLevels():null);
  }
  async function chartFor(params,canvas,empty) {
    const key=JSON.stringify(params);
    if(chartInFlight.get(canvas)?.key===key)return null;
    const ticket=(chartRequests.get(canvas)||0)+1;chartRequests.set(canvas,ticket);
    chartInFlight.set(canvas,{key,ticket});
    const previous=chartPayloads.get(canvas);
    const same=previous?.requestKey===key;
    const last=same&&previous.candles?.at(-1)?.time;
    const query=last&&!params.signal?{...params,after:last}:params;
    try {
    const path=appPath("/api/v1/markets/chart/?");
    const payload=await api(path+new URLSearchParams(query).toString());
    if(chartRequests.get(canvas)!==ticket)return null;
    if(canvas.hasAttribute("data-newtrade-chart") &&
       (!state.market||Number(state.market.id)!==Number(params.market)||state.interval!==params.interval))return null;
    if(canvas.hasAttribute("data-signal-chart") && Number(state.selectedSignal?.id)!==Number(params.signal))return null;
    if(canvas.hasAttribute("data-trade-chart") && (Number(state.selectedTrade?.market_id)!==Number(params.market)||((params.trade||params.external)&&Number(state.selectedTrade?.id)!==Number(params.trade||params.external))))return null;
    payload.requestKey=key;
    if(last&&!params.signal)payload.candles=window.CryptoSniperChart.mergeRows(previous.candles,payload.candles||[]).slice(-300);
    drawChart(canvas,payload,empty);
    window.CryptoSniperChart.setHistoryLoader(canvas,before=>api(path+new URLSearchParams({...params,before}).toString()));
    return payload;
    } finally { if(chartInFlight.get(canvas)?.ticket===ticket)chartInFlight.delete(canvas); }
  }

  function miniSignal() {
    return '<div class="s24-mini s24-muted">نمودار واقعی در جزئیات سیگنال</div>';
  }

  function signalCard(item) {
    return `<article class="s24-card ${state.selectedSignal?.id === item.id ? "selected" : ""}" data-signal-id="${item.id}" role="button" tabindex="0" aria-label="نمایش جزئیات ${esc(item.symbol || "Signal #" + item.id)}">
      <div class="s24-card-head"><div><div class="s24-card-title">${esc(item.symbol || "Signal #" + item.id)} · ${esc(item.side || "—")}</div><div class="s24-card-sub">${esc(item.source_name || item.source_method)} · ${faDate(item.created_at)}</div></div><span class="s24-card-badge">${esc(item.status)}</span></div>
      ${miniSignal(item)}
      <div class="s24-card-actions"><label class="s24-signal-check"><input type="checkbox" data-signal-check="${item.id}" aria-label="انتخاب سیگنال ${item.id}"> انتخاب</label><span class="s24-card-sub">Entry ${n(item.entry)}</span>${state.signalView === "trash" ? "" : `<button type="button" data-signal-archive="${item.id}">${item.archived_at ? "بازگردانی" : "بایگانی"}</button>`}</div>
    </article>`;
  }

  function signalTable(items) {
    return `<div class="s24-table-scroll"><table class="s24-table"><thead><tr><th>بازار</th><th>جهت</th><th>Entry</th><th>TP</th><th>SL</th><th>وضعیت</th><th>زمان</th><th></th></tr></thead><tbody>
      ${items.map((item) => `<tr data-signal-id="${item.id}" tabindex="0"><td>${esc(item.symbol || "—")}</td><td>${esc(item.side || "—")}</td><td>${n(item.entry)}</td><td>${(item.targets || []).map(t => n(t.price)).join(" / ") || "—"}</td><td>${n(item.stop_loss)}</td><td>${esc(item.status)}</td><td>${faDate(item.created_at)}</td><td><label><input type="checkbox" data-signal-check="${item.id}" aria-label="انتخاب سیگنال ${item.id}"></label> ${state.signalView === "trash" ? "" : `<button class="s24-button ghost" data-signal-archive="${item.id}">${item.archived_at ? "بازگردانی" : "بایگانی"}</button>`}</td></tr>`).join("")}
    </tbody></table></div>`;
  }

  function bindSignalList() {
    qsa("[data-signal-id]", qs("[data-signal-list]")).forEach((node) => {
      node.addEventListener("click", (event) => {
        if (event.target.closest("[data-signal-archive], [data-signal-check]")) return;
        const item = state.signals.find((x) => x.id === Number(node.dataset.signalId));
        if (item) selectSignal(item);
      });
      node.addEventListener("keydown", (event) => {
        if (event.target !== node || !["Enter", " "].includes(event.key)) return;
        event.preventDefault();
        const item = state.signals.find((x) => x.id === Number(node.dataset.signalId));
        if (item) selectSignal(item);
      });
    });
    qsa("[data-signal-archive]", qs("[data-signal-list]")).forEach((button) => {
      button.addEventListener("click", async (event) => {
        event.stopPropagation();
        const item = state.signals.find((x) => x.id === Number(button.dataset.signalArchive));
        if (!item) return;
        button.disabled = true;
        try {
          await api(appPath(`/api/v1/inbox/${item.id}/archive/`), {
            method: "POST", body: JSON.stringify({ archived: !item.archived_at })
          });
          toast(item.archived_at ? "سیگنال به فهرست فعال برگشت." : "سیگنال بایگانی شد.");
          await loadSignals();
        } catch (error) { toast(error.message, true); }
        finally { button.disabled = false; }
      });
    });
  }

  function renderSignals() {
    const list = qs("[data-signal-list]");
    if (!state.signals.length) {
      list.className = "s24-empty-inline";
      list.innerHTML = "در این فیلتر سیگنالی وجود ندارد.";
      return;
    }
    if (state.signalLayout === "cards") {
      list.className = "s24-card-grid";
      list.innerHTML = state.signals.map(signalCard).join("");
    } else {
      list.className = "";
      list.innerHTML = signalTable(state.signals);
    }
    bindSignalList();
  }

  async function loadSignals() {
    try {
      const query = state.signalView === "trash" ? "trash=1" : `view=${state.signalView}`;
      const payload = await api(appPath(`/api/v1/inbox/?${query}`));
      state.signals = payload.items || [];
      if (state.selectedSignal && !state.signals.some(x => x.id === state.selectedSignal.id)) {
        state.selectedSignal = null;
      }
      renderSignals();
      if (!state.selectedSignal && state.signals.length && state.signalView !== "trash") selectSignal(state.signals[0]);
    } catch (error) {
      qs("[data-signal-list]").innerHTML = `<div class="s24-empty-inline">${esc(error.message)}</div>`;
    }
  }

  function signalScheme(detail) {
    const s = detail.signal;
    const st = s.structured || {};
    const targets = st.targets || [];
    const status = s.outcome?.status || s.status;
    const line = (label, price, cls, top) => `<div class="s24-scheme-line ${cls}" style="top:${top}%"><span>${esc(label)} ${n(price)}</span></div>`;
    return `<div class="s24-scheme">
      ${targets.slice(0,3).map((t,i)=>line("TP"+t.position,t.price,"",18+i*16)).join("")}
      ${line("Entry",st.entry,"",72)}
      ${line("SL",st.stop_loss,"sl",88)}
      <svg viewBox="0 0 220 170" preserveAspectRatio="none" aria-hidden="true"><path d="M5 130 C34 158 53 106 80 120 C106 134 119 72 145 82 C168 90 181 37 215 22" fill="none" stroke="#2e66e8" stroke-width="3"/></svg>
      <i class="dot" style="left:34%;top:70%"></i><i class="dot" style="left:68%;top:35%"></i>
    </div>
    <div class="s24-detail-facts">
      <div class="s24-fact"><span>وضعیت</span><strong>${esc(status)}</strong></div>
      <div class="s24-fact"><span>جهت</span><strong>${esc(st.side || "—")}</strong></div>
      <div class="s24-fact"><span>Entry</span><strong>${n(st.entry)}</strong></div>
      <div class="s24-fact"><span>Stop Loss</span><strong>${n(st.stop_loss)}</strong></div>
    </div>`;
  }

  async function selectSignal(item) {
    if (state.signalView === "trash") return;
    state.selectedSignal = item;
    renderSignals();
    qs("[data-signal-symbol]").textContent = item.symbol || ("Signal #" + item.id);
    qs("[data-signal-source]").textContent = item.source_name || item.source_method || "—";
    try {
      const detail = await api(appPath(`/api/v1/inbox/${item.id}/`));
      state.selectedSignalDetail = detail;
      qs("[data-signal-status]").textContent = detail.signal.outcome?.status || detail.signal.status;
      qs("[data-signal-detail]").innerHTML = signalScheme(detail);
      if (item.market_id) {
        await chartFor(
          { market: item.market_id, signal: item.id, interval: "5m", bars: 300 },
          qs("[data-signal-chart]"), qs("[data-signal-chart-empty]")
        );
      } else {
        qs("[data-signal-chart-empty]").hidden = false;
        qs("[data-signal-chart-empty]").textContent = "این سیگنال هنوز به بازار مشخصی متصل نشده است.";
      }
    } catch (error) { toast(error.message, true); }
  }

  function tradeRow(row) {
    const originClass = row.origin === "external" ? "external" : "";
    return `<tr data-trade-key="${esc(row.key)}">
      <td><strong dir="ltr">${esc(row.symbol || "—")}</strong><br><small>${esc(row.exchange || "")}${row.account_label ? " · " + esc(row.account_label) : ""}</small></td>
      <td><span class="origin ${originClass}">${esc(row.origin_label)}</span></td>
      <td>${esc(row.side || "—")}</td><td>${n(row.entry)}</td><td data-trade-mark>${n(row.mark)}<small data-trade-pnl></small></td><td>${esc(row.state_label || row.state || "—")}</td>
      <td>${faDate(row.updated_at)}</td>
      <td><button type="button" class="s24-button ghost" data-trade-archive="${esc(row.key)}">${row.archived_at ? "بازگردانی" : "حذف از دید"}</button></td>
    </tr>`;
  }

  function renderTrades() {
    qs("[data-trade-list]").innerHTML = state.trades.map(tradeRow).join("") || '<tr><td colspan="8">معامله‌ای در این فیلتر نیست.</td></tr>';
    qs("[data-trade-count]").textContent = state.trades.length + " رکورد";
    qsa("[data-trade-key]", qs("[data-trade-list]")).forEach((row) => {
      row.addEventListener("click", (event) => {
        if (event.target.closest("[data-trade-archive]")) return;
        const item = state.trades.find((x) => x.key === row.dataset.tradeKey);
        if (item) selectTrade(item);
      });
    });
    qsa("[data-trade-archive]", qs("[data-trade-list]")).forEach((button) => {
      button.addEventListener("click", async (event) => {
        event.stopPropagation();
        const item = state.trades.find((x) => x.key === button.dataset.tradeArchive);
        if (!item) return;
        try {
          await api(appPath("/api/v1/trades/archive/"), {
            method: "POST",
            body: JSON.stringify({ kind: item.kind, id: item.id, archived: !item.archived_at })
          });
          toast(item.archived_at ? "معامله به فهرست بازگشت." : "معامله بایگانی شد؛ داده آن حذف نشد.");
          await loadTrades();
        } catch (error) { toast(error.message, true); }
      });
    });
  }

  let marksBusy=false;
  async function refreshTradeMarks() {
    if(marksBusy||state.route!=="trades")return;
    const ids=[...new Set(state.trades.filter(r=>r.open&&r.market_id).map(r=>r.market_id))].slice(0,20);
    if(!ids.length)return;
    marksBusy=true;
    try{
      const query=new URLSearchParams({paper_pnl:"1"});ids.forEach(id=>query.append("market",id));
      const response=await api(appPath("/api/v1/markets/quotes/?")+query.toString());
      const marks=new Map(response.markets.map(item=>[item.market_id,item.quote]));
      for(const row of state.trades){
        const quote=marks.get(row.market_id), node=qsa("[data-trade-key]").find(el=>el.dataset.tradeKey===row.key);
        if(!node||!row.open)continue;
        const cell=qs("[data-trade-mark]",node);
        if(!cell)continue;
        cell.textContent=quote?.price ? n(quote.price)+(quote.stale?" (قدیمی)":"") : "—";
        const pnl=row.kind==="paper"&&response.paper_gross_pnl?.[String(row.id)];
        if(pnl!==undefined&&pnl!==false){const small=document.createElement("small");small.textContent=" · PnL ناخالص تقریبی "+money(pnl, row.symbol?.split("/")[1]);cell.append(small);}
      }
    }catch(_){/* quote unavailable; no order-state inference */}
    finally{marksBusy=false;}
  }

  async function loadTrades() {
    try {
      const payload = await api(appPath(`/api/v1/trades/?view=${state.tradeView}`));
      state.trades = payload.trades || [];
      renderTrades();
      refreshTradeMarks();
      if (!state.selectedTrade && state.trades.length) selectTrade(state.trades[0]);
    } catch (error) {
      qs("[data-trade-list]").innerHTML = `<tr><td colspan="8">${esc(error.message)}</td></tr>`;
    }
  }

  function tradeDetail(row) {
    const levels = (row.tp || []).map((v,i)=>`<div class="s24-level tp"><b>TP${i+1}</b><span>${n(v)}</span></div>`).join("");
    const external = row.kind === "external"
      ? `<div class="s24-fact"><span>شناسه صرافی</span><strong dir="ltr">${esc(row.provider_id || "—")}</strong></div><div class="s24-fact"><span>آخرین مشاهده</span><strong>${faDate(row.observed_at)}</strong></div>`
      : "";
    return `<div class="hero"><span>${esc(row.origin_label)}</span><strong dir="ltr">${esc(row.symbol || "—")}</strong><span>${esc(row.exchange || "")} · ${esc(row.side || "")}</span></div>
      <div class="s24-trade-levels"><div class="s24-level"><b>Entry</b><span>${n(row.entry)}</span></div><div class="s24-level"><b>Amount</b><span>${n(row.amount)}</span></div>${levels}${row.stop_loss ? `<div class="s24-level sl"><b>Stop Loss</b><span>${n(row.stop_loss)}</span></div>` : ""}</div>
      <div class="s24-fact"><span>وضعیت</span><strong>${esc(row.state_label || row.state || "—")}</strong></div>${external}`;
  }

  async function selectTrade(row) {
    state.selectedTrade = row;
    qs("[data-trade-symbol]").textContent = row.symbol || row.key;
    qs("[data-trade-origin]").textContent = row.origin_label || "—";
    qs("[data-trade-status]").textContent = row.state_label || row.state || "—";
    qs("[data-trade-detail]").innerHTML = tradeDetail(row);
    const canvas = qs("[data-trade-chart]"), empty = qs("[data-trade-chart-empty]");
    if (!row.market_id) {
      empty.hidden = false; empty.textContent = "برای این رکورد خارجی هنوز بازار متناظر همگام نشده است.";
      drawChart(canvas, { candles: [] }, empty); return;
    }
    const params = { market: row.market_id, interval: "5m", bars: 300 };
    if (row.kind === "paper") params.trade = row.id;
    if (row.kind === "external") params.external = row.id;
    try { await chartFor(params, canvas, empty); } catch (error) { empty.hidden = false; empty.textContent = error.message; }
  }

  async function refreshTrades() {
    const button = qs("[data-trades-refresh]");
    const stateNode = qs("[data-trade-refresh-state]");
    button.disabled = true; stateNode.textContent = "در حال Sync واقعی صرافی…";
    try {
      const payload = await api(appPath("/api/v1/trades/refresh/"), { method: "POST", body: "{}" });
      stateNode.textContent = `آخرین Sync: ${faDate(payload.as_of)} · ${payload.open} باز`;
      state.trades = payload.trades || [];
      renderTrades();
      toast("اطلاعات حساب‌ها و معاملات از صرافی تازه‌سازی شد.");
    } catch (error) {
      stateNode.textContent = "خطا در تازه‌سازی";
      toast(error.message, true);
    } finally { button.disabled = false; }
  }

  let marketTimer = null;

  function chooseMarket(button) {
    const canvas=qs("[data-newtrade-chart]");chartPayloads.delete(canvas);
    window.CryptoSniperChart.reset(canvas,chartStatuses.get(canvas));
    qs("[data-newtrade-form] [name=entry_price]").value="";
    qs("[data-newtrade-empty]").hidden=false;qs("[data-newtrade-empty]").textContent="در حال دریافت نمودار بازار…";
    chartRequests.set(canvas,(chartRequests.get(canvas)||0)+1);chartInFlight.delete(canvas);
    invalidateFixedLoss("بازار تغییر کرد؛ Fix Loss را دوباره محاسبه کنید.");
    state.market = {
      id: Number(button.dataset.marketId),
      symbol: button.dataset.marketSymbol,
      exchange: button.dataset.marketExchange,
    };
    const box = qs("[data-market-results]");
    qs("[data-market-hidden]").value = String(state.market.id);
    qs("[data-market-search]").value = state.market.symbol;
    qs("[data-newtrade-symbol]").textContent = state.market.symbol;
    qs("[data-newtrade-exchange]").textContent = state.market.exchange;
    if (box) box.hidden = true;
    searchGeneration++; searchBusy=false;
    loadNewTradeChart();
    loadFeeStatus();
  }

  let searchGeneration=0;
  let searchBusy=false;
  let searchedTerm="";
  async function searchMarkets(term = "", polling=false) {
    if (polling && searchBusy) return;
    const generation=++searchGeneration;
    searchedTerm=term;
    searchBusy=true;
    const box = qs("[data-market-results]");
    const account = qs("[data-account-select]");
    if (!box || !account || !account.value) {
      if (box) {
        box.hidden = false;
        box.innerHTML = "<div class='s24-empty-inline'>ابتدا حساب صرافی را انتخاب کنید.</div>";
      }
      searchBusy=false; return;
    }
    const accountId=account.value;
    try {
      const query = new URLSearchParams({account: accountId, q: term.trim()});
      const payload = await api(appPath("/api/v1/markets/search/?") + query.toString());
      if(generation!==searchGeneration || account.value!==accountId || (polling&&box.hidden))return;
      const rows = payload.results || [];
      box.innerHTML = rows.map((m) =>
        `<button type="button" data-market-id="${m.id}" data-market-symbol="${esc(m.symbol)}" data-market-exchange="${esc(m.exchange)}">
           <strong dir="ltr">${esc(m.symbol)}</strong>
           <span>${esc(m.exchange_name)} · ${esc(m.market_type)}${m.metadata_fresh ? " · synced" : ""} · ${m.quote?.price ? n(m.quote.price) + (m.quote.stale ? " (قدیمی)" : "") : "قیمت نامعلوم"}</span>
         </button>`
      ).join("") || "<div class='s24-empty-inline'>برای این حساب بازار خوانا پیدا نشد؛ Sync صرافی یا مجوز Read را بررسی کنید.</div>";
      box.hidden = false;
      qsa("[data-market-id]", box).forEach((button) => button.addEventListener("click", () => chooseMarket(button)));
    } catch (error) {
      if(generation===searchGeneration&&!polling){box.hidden = false;box.innerHTML = `<div class="s24-empty-inline">${esc(error.message)}</div>`;}
    } finally { if(generation===searchGeneration)searchBusy=false; }
  }

  async function loadNewTradeChart() {
    if (!state.market) return;
    try {
      const payload = await chartFor(
        { market: state.market.id, interval: state.interval, bars: 300 },
        qs("[data-newtrade-chart]"), qs("[data-newtrade-empty]")
      );
      if (!payload) return;
      const provider = qs("[data-market-provider]");
      if (provider) provider.textContent = (payload.provider_label || payload.provider || "داده عمومی بازار") + (payload.quote?.observed_at ? " · " + faDate(payload.quote.observed_at) : "");
      const label = qs("[data-market-live-label]");
      const last = payload.candles?.at(-1);
      if (label) label.textContent = payload.quote?.price && !payload.quote.stale
        ? `قیمت فعلی ${n(payload.quote.price)} ${payload.market?.price_unit||""}`
        : last ? `آخرین کندل ${n(last.close)} · قیمت لحظه‌ای تأیید نشده` : "قیمت تازه در دسترس نیست";
      const entry = qs('[data-newtrade-form] [name="entry_price"]');
      if (entry && qs('[data-newtrade-form] [name="entry_mode"]')?.value === "market") {
        entry.value = payload.quote?.price && !payload.quote.stale ? payload.quote.price : "";
      } else if (entry && !entry.value && payload.quote?.price && !payload.quote.stale) entry.value = payload.quote.price;
      syncFixedLoss();
      updateNewTradeDistances();
      drawChart(qs("[data-newtrade-chart]"),payload,qs("[data-newtrade-empty]"));
    } catch (error) {
      qs("[data-newtrade-empty]").hidden = false;
      qs("[data-newtrade-empty]").textContent = error.message;
    }
  }

  function updateNewTradeDistances() {
    const form = qs("[data-newtrade-form]");
    const base = Number(form.elements.namedItem("entry_price")?.value);
    const sign = form.elements.namedItem("side")?.value === "short" ? -1 : 1;
    for (const name of ["tp1", "tp2", "tp3", "tp4"]) {
      const output = qs(`[data-distance="${name}"]`, form);
      const price = Number(form.elements.namedItem(name)?.value);
      if (!output) continue;
      const distance = (price - base) / base * 100 * sign;
      output.textContent = base > 0 && price > 0 && Number.isFinite(distance)
        ? `فاصله از ورود: ${new Intl.NumberFormat("fa-IR", {maximumFractionDigits:3}).format(distance)}٪${distance <= 0 ? " · جهت هدف را بررسی کنید" : ""}`
        : "فاصله از ورود: —";
    }
  }

  function updateEntryNote() {
    const form=qs("[data-newtrade-form]");
    const isMarket=form.elements.namedItem("entry_mode")?.value==="market";
    const paper=selectedCapabilities?.account?.environment==="paper" && selectedCapabilities?.account?.exchange==="simulator";
    const live=selectedCapabilities?.live;
    const note=qs("[data-entry-mode-note]");
    const blockers = (isMarket ? live?.market_blockers : live?.blockers) || [];
    const reason = blockers.map(item => item.label).join(" ");
    if(isMarket)note.textContent=paper
      ? "Market: اجرای شبیه‌ساز Paper پس از تأیید طرح و کنترل قیمت؛ بدون ارسال سفارش واقعی."
      : live?.market_ready
        ? "Market: قیمت اجرا تضمین‌شده نیست. بررسی نهایی و پذیرش واقعی حساب لازم است."
        : `Market واقعی در دسترس نیست؛ قیمت فقط برآورد است. ${reason}`;
    else note.textContent=live?.limit_ready
      ? "Limit: بعد از ساخت و تأیید طرح، مسیر بررسی سفارش واقعی در دسترس است."
      : `Limit: پیش‌نویس بدون سفارش واقعی. ${reason || "Live نیازمند پذیرش صرافی و مجوز حساب است."}`;
  }

  function updateNewTradeMode() {
    const form = qs("[data-newtrade-form]");
    const isMarket = form.elements.namedItem("entry_mode")?.value === "market";
    const entry = form.elements.namedItem("entry_price");
    entry.readOnly = isMarket;
    updateEntryNote();
    if (isMarket) { entry.value = ""; loadNewTradeChart(); }
    syncFixedLoss();
    updateNewTradeDistances();
  }

  let feeGeneration = 0, feeAdapter = "", feeRefreshAuthorized = false;
  const feeRequests = new Map();
  const quoteBalanceRequests = new Map();
  function selectedFeeContext() {
    return {account: qs("[data-account-select]")?.value || "", market: String(state.market?.id || "")};
  }
  function renderFeeStatus(fee) {
    const node = qs("[data-account-fee-status]");
    if (!node) return;
    const rate = value => value == null ? "—" : n(Number(value) * 100) + "%";
    feeRefreshAuthorized = Boolean(fee?.refresh_authorized);
    node.textContent = fee?.taker_fee != null
      ? "Maker: " + rate(fee.maker_fee) + " · Taker: " + rate(fee.taker_fee) + " · " + fee.message + (fee.fee_observed_at ? " · " + faDate(fee.fee_observed_at) : "")
      : fee?.message || "نرخ کارمزد حساب دریافت نشده است.";
  }
  function resetFeeStatus() {
    feeGeneration++;
    feeAdapter = "";
    feeRefreshAuthorized = false;
    const button = qs("[data-refresh-fee]");
    if (button) button.disabled = true;
    qs("[data-refresh-quote-balance]").disabled = true;
    qs("[data-quote-balance-status]").textContent = "ابتدا حساب و بازار را انتخاب کنید.";
    const save = qs("[data-save-owner-fee]");
    if (save) save.disabled = false;
    const panel = qs("[data-owner-fee-panel]");
    if (panel) { panel.hidden = true; panel.open = false; }
    qs("[data-maker-percent]").value = "";
    qs("[data-taker-percent]").value = "";
    qs("[data-confirm-owner-fee]").checked = false;
    qs("[data-account-fee-status]").textContent = "ابتدا حساب و بازار را انتخاب کنید.";
  }
  async function loadFeeStatus() {
    resetFeeStatus();
    const selection = selectedFeeContext(), generation = feeGeneration;
    if (!selection.account || !selection.market) return;
    qs("[data-account-fee-status]").textContent = "در حال بررسی کارمزد حساب…";
    try {
      const query = new URLSearchParams(selection);
      const result = await api(appPath("/api/v1/manual/context/") + "?" + query);
      if (generation !== feeGeneration) return;
      feeAdapter = result.account?.adapter || "";
      qs("[data-owner-fee-panel]").hidden = !["nobitex", "bitunix", "lbank"].includes(feeAdapter);
      qs("[data-refresh-fee]").disabled = !["nobitex", "bitunix", "lbank"].includes(feeAdapter);
      renderFeeStatus(result.fee);
      renderQuoteBalance(result.balance, result.market?.quote_asset);
      const canReadQuote = ["nobitex", "bitunix", "lbank"].includes(feeAdapter) &&
        result.market?.market_type === "spot";
      qs("[data-refresh-quote-balance]").disabled = !canReadQuote;
      if (canReadQuote && (!result.balance || result.balance.stale)) await changeQuoteBalance(false);
      if (generation !== feeGeneration) return;
      if (feeRefreshAuthorized && !result.fee?.fee_verified) await changeFee("refresh");
    } catch (error) {
      if (generation === feeGeneration) qs("[data-account-fee-status]").textContent = error.message;
    }
  }
  function renderQuoteBalance(balance, unit="") {
    const status = qs("[data-quote-balance-status]");
    status.textContent = balance
      ? "آزاد: " + n(balance.free) + " " + balance.asset +
        (balance.locked != null ? " · قفل: " + n(balance.locked) : "") +
        (balance.total != null ? " · کل: " + n(balance.total) : "") +
        (balance.stale ? " · قدیمی" : " · تازه") + " · " + faDate(balance.captured_at)
      : "موجودی آزاد " + unit + " دریافت نشده است.";
  }

  async function changeQuoteBalance(force=true) {
    const selection = selectedFeeContext(), generation = feeGeneration;
    if (!selection.account || !selection.market) return;
    if (quoteBalanceRequests.has(generation)) return quoteBalanceRequests.get(generation);
    const button = qs("[data-refresh-quote-balance]");
    button.disabled = true;
    qs("[data-quote-balance-status]").textContent = "در حال دریافت موجودی واقعی…";
    const pending = (async () => {
      try {
        const result = await api(appPath("/api/v1/manual/balance/"), {
          method: "POST", body: JSON.stringify({...selection, force})
        });
        if (generation !== feeGeneration) return;
        renderQuoteBalance(result.balance);
        loadBalance();
      } catch (error) {
        if (generation === feeGeneration) qs("[data-quote-balance-status]").textContent = error.message;
      } finally {
        quoteBalanceRequests.delete(generation);
        if (generation === feeGeneration) button.disabled = false;
      }
    })();
    quoteBalanceRequests.set(generation, pending);
    return pending;
  }

  async function changeFee(action) {
    const selection = selectedFeeContext(), generation = feeGeneration;
    if (!selection.account || !selection.market) return;
    if (feeRequests.has(generation)) return feeRequests.get(generation);
    const body = {...selection, action};
    if (action === "owner_observed") {
      body.maker_percent = qs("[data-maker-percent]").value.trim();
      body.taker_percent = qs("[data-taker-percent]").value.trim();
      body.confirmed = qs("[data-confirm-owner-fee]").checked;
      if (!body.confirmed || !body.maker_percent || !body.taker_percent) {
        qs("[data-account-fee-status]").textContent = "نرخ‌های واقعی مشاهده‌شده و تأیید را تکمیل کنید.";
        return;
      }
    } else if (feeAdapter === "lbank" && !feeRefreshAuthorized) {
      body.confirm_v3_read_only = window.confirm("آیا کلید این حساب، کلید LBank V3 است و اجازه دریافت فقط‌خواندنی کارمزد را می‌دهید؟");
      if (!body.confirm_v3_read_only) return;
    }
    const refresh = qs("[data-refresh-fee]"), save = qs("[data-save-owner-fee]");
    refresh.disabled = save.disabled = true;
    qs("[data-account-fee-status]").textContent = "در حال ثبت یا دریافت کارمزد…";
    const pending = (async () => {
    try {
      const result = await api(appPath("/api/v1/manual/fee/"), {method:"POST", body:JSON.stringify(body)});
      if (generation !== feeGeneration) return;
      invalidateFixedLoss("کارمزد تغییر کرد؛ Fix Loss را دوباره محاسبه کنید.");
      renderFeeStatus(result.fee);
    } catch (error) {
      if (generation === feeGeneration) qs("[data-account-fee-status]").textContent = error.message;
    } finally {
      feeRequests.delete(generation);
      if (generation === feeGeneration) {
        save.disabled = false;
        refresh.disabled = false;
      }
    }
    })();
    feeRequests.set(generation, pending);
    return pending;
  }

  let fixedLossGeneration = 0, fixedLossApplied = null, fixedLossSignature = "";
  function fixedLossInputs() {
    const form = qs("[data-newtrade-form]");
    return {
      account: form.elements.namedItem("account")?.value || "",
      market: state.market ? String(state.market.id) : "",
      entry: form.elements.namedItem("entry_price")?.value || "",
      stop: form.elements.namedItem("stop_loss")?.value || "",
      side: form.elements.namedItem("side")?.value || "",
      entry_mode: form.elements.namedItem("entry_mode")?.value || "",
      risk_mode: qs("[data-fix-loss-mode]")?.value || "usdt",
      risk_value: qs("[data-fix-loss-value]")?.value.trim() || "",
      slippage_percent: qs("[data-fix-loss-slippage]")?.value.trim() || "0",
    };
  }
  function invalidateFixedLoss(message) {
    fixedLossGeneration++;
    const capital = qs('[data-newtrade-form] [name="capital"]');
    if (fixedLossApplied && capital.value === fixedLossApplied.capital) capital.value = "";
    fixedLossApplied = null;
    qs("[data-fix-loss-results]").hidden = true;
    qs("[data-fix-loss-status]").textContent = message;
    qs("[data-fix-loss-apply]").disabled = false;
  }
  function syncFixedLoss() {
    const data = fixedLossInputs(), signature = JSON.stringify(data);
    if (signature !== fixedLossSignature) {
      if (fixedLossSignature) invalidateFixedLoss("ورودی تغییر کرد؛ Fix Loss را دوباره محاسبه کنید.");
      fixedLossSignature = signature;
    }
    const capital = qs('[data-newtrade-form] [name="capital"]');
    if (fixedLossApplied && capital.value !== fixedLossApplied.capital) {
      fixedLossApplied = null;
      qs("[data-fix-loss-results]").hidden = true;
      qs("[data-fix-loss-status]").textContent = "مبلغ ورود به‌صورت دستی تغییر کرد.";
    }
  }
  async function requestFixedLoss(data) {
    return api(appPath("/api/v1/manual/fix-loss/"), {method: "POST", body: JSON.stringify(data)});
  }
  async function applyFixedLoss() {
    syncFixedLoss();
    const data = fixedLossInputs(), signature = JSON.stringify(data);
    if (!data.account || !data.market || !data.entry || !data.stop || !data.risk_value) {
      qs("[data-fix-loss-status]").textContent = "حساب، بازار، Entry، SL و حد زیان را کامل کنید.";
      return;
    }
    if (data.entry_mode !== "limit" || data.side !== "long" || !state.market?.symbol.endsWith("/USDT")) {
      qs("[data-fix-loss-status]").textContent = "Fix Loss فعلاً فقط برای Long Spot USDT با ورود Limit است.";
      return;
    }
    const capitalInput = qs('[data-newtrade-form] [name="capital"]'), beforeCapital = capitalInput.value;
    const generation = ++fixedLossGeneration, button = qs("[data-fix-loss-apply]");
    button.disabled = true;
    qs("[data-fix-loss-status]").textContent = "در حال محاسبه با اطلاعات حساب منتخب…";
    try {
      const result = await requestFixedLoss(data);
      if (generation !== fixedLossGeneration || signature !== JSON.stringify(fixedLossInputs())) return;
      if (capitalInput.value !== beforeCapital) { invalidateFixedLoss("مبلغ ورود در زمان محاسبه تغییر کرد؛ دوباره محاسبه کنید."); return; }
      capitalInput.value = result.capital;
      fixedLossApplied = {...result, signature};
      const amount = value => money(value, "USDT") + " USDT";
      qs("[data-fix-loss-capital]").textContent = amount(result.capital);
      qs("[data-fix-loss-estimate]").textContent = amount(result.estimated_loss);
      qs("[data-fix-loss-available]").textContent = amount(result.available_usdt);
      qs("[data-fix-loss-reserved]").textContent = amount(result.reserved_usdt);
      qs("[data-fix-loss-quantity]").textContent = result.quantity;
      qs("[data-fix-loss-fees]").textContent = money(result.entry_fee, "USDT") + " / " + amount(result.exit_fee);
      qs("[data-fix-loss-slip]").textContent = amount(result.slippage_cost);
      qs("[data-fix-loss-distance]").textContent = n(result.stop_distance_percent) + "%";
      qs("[data-fix-loss-results]").hidden = false;
      qs("[data-fix-loss-status]").textContent = "مبلغ ورود اعمال شد؛ قبل از ساخت برنامه قابل تغییر است."
        + (result.capped_by_available ? " محدود به موجودی قابل تخصیص." : "");
    } catch (error) {
      if (generation === fixedLossGeneration) invalidateFixedLoss(error.message);
    } finally {
      if (generation === fixedLossGeneration) button.disabled = false;
    }
  }

  const reviewDialog=qs("[data-real-spot-review]");
  qs("[data-real-spot-cancel]")?.addEventListener("click",()=>reviewDialog?.close());
  function showRealSpotReview(plan) {
    const terms=plan.snapshot || {};
    const account=selectedCapabilities?.account || {};
    const market=terms.entry_mode==="market";
    const side=terms.order_side || (terms.direction==="short"?"sell":terms.direction==="long"?"buy":null);
    const validSide=side==="buy" || side==="sell";
    const aligned=String(account.id)===String(plan.account_id) && String(state.market?.id)===String(plan.market_id);
    const ready=validSide && aligned && (market ? selectedCapabilities?.live?.market_ready : selectedCapabilities?.live?.limit_ready);
    const blockers=(market ? selectedCapabilities?.live?.market_blockers : selectedCapabilities?.live?.blockers)||[];
    const targets=terms.targets || [];
    const rows=[
      ["حساب و صرافی", [aligned ? account.label : "#"+plan.account_id,terms.exchange].filter(Boolean).join(" · ")],
      ["بازار",terms.market_symbol],["جهت",side==="sell"?"فروش دارایی موجود Spot":side==="buy"?"خرید Spot":"جهت نامعتبر"],["نوع سفارش",market?"Market":"Limit"],
      [market?"قیمت مرجع":"قیمت Limit",terms.entry_price],["مقدار",terms.quantity ? terms.quantity+" "+(terms.base_asset||"") : null],
      ["ارزش سفارش",terms.notional ? terms.notional+" "+terms.quote_asset : null],
      ["کارمزد تخمینی",terms.fee_verified ? terms.estimated_entry_fee_amount+" "+terms.estimated_entry_fee_asset : "نرخ اجرای واقعی تأیید نشده"],
      ["موجودی آزاد",terms.balance_free != null ? terms.balance_free+" "+terms.balance_asset : null],
      ["مانده تخمینی قبل از رزروهای دیگر",terms.balance_remaining != null ? terms.balance_remaining+" "+terms.balance_asset : null],
      ["لغزش قیمت",market?"بازه کنترل مرجع ۱٪؛ تضمین اجرا نیست":"Limit؛ قیمت مشخص"],
      ...[1,2,3,4].map((slot)=>["TP"+slot,targets[slot-1]?.price]),
      ["SL",terms.stop_loss]
    ];
    qs("[data-real-spot-review-details]").innerHTML='<div class="s24-detail-facts">'+rows.map(([key,val])=>
      '<div class="s24-fact"><span>'+esc(key)+'</span><strong dir="auto">'+esc(val||"—")+'</strong></div>').join("")+'</div>';
    qs("[data-real-spot-review-notice]").textContent=ready
      ?"هنوز هیچ سفارشی ارسال نشده است. برای تأیید نهایی و کنترل دوباره ادامه دهید؛ TP/SL خودکار تضمین نشده‌اند."
      :"ارسال واقعی در دسترس نیست؛ هیچ سفارشی ثبت نشده است. "+blockers.map(x=>x.label).join(" ");
    const next=qs("[data-real-spot-continue]");
    next.hidden=!ready;
    if(ready)next.href=appPath(`/manual/${plan.id}/live/`);else next.removeAttribute("href");
    reviewDialog.showModal();
  }
  let submitBusy=false, previousSubmission=null;
  async function submitTrade(event) {
    event.preventDefault();
    if(submitBusy)return;
    const form = event.currentTarget;
    const status = qs("[data-newtrade-status]");
    if (!state.market) { status.textContent = "بازار را انتخاب کنید."; return; }
    const fd = new FormData(form);
    const body = {
      account: fd.get("account"), market: String(state.market.id), source: "manual",
      entry_mode: fd.get("entry_mode") || "limit",
      side: fd.get("side"), entry_price: fd.get("entry_price"),
      tp1: fd.get("tp1"), tp2: fd.get("tp2") || "", tp3: fd.get("tp3") || "", tp4: fd.get("tp4") || "",
      stop_loss: fd.get("stop_loss"), capital: fd.get("capital"), leverage: "1",
      trailing_sl: fd.get("trailing_sl") === "on",
      percentage_trailing: fd.get("percentage_trailing") === "on",
      trailing_trigger: fd.get("trailing_trigger") || "tp1",
      trailing_distance: fd.get("trailing_distance") || "1",

    };
    const digest=JSON.stringify(body);
    if(previousSubmission?.digest!==digest)previousSubmission={digest,token:crypto.randomUUID()};
    body.client_token=previousSubmission.token;
    submitBusy=true;
    const button=form.querySelector('[type="submit"]');button.disabled=true;
    status.textContent = "در حال ساخت برنامه معامله…";
    try {
      const selectedGeneration = feeGeneration;
      if (feeRequests.has(selectedGeneration)) {
        status.textContent = "در حال تکمیل همگام‌سازی کارمزد…";
        await feeRequests.get(selectedGeneration);
      }
      if (quoteBalanceRequests.has(selectedGeneration)) {
        status.textContent = "در حال تکمیل همگام‌سازی موجودی…";
        await quoteBalanceRequests.get(selectedGeneration);
      }
      if (selectedGeneration !== feeGeneration) throw new Error("حساب یا بازار تغییر کرد؛ دوباره ثبت کنید.");
      if (fixedLossApplied) {
        const expected = fixedLossApplied;
        const fresh = await requestFixedLoss(fixedLossInputs());
        if (expected !== fixedLossApplied || expected.signature !== JSON.stringify(fixedLossInputs()) ||
            fresh.capital !== expected.capital || fresh.quantity !== expected.quantity ||
            fresh.estimated_loss !== expected.estimated_loss) {
          invalidateFixedLoss("شرایط Fix Loss تغییر کرده است؛ دوباره محاسبه کنید.");
          throw new Error("شرایط Fix Loss تغییر کرده است؛ دوباره محاسبه کنید.");
        }
      }
      const payload = await api(appPath("/api/v1/manual/plans/"), {method:"POST", body:JSON.stringify(body)});
      if(reviewDialog){status.textContent="اطلاعات بررسی شد؛ سفارش ارسال نشده است.";showRealSpotReview(payload.plan);}
      else {status.innerHTML = `برنامه #${payload.plan.id} ساخته شد. <a href="${appPath(`/manual/${payload.plan.id}/`)}">مشاهده و تأیید</a>`;toast("برنامه معامله ساخته شد.");}
    } catch (error) {
      status.textContent = error.message;
      toast(error.message, true);
    } finally { submitBusy=false; button.disabled=false; }
  }

  function restartPolling() {
    if (state.poller) clearInterval(state.poller);
    state.poller = setInterval(() => {
      if (document.hidden) return;
      if (state.route === "overview") loadOverview();
      if (state.route === "inbox" && state.selectedSignal?.market_id) {
        chartFor({ market: state.selectedSignal.market_id, signal: state.selectedSignal.id, interval: "5m", bars: 300 }, qs("[data-signal-chart]"), qs("[data-signal-chart-empty]")).catch(()=>{});
      }
      if (state.route === "trades") {refreshTradeMarks();if(state.selectedTrade?.market_id)selectTrade(state.selectedTrade);}
      if (state.route === "newtrade") {
        loadBalance(true);
        if(state.market)loadNewTradeChart();
        if(!qs("[data-market-results]").hidden)searchMarkets(searchedTerm,true);
      }
    }, 2000);
  }

  qs("[data-signal-view]").addEventListener("click", (e) => {
    const button = e.target.closest("[data-view]"); if (!button) return;
    state.signalView = button.dataset.view; setActive(e.currentTarget, "view", state.signalView); state.selectedSignal = null; loadSignals();
    qs("[data-signals-bulk]").textContent = state.signalView === "trash" ? "بازیابی انتخاب‌ها" : "انتقال انتخاب‌ها به سطل زباله";
    if (state.signalView === "trash") {
      qs("[data-signal-detail]").textContent = "سیگنال‌های سطل زباله را بازیابی کنید تا جزئیاتشان نمایش داده شود.";
      qs("[data-signal-symbol]").textContent = "سطل زباله";
      drawChart(qs("[data-signal-chart]"), {candles: []}, qs("[data-signal-chart-empty]"));
    }
  });
  qs("[data-signal-layout]").addEventListener("click", (e) => {
    const button = e.target.closest("[data-layout]"); if (!button) return;
    state.signalLayout = button.dataset.layout; setActive(e.currentTarget, "layout", state.signalLayout); renderSignals();
  });
  qs("[data-signal-add-form]")?.addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const data = new FormData(form);
      await api(appPath("/api/v1/inbox/receive/"), {
        method: "POST", body: JSON.stringify({ method: data.get("method"), text: data.get("text") })
      });
      form.reset();
      form.closest("details").open = false;
      state.signalView = "active";
      setActive(qs("[data-signal-view]"), "view", state.signalView);
      state.selectedSignal = null;
      await loadSignals();
      toast("سیگنال ثبت شد.");
    } catch (error) {
      toast(error.message, true);
    } finally {
      button.disabled = false;
    }
  });
  qs("[data-signals-reload]").addEventListener("click", loadSignals);
  qs("[data-signals-bulk]").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const ids = qsa("[data-signal-check]:checked", qs("[data-signal-list]")).map((el) => Number(el.dataset.signalCheck));
    if (!ids.length) { toast("ابتدا سیگنال‌ها را انتخاب کنید."); return; }
    button.disabled = true;
    try {
      const action = state.signalView === "trash" ? "restore" : "trash";
      const result = await api(appPath("/api/v1/inbox/bulk/"), {method:"POST", body:JSON.stringify({action, ids})});
      toast(`${result.changed} سیگنال ${action === "trash" ? "به سطل زباله منتقل شد" : "بازیابی شد"}.`);
      state.selectedSignal = null; await loadSignals();
    } catch (error) { toast(error.message, true); }
    finally { button.disabled = false; }
  });
  qs("[data-trade-view]").addEventListener("click", (e) => {
    const button = e.target.closest("[data-view]"); if (!button) return;
    state.tradeView = button.dataset.view; setActive(e.currentTarget, "view", state.tradeView); state.selectedTrade = null; loadTrades();
  });
  qs("[data-trades-refresh]").addEventListener("click", refreshTrades);
  qs("[data-newtrade-interval]").addEventListener("click", (e) => {
    const button = e.target.closest("[data-interval]"); if (!button) return;
    state.interval = button.dataset.interval; setActive(e.currentTarget, "interval", state.interval); loadNewTradeChart();
  });
  qs("[data-account-select]")?.addEventListener("change", () => {
    invalidateFixedLoss("حساب تغییر کرد؛ Fix Loss را دوباره محاسبه کنید.");
    state.market = null;
    resetFeeStatus();
    loadBalance();
    updateEntryNote();
    const chart=qs("[data-newtrade-chart]");chartRequests.set(chart,(chartRequests.get(chart)||0)+1);chartInFlight.delete(chart);
    chartPayloads.delete(chart);window.CryptoSniperChart.reset(chart,chartStatuses.get(chart));
    qs("[data-newtrade-empty]").hidden=false;qs("[data-newtrade-empty]").textContent="ابتدا بازار انتخاب شود.";
    qs("[data-newtrade-form] [name=entry_price]").value="";
    qs("[data-market-hidden]").value = "";
    qs("[data-market-search]").value = "";
    qs("[data-newtrade-symbol]").textContent = "بازار را انتخاب کنید";
    qs("[data-newtrade-exchange]").textContent = "—";
    searchMarkets("");
  });
  qs("[data-market-search]")?.addEventListener("focus", (e) => searchMarkets(e.target.value));
  qs("[data-market-search]")?.addEventListener("input", (e) => {
    searchGeneration++; searchedTerm=e.target.value; searchBusy=false;
    clearTimeout(marketTimer); marketTimer = setTimeout(() => searchMarkets(e.target.value), 180);
  });
  qs("[data-newtrade-form]")?.addEventListener("submit", submitTrade);
  qs("[data-newtrade-form]")?.addEventListener("input", () => {
    syncFixedLoss();
    updateNewTradeDistances();const canvas=qs("[data-newtrade-chart]"),payload=chartPayloads.get(canvas);
    if(payload&&Number(payload.market?.id)===Number(state.market?.id)&&payload.interval===state.interval)
      drawChart(canvas,payload,qs("[data-newtrade-empty]"));
  });
  qs('[data-newtrade-form] [name="entry_mode"]')?.addEventListener("change", updateNewTradeMode);
  qs("[data-fix-loss-mode]")?.addEventListener("change", () => {
    const isPercent = qs("[data-fix-loss-mode]").value === "percent";
    qs("[data-fix-loss-label]").textContent = isPercent ? "درصد زیان از موجودی قابل تخصیص" : "حد زیان USDT";
    qs("[data-fix-loss-value]").value = "";
    syncFixedLoss();
  });
  qs("[data-fix-loss-apply]")?.addEventListener("click", applyFixedLoss);
  qs("[data-refresh-quote-balance]")?.addEventListener("click", () => changeQuoteBalance(true));
  qs("[data-refresh-fee]")?.addEventListener("click", () => changeFee("refresh"));
  qs("[data-save-owner-fee]")?.addEventListener("click", () => changeFee("owner_observed"));
  window.addEventListener("hashchange", route);
  document.addEventListener("visibilitychange", restartPolling);

  route();
  restartPolling();
})();
