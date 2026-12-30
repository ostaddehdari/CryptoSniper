from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from kombu.exceptions import OperationalError

from apps.accounts.audit import record_audit
from apps.accounts.security import session_api_required, step_up_required
from apps.core.public_scope import real_accounts
from apps.tradeplans.models import ScheduledSpotAction
from apps.tradeplans.scheduling import parse_owner_time, schedule_close

from .account_activity import read_bitunix_activity, read_profile_summary
from .adapters import AdapterError
from .forms import ExchangeConnectionForm, LiveSpotOrderForm, NobitexCredentialReplacementForm
from .live_orders import queue_live_spot_order
from .manual_close import close_intent, signed_close, verify_close
from .models import Exchange, ExchangeMarket, LiveSpotOrder, UserExchangeAccount
from .security import revoke_account_credentials, rotate_account_credentials
from .services import latest_balances
from .tasks import live_spot_order, sync_exchange_account


def _owned_account(user, pk):
    return get_object_or_404(
        real_accounts(UserExchangeAccount.objects.for_user(user)).select_related("exchange"), pk=pk
    )


@login_required
@never_cache
@require_GET
def exchange_center(request):
    accounts = (
        real_accounts(UserExchangeAccount.objects.for_user(request.user))
        .exclude(credentials_encrypted="")
        .select_related("exchange")
    )
    return render(
        request,
        "exchanges/center.html",
        {"accounts": accounts, "nav": "exchanges"},
    )


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def add_exchange_account(request):
    form = ExchangeConnectionForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                account = form.save()
                record_audit(
                    "exchange_account.added",
                    request=request,
                    user=request.user,
                    metadata={
                        "exchange": account.exchange.code,
                        "environment": account.environment,
                        "account_id": account.pk,
                    },
                )
        except IntegrityError:
            # Database diagnostics can include an entire failing row. Do not
            # echo encrypted credential blobs or provider metadata into HTML.
            form.add_error(
                None,
                "اتصال ذخیره نشد؛ ساختار پایگاه داده یا نام تکراری را بررسی کنید.",
            )
        except (ValidationError, ImproperlyConfigured, ValueError):
            form.add_error(None, "اتصال ذخیره نشد؛ مجوزها و اتصال فعال موجود را بررسی کنید.")
        else:
            try:
                sync_exchange_account.apply_async(args=[account.pk], queue="maintenance")
                messages.success(request, "اتصال ساخته شد و بررسی امن آن در صف قرار گرفت.")
            except OperationalError:
                messages.warning(
                    request,
                    "اتصال ذخیره شد اما صف پردازش در دسترس نیست؛ بعداً «همگام‌سازی» را بزنید.",
                )
            return redirect("exchange-account-detail", pk=account.pk)
    return render(
        request,
        "exchanges/add.html",
        {"form": form, "nav": "exchanges"},
    )


@login_required
@never_cache
@require_GET
def exchange_account_detail(request, pk):
    account = _owned_account(request.user, pk)
    markets = account.exchange.markets.filter(active=True)[:50]
    connection_errors = {
        "authentication_error": "کلید یا امضای API رد شد؛ کلید، Secret و IP را بررسی کنید.",
        "unsafe_permissions": "مجوز برداشت فعال است؛ کلید بدون برداشت بسازید.",
        "invalid_provider_response": "پاسخ صرافی معتبر نبود؛ دسترسی API را بررسی کنید.",
        "credential_unavailable": "کلید قابل خواندن نیست؛ رمزنگاری سرور را بررسی کنید.",
        "nobitex_private_key_required": (
            "این API Key بدون کلید خصوصی ذخیره شده است؛ کلید را در همین صفحه جایگزین کنید."
        ),
        "nobitex_key_pair_invalid": (
            "فرمت یا جفت کلید عمومی و خصوصی نوبیتکس معتبر نیست؛ اطلاعات را دوباره وارد کنید."
        ),
        "nobitex_permission_denied": (
            "نوبیتکس مجوز این درخواست را رد کرد؛ READ و TRADE را در پنل کلید بررسی کنید."
        ),
        "nobitex_user_inactive": "نوبیتکس حساب را غیرفعال یا حذف‌شده گزارش کرد.",
        "adapter_error": "ارتباط با صرافی کامل نشد؛ بعداً دوباره همگام‌سازی کنید.",
    }
    return render(
        request,
        "exchanges/detail.html",
        {
            "account": account,
            "connection_error_label": connection_errors.get(
                account.permissions.get("connection_error"),
                "اتصال برقرار نشد؛ تنظیمات کلید و وضعیت API صرافی را بررسی کنید.",
            )
            if account.status == UserExchangeAccount.Status.ERROR
            else None,
            "balances": latest_balances(account),
            "markets": markets,
            "live_enabled": settings.LIVE_TRADING_ENABLED,
            "live_readiness": _live_readiness(account),
            "live_order_form": LiveSpotOrderForm(request.user, account),
            "live_orders": LiveSpotOrder.objects.filter(owner=request.user, account=account)[:20],
            "replacement_form": NobitexCredentialReplacementForm()
            if account.exchange.adapter_code == "nobitex" and account.status != "disabled"
            else None,
            "nav": "exchanges",
        },
    )


@login_required
@never_cache
@require_POST
def exchange_account_activity(request, pk):
    """Bounded, authenticated owner-only account statistics and paid fee history."""
    account = _owned_account(request.user, pk)
    provider = account.exchange.adapter_code
    market = None
    if provider == "bitunix":
        symbol = request.POST.get("market_symbol", "").strip().upper()
        market = get_object_or_404(
            ExchangeMarket,
            exchange=account.exchange,
            symbol=symbol,
            market_type="spot",
            active=True,
        )
    elif provider != "nobitex":
        return redirect("exchange-account-detail", pk=pk)
    if not cache.add(f"exchange-account-activity:{account.pk}", 1, timeout=30):
        messages.warning(request, "درخواست دیگری در جریان است؛ کمی صبر کنید.")
        return redirect("exchange-account-detail", pk=pk)
    try:
        activity = (
            read_bitunix_activity(account, market)
            if market is not None
            else read_profile_summary(account)
        )
    except (AdapterError, ValidationError, ImproperlyConfigured, ArithmeticError):
        messages.error(request, "اطلاعات تکمیلی از API حساب دریافت نشد؛ مجوز خواندن را بررسی کنید.")
        return redirect("exchange-account-detail", pk=pk)
    return render(
        request,
        "exchanges/activity.html",
        {"account": account, "market": market, "activity": activity, "nav": "exchanges"},
    )


@login_required
@require_POST
@step_up_required
def replace_nobitex_credentials(request, pk):
    account = _owned_account(request.user, pk)
    form = NobitexCredentialReplacementForm(request.POST)
    if not form.is_valid():
        messages.error(
            request,
            "؛ ".join(str(item) for values in form.errors.values() for item in values),
        )
        return redirect("exchange-account-detail", pk=pk)
    try:
        with transaction.atomic():
            form.replace(account)
            record_audit(
                "exchange_account.credentials_replaced",
                request=request,
                user=request.user,
                metadata={"account_id": account.pk, "exchange": account.exchange.code},
            )
    except (ValidationError, IntegrityError):
        messages.error(request, "جایگزینی کلید انجام نشد؛ وضعیت اتصال را بررسی کنید.")
        return redirect("exchange-account-detail", pk=pk)
    try:
        sync_exchange_account.apply_async(args=[account.pk], queue="maintenance")
        messages.success(request, "کلید جایگزین شد و بررسی اتصال در صف قرار گرفت.")
    except OperationalError:
        messages.warning(request, "کلید جایگزین شد؛ صف در دسترس نیست. همگام‌سازی را دوباره بزنید.")
    return redirect("exchange-account-detail", pk=pk)


@login_required
@require_POST
@step_up_required
def submit_live_spot_order(request, pk):
    account = _owned_account(request.user, pk)
    form = LiveSpotOrderForm(request.user, account, request.POST)
    try:
        if not form.is_valid():
            errors = [str(item) for values in form.errors.values() for item in values]
            raise ValidationError("؛ ".join(errors))
        order, created = queue_live_spot_order(request.user, account, form.cleaned_data)
        if created:
            record_audit(
                "live_spot_order.queued",
                request=request,
                user=request.user,
                metadata={
                    "order_id": order.pk,
                    "exchange": account.exchange.code,
                    "market_id": order.market_id,
                    "side": order.side,
                },
            )
            try:
                live_spot_order.apply_async(args=[order.pk], queue="orders")
                messages.success(request, "سفارش واقعی با شناسه یکتا در صف امن orders ثبت شد.")
            except OperationalError:
                messages.warning(
                    request,
                    "سفارش با شناسه یکتا ذخیره شد اما Broker موقتاً در دسترس نیست؛ "
                    "Dispatcher دوره‌ای پس از بازیابی صف آن را برمی‌دارد.",
                )
        else:
            messages.info(request, "این درخواست قبلاً ثبت شده و دوباره ارسال نشد.")
    except (ValidationError, IntegrityError, ValueError) as error:
        messages.error(request, str(error))
    return redirect("exchange-account-detail", pk=account.pk)


def _owned_buy(user, pk):
    return get_object_or_404(
        LiveSpotOrder.objects.select_related("account__exchange", "market"),
        owner=user,
        pk=pk,
        side="buy",
    )


@login_required
@never_cache
@require_GET
def preview_manual_close(request, pk):
    buy = _owned_buy(request.user, pk)
    try:
        intent = close_intent(buy)
        token = signed_close(buy, intent)
        error = None
    except (ValidationError, AdapterError, ValueError, ArithmeticError) as exc:
        intent, token = None, None
        error = "؛ ".join(getattr(exc, "messages", [str(exc)]))
    return render(
        request,
        "exchanges/manual_close.html",
        {
            "buy": buy,
            "intent": intent,
            "token": token,
            "error": error,
            "nav": "exchanges",
            "scheduled_actions": ScheduledSpotAction.objects.filter(
                owner=request.user, close_source=buy
            ).order_by("-created_at")[:5],
        },
    )


@login_required
@require_POST
@step_up_required
def submit_manual_close(request, pk):
    buy = _owned_buy(request.user, pk)
    try:
        fresh = close_intent(buy)
        intent = verify_close(buy, request.POST.get("preview_token", ""), fresh)
        order, created = queue_live_spot_order(request.user, buy.account, intent)
        if created:
            record_audit(
                "live_spot_order.manual_close_queued",
                request=request,
                user=request.user,
                metadata={"buy_id": buy.pk, "sell_id": order.pk},
            )
            try:
                live_spot_order.apply_async(args=[order.pk], queue="orders")
                messages.success(request, "سفارش فروش Limit برای بستن دستی در صف ثبت شد.")
            except OperationalError:
                messages.warning(request, "سفارش فروش ذخیره شد؛ Dispatcher آن را پیگیری می‌کند.")
        else:
            messages.info(request, "درخواست بستن این خرید قبلاً ثبت شده است.")
        return redirect("exchange-account-detail", pk=buy.account_id)
    except (ValidationError, AdapterError, IntegrityError, ValueError, ArithmeticError) as exc:
        messages.error(request, "؛ ".join(getattr(exc, "messages", [str(exc)])))
        return redirect("exchange-manual-close-preview", pk=pk)


@login_required
@require_POST
@step_up_required
def schedule_manual_close(request, pk):
    buy = _owned_buy(request.user, pk)
    try:
        due_at = parse_owner_time(request.user, request.POST.get("due_at"))
        action = schedule_close(request.user, buy, due_at, request.POST.get("min_sell_price"))
        messages.success(
            request, f"زمان‌بندی فروش #{action.pk} ثبت شد؛ قیمت کف در زمان اجرا بررسی می‌شود."
        )
    except (ValidationError, AdapterError, IntegrityError, ValueError, ArithmeticError) as exc:
        messages.error(request, "؛ ".join(getattr(exc, "messages", [str(exc)])))
    return redirect("exchange-manual-close-preview", pk=pk)


@login_required
@require_POST
def request_account_sync(request, pk):
    account = _owned_account(request.user, pk)
    if account.status == UserExchangeAccount.Status.DISABLED:
        messages.error(request, "اتصال غیرفعال است و همگام‌سازی نمی‌شود.")
    else:
        account.status = UserExchangeAccount.Status.PENDING
        account.trading_enabled = False
        account.permissions = {}
        account.save(update_fields=("status", "trading_enabled", "permissions", "updated_at"))
        try:
            sync_exchange_account.apply_async(args=[account.pk], queue="maintenance")
        except OperationalError:
            messages.warning(
                request,
                "درخواست همگام‌سازی ثبت نشد چون Broker در دسترس نیست؛ "
                "پس از بازیابی دوباره تلاش کنید.",
            )
            return redirect("exchange-account-detail", pk=account.pk)
        record_audit(
            "exchange_account.sync_requested",
            request=request,
            user=request.user,
            metadata={"exchange": account.exchange.code, "account_id": account.pk},
        )
        messages.success(request, "بررسی مجوز، بازارها و موجودی در صف قرار گرفت.")
    return redirect("exchange-account-detail", pk=account.pk)


@login_required
@require_POST
def enable_exchange_account(request, pk):
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        account = get_object_or_404(
            real_accounts(UserExchangeAccount.objects.for_user(request.user)).select_for_update(),
            pk=pk,
        )
        if (
            account.status != UserExchangeAccount.Status.DISABLED
            or not account.credentials_encrypted
        ):
            messages.error(request, "این اتصال برای فعال‌سازی دوباره در دسترس نیست.")
            return redirect("exchange-account-detail", pk=account.pk)
        if account.environment == UserExchangeAccount.Environment.LIVE and (
            UserExchangeAccount.has_active_live_connection(
                request.user, account.exchange, exclude_pk=account.pk
            )
        ):
            messages.error(request, "برای این صرافی یک اتصال فعال وجود دارد.")
            return redirect("exchange-account-detail", pk=account.pk)
        account.status = UserExchangeAccount.Status.PENDING
        account.trading_enabled = False
        account.permissions = {}
        account.save(update_fields=("status", "trading_enabled", "permissions", "updated_at"))
        record_audit(
            "exchange_account.reenabled",
            request=request,
            user=request.user,
            metadata={"exchange": account.exchange.code, "account_id": account.pk},
        )
    try:
        sync_exchange_account.apply_async(args=[account.pk], queue="maintenance")
        messages.success(request, "اتصال برای بررسی دوباره در صف قرار گرفت.")
    except OperationalError:
        messages.warning(
            request, "اتصال در انتظار بررسی است؛ صف در دسترس نیست. همگام‌سازی را بزنید."
        )
    return redirect("exchange-account-detail", pk=account.pk)


@login_required
@require_POST
def disable_exchange_account(request, pk):
    account = _owned_account(request.user, pk)
    account.status = UserExchangeAccount.Status.DISABLED
    account.trading_enabled = False
    account.save(update_fields=("status", "trading_enabled", "updated_at"))
    record_audit(
        "exchange_account.disabled",
        request=request,
        user=request.user,
        metadata={"exchange": account.exchange.code, "account_id": account.pk},
    )
    messages.success(request, "اتصال فوراً غیرفعال شد.")
    return redirect("exchange-account-detail", pk=account.pk)


@login_required
@require_POST
@step_up_required
def rotate_exchange_account(request, pk):
    account = _owned_account(request.user, pk)
    if account.status == UserExchangeAccount.Status.DISABLED or not account.credentials_encrypted:
        messages.error(request, "اتصال غیرفعال یا فاقد کلید قابل گردش است.")
    else:
        version = rotate_account_credentials(account)
        account.trading_enabled = False
        account.status = UserExchangeAccount.Status.PENDING
        account.save(update_fields=("trading_enabled", "status", "updated_at"))
        record_audit(
            "exchange_account.credentials_rotated",
            request=request,
            user=request.user,
            metadata={"account_id": account.pk, "key_version": version},
        )
        messages.success(request, "کلید رمزنگاری گردش یافت؛ اتصال تا بررسی مجدد غیرفعال است.")
    return redirect("exchange-account-detail", pk=account.pk)


@login_required
@require_POST
@step_up_required
def revoke_exchange_account(request, pk):
    account = _owned_account(request.user, pk)
    revoke_account_credentials(account)
    record_audit(
        "exchange_account.credentials_revoked",
        request=request,
        user=request.user,
        metadata={"account_id": account.pk, "exchange": account.exchange.code},
    )
    messages.success(request, "کلید اتصال حذف و اجرای آن فوراً متوقف شد؛ سابقهٔ معاملات حفظ شد.")
    return redirect("exchange-center")


def _live_readiness(account):
    """Report observed scope separately from the account and provider execution gates."""
    from apps.exchanges.adapters import SPOT_PROVIDER_CONTRACTS
    from apps.exchanges.market_wire import MARKET_TEST_MODES
    from apps.operations.acceptance import market_provider_acceptance, spot_provider_acceptance
    from apps.operations.models import AccountControl

    provider = account.exchange.adapter_code
    acceptance = spot_provider_acceptance(provider) if provider in SPOT_PROVIDER_CONTRACTS else None
    market = market_provider_acceptance(provider)
    live_account = account.environment == UserExchangeAccount.Environment.LIVE
    read_authenticated = bool(
        account.status == UserExchangeAccount.Status.CONNECTED
        and account.credentials_encrypted
        and account.permissions.get("can_read") is True
    )
    spot_scope_verified = bool(
        read_authenticated
        and account.permissions.get("can_trade_spot") is True
        and account.permissions.get("can_withdraw") is False
    )
    paused = live_account and AccountControl.objects.filter(account=account, paused=True).exists()
    provider_accepted = bool(acceptance and acceptance["status"] == "accepted")
    blockers = []

    def block(code, label):
        blockers.append({"code": code, "label": label})

    if not live_account:
        block("not_live_account", "حساب اصلی Live انتخاب نشده است.")
    if not read_authenticated:
        block("read_unverified", "اتصال و مجوز خواندن تأیید نشده است.")
    if not spot_scope_verified:
        block("spot_scope_unverified", "مجوز Spot و خاموش بودن برداشت تأیید نشده است.")
        if provider == "nobitex":
            block(
                "nobitex_key_management_token_only",
                "نوبیتکس: READ و TRADE و نبود WITHDRAW را در پنل کلید بررسی کنید؛ "
                "API فهرست کلیدها با امضای API Key در دسترس نیست.",
            )
        if account.permissions.get("can_trade_spot") is not True:
            block("spot_permission_missing", "مجوز معامله Spot از پاسخ صرافی تأیید نشده است.")
        if account.permissions.get("can_withdraw") is True:
            block("withdraw_enabled", "مجوز برداشت فعال است؛ کلید محدود بدون برداشت لازم است.")
        elif account.permissions.get("can_withdraw") is not False:
            block("withdraw_unknown", "خاموش بودن برداشت از پاسخ صرافی تأیید نشده است.")
    if not settings.LIVE_TRADING_ENABLED:
        block("server_disabled", "اجرای Live روی سرور خاموش است.")
    if not account.trading_enabled:
        block("account_disabled", "دروازه اجرای معامله برای این حساب فعال نیست.")
    if paused:
        block("account_paused", "ورود سفارش جدید برای این حساب متوقف شده است.")
    if not provider_accepted:
        block("provider_unaccepted", "پذیرش مستقل موتور Live این صرافی کامل نیست.")
    if acceptance and not acceptance["recoverable_after_unknown_submit"]:
        block(
            "provider_recovery_unverified",
            "نیازمند توسعه: بازیابی سفارش با نتیجه نامعلوم برای این صرافی تأیید نشده است.",
        )

    market_blockers = list(blockers)
    if not market["implemented"]:
        market_blockers.append(
            {
                "code": "market_not_implemented",
                "label": "نیازمند توسعه: اجرای Market این صرافی هنوز کامل نشده است.",
            }
        )
    if not market["accepted"]:
        market_blockers.append(
            {
                "code": "market_unaccepted",
                "label": "پذیرش مستقل اجرای Market این صرافی کامل نیست.",
            }
        )
    return {
        "global_enabled": settings.LIVE_TRADING_ENABLED,
        "provider_accepted": provider_accepted,
        "read_authenticated": read_authenticated,
        "spot_scope_verified": spot_scope_verified,
        "account_trading_enabled": account.trading_enabled,
        "account_paused": paused,
        "permissions_verified": bool(
            spot_scope_verified and account.trading_enabled and not paused
        ),
        "limit_ready": not blockers,
        "market_ready": not market_blockers,
        "blockers": blockers,
        "market_blockers": market_blockers,
        "market_specific_blockers": market_blockers[len(blockers) :],
        "market_supported": not market_blockers,
        "market_implementation": market,
        "market_test_mode": MARKET_TEST_MODES.get(provider, "simulator"),
        "sandbox_account": account.environment == "sandbox",
        "missing_evidence": acceptance["missing_evidence"] if acceptance else [],
        "mainnet_missing_evidence": acceptance["mainnet_missing_evidence"] if acceptance else [],
    }


def _account_payload(account):
    return {
        "id": account.pk,
        "exchange": account.exchange.code,
        "label": account.label,
        "environment": account.environment,
        "status": account.status,
        "credential_hint": account.credential_hint,
        "trading_permission_verified": account.trading_enabled,
        "permissions": account.permissions,
        "last_verified_at": account.last_verified_at,
        "last_sync_at": account.last_sync_at,
    }


@session_api_required
@never_cache
@require_GET
def api_exchanges(request):
    catalog_queryset = Exchange.objects.filter(enabled=True)
    if settings.REAL_SPOT_ONLY:
        catalog_queryset = catalog_queryset.filter(spot_supported=True).exclude(
            adapter_code="simulator"
        )
    catalog = [
        {
            "code": exchange.code,
            "name": exchange.name,
            "spot": exchange.spot_supported,
            "margin": exchange.margin_supported,
            "futures": False,
            "sandbox": exchange.sandbox_supported,
        }
        for exchange in catalog_queryset
    ]
    accounts = [
        _account_payload(account)
        for account in real_accounts(UserExchangeAccount.objects.for_user(request.user))
        .exclude(status=UserExchangeAccount.Status.DISABLED)
        .exclude(credentials_encrypted="")
        .select_related("exchange")
    ]
    response = JsonResponse({"exchanges": catalog, "accounts": accounts})
    response["Cache-Control"] = "no-store"
    return response


@session_api_required
@never_cache
@require_GET
def api_exchange_account(request, pk):
    account = _owned_account(request.user, pk)
    snapshot = (
        account.balance_snapshots.filter(asset__symbol="USDT", wallet_scope="spot")
        .order_by("-captured_at", "-pk")
        .first()
    )
    balance = None
    if snapshot:
        balance = {
            "free": str(snapshot.free_balance),
            "locked": str(snapshot.locked_balance),
            "total": str(snapshot.total_balance),
            "captured_at": snapshot.captured_at.isoformat(),
            "stale": snapshot.captured_at < timezone.now() - timedelta(minutes=15),
        }
    live = _live_readiness(account)
    response = JsonResponse(
        {"account": _account_payload(account), "spot_usdt": balance, "live": live}
    )
    response["Cache-Control"] = "no-store"
    return response
