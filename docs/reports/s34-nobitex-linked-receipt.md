# S34 — Nobitex linked historical receipt increment (2026-12-30)

Official contract: https://apidocs.nobitex.ir/ (Spot orders/list and API key guide). With details=2 and includeTrades=true, order history embeds trades and limits page size to 50. The order status search by client ID covers only open orders. Key management is not a signed API-key scope introspection interface.

Independent read-only production inventory: https://github.com/ostaddehdari/deployment-center/actions/runs/52827207116. The already deployed source a9b4838003ca0290a94a8203b0ad488bacc23d41 read authenticated terminal buy and sell history, observed nested trade arrays and at least one verified linked fill total. The bounded history sample did not expose terminal client IDs or explicit fee currency. No order write was made.

This increment uses the documented nested trades after exact, unique, time-bound order identity is established, preserving a 200-row bound. It checks redundant order/side/market identifiers where present, unique trade IDs, fill amount, explicit homogeneous fee currency and consistency with the receipt. Missing/incomplete linked fills fall back to the existing read-only trade history; missing fee units remain unknown. Historical known-ID recovery is not proof of unknown-ID terminal recovery.

Nine isolated exact helper checks and four exact installer guard checks passed; the added pytest entries require full CI. No independent permission or Live acceptance flag is set, no trading permissions are escalated, no order is submitted. The user should supply only redacted selected key-panel permission indicators for independent operator review and never a private key/token; a panel screenshot is not API-authenticated scope proof. Provider support must clarify terminal client ID persistence/lookup and a safe, read-only key-scope verifier.

