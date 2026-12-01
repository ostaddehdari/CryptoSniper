# S31-W01-T01 — read-only external inventory

- Release source: `c573a0fcaf457d09eac0eaccfb6093d49af54086` (PR #11).
- Exact-source CI: https://github.com/ostaddehdari/CryptoSniper/actions/runs/46585495272 — success; PostgreSQL integration, restore drill, Worker/Beat/HTTP and desktop/mobile smoke. PR CI attempt 2: https://github.com/ostaddehdari/CryptoSniper/actions/runs/46584538073 — success after retrying a Paper navigation race in the unrelated browser smoke.
- Guarded production deployment: https://github.com/ostaddehdari/deployment-center/actions/runs/46585920564 — success; encrypted backup, exact installed source verification, service heartbeats, local/public readiness and application route.
- External observations are owner scoped. Asset free/locked amounts, orders and execution history appear separately with account label, provider order identity and observation time. An open order is not a held position. Missing open orders after a complete refresh are unknown, never inferred filled or canceled; unsupported open-order reads do not mark orders missing. Management requires explicit adoption and server gates.
- Five synthetic provider fixtures (Bitunix, LBank, Nobitex, Weex, Ourbit) verify stable order identity and deduplication over repeated refresh. Cross-owner inventory visibility is tested.
- Production `LIVE_TRADING_ENABLED=false`, `LIVE_EXIT_MANAGEMENT_ENABLED=false`, no enabled trading account or unfinished local Live work at preflight. Nobitex sandbox receipt task S29-W02-T01 remains blocked without a registered sandbox account. No live order was submitted.
