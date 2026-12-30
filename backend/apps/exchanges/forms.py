import uuid
from decimal import Decimal

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Exchange, ExchangeMarket, UserExchangeAccount
from .nobitex import NobitexAdapter, NobitexKeyPairInvalid
from .security import set_account_credentials


def _validate_secret_field(form, field, value):
    if value and any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        form.add_error(field, "کلید نباید فاصله یا نویسه کنترلی داشته باشد.")


def _validate_nobitex_pair(form, key, secret):
    if key and secret:
        try:
            NobitexAdapter.validate_key_pair(key, secret)
        except NobitexKeyPairInvalid:
            form.add_error("api_secret", "فرمت یا جفت کلید عمومی و خصوصی نوبیتکس معتبر نیست.")


class ExchangeConnectionForm(forms.Form):
    exchange = forms.ModelChoiceField(
        label="صرافی",
        queryset=Exchange.objects.none(),
        widget=forms.Select(attrs={"class": "input"}),
    )
    nobitex_auth_method = forms.ChoiceField(
        label="روش نوبیتکس (برای سایر صرافی‌ها بی‌اثر)",
        choices=(("api_key", "API Key + کلید خصوصی"), ("token", "توکن حساب قدیمی")),
        initial="api_key",
        required=False,
        widget=forms.Select(attrs={"class": "input"}),
    )
    lbank_api_version = forms.ChoiceField(
        label="نسخه کلید LBank (فقط برای LBank)",
        choices=(("v3", "V3 · New Trading Engine"), ("v2", "V2 · Old Trading Engine")),
        initial="v3",
        required=False,
        help_text="نسخه کلید را از API Management صرافی انتخاب کنید؛ V3 فعلاً فقط‌خواندنی است.",
        widget=forms.Select(attrs={"class": "input"}),
    )
    api_key = forms.CharField(
        label="API Key",
        max_length=1024,
        widget=forms.PasswordInput(
            attrs={"class": "input", "autocomplete": "new-password", "spellcheck": "false"}
        ),
    )
    api_secret = forms.CharField(
        label="API Secret / کلید خصوصی نوبیتکس",
        required=False,
        max_length=1024,
        strip=True,
        widget=forms.PasswordInput(
            attrs={"class": "input", "autocomplete": "new-password", "spellcheck": "false"}
        ),
    )
    passphrase = forms.CharField(
        label="Passphrase (فقط در صورت نیاز صرافی)",
        required=False,
        max_length=1024,
        widget=forms.PasswordInput(
            attrs={"class": "input", "autocomplete": "new-password", "spellcheck": "false"}
        ),
    )

    def __init__(self, owner, *args, **kwargs):
        self.owner = owner
        super().__init__(*args, **kwargs)
        self.fields["exchange"].queryset = Exchange.objects.filter(
            enabled=True, spot_supported=True
        ).exclude(adapter_code="simulator")

    def clean(self):
        cleaned = super().clean()
        exchange = cleaned.get("exchange")
        if not exchange:
            return cleaned
        for field in ("api_key", "api_secret", "passphrase"):
            _validate_secret_field(self, field, cleaned.get(field))
        if exchange.adapter_code == "nobitex":
            if (cleaned.get("nobitex_auth_method") or "api_key") == "token":
                cleaned["api_secret"] = ""
            elif not cleaned.get("api_secret"):
                self.add_error("api_secret", "کلید خصوصی برای API Key نوبیتکس لازم است.")
            else:
                _validate_nobitex_pair(self, cleaned.get("api_key"), cleaned.get("api_secret"))
        elif not cleaned.get("api_secret"):
            self.add_error("api_secret", "API Secret برای این صرافی لازم است.")
        if exchange.adapter_code == "weex" and not cleaned.get("passphrase"):
            self.add_error("passphrase", "Passphrase برای WEEX لازم است.")
        if UserExchangeAccount.has_active_live_connection(self.owner, exchange):
            self.add_error(
                "exchange", "یک اتصال فعال برای این صرافی دارید؛ ابتدا آن را مدیریت کنید."
            )
        return cleaned

    @transaction.atomic
    def save(self):
        exchange = self.cleaned_data["exchange"]
        # Serialize creation and re-enable for the same owner. Existing historical
        # connections remain intact; only a second active connection is rejected.
        get_user_model().objects.select_for_update().get(pk=self.owner.pk)
        if UserExchangeAccount.has_active_live_connection(self.owner, exchange):
            raise ValidationError("یک اتصال فعال برای این صرافی وجود دارد.")
        account = UserExchangeAccount(
            owner=self.owner,
            exchange=exchange,
            label=f"{exchange.name[:55]} · {uuid.uuid4().hex[:12]}",
            environment=UserExchangeAccount.Environment.LIVE,
        )
        set_account_credentials(
            account,
            {
                "api_key": self.cleaned_data["api_key"],
                "api_secret": self.cleaned_data.get("api_secret", ""),
                "auth_method": (
                    self.cleaned_data.get("nobitex_auth_method") or "api_key"
                    if exchange.adapter_code == "nobitex"
                    else ""
                ),
                "passphrase": self.cleaned_data.get("passphrase", ""),
                "api_version": (
                    self.cleaned_data.get("lbank_api_version") or "v2"
                    if exchange.adapter_code == "lbank"
                    else ""
                ),
            },
        )
        account.save()
        return account


class NobitexCredentialReplacementForm(forms.Form):
    auth_method = forms.ChoiceField(
        label="روش احراز هویت",
        choices=(("api_key", "API Key + کلید خصوصی"), ("token", "توکن حساب قدیمی")),
        initial="api_key",
        widget=forms.Select(attrs={"class": "input"}),
    )
    api_key = forms.CharField(
        label="API Key عمومی یا Token",
        max_length=1024,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"}),
    )
    api_secret = forms.CharField(
        label="کلید خصوصی API Key",
        required=False,
        max_length=1024,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"}),
    )

    def clean(self):
        cleaned = super().clean()
        for field in ("api_key", "api_secret"):
            _validate_secret_field(self, field, cleaned.get(field))
        if cleaned.get("auth_method") == "api_key":
            if not cleaned.get("api_secret"):
                self.add_error("api_secret", "کلید خصوصی برای API Key لازم است.")
            else:
                _validate_nobitex_pair(self, cleaned.get("api_key"), cleaned.get("api_secret"))
        if cleaned.get("auth_method") == "token":
            cleaned["api_secret"] = ""
        return cleaned

    def replace(self, account):
        if account.exchange.adapter_code != "nobitex" or account.status == account.Status.DISABLED:
            raise ValidationError("این اتصال برای جایگزینی کلید در دسترس نیست.")
        set_account_credentials(
            account,
            {
                "api_key": self.cleaned_data["api_key"],
                "api_secret": self.cleaned_data.get("api_secret", ""),
                "auth_method": self.cleaned_data["auth_method"],
            },
        )
        account.status = account.Status.PENDING
        account.trading_enabled = False
        account.permissions = {}
        account.save(
            update_fields=(
                "credentials_encrypted",
                "credential_hint",
                "credential_key_version",
                "status",
                "trading_enabled",
                "permissions",
                "updated_at",
            )
        )
        return account


class LiveSpotOrderForm(forms.Form):
    market = forms.ModelChoiceField(label="بازار Spot", queryset=ExchangeMarket.objects.none())
    side = forms.ChoiceField(label="جهت", choices=(("buy", "خرید"), ("sell", "فروش")))
    order_type = forms.ChoiceField(
        label="نوع سفارش",
        choices=(("limit", "Limit"), ("market", "Market")),
        initial="limit",
        required=False,
    )
    amount = forms.DecimalField(label="مقدار ارز پایه", min_value=Decimal("0.0000000000000001"))
    price = forms.DecimalField(
        label="قیمت Limit / قیمت مرجع Market", min_value=Decimal("0.0000000000000001")
    )
    request_key = forms.UUIDField(widget=forms.HiddenInput)
    confirmed = forms.BooleanField(label="ریسک سفارش واقعی را تأیید می‌کنم")

    def __init__(self, owner, account, *args, **kwargs):
        self.owner, self.account = owner, account
        super().__init__(*args, **kwargs)
        self.fields["market"].queryset = ExchangeMarket.objects.filter(
            exchange=account.exchange, market_type="spot", active=True
        ).select_related("base_asset", "quote_asset")
        self.fields["market"].widget.attrs["class"] = "input"
        for name in ("side", "amount", "price"):
            self.fields[name].widget.attrs["class"] = "input"
        self.initial.setdefault("request_key", uuid.uuid4())

    def clean(self):
        cleaned = super().clean()
        account = self.account
        if not settings.LIVE_TRADING_ENABLED:
            raise ValidationError("ارسال سفارش واقعی در تنظیمات سرور خاموش است.")
        if account.owner_id != self.owner.pk or account.environment != "live":
            raise ValidationError("حساب Live متعلق به کاربر لازم است.")
        if account.status != "connected" or not account.trading_enabled:
            raise ValidationError("ابتدا مجوز Read+Spot و نبود مجوز برداشت را همگام‌سازی کنید.")
        if account.permissions.get("can_read") is not True:
            raise ValidationError("مجوز Read حساب تأیید نشده است.")
        if account.permissions.get("can_trade_spot") is not True:
            raise ValidationError("مجوز Spot Trading این حساب تأیید نشده است.")
        if account.permissions.get("can_withdraw") is not False:
            raise ValidationError("مجوز برداشت باید صریحاً خاموش و توسط API گزارش شود.")
        cleaned["order_type"] = cleaned.get("order_type") or "limit"
        if cleaned["order_type"] == "market":
            from apps.trading.boundary import require_approved_live_market_provider

            require_approved_live_market_provider(account)
        market = cleaned.get("market")
        amount, price = cleaned.get("amount"), cleaned.get("price")
        if not market or amount is None or price is None:
            return cleaned
        if market.exchange_id != account.exchange_id:
            raise ValidationError("بازار با حساب صرافی هم‌خوان نیست.")
        if market.amount_step and amount % market.amount_step:
            self.add_error("amount", "مقدار با Lot Step صرافی سازگار نیست.")
        if market.price_step and price % market.price_step:
            self.add_error("price", "قیمت با Tick Size صرافی سازگار نیست.")
        if market.min_amount and amount < market.min_amount:
            self.add_error("amount", "مقدار از حداقل بازار کمتر است.")
        if market.min_notional and amount * price < market.min_notional:
            self.add_error("amount", "ارزش سفارش از Min Notional کمتر است.")
        return cleaned
