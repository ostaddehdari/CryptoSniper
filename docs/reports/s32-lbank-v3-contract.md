# LBank V3 Spot migration preparation
Independent V3 HMAC-SHA256 wire contract, using exact nanosecond timestamps, per-call nonce, sorted encoded query, exact JSON body hash and pinned V3 host. Pure Spot Limit create/cancel payload and strict acknowledgement parser; no mutation dispatch is enabled. Read-only fee, current ordinary Limit order pagination, exact system/client ID detail queries, and wallet schema probe. No V2 fallback, no inferred fee asset, no partial pagination result, no fabricated fill. Unknown or malformed data fails closed.

Operator command (only after selecting an authorized existing V3 account):
`python backend/manage.py lbank_v3_read_probe --account-id <local-id> --symbol BTC/USDT --confirm-v3-read-only`
Reports only read-path PASS flags and explicitly reports placement entitlement and no-withdrawal scope as unverified. Does not persist credentials/results, mutate an order, or switch account version. Unit tests use fake responses. V3 read access does not establish trading permission or the absence of withdrawal permission. Keep existing Live admission gates and V2 registry unchanged; after verified V3 account upgrade and independent Spot placement/no-withdrawal evidence, integrate version-specific account routing and acceptance. Do not upgrade an existing V2 account blindly.

Official references:
- https://www.lbank.com/apidocs/guides/v2-to-v3/
- https://www.lbank.com/apidocs/guides/integration/
- https://www.lbank.com/apidocs/api-reference/trading/create-order/
- https://www.lbank.com/apidocs/api-reference/trading/cancel-order/
- https://www.lbank.com/apidocs/api-reference/orders/get-current-orders/
- https://www.lbank.com/apidocs/api-reference/orders/get-user-order-detail/
- https://www.lbank.com/apidocs/api-reference/accounts/get-fee-rate/
- https://www.lbank.com/apidocs/api-reference/accounts/get-wallet-balance/
The documented pre-check is linear-only; never use it as Spot acceptance.
