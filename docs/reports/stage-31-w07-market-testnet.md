# S31-W07 — Market provider acceptance checkpoint, 2026-12-20 Tehran

Base source actually deployed: 5d8ce18f311fd1a8e174b6349bf48d83c77b9fbd.
Central inventory runner 50537615890: SPOT_SANDBOX_COUNTS [] for all six adapters
on the pinned SRUN deployment, both Live flags off. First inventory attempt
50537562963 failed due unrelated oversized control-repository path; sparse
checkout of only projects/cryptosniper recovered read-only inventory.

## Contract matrix (Spot only)
- Nobitex: official Testnet testnetapiv2.nobitex.ir; Market order amount BASE on
  both sides, reference price required by our probe. Official docs recommend
  reference price. READ/TRADE/no-WITHDRAW scope still needs verified evidence.
  Separate sandbox submit and readback by order ID; ambiguous POST never replayed.
- Binance: Spot Testnet testnet.binance.vision; quote budget buy, base sell;
  nonmatching test order followed by sandbox matching only on explicit probe.
  Production writes remain blocked.
- LBank: /v2/supplement/create_order_test.do validates without live matching.
  buy_market's price field is quote spend, sell_market's amount is base volume.
- Ourbit: /api/v3/order/test validates without matching. Buy quoteOrderQty,
  sell quantity. Production writes remain blocked for Market.
- WEEX: current docs permit quoteOrderQty only when quantity omitted; use
  quote buy and base sell fixture encoding; no verified matching sandbox.
- Bitunix: documentation defines Market volume in quote units, not base.
  Read-only wallet access plus manual checkbox does not prove trading or lack of
  withdrawal rights. Sell base-unit conversion and independent client-ID
  recovery remain unverified, so reject Market writes rather than guess units.

The dedicated operator command requires explicit account ID, request UUID and
side/unit/amount, only BTC/USDT, virtual notional at most 25 test USDT, fresh
sandbox quote, min-notional and balance checks, Live gates off. Old or ambiguous
requests never submit again, new requests blocked until reconciled. No production
order is sent. Sandbox balances/observations and market metadata cannot update
the Live market catalog; dashboard aggregate omits sandbox balances by default.

Create an account at the official Testnet and enter the key in CryptoSniper
connections, choosing environment Sandbox. Do not share keys in chat.
Only after test account provisioning and independent operator approval run the
command with explicit virtual amount and unique request ID. A successful
validated-only or virtual receipt is NOT production provider acceptance. Fee
and terminal order recovery still require independent tests and acceptance.

Official references (checked 2026-12-20):
https://apidocs.nobitex.ir/faq
https://apidocs.nobitex.ir/api_key/api-key-guide
https://github.com/nobitex/docs-api/blob/master/source/includes/_market_trade.md
https://developers.binance.com/en/docs/products/spot/testnet/TESTNET-TERMS-OF-USE
https://www.lbank.com/docs/
https://ourbitdevelop.github.io/apidocs/spot_v3_en/
https://www.weex.com/api-doc/catalog/core-trading-spot/api/rest-api/orderapi
https://www.bitunix.com/api-docs/spots/en_us/order/

Local evidence: 37 selected non-DB tests pass, 2 PostgreSQL cases not locally
executed (database unavailable), Ruff and Django checks pass. CI full DB/worker/
browser required before guarded release. Actual provider sandbox fills: zero;
no credentials exist on SRUN; no live permission acceptance.
