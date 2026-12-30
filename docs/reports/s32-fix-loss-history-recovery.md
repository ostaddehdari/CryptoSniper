# S32-W05 historical Fix Loss recovery

The historical branch `stage30-final-trading` contains the implementation at
commit `c58ffcab415dab9f5cb40a5ccde180a2dc1b9700`:
- [Historical calculator](https://github.com/ostaddehdari/CryptoSniper/blob/c58ffcab415dab9f5cb40a5ccde180a2dc1b9700/backend/apps/tradeplans/fix_loss.py)
- [Stage 30 evidence](https://github.com/ostaddehdari/CryptoSniper/blob/c58ffcab415dab9f5cb40a5ccde180a2dc1b9700/docs/reports/stage-30.md)
- [Historical CI reference](https://github.com/ostaddehdari/CryptoSniper/actions/runs/40357466172)

The historical calculator takes a percentage of fresh free quote balance as
a risk budget. It divides that budget by the relative entry/SL distance,
caps notional by available collateral plus entry fee and exchange max amount,
floors capital, then floors the derived quantity to its amount step.
Its result explicitly excludes fees from the risk budget; it is advisory.
The candidate `c5c60f0a1125a2ddd850e3183e76940a1f5a668a` already has
a separate approximate fixed-loss input in the legacy manual-entry JS that
includes estimated entry and exit fees and forecasts integer capital.
Neither should be copied blindly: historical percent-of-balance risk and
the requested absolute USDT loss are different contract semantics.

This locates the missing reference (T01). It does not claim T02-T08 complete,
replace the sizing engine, attest to a provider, or activate Live.
