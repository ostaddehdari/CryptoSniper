"""Machine-readable Stage22 product delivery contract."""

from django.conf import settings

from apps.exchanges.adapters import SPOT_PROVIDER_CONTRACTS

from .readiness import engine_readiness

# Populated by a reviewed source change only after provider-specific sandbox
# receipts, permission evidence and operator sign-off have been recorded.
APPROVED_SPOT_EVIDENCE = {}
REQUIRED_SPOT_EVIDENCE = frozenset(
    {"permission_scope", "sandbox_order", "cancel_receipt", "reconcile_receipt", "operator_review"}
)


def spot_provider_acceptance(code):
    contract = SPOT_PROVIDER_CONTRACTS[code]
    evidence = APPROVED_SPOT_EVIDENCE.get(code, {})
    evidence_complete = (
        isinstance(evidence, dict)
        and REQUIRED_SPOT_EVIDENCE <= evidence.keys()
        and all(isinstance(evidence[key], str) and evidence[key] for key in REQUIRED_SPOT_EVIDENCE)
    )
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
        "missing_evidence": sorted(REQUIRED_SPOT_EVIDENCE - evidence.keys())
        if isinstance(evidence, dict)
        else sorted(REQUIRED_SPOT_EVIDENCE),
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
        "paper_only": not live_ready,
        "real_order_writes": bool(live_ready),
        "live_spot_providers": providers,
        "accepted_inputs": ["manual", "smart_paste", "telegram_feature_gated"],
        "accepted_markets": ["spot_long", "margin_long", "margin_short"],
        "accepted_pipeline": [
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
