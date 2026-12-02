# S31 — connection and exchange chart preflight

The owner prioritized account connection, prices, direct Spot execution and a chart of the traded pair before cosmetic work. This change repairs a rolled-back connection error state, permits a verified read-only connection without granting trading, and shows a bounded diagnostic on the account page.

Bitunix pending orders and cancellation now send the required symbol. Pending orders are read for up to eight owner-watchlisted or held-asset markets. Pairs outside that scope retain unknown state; absence is never treated as a fill or cancellation. The Bitunix chart stores public Spot candles under `bitunix_public` and labels their source. Price quotes remain display-only.

External management now accepts TP4 and displays all four target levels on its chart and trade row, including an optional TP4 trailing trigger. This is a user-defined price level, not an exchange-native take-profit order or proof of execution.

A production Nobitex account-creation error exposed an older database column (`last_error_code`) that the current model no longer declares. The forward-only compatibility migration sets its missing database default when that column exists, so fresh installs are unchanged. Its application on the target host must be verified before claiming that Nobitex account registration is repaired.

This source change does not approve a provider or enable Live trading. A real order/close demonstration still needs a restricted account, exchange permission evidence, order/cancel/reconcile receipts and operator review. Direct close controls remain subsequent S31 work.
