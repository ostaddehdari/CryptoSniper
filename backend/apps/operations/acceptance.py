"""Machine-readable Stage22 product delivery contract."""

from django.conf import settings

from apps.exchanges.adapters import SPOT_PROVIDER_CONTRACTS

from .readiness import engine_readiness

# Populated by a reviewed source change only after provider-specific independent
# receipt, permission and recovery evidence and operator sign-off have been recorded.
APPROVED_SPOT_EVIDENCE = {}
REQUIRED_SPOT_EVIDENCE = frozenset(
    {"permission_scope", "sandbox_order", "cancel_receipt", "reconcile_receipt", "operator_review"}
)


# Equivalent production-only review route: historical verified mainnet evidence
# may satisfy acceptance, not a checkbox, a software fixture, or a real write
# by the deployment runner. Recovery and independent operator review still required.
REQUIRED_MAINNET_SPOT_EVIDENCE = frozenset(
    {
        "permission_scope",
        "mainnet_order_receipt",
        "mainnet_cancel_receipt",
        "mainnet_reconcile_receipt",
        "unknown_submit_recovery",
        "provider_contract",
        "operator_review",
    }
)


def _missing(evidence, required):
    if not isinstance(evidence, dict):
        return sorted(required)
    return sorted(
        key
        for key in required
        if not isinstance(evidence.get(key), str) or not evidence[key].strip()
    )


def _complete(evidence, required):
    return not _missing(evidence, required)


def spot_provider_acceptance(code):
    contract = SPOT_PROVIDER_CONTRACTS[code]
    evidence = APPROVED_SPOT_EVIDENCE.get(code, {})
    sandbox_complete = _complete(evidence, REQUIRED_SPOT_EVIDENCE)
    mainnet_complete = _complete(evidence, REQUIRED_MAINNET_SPOT_EVIDENCE)
    evidence_complete = sandbox_complete or mainnet_complete
    accepted = (
        evidence_complete
        and contract.recoverable_after_unknown_submit
        and code in settings.LIVE_SPOT_APPROVED_PROVIDERS
    )
    return {
        "provider": code,
        "status": "accepted" if accepted else "blocked",
        "recoverable_after_unknown_submit": contract.recoverable_after_unknown_submit,
        "sandbox_available": contract.sandbox_available,
        "evidence_complete": evidence_complete,
        "mainnet_evidence_complete": mainnet_complete,
        "mainnet_missing_evidence": _missing(evidence, REQUIRED_MAINNET_SPOT_EVIDENCE),
        "missing_evidence": _missing(evidence, REQUIRED_SPOT_EVIDENCE),
    }


# Market evidence is separate from Limit acceptance; never inherit approval.
# Source support alone is not production acceptance.
LIVE_MARKET_IMPLEMENTED = frozenset({"nobitex"})
APPROVED_MARKET_EVIDENCE = {}
REQUIRED_MARKET_EVIDENCE = frozenset(
    {"buy_receipt", "sell_receipt", "fee_units", "unknown_submit_recovery", "operator_review"}
)


def market_provider_acceptance(code):
    evidence = APPROVED_MARKET_EVIDENCE.get(code, {})
    complete = _complete(evidence, REQUIRED_MARKET_EVIDENCE)
    return {
        "implemented": code in LIVE_MARKET_IMPLEMENTED,
        "accepted": bool(
            complete
            and code in LIVE_MARKET_IMPLEMENTED
            and code in SPOT_PROVIDER_CONTRACTS
            and spot_provider_acceptance(code)["status"] == "accepted"
        ),
        "missing_evidence": _missing(evidence, REQUIRED_MARKET_EVIDENCE),
    }


def base_product_acceptance():
    engine = engine_readiness()
    providers = {code: spot_provider_acceptance(code) for code in SPOT_PROVIDER_CONTRACTS}
    live_ready = settings.LIVE_TRADING_ENABLED and any(
        provider["status"] == "accepted" for provider in providers.values()
    )
    return {
        "release": settings.RELEASE_VERSION,
        "source_revision": settings.SOURCE_REVISION,
        "environment": settings.DEPLOYMENT_ENVIRONMENT,
        "status": "base_product_ready_for_operator_acceptance",
        "real_spot_only": settings.REAL_SPOT_ONLY,
        "paper_only": not settings.REAL_SPOT_ONLY and not live_ready,
        "real_order_writes": bool(live_ready),
        "live_spot_providers": providers,
        "accepted_inputs": ["manual", "smart_paste", "telegram_feature_gated"],
        "accepted_markets": ["spot"]
        if settings.REAL_SPOT_ONLY
        else ["spot_long", "margin_long", "margin_short"],
        "accepted_pipeline": ["preview", "risk", "alerts", "reports", "recovery"]
        if settings.REAL_SPOT_ONLY
        else [
            "preview",
            "risk",
            "paper_execution",
            "tp_sl_trailing",
            "alerts",
            "reports",
            "recovery",
        ],
        "evidence": {
            "engine": engine,
            "user_guide": "docs/user-guide.md",
            "admin_guide": "docs/admin-guide.md",
            "checklist": "docs/acceptance/stage20-checklist.md",
        },
        "deferred": {
            "telegram_real_account_validation": "credentials_required",
            "telegram_full_archive_validation": "authorized_channel_required",
            "channel_ai_provider_validation": "provider_credentials_required",
            "provider_specific_historical_candles": "not_implemented_binance_public_only",
            "real_binance_writes": "disabled_not_verified",
            "five_exchange_live_validation": "credentials_required",
        },
        "operator_checks_required": [
            "install immutable package on the target host",
            "verify public HTTPS with an independent browser",
            "run encrypted restore drill against a separate database",
            "configure and verify an independent offsite backup destination",
        ],
    }
