# S31-W07 — Market recovery contracts, second mainnet candidate

Base PR #51 f4acdb757d49a464f6bd9681cc5f47ca83af0b21 (414 CI tests). Installed production remains 5d8ce18f311fd1a8e174b6349bf48d83c77b9fbd, Live OFF. Prior read-only permission/history runs 50539365859 and 50540758550 authenticated both providers but did not prove safe scope or a complete buy/sell receipt. The owner asks for real trading and only a ready release, not Testnet.

## New code

- Nobitex manual Market: read-only recovery searches authenticated all-status order history (including terminal orders), matches exact random client ID, validates timestamp within submission window, pair, side, type and quantity; rejects ambiguous/missing/foreign results. Explicit provider ID cannot change or be attached to a second internal order. Do not retry POST. Recent order-linked trade receipts verify executed quote subtotal using provider `total`, when matched base sum verifies the order. The fee currency remains unknown if not explicitly reported; mixed fee units are not summed. Bounded two-page searches are not evidence of rejection; provider history retention/paging and actual terminal receipt behavior still require acceptance.
- Bitunix: explicit **quote-value** buy and sell wire builder, gated signed Market submission contract that verifies acknowledged provider ID, side/type/symbol/value/status. The base-quantity sell engine is deliberately not wired to this quote-value contract; no safe documented maximum base-amount cap or price bound exists. No durable product submission route is enabled. Known-ID recovery verifies detail and matching deals, validates exact quote intent, sums individually reported fee currencies and a separately labeled calculated quote subtotal only when deal volumes agree with filled base. Bounded time/pair/value candidate search never auto-binds by heuristic, even when only one candidate exists. Unknown-ID recovery cannot be guaranteed because the provider does not document client-order ID echo.
- Acceptance gates, no-withdraw key-scope checks and global Live setting unchanged. No real order submitted. Existing owner-reported permissions are not provider verification.

## Validation

Fixture-only local tests: Market/recovery, previous provider contracts and W07; 52 passed before DB-specific recovery cases. Actual PostgreSQL/CI test results recorded separately in deployment-center. No provider order write or deployment authorized by a test result.

## Official contracts

- https://www.bitunix.com/api-docs/spots/en_us/order/ (place order, history, order detail, matching orders)
- https://github.com/nobitex/docs-api/blob/master/source/includes/_market_trade.md (all-status history, order status and trade list)

## Remaining work to enable Live

Both providers still require independent verified key scope, actual receipt evidence and operator acceptance. Nobitex order-history recovery is implemented at software level but has not been demonstrated on a genuine terminal Market order. Bitunix still requires provider confirmation of recovery after acknowledgement loss and explicit bounded base-volume sell semantics (or a separately reviewed, explicitly authorized quote-target product contract); no automatic correlation by amount/time and no global bypass. Do not deploy this incomplete candidate against owner instructions.

## New actual historical read evidence (no order writes)

SRUN read-only runs 50543239870 and 50543331927 found genuine terminal buy and sell Market receipts for Nobitex; known-ID status and at least one linked trade subtotal verified. The bounded sample did not return terminal client IDs or explicit fee currency; Bitunix six-pair query did not locate a qualifying filled Market order. Accordingly, the recovery code also accepts a previously durably acknowledged exact provider ID where the client ID is missing, never a heuristic and never a missing-ID recovery; mismatched client ID remains a hard error. Still no proof of lost-ack terminal recovery or safe key scope. No orders sent, no deployment.
