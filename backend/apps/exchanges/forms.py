import uuid
from decimal import Decimal

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError

from .models import Exchange, ExchangeMarket, UserExchangeAccount
from .security import set_account_credentials


class ExchangeConnectionForm(forms.Form):
    exchange = forms.ModelChoiceField(
        label="صرافی",
        queryset=Exchange.objects.none(),
        widget=forms.Select(attrs={"class": "input"}),
    )
    label = forms.CharField(
        label="نام این اتصال",
        max_length=80,
        widget=forms.TextInput(attrs={"class": "input", "placeholder": "مثلاً حساب اصلی یا تمرین"}),
    )
    environment = forms.ChoiceField(
        label="محیط",
        choices=UserExchangeAccount.Environment.choices,
        widget=forms.Select(attrs={"class": "input"}),
    )
    nobitex_auth_method = forms.ChoiceField(
        label="روش نوبیتکس (برای سایر صرافی‌ها بی‌اثر)",
        choices=(("api_key", "API Key + کلید خصوصی"), ("token", "توکن حساب قدیمی")),
        initial="api_key",
        required=False,
        widget=forms.Select(attrs={"class": "input"}),
    )
    api_key = forms.CharField(
        label="API Key عمومی یا Token",
        required=False,
        strip=True,
        widget=forms.PasswordInput(
            attrs={"class": "input", "autocomplete": "new-password", "spellcheck": "false"}
        ),
    )
    api_secret = forms.CharField(
        label="API Secret / کلید خصوصی نوبیتکس",
        required=False,
        strip=True,
        help_text="برای API Key نوبیتکس، کلید خصوصیِ نمایش‌داده‌شده هنگام ساخت کلید را وارد کنید.",
        widget=forms.PasswordInput(
            attrs={"class": "input", "autocomplete": "new-password", "spellcheck": "false"}
        ),
    )
    passphrase = forms.CharField(
        label="Passphrase در صورت نیاز",
        required=False,
        strip=True,
        widget=forms.PasswordInput(
            attrs={"class": "input", "autocomplete": "new-password", "spellcheck": "false"}
        ),
    )
    no_withdrawal_confirmed = forms.BooleanField(
        label="تأیید می‌کنم مجوز برداشت این کلید خاموش است",
        required=False,
    )
    ip_restricted_confirmed = forms.BooleanField(
        label="کلید را به IP ثابت سرور محدود کرده‌ام",
        required=False,
    )

    def __init__(self, owner, *args, **kwargs):
        self.owner = owner
        super().__init__(*args, **kwargs)
        self.fields["exchange"].queryset = Exchange.objects.filter(enabled=True)

    def clean(self):
        cleaned = super().clean()
        exchange = cleaned.get("exchange")
        environment = cleaned.get("environment")
        if not exchange:
            return cleaned
        if exchange.adapter_code == "simulator":
            cleaned["environment"] = UserExchangeAccount.Environment.PAPER
            cleaned["api_key"] = ""
            cleaned["api_secret"] = ""
            cleaned["passphrase"] = ""
        elif environment == UserExchangeAccount.Environment.PAPER:
            self.add_error("environment", "برای Paper، شبیه‌ساز CryptoSniper را انتخاب کنید.")
        elif (
            environment == UserExchangeAccount.Environment.SANDBOX
            and not exchange.sandbox_supported
        ):
            self.add_error("environment", "این Adapter هنوز Sandbox تأییدشده ندارد.")
        elif not cleaned.get("api_key"):
            self.add_error("api_key", "API Key یا Token برای صرافی واقعی لازم است.")
        elif (
            exchange.adapter_code == "nobitex"
            and (cleaned.get("nobitex_auth_method") or "api_key") == "api_key"
            and not cleaned.get("api_secret")
        ):
            self.add_error(
                "api_secret", "کلید خصوصی برای API Key نوبیتکس لازم است؛ Token روش جداگانه‌ای است."
            )
        elif exchange.adapter_code != "nobitex" and not cleaned.get("api_secret"):
            self.add_error("api_secret", "API Secret برای این صرافی لازم است.")
        elif exchange.adapter_code == "weex" and not cleaned.get("passphrase"):
            self.add_error("passphrase", "Passphrase برای WEEX لازم است.")
        elif not cleaned.get("no_withdrawal_confirmed"):
            self.add_error("no_withdrawal_confirmed", "کلید واقعی نباید مجوز برداشت داشته باشد.")
        if exchange.adapter_code == "nobitex" and cleaned.get("nobitex_auth_method") == "token":
            cleaned["api_secret"] = ""
        label = cleaned.get("label", "").strip()
        if (
            exchange
            and UserExchangeAccount.objects.filter(owner=self.owner, exchange=exchange, label=label)
            .exclude(credentials_encrypted="")
            .exists()
        ):
            self.add_error("label", "اتصالی با این نام قبلاً ساخته شده است.")
        return cleaned

    def save(self):
        account = UserExchangeAccount(
            owner=self.owner,
            exchange=self.cleaned_data["exchange"],
            label=self.cleaned_data["label"].strip(),
            environment=self.cleaned_data["environment"],
        )
        set_account_credentials(
            account,
            {
                "api_key": self.cleaned_data.get("api_key", ""),
                "api_secret": self.cleaned_data.get("api_secret", ""),
                "auth_method": (
                    self.cleaned_data.get("nobitex_auth_method") or "api_key"
                    if self.cleaned_data["exchange"].adapter_code == "nobitex"
                    else ""
                ),
                "passphrase": self.cleaned_data.get("passphrase", ""),
                "no_withdrawal_confirmed": (
                    "true" if self.cleaned_data.get("no_withdrawal_confirmed") else ""
                ),
                "ip_restricted_confirmed": (
                    "true" if self.cleaned_data.get("ip_restricted_confirmed") else ""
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
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"}),
    )
    api_secret = forms.CharField(
        label="کلید خصوصی API Key",
        required=False,
        widget=forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"}),
    )
    no_withdrawal_confirmed = forms.BooleanField(label="تأیید می‌کنم مجوز برداشت این کلید خاموش است")
    ip_restricted_confirmed = forms.BooleanField(
        label="این کلید به IP سرور محدود شده است", required=False
    )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("auth_method") == "api_key" and not cleaned.get("api_secret"):
            self.add_error("api_secret", "کلید خصوصی برای API Key لازم است.")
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
                "no_withdrawal_confirmed": "true",
                "ip_restricted_confirmed": (
                    "true" if self.cleaned_data.get("ip_restricted_confirmed") else ""
                ),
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
