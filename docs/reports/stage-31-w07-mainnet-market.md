# S31-W07 — Mainnet Market production path (Nobitex and Bitunix)

Source follows PR #51 and the production read-only permission probe in
deployment-center run 50539365859: real read authentication succeeded, no
independently verified safe API key scope, no real order sent.

## Implemented

- Explicit Spot Market order type for manual buy/sell. The plan's signed
  confirmation binds order type, size, reference, and reserved cash; immediate
  execution only. No automatic Market exit or scheduled order.
- Nobitex USDT Spot base-quantity Market mainnet request, independent provider
  acceptance required in addition to Spot acceptance and global Live flag.
  Uses the documented reference price; preflight checks 15-second cached
  reference, provider-timestamped 10-second book, 1% reference band and sufficient
  visible depth, fresh free wallet balance including adverse reference reserve and
  fee estimate. Market price is not a guaranteed fill price. Worker expires at
  120 seconds, rejects account credential changes, blocks unresolved same-account
  Market intents, never replays unknown POST.
- Acknowledged provider order ID is persisted before status readback for both
  Market and Limit. Receipt requires type, pair, side, amount, ID and monotonic
  fill checks; stores provider fee amount, fee asset only if explicitly reported,
  executed quote only if explicitly reported. No inferred fee currency, no fake
  exact quote execution amount. Unknown outcomes remain unresolved.
- Nobitex status by client ID is bounded reconciliation, not proof of rejection
  when absent: official client-ID lookup covers open/active/inactive only.
- Bitunix Market order detail is read separately: requested quote, executed base,
  average, fee amount and fee asset. Generic base-quantity order parsing rejects
  ambiguous market volume. Its quote-based sell and independently observable key
  scope and recovery remain unverified; production submits remain blocked.
- Real account scope/readiness values are exposed as before without claiming
  approval. No Testnet is required to exercise local fixture-based code tests;
  no production financial order has been sent by this delivery.

## Remaining blocking conditions
All provider acceptance flags remain closed: prior live credential probe did
not verify no-withdrawal+Spot scope. Existing independent Spot acceptance is
still required, and Market needs independent buy and sell, fees, recovery and
operator sign-off. Nobitex fee asset and terminal client-ID recovery not proven;
Bitunix quote-volume sell maximum base and missing client ID are unresolved.
The app does not assert actual provider acceptance from fixture tests.
No user credentials or financial amounts in this report.

## Official contracts
- https://github.com/nobitex/docs-api/blob/master/source/includes/_market_trade.md
- https://www.bitunix.com/api-docs/spots/en_us/order/

Local unit fixtures, Ruff, Django model checks, full GitHub CI required;
production readiness is not a software test result.

## Subsequent real read-only receipt check

Deployment-center workflow 50540758550 successfully queried authenticated
production order history for Nobitex and Bitunix through audited read-only
endpoints. No qualifying Market buy or sell receipt with all required fields
was verified within the bounded query; fee currency not proven. No new order
was submitted. The approval contract now explicitly accepts equivalently strong
mainnet historical receipt, cancellation, independent recovery, permission and
operator review evidence instead of requiring a sandbox receipt. This removes
the testnet-only workflow restriction, not the underlying safety requirements.
Owner explicitly declined a production deployment while Live is not ready.
