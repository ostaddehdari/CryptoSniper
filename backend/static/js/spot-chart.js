(() => {
  "use strict";
  function render(canvas, status, payload, customLevels = []) {
    if (!canvas || !status) return;
    const candles = (payload.candles || []).filter(row =>
      [row.open, row.high, row.low, row.close].every(Number.isFinite)
    );
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(canvas.clientWidth, 300), height = 290;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    const ctx = canvas.getContext("2d");
    ctx.scale(ratio, ratio);
    ctx.clearRect(0, 0, width, height);
    if (!candles.length) {
      status.textContent = `${payload.provider_label || "بازار"} · کندل در دسترس نیست`;
      return;
    }
    const levels = (customLevels.length ? customLevels : payload.overlay?.levels || [])
      .filter(row => Number.isFinite(Number(row.price)) && Number(row.price) > 0);
    const low = Math.min(...candles.map(row => row.low), ...levels.map(row => Number(row.price)));
    const high = Math.max(...candles.map(row => row.high), ...levels.map(row => Number(row.price)));
    const pad = Math.max((high - low) * 0.08, Math.abs(high) * 0.001, 0.00000001);
    const y = value => 12 + (high + pad - value) / (high - low + 2 * pad) * (height - 38);
    const left = 10, right = width - 10, step = (right - left) / candles.length;
    ctx.strokeStyle = "#8794a544";
    for (let line = 1; line <= 3; line++) {
      const pos = 12 + line * (height - 38) / 4;
      ctx.beginPath(); ctx.moveTo(left, pos); ctx.lineTo(right, pos); ctx.stroke();
    }
    candles.forEach((row, index) => {
      const x = left + (index + 0.5) * step;
      ctx.strokeStyle = row.close >= row.open ? "#43c691" : "#f16668";
      ctx.fillStyle = ctx.strokeStyle;
      ctx.beginPath(); ctx.moveTo(x, y(row.high)); ctx.lineTo(x, y(row.low)); ctx.stroke();
      const top = y(Math.max(row.open, row.close)), bottom = y(Math.min(row.open, row.close));
      ctx.fillRect(x - Math.max(1, step * 0.32), top, Math.max(2, step * 0.64), Math.max(1, bottom - top));
    });
    ctx.font = "12px sans-serif";
    for (const row of levels) {
      const pos = y(Number(row.price));
      const color = row.kind === "sl" ? "#f16668" : row.kind === "entry" ? "#4da3ff" : "#43c691";
      ctx.strokeStyle = color; ctx.fillStyle = color;
      ctx.setLineDash([4, 3]);
      ctx.beginPath(); ctx.moveTo(left, pos); ctx.lineTo(right, pos); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillText(`${row.label} ${row.price}`, left + 4, Math.max(12, pos - 3));
    }
    for (const marker of payload.overlay?.markers || []) {
      const index = candles.findIndex(row => row.time >= marker.time);
      if (index < 0) continue;
      const x = left + (index + 0.5) * step;
      ctx.strokeStyle = "#ffd166"; ctx.setLineDash([2, 4]);
      ctx.beginPath(); ctx.moveTo(x, 12); ctx.lineTo(x, height - 20); ctx.stroke();
      ctx.setLineDash([]);
    }
    const freshness = payload.quote?.stale ? "قیمت قدیمی" : `قیمت ${payload.quote?.price ?? "—"}`;
    status.textContent = `${payload.market?.symbol || ""} · ${payload.provider_label || ""} · ${freshness}`;
  }
  window.CryptoSniperChart = Object.freeze({render});
})();
