# S32-W06-T04 — read-only Nobitex Spot profile fee mapping

Authenticated production schema probe (deployment-center run 51637422507) confirmed numeric `profile.options.makerFee`, `fee`, `makerFeeUsdt` and `feeUsdt`, plus boolean `isManualFee`; it did not disclose their values.
Official profile contract: https://github.com/nobitex/docs-api/blob/master/source/includes/_user_data.md
Official role / market / percent schedule: https://nobitex.company/pricing/ (reviewed 2026-12-24).

The implementation accepts only a complete actual four-value authenticated profile tuple that exactly matches a single standard published Maker/Taker tier across both fiat and Tether markets, with isManualFee explicitly false. Values are converted from percent to fraction, according to the selected market quote. No default, inferred user tier, approximate match, custom schedule, unsupported quote, Testnet rate, or market catalog value can be used. The published schedule is a validation guard, not a source of replacement values. A changed provider schema or schedule fails closed until reviewed. The selected account/market snapshot is written using existing ownership, credential fingerprint and freshness guards. The form automatically calls the existing owner-scoped, throttled read-only refresh on missing/stale rate when authorized for Nobitex, and retains the operator confirmation flow for LBank V3.

Bitunix Spot signed user-info does not include rates; its official public VIP schedule is not proof of a particular account's fee. LBank V3 fee route is implemented, account connection/read permission and consent remain required. No real order, Live gate or provider eligibility modification.
