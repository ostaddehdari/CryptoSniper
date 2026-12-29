import logging
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from kombu.exceptions import OperationalError

from apps.accounts.audit import record_audit
from apps.accounts.models import TradingPreferences
from apps.accounts.security import session_api_required, step_up_required
from apps.core.public_scope import real_accounts, spot_markets
from apps.exchanges.fees import FeeUnavailable, ensure_preview_fee
from apps.exchanges.live_orders import queue_live_spot_order
from apps.exchanges.models import UserExchangeAccount
from apps.exchanges.preview_balance import BalanceUnavailable, ensure_preview_balance
from apps.exchanges.tasks import live_spot_order
from apps.marketdata.search import eligible_markets
from apps.signals.models import Signal

from .forms import ManualTradeForm
from .live_entry import entry_intent, signed_intent, verify_intent
from .models import ScheduledSpotAction, TradePlan
from .scheduling import cancel_schedule, parse_owner_time, schedule_open
from .service import approve_plan, create_draft, update_draft

logger = logging.getLogger(__name__)
DRAFT_STORAGE_ERROR = "ثبت طرح معامله در پایگاه داده ممکن نشد؛ دوباره تلاش کنید."


def _retry_preview(operation, account, market, *, direction="long"):
    # Each read is attempted at most once, outside the failed atomic draft write.
    attempted = set()
    while True:
        try:
            return operation()
        except (FeeUnavailable, BalanceUnavailable) as error:
            kind = type(error)
            if kind in attempted:
                raise
            attempted.add(kind)
            if isinstance(error, FeeUnavailable):
                ensure_preview_fee(account, market)
            else:
                side = "sell" if direction == "short" and market.market_type == "spot" else "buy"
                ensure_preview_balance(account, market, side=side)


def _create_with_fee_refresh(owner, data):
    return _retry_preview(
        lambda: create_draft(owner, data), data["account"], data["market"], direction=data["side"]
    )


def _edit_with_fee_refresh(plan, data, revision):
    return _retry_preview(
        lambda: update_draft(plan, data, revision),
        data["account"],
        data["market"],
        direction=data["side"],
    )


def _approve_with_refresh(plan, revision):
    return _retry_preview(
        lambda: approve_plan(plan.owner, plan.pk, revision),
        plan.exchange_account,
        plan.market,
        direction=plan.side,
    )


def owned(user, pk):
    return get_object_or_404(
        spot_markets(
            real_accounts(
                TradePlan.objects.select_related("market", "market__exchange", "exchange_account"),
                "exchange_account__",
            ),
            "market__",
        ),
        owner=user,
        pk=pk,
    )


@login_required
@never_cache
@require_GET
def list_plans(request):
    plans = spot_markets(
        real_accounts(TradePlan.objects.filter(owner=request.user), "exchange_account__"),
        "market__",
    ).select_related("market", "exchange_account")[:100]
    return render(request, "tradeplans/list.html", {"plans": plans, "nav": "manual"})


def _form_context(form, request, *, plan=None):
    accounts = list(form.fields["account"].queryset)
    markets = list(form.fields["market"].queryset.select_related("exchange"))
    form.fields["account"].widget.attrs["data-accounts"] = "1"
    return {"form": form, "accounts": accounts, "markets": markets, "plan": plan, "nav": "manual"}


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def new_plan(request):
    preferences, _ = TradingPreferences.objects.get_or_create(owner=request.user)
    initial = {
        "source": "manual",
        "entry_mode": "limit",
        "entry_price": None,
        "capital": int(preferences.default_order_amount),
        "leverage": 1,
        "trailing_sl": preferences.trailing_sl_enabled,
        "percentage_trailing": preferences.trailing_tp_enabled,
        "trailing_trigger": preferences.trailing_trigger,
        "trailing_distance": int(preferences.trailing_distance_percent),
    }
    signal_id = request.GET.get("signal")
    market_id = request.GET.get("market")
    if market_id and request.method == "GET" and not signal_id:
        try:
            market_id = int(market_id)
        except (TypeError, ValueError):
            market_id = None
        # Never trust an incoming account ID; select only this owner's readable account.
        selected = (
            eligible_markets(request.user).filter(pk=market_id).first() if market_id else None
        )
        if selected:
            account = (
                real_accounts(UserExchangeAccount.objects.for_user(request.user))
                .filter(
                    exchange=selected.exchange,
                    status__in=("connected", "restricted"),
                    permissions__can_read=True,
                )
                .order_by("pk")
                .first()
            )
            if account:
                initial.update({"account": account.pk, "market": selected.pk})
    if signal_id and request.method == "GET":
        signal = get_object_or_404(
            Signal, pk=signal_id, owner=request.user, status=Signal.Status.APPROVED
        )
        initial.update(
            {
                "origin_signal": signal.pk,
                "account": signal.exchange_account_id,
                "market": signal.market_id,
                "source": "manual",
                "side": signal.side,
                "entry_price": signal.entry_price,
                "stop_loss": signal.stop_loss,
                "leverage": 1,
                "capital": int(preferences.default_order_amount),
                "trailing_distance": int(preferences.trailing_distance_percent),
                "trailing_sl": bool(
                    signal.parsed_payload.get("trailing_sl", preferences.trailing_sl_enabled)
                ),
                "percentage_trailing": bool(
                    signal.parsed_payload.get(
                        "percentage_trailing", preferences.trailing_tp_enabled
                    )
                ),
                "trailing_trigger": signal.parsed_payload.get(
                    "percentage_trigger", preferences.trailing_trigger
                ),
            }
        )
        for target in signal.targets.order_by("position"):
            initial[f"tp{target.position}"] = target.price
    form = ManualTradeForm(
        request.user, request.POST if request.method == "POST" else None, initial=initial
    )
    if request.method == "POST" and form.is_valid():
        try:
            plan, _ = _create_with_fee_refresh(request.user, form.cleaned_data)
            return redirect("manual-preview", pk=plan.pk)
        except ValidationError as error:
            form.add_error(None, "؛ ".join(error.messages))
        except IntegrityError:
            logger.warning("tradeplan_draft_storage_error")
            form.add_error(None, DRAFT_STORAGE_ERROR)
    return render(request, "tradeplans/form.html", _form_context(form, request))


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def edit_plan(request, pk):
    plan = owned(request.user, pk)
    if plan.status != TradePlan.Status.DRAFT:
        return redirect("manual-preview", pk=pk)
    initial = {
        "account": plan.exchange_account_id,
        "market": plan.market_id,
        "source": "manual",
        "entry_mode": plan.preview.get("entry_mode", "limit"),
        "origin_signal": plan.origin_signal_id,
        "side": plan.side,
        "entry_price": plan.entry_price,
        "stop_loss": plan.stop_loss,
        "tp1": plan.tp1,
        "tp2": plan.tp2,
        "tp3": plan.tp3,
        "tp4": plan.tp4,
        "capital": plan.capital,
        "leverage": plan.leverage,
        "trailing_sl": plan.trailing_sl,
        "percentage_trailing": plan.percentage_trailing,
        "trailing_trigger": plan.trailing_trigger,
        "trailing_distance": plan.trailing_distance,
        "client_token": plan.client_token,
    }
    form = ManualTradeForm(
        request.user, request.POST if request.method == "POST" else None, initial=initial
    )
    if request.method == "POST" and form.is_valid():
        try:
            expected = int(request.POST.get("revision", "0"))
            _edit_with_fee_refresh(plan, form.cleaned_data, expected)
            return redirect("manual-preview", pk=pk)
        except (ValidationError, ValueError) as error:
            form.add_error(None, str(error))
    return render(request, "tradeplans/form.html", _form_context(form, request, plan=plan))


@login_required
@never_cache
@require_GET
def preview_plan(request, pk):
    plan = owned(request.user, pk)
    return render(
        request,
        "tradeplans/preview.html",
        {
            "plan": plan,
            "nav": "manual",
            "paper_request_key": uuid.uuid4(),
            "snapshot": plan.approved_snapshot if plan.status == "ready" else plan.preview,
            "scheduled_actions": ScheduledSpotAction.objects.filter(owner=request.user, plan=plan)
            .select_related("order")
            .order_by("-created_at")[:5],
        },
    )


@login_required
@require_POST
def confirm_plan(request, pk):
    plan = owned(request.user, pk)
    try:
        revision = int(request.POST.get("revision", "0"))
        _approve_with_refresh(plan, revision)
        messages.success(request, "اطلاعات برنامه تأیید شد؛ هنوز سفارشی ارسال نشده است.")
    except (ValueError, ValidationError) as error:
        messages.error(request, str(error))
    return redirect("manual-preview", pk=pk)


@login_required
@never_cache
@require_GET
def preview_live_entry(request, pk):
    plan = owned(request.user, pk)
    try:
        intent = entry_intent(plan, allow_draft=True)
        token = signed_intent(plan, intent)
        error = None
    except (ValidationError, ValueError, KeyError) as exc:
        intent, token = None, None
        error = "؛ ".join(getattr(exc, "messages", [str(exc)]))
    return render(
        request,
        "tradeplans/live_entry.html",
        {"plan": plan, "intent": intent, "token": token, "error": error, "nav": "manual"},
    )


@login_required
@require_POST
@step_up_required
def submit_live_entry(request, pk):
    plan = owned(request.user, pk)
    try:
        token = request.POST.get("preview_token", "")
        with transaction.atomic():
            plan = TradePlan.objects.select_for_update().get(pk=plan.pk, owner=request.user)
            intent = entry_intent(plan, allow_draft=True)
            verify_intent(plan, token, intent)
            if plan.status == TradePlan.Status.DRAFT:
                plan = approve_plan(request.user, plan.pk, plan.revision)
            intent = entry_intent(plan)
            verify_intent(plan, token, intent)
            order, created = queue_live_spot_order(request.user, plan.exchange_account, intent)
        if created:
            record_audit(
                "manual.live_entry_queued",
                request=request,
                user=request.user,
                metadata={"plan_id": plan.pk, "order_id": order.pk},
            )
            try:
                live_spot_order.apply_async(args=[order.pk], queue="orders")
                messages.success(
                    request, "سفارش با شناسهٔ یکتا در صف ثبت شد؛ رسید صرافی هنوز قطعی نیست."
                )
            except OperationalError:
                messages.warning(
                    request, "سفارش ذخیره شد؛ Dispatcher پس از بازیابی صف آن را می‌فرستد."
                )
        else:
            messages.info(request, "سفارش این برنامه قبلاً ثبت شده است؛ درخواست تکرار نشد.")
        return redirect("exchange-account-detail", pk=plan.exchange_account_id)
    except (ValidationError, IntegrityError, ValueError, KeyError) as exc:
        messages.error(request, "؛ ".join(getattr(exc, "messages", [str(exc)])))
        return redirect("manual-live-preview", pk=pk)


@login_required
@require_POST
@step_up_required
def schedule_live_entry(request, pk):
    plan = owned(request.user, pk)
    try:
        due_at = parse_owner_time(request.user, request.POST.get("due_at"))
        action = schedule_open(request.user, plan, due_at)
        messages.success(request, f"زمان‌بندی ورود #{action.pk} ثبت شد؛ اجرای دیرهنگام مجاز نیست.")
    except (ValidationError, IntegrityError, ValueError, KeyError) as exc:
        messages.error(request, "؛ ".join(getattr(exc, "messages", [str(exc)])))
    return redirect("manual-preview", pk=pk)


@login_required
@require_POST
@step_up_required
def cancel_live_schedule(request, pk):
    action = get_object_or_404(ScheduledSpotAction, pk=pk, owner=request.user)
    try:
        cancel_schedule(request.user, pk)
        messages.success(request, "زمان‌بندی لغو شد.")
    except ValidationError as exc:
        messages.error(request, "؛ ".join(exc.messages))
    if action.plan_id:
        return redirect("manual-preview", pk=action.plan_id)
    return redirect("exchange-manual-close-preview", pk=action.close_source_id)


def _serialized(plan):
    return {
        "id": plan.pk,
        "status": plan.status,
        "revision": plan.revision,
        "market_id": plan.market_id,
        "account_id": plan.exchange_account_id,
        "client_token": str(plan.client_token),
        "snapshot": plan.approved_snapshot if plan.status == "ready" else plan.preview,
        "orders_submitted": 0,
    }


@session_api_required
@never_cache
@require_GET
def api_plan(request, pk):
    return JsonResponse({"plan": _serialized(owned(request.user, pk))})


@session_api_required
@never_cache
@require_http_methods(["POST"])
def api_create(request):
    try:
        import json

        if request.content_type != "application/json":
            return JsonResponse({"error": "application/json لازم است"}, status=415)
        body = json.loads(request.body)
        if not isinstance(body, dict):
            raise ValueError("invalid json")
        form = ManualTradeForm(request.user, body)
        if not form.is_valid():
            return JsonResponse({"errors": form.errors.get_json_data()}, status=422)
        plan, created = _create_with_fee_refresh(request.user, form.cleaned_data)
        return JsonResponse(
            {"plan": _serialized(plan), "created": created}, status=201 if created else 200
        )
    except (FeeUnavailable, BalanceUnavailable) as error:
        return JsonResponse({"error": error.messages[0], "code": error.code}, status=422)
    except ValidationError as e:
        return JsonResponse(
            {"error": "؛ ".join(e.messages), "code": getattr(e, "code", None)}, status=422
        )
    except IntegrityError:
        logger.warning("tradeplan_draft_storage_error")
        return JsonResponse(
            {"error": DRAFT_STORAGE_ERROR, "code": "draft_storage_error"}, status=503
        )
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)


@session_api_required
@never_cache
@require_http_methods(["POST"])
def api_confirm(request, pk):
    import json

    plan = owned(request.user, pk)
    try:
        body = (
            json.loads(request.body) if request.content_type == "application/json" else request.POST
        )
        revision = int(body.get("revision", 0))
        plan = _approve_with_refresh(plan, revision)
        return JsonResponse({"plan": _serialized(plan)})
    except (FeeUnavailable, BalanceUnavailable) as error:
        return JsonResponse({"error": error.messages[0], "code": error.code}, status=422)
    except ValidationError as e:
        return JsonResponse(
            {"error": "؛ ".join(e.messages), "code": getattr(e, "code", None)}, status=400
        )
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)


@session_api_required
@never_cache
@require_http_methods(["POST"])
def api_edit(request, pk):
    import json

    plan = owned(request.user, pk)
    if request.content_type != "application/json":
        return JsonResponse({"error": "application/json لازم است"}, status=415)
    try:
        payload = json.loads(request.body)
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        revision = int(payload.get("revision", 0))
        form = ManualTradeForm(request.user, payload)
        if not form.is_valid():
            return JsonResponse({"errors": form.errors.get_json_data()}, status=400)
        result = _edit_with_fee_refresh(plan, form.cleaned_data, revision)
        return JsonResponse({"plan": _serialized(result)})
    except (FeeUnavailable, BalanceUnavailable) as error:
        return JsonResponse({"error": error.messages[0], "code": error.code}, status=422)
    except ValidationError as error:
        return JsonResponse(
            {"error": "؛ ".join(error.messages), "code": getattr(error, "code", None)}, status=422
        )
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)
