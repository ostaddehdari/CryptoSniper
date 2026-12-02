# S31 — connection and exchange chart preflight

The owner prioritized account connection, prices, direct Spot execution and a chart of the traded pair before cosmetic work. This change repairs a rolled-back connection error state, permits a verified read-only connection without granting trading, and shows a bounded diagnostic on the account page.

Bitunix pending orders and cancellation now send the required symbol. Pending orders are read for up to eight owner-watchlisted or held-asset markets. Pairs outside that scope retain unknown state; absence is never treated as a fill or cancellation. The Bitunix chart stores public Spot candles under `bitunix_public` and labels their source. Price quotes remain display-only.

This source change does not approve a provider or enable Live trading. A real order/close demonstration still needs a restricted account, exchange permission evidence, order/cancel/reconcile receipts and operator review. TP4 and direct close controls remain subsequent S31 work.
