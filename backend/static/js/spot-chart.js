(() => {
  "use strict";
  const states = new WeakMap();
  const positive = value => Number.isFinite(Number(value)) && value !== null && Number(value) > 0;
  function bounds(candles) {
    const low = Math.min(...candles.map(row => row.low));
    const high = Math.max(...candles.map(row => row.high));
    const pad = Math.max((high - low) * .075, high * .0005, Number.MIN_VALUE);
    return [Math.max(Number.MIN_VALUE, low - pad), high + pad];
  }
  function fmt(value, span) {
    const digits = Math.max(0, Math.min(16, Math.ceil(-Math.log10(span / 5)) + 1));
    return Number(value).toLocaleString("en-US", {maximumFractionDigits:digits, minimumFractionDigits:0});
  }
  function mergeRows(oldRows, newRows, anchor=null) {
    const rows=[...new Map([...oldRows,...newRows].map(row=>[row.time,row])).values()].sort((a,b)=>a.time-b.time);
    if(rows.length<=1800)return rows;
    if(anchor===null)return rows.slice(-1800);
    const index=rows.findIndex(row=>row.time>=anchor);
    const start=Math.max(0,Math.min(rows.length-1800,index-900));
    return rows.slice(start,start+1800);
  }
  function viewportAnchor(state){
    return state.offset>0?state.rows[state.rows.length-state.offset-1]?.time??null:null;
  }
  function restoreAnchor(state,anchor){
    if(anchor===null){state.offset=0;return;}
    const idx=state.rows.findIndex(row=>row.time>=anchor);
    state.offset=idx<0?0:Math.max(0,state.rows.length-1-idx);
  }
  function init(canvas, status) {
    const state = {rows:[], levels:[], payload:null, count:120, offset:0, hover:null, loader:null, loading:false};
    const controls = document.createElement("div");
    controls.className = "s24-chart-controls";
    controls.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;margin:6px 0;align-items:center";
    const button = (label, action) => {
      const node = document.createElement("button");
      node.type = "button"; node.className = "s24-button"; node.textContent = label;
      node.addEventListener("click", action); controls.append(node); return node;
    };
    const controller=new AbortController();state.controller=controller;
    const eventOptions={signal:controller.signal};
    let frame=0;
    const redraw=()=>{if(frame||document.hidden)return;frame=requestAnimationFrame(()=>{frame=0;if(!document.hidden&&canvas.clientWidth)draw(canvas,status,state);});};
    state.cancelFrame=()=>{if(frame)cancelAnimationFrame(frame);frame=0;};
    const panel=canvas.closest(".s24-chart-panel");
    button("زوم +", () => {state.count=Math.max(20, Math.floor(state.count*.7)); redraw();});
    button("زوم −", () => {state.count=Math.min(state.rows.length || 300, Math.ceil(state.count*1.4)); redraw();});
    button("قدیمی‌تر", () => {state.offset=Math.min(Math.max(0,state.rows.length-state.count),state.offset+Math.ceil(state.count/3)); redraw();});
    button("جدیدتر", () => {state.offset=Math.max(0,state.offset-Math.ceil(state.count/3)); redraw();});
    button("نمای کامل", () => {state.count=Math.max(20,state.rows.length);state.offset=0;redraw();});
    const full=button("تمام‌صفحه",async()=>{
      try{if(document.fullscreenElement===panel)await document.exitFullscreen();else if(panel?.requestFullscreen)await panel.requestFullscreen();else state.notice="تمام‌صفحه توسط مرورگر پشتیبانی نمی‌شود.";}
      catch(_){state.notice="تمام‌صفحه در دسترس نیست.";}redraw();
    });
    document.addEventListener("fullscreenchange",()=>{full.textContent=document.fullscreenElement===panel?"خروج از تمام‌صفحه":"تمام‌صفحه";redraw();},eventOptions);
    state.loadButton = button("دریافت تاریخچه قبل", async () => {
      if (state.loading || !state.loader || !state.rows.length) return;
      state.loading=true;state.loadButton.disabled=true;
      const key=state.key, before=state.rows[0].time;
      try {
        const data=await state.loader(before);
        if (state.key!==key) return;
        const older=(data.candles||[]).filter(row=>row.time<before);
        if (older.length) {
          const anchor=viewportAnchor(state)??state.rows[0].time;
          state.rows=mergeRows(older,state.rows,anchor);
          restoreAnchor(state,anchor);
          state.offset=Math.min(Math.max(0,state.rows.length-state.count),state.offset+Math.ceil(state.count/2));
          state.notice="";
        } else state.notice="تاریخچه قدیمی‌تر در دسترس نیست.";
      } catch (_) {state.notice="دریافت تاریخچه قدیمی‌تر ناموفق بود.";}
      finally {state.loading=false;state.loadButton.disabled=!state.loader;redraw();}
    });
    state.loadButton.disabled=true;
    const anchor=canvas.closest(".s24-chart-wrap")||canvas;
    anchor.before(controls);
    state.readout = document.createElement("output");
    state.readout.style.cssText="display:block;min-height:1.4em;direction:ltr;font-size:12px";
    anchor.after(state.readout);
    canvas.style.touchAction="pan-y";
    canvas.addEventListener("pointerdown",event=>{
      if(event.button!==0)return;
      state.drag={id:event.pointerId,x:event.clientX,offset:state.offset};
      canvas.setPointerCapture?.(event.pointerId);
    },eventOptions);
    canvas.addEventListener("pointermove", event => {
      const rect=canvas.getBoundingClientRect();
      if(state.drag?.id===event.pointerId){
        const pixels=Math.max(1,(rect.width-Math.min(105,rect.width*.32)-8)/Math.max(1,Math.min(state.rows.length,state.count)));
        state.offset=Math.max(0,Math.min(Math.max(0,state.rows.length-state.count),state.drag.offset+Math.round((event.clientX-state.drag.x)/pixels)));
      }
      state.hover={x:event.clientX-rect.left,y:event.clientY-rect.top};redraw();
    },eventOptions);
    const endDrag=()=>{state.drag=null;redraw();};
    canvas.addEventListener("pointerup",endDrag,eventOptions);
    canvas.addEventListener("pointercancel",endDrag,eventOptions);
    canvas.addEventListener("lostpointercapture",endDrag,eventOptions);
    canvas.addEventListener("pointerleave",()=>{state.hover=null;redraw();},eventOptions);
    document.addEventListener("visibilitychange",()=>{if(document.hidden)state.cancelFrame();else redraw();},eventOptions);
    if (window.ResizeObserver){state.observer=new ResizeObserver(redraw);state.observer.observe(canvas);}
    state.controls=controls;state.redraw=redraw;
    states.set(canvas,state);return state;
  }
  function draw(canvas,status,state) {
    if (!state.payload) return;
    const payload=state.payload;
    const ratio=Math.min(window.devicePixelRatio||1,2);
    const width=Math.max(120,canvas.clientWidth),height=Math.max(200,canvas.clientHeight||290);
    canvas.width=Math.round(width*ratio);canvas.height=Math.round(height*ratio);
    const ctx=canvas.getContext("2d");ctx.scale(ratio,ratio);ctx.clearRect(0,0,width,height);
    const end=Math.max(0,state.rows.length-state.offset),start=Math.max(0,end-state.count);
    const candles=state.rows.slice(start,end);
    const freshness=payload.quote?.stale?"قیمت قدیمی/ناموجود":`قیمت ${payload.quote?.price??"—"}`;
    const unit=payload.market?.price_unit||"";
    const fetched=payload.history?.last_fetched_at;
    const when=fetched?new Date(fetched).toLocaleTimeString("fa-IR"):"—";
    status.textContent=`${payload.market?.symbol||""} · ${payload.provider_label||""} · ${freshness} ${unit} · ${state.rows.length} کندل · آخرین دریافت ${when}`+
      (payload.history?.error?` · خطای تاریخچه: ${payload.history.error}`:"")+(state.notice?` · ${state.notice}`:"");
    if (!candles.length) {status.textContent+=" · کندل در دسترس نیست";state.readout.textContent="";return;}
    // Price scale follows visible OHLC; distant order levels remain explicitly labelled.
    const [low,high]=bounds(candles),span=high-low;
    const left=8,right=Math.max(left+20,width-Math.min(105,width*.32)),top=14,bottom=height-60,volumeBottom=height-23;
    const y=value=>top+(high-value)/span*(bottom-top);
    const step=(right-left)/candles.length;
    ctx.font="11px sans-serif";ctx.textAlign="left";
    for(let i=0;i<=4;i++){
      const price=high-span*i/4,pos=y(price);
      ctx.strokeStyle="#8794a544";ctx.beginPath();ctx.moveTo(left,pos);ctx.lineTo(right,pos);ctx.stroke();
      ctx.fillStyle="#8492a6";ctx.fillText(fmt(price,span),right+3,pos+4);
    }
    const volumes=candles.map(row=>row.volume!=null&&Number.isFinite(Number(row.volume))&&Number(row.volume)>=0?Number(row.volume):null);
    const maxVolume=Math.max(0,...volumes.filter(v=>v!==null));
    ctx.fillStyle="#8492a6";ctx.fillText(volumes.some(v=>v!==null)?"Volume":"Volume —",left,bottom+12);
    candles.forEach((row,i)=>{
      const x=left+(i+.5)*step;
      ctx.strokeStyle=row.close>=row.open?"#15966c":"#e34d62";ctx.fillStyle=ctx.strokeStyle;
      ctx.beginPath();ctx.moveTo(x,y(row.high));ctx.lineTo(x,y(row.low));ctx.stroke();
      const t=y(Math.max(row.open,row.close)),b=y(Math.min(row.open,row.close));
      const w=Math.max(1,step*.65);ctx.fillRect(x-w/2,t,w,Math.max(1,b-t));
      if(volumes[i]!==null&&maxVolume>0){const h=volumes[i]/maxVolume*18;ctx.globalAlpha=.55;ctx.fillRect(x-w/2,volumeBottom-h,w,h);ctx.globalAlpha=1;}
    });
    for(const row of state.levels){
      const val=Number(row.price),pos=Math.max(top,Math.min(bottom,y(val)));
      const color=row.kind==="sl"?"#e34d62":row.kind==="entry"?"#3478e5":"#15966c";
      ctx.strokeStyle=color;ctx.fillStyle=color;ctx.setLineDash([4,3]);ctx.beginPath();
      ctx.moveTo(left,pos);ctx.lineTo(right,pos);ctx.stroke();ctx.setLineDash([]);
      ctx.fillText(`${row.label} ${val>high?"↑":val<low?"↓":""}${fmt(val,span)}`,left+4,Math.max(11,pos-3));
    }
    for(const marker of payload.overlay?.markers||[]){
      if(marker.time<candles[0].time||marker.time>candles[candles.length-1].time) continue;
      const i=candles.findIndex(row=>row.time>=marker.time);if(i<0)continue;
      const x=left+(i+.5)*step;ctx.strokeStyle="#d6a341";ctx.setLineDash([2,4]);
      ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,bottom);ctx.stroke();ctx.setLineDash([]);
    }
    ctx.fillStyle="#8492a6";
    for(let i=0;i<Math.min(4,candles.length);i++){
      const idx=Math.floor(i*(candles.length-1)/Math.max(1,Math.min(4,candles.length)-1));
      const date=new Date(candles[idx].time*1000);
      ctx.fillText(date.toLocaleTimeString("fa-IR",{hour:"2-digit",minute:"2-digit"}),Math.min(right-35,left+idx*step),height-7);
    }
    if(state.hover && state.hover.x>=left && state.hover.x<=right){
      const i=Math.min(candles.length-1,Math.max(0,Math.floor((state.hover.x-left)/step))),row=candles[i];
      const x=left+(i+.5)*step,yy=Math.max(top,Math.min(bottom,state.hover.y));
      ctx.strokeStyle="#8292aa";ctx.setLineDash([3,3]);ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,bottom);
      ctx.moveTo(left,yy);ctx.lineTo(right,yy);ctx.stroke();ctx.setLineDash([]);
      state.readout.textContent=`${new Date(row.time*1000).toLocaleString("fa-IR")} | O ${row.open} H ${row.high} L ${row.low} C ${row.close} V ${row.volume??"—"}`;
    }else state.readout.textContent="";
  }
  function render(canvas,status,payload,customLevels=null){
    if(!canvas||!status)return;
    const state=states.get(canvas)||init(canvas,status);
    const key=[payload.market?.id,payload.market?.exchange,payload.market?.symbol,payload.interval,payload.overlay?.type,payload.overlay?.id].join(":");
    if(key!==state.key){state.rows=[];state.offset=0;state.count=120;state.key=key;state.notice="";state.hover=null;state.loader=null;}
    const rows=(payload.candles||[]).filter(row=>
      Number.isFinite(row.time)&&[row.open,row.high,row.low,row.close].every(positive)&&
      row.low<=Math.min(row.open,row.close)&&row.high>=Math.max(row.open,row.close));
    const anchor=viewportAnchor(state);
    state.rows=mergeRows(state.rows,rows,anchor);
    restoreAnchor(state,anchor);
    state.levels=(customLevels??payload.overlay?.levels??[]).filter(row=>positive(row.price));
    state.payload=payload;state.loadButton.disabled=!state.loader||state.loading;
    if(!document.hidden&&canvas.clientWidth)draw(canvas,status,state);else state.redraw();
  }
  function setHistoryLoader(canvas,loader){
    const state=states.get(canvas);if(state){state.loader=loader;state.loadButton.disabled=!loader||state.loading;}
  }
  function reset(canvas,status){
    const state=states.get(canvas);if(state){state.rows=[];state.key=null;state.payload=null;state.loader=null;state.loadButton.disabled=true;state.readout.textContent="";}
    canvas?.getContext("2d").clearRect(0,0,canvas.width,canvas.height);
    if(status)status.textContent="در حال دریافت نمودار…";
  }
  function destroy(canvas){
    const state=states.get(canvas);if(!state)return;
    state.controller.abort();state.cancelFrame();state.observer?.disconnect();state.controls.remove();state.readout.remove();state.key=null;states.delete(canvas);
  }
  window.addEventListener("pagehide",event=>{if(!event.persisted)document.querySelectorAll("canvas").forEach(destroy);});
  window.CryptoSniperChart = Object.freeze({render,setHistoryLoader,reset,destroy,bounds,mergeRows});
})();
