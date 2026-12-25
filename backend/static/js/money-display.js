/* Presentation only: never feed rendered strings back into order data. */
(() => {
  "use strict";
  window.CryptoSniperMoney = Object.freeze({
    usdt(value, locale = "en-US") {
      if (value === null || value === undefined || String(value).trim() === "") return "—";
      const raw = String(value).trim();
      if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(raw) || !Number.isFinite(Number(raw))) return "—";
      return new Intl.NumberFormat(locale, {minimumFractionDigits: 1, maximumFractionDigits: 1}).format(raw);
    },
  });
})();
