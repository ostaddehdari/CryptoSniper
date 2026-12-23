# S33 W01–W04: independent workspace and read-only portfolio valuation

Scope: independent teal/graphite tokens, light/dark shell, RTL, keyboard-accessible sidebar and route indicator, persistent desktop collapse and responsive mobile navigation, six independent public quotes and Nobitex toman, fresh-only rise/fall animation (reduced motion respected), no extra polling, portfolio route compatibility, exact Spot USDT capital per account and per environment.

Capital is a known-price subtotal, not an estimate of unavailable assets. Paper/sandbox capital is never mixed into real capital; free and locked values reconcile exactly to the total using Decimal, not displayed rounded values. Missing prices, stale balances and no coverage are shown as unknown or partial. Oldest contributing observation is reported. Unknown non-Spot wallets are outside the labelled Spot valuation. No real order or permission change. Existing Limit/Market, historical Fix Loss, one-decimal amount formatter, and Live safety gates remain unchanged.

Evidence: tests/test_s33_workspace.py, existing test_s32_header_markets.py, test_portfolio_stage13.py, scripts/stage33_workspace_smoke.py (actual Django-rendered template, deterministic read-only HTTP fixtures), exact source CI and pinned deployment. No claim of authenticated provider acceptance from fixtures. 
