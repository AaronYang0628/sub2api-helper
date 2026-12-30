from datetime import time
from decimal import Decimal
from typing import Annotated, Literal
from unicodedata import category
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_serializer, model_validator

from .subscription_platforms import SUBSCRIPTION_PLATFORMS


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Schedule(Input):
    name: str = Field(min_length=1, max_length=100)
    account_ids: list[int] = Field(min_length=1, max_length=500)
    start: str = "23:00"
    end: str = "09:00"
    timezone: str = "Asia/Shanghai"
    weekdays: list[int] = Field(default_factory=lambda: list(range(7)), min_length=1, max_length=7)
    enabled: bool = False

    @field_validator("start", "end")
    @classmethod
    def valid_time(cls, value):
        if len(value) != 5 or value[2] != ":":
            raise ValueError("时间格式必须为 HH:MM")
        try:
            time.fromisoformat(value)
        except ValueError:
            # The library error echoes the submitted string; 422 responses must not.
            raise ValueError("时间格式必须为 HH:MM") from None
        return value

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("无效时区")
        return value

    @model_validator(mode="after")
    def valid_window(self):
        if self.start == self.end:
            raise ValueError("开始与结束时间不能相同")
        if any(n < 0 or n > 6 for n in self.weekdays) or len(set(self.weekdays)) != len(self.weekdays):
            raise ValueError("星期取值为 0 至 6，不能重复")
        if any(n <= 0 for n in self.account_ids) or len(set(self.account_ids)) != len(self.account_ids):
            raise ValueError("账号 ID 必须为正整数且不能重复")
        return self


class Rule(Input):
    name: str = Field(min_length=1, max_length=100)
    days: int = Field(default=30, ge=1, le=3650)
    enabled: bool = False
    subject: str = Field(default="账号闲置提醒", min_length=1, max_length=200)
    body: str = Field(default="您好 {username}，您的账号已有 {days} 天未使用，请联系管理员了解详情。", min_length=1, max_length=20000)
    disable_after_email: bool = False

    @field_validator("subject")
    @classmethod
    def no_header_injection(cls, value):
        if "\r" in value or "\n" in value:
            raise ValueError("邮件标题不能包含换行")
        return value


class ReminderTest(Input):
    rule_id: int = Field(gt=0, strict=True)
    token: str = Field(min_length=1, max_length=64)


Tone = Literal["gray", "yellow", "green", "red", "blue"]


class Email(Input):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)
    # The template the mail was composed from, if any. The server derives the row tint from it;
    # a free-form mail sends none and leaves the row alone.
    template_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("subject")
    @classmethod
    def safe_subject(cls, value):
        return Rule.no_header_injection(value)


class SmtpPassword(Input):
    model_config = ConfigDict(str_strip_whitespace=False)
    password: str = Field(min_length=1, max_length=512, repr=False, strict=True,
                          pattern=r"^[^\p{Cc}]+$")


class EmailTemplate(Input):
    name: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)
    color: Tone = "gray"

    @field_validator("subject")
    @classmethod
    def safe_subject(cls, value):
        return Rule.no_header_injection(value)


class Toggle(Input):
    schedulable: bool


class UserStatus(Input):
    status: Literal["active", "disabled"]


class ModuleVisibility(Input):
    # Upstream's custom menu item has a single visibility. A "user" item is listed for ordinary
    # users and in an administrator's personal section; an "admin" item only in the admin sidebar.
    benchmark: Literal["user", "admin"] = "user"
    pricing: Literal["user", "admin"] = "user"
    ranking: Literal["user", "admin"] = "user"
    catalog: Literal["user", "admin"] = "user"
    operations: Literal["user", "admin"] = "admin"
    guide: Literal["user", "admin"] = "user"
    polls: Literal["user", "admin"] = "user"


Accent = Literal["teal", "blue", "indigo", "amber", "rose"]


class Appearance(Input):
    accent: Accent


class UpdatePolicy(Input):
    skip_automatic: bool = Field(strict=True)


class Modules(Input):
    benchmark: bool = False
    pricing: bool = False
    ranking: bool = False
    catalog: bool = False
    operations: bool = Field(default=False, strict=True)
    guide: bool = Field(default=False, strict=True)
    polls: bool = Field(default=False, strict=True)
    # Guest access is an explicit local grant, never another upstream menu item.
    guide_public: bool = Field(default=False, strict=True)
    # Show public or administrator-entered reference prices on 可用模型, never site billing rates.
    catalog_prices: bool = True
    ranking_admins: bool = Field(default=True, strict=True)
    visibility: ModuleVisibility = Field(default_factory=ModuleVisibility)


# A blank form value and null mean the same thing. Only a new payment supplies a default.
PaidTime = Annotated[str | None, Field(pattern=r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$'),
                     BeforeValidator(lambda v: None if isinstance(v, str) and not v.strip() else v)]
CostCategoryId = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]{0,63}$')]
BillingDay = Annotated[int, Field(strict=True, ge=1, le=31)]
BillingMonth = Annotated[int, Field(strict=True, ge=1, le=12)]


def _known_platform(value: str) -> str:
    if value not in SUBSCRIPTION_PLATFORMS:
        raise ValueError('请选择内置订阅平台')
    return value


SubscriptionPlatform = Annotated[str, AfterValidator(_known_platform)]


class CostItem(Input):
    category: CostCategoryId | None = None
    subscription_platform: SubscriptionPlatform | None = None
    recurring: bool = Field(default=False, strict=True)
    billing_day: BillingDay | None = None
    billing_month: BillingMonth | None = None
    # Clients may round-trip these GET projections. Only server-side state determines due dates.
    next_due: str | None = Field(default=None, max_length=10)
    recurring_note: str | None = Field(default=None, max_length=300)
    name: str = Field(min_length=1, max_length=100)
    # Legacy rows hold only site credits. On currency rows all values except the
    # original currency and amount are server projections (accepted on a round trip).
    amount: Decimal | None = Field(default=None, ge=0, le=1000000000, decimal_places=6)
    cost_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    currency: Literal["CNY", "USD"] | None = None
    original_amount: Decimal | None = Field(default=None, gt=0, le=1000000000, decimal_places=2)
    cny_amount: Decimal | None = Field(default=None, ge=0, le=1000000000, decimal_places=2)
    credits_per_cny: Decimal | None = Field(default=None, gt=0, le=1000000000, decimal_places=8)
    cny_per_usd: Decimal | None = Field(default=None, gt=0, le=1000000000, decimal_places=8)
    entry_id: int | None = Field(default=None, gt=0, strict=True)
    entry_state: Literal["valid", "voided"] | None = None
    period: Literal["day", "month", "year"]
    payment_icon: Literal["", "alipay", "wechat", "card", "stripe", "paypal", "visa", "mastercard", "unionpay", "usdt", "bank", "cash"] = ""
    payment_method: str = Field(default="", max_length=40)
    paid_at: str | None = Field(default=None, pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    paid_time: PaidTime = None

    @model_validator(mode="after")
    def monetary_input(self):
        if self.paid_time is not None and (not self.paid_at or not self.currency):
            raise ValueError("填写支付时分前请确认付款日期和原币金额")
        if self.currency is None and self.original_amount is None:
            if self.amount is None:
                raise ValueError("请填写成本金额")
            return self
        if self.currency is None or self.original_amount is None:
            raise ValueError("请同时填写原币金额与币种")
        if self.period == "day" and not self.paid_at:
            raise ValueError("日成本必须填写支付日期")
        if self.paid_at and not 2000 <= int(self.paid_at[:4]) <= 9998:
            raise ValueError("支付日期年份须在 2000 至 9998 之间")
        return self

    @field_validator("payment_method", mode="before")
    @classmethod
    def printable_payment_method(cls, value):
        if isinstance(value, str) and any(category(char) == "Cc" for char in value):
            raise ValueError("付款方式不能包含控制字符")
        return value

    @field_validator("paid_at", mode="before")
    @classmethod
    def calendar_date(cls, value):
        from datetime import date
        if isinstance(value, str):
            try:
                date.fromisoformat(value)
            except ValueError:
                # The library error echoes the submitted string; 422 responses must not.
                raise ValueError("支付日期格式无效，应为 YYYY-MM-DD") from None
        return value


UnitPrice = Annotated[Decimal, Field(ge=0, le=1000000, decimal_places=8)]
MODEL_MODALITIES = ("text", "image", "audio", "video")
MODEL_REASONING_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
ModelModality = Literal["text", "image", "audio", "video"]
ModelReasoningEffort = Literal["minimal", "low", "medium", "high", "xhigh", "max"]
_MODEL_CAPABILITY_FIELDS = (
    "context_tokens", "max_output_tokens",
    "input_modalities", "output_modalities",
    "reasoning_efforts", "supports_reasoning",
)


class ModelPrice(Input):
    input: UnitPrice | None = None
    output: UnitPrice | None = None
    cache_read: UnitPrice | None = None
    cache_write: UnitPrice | None = None
    context_tokens: int | None = None
    max_output_tokens: int | None = None
    input_modalities: list[ModelModality] | None = None
    output_modalities: list[ModelModality] | None = None
    reasoning_efforts: list[ModelReasoningEffort] | None = None
    supports_reasoning: bool | None = Field(default=None, strict=True)

    @field_validator("context_tokens", "max_output_tokens", mode="before")
    @classmethod
    def valid_token_limit(cls, value):
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("Token 上限必须为正整数")
        if isinstance(value, int):
            parsed = value
        elif isinstance(value, str):
            text = value.strip()
            if not text.isascii() or not text.isdigit():
                raise ValueError("Token 上限必须为正整数")
            parsed = int(text)
        else:
            raise ValueError("Token 上限必须为正整数")
        if not 1 <= parsed <= 100_000_000:
            raise ValueError("Token 上限须在 1 至 100000000 之间")
        return parsed

    @field_validator("input_modalities", "output_modalities")
    @classmethod
    def normalize_modalities(cls, value):
        if value is None:
            return None
        return [item for item in MODEL_MODALITIES if item in value] or None

    @field_validator("reasoning_efforts")
    @classmethod
    def normalize_efforts(cls, value):
        if value is None:
            return None
        return [item for item in MODEL_REASONING_EFFORTS if item in value] or None

    @model_validator(mode="after")
    def has_info(self):
        if self.reasoning_efforts and self.supports_reasoning is False:
            raise ValueError("已选择思考档位时不能同时标记为不支持思考")
        if all(value is None for value in (
            self.input, self.output, self.cache_read, self.cache_write,
            self.context_tokens, self.max_output_tokens,
            self.input_modalities, self.output_modalities,
            self.reasoning_efforts, self.supports_reasoning,
        )):
            raise ValueError("至少填写一种单价或模型信息")
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        for key in _MODEL_CAPABILITY_FIELDS:
            if data.get(key) is None:
                data.pop(key, None)
        return data


class ModelSyncRequest(Input):
    model: str = Field(min_length=1, max_length=200)

    @field_validator("model", mode="before")
    @classmethod
    def valid_model(cls, value):
        if isinstance(value, str) and any(category(char) == "Cc" for char in value):
            raise ValueError("模型名称格式无效")
        return value


class PricingSettings(Input):
    cost_items: list[CostItem] = Field(default_factory=list, max_length=50)
    model_prices: dict[str, ModelPrice] = Field(default_factory=dict, max_length=500)

    @field_validator("model_prices", mode="before")
    @classmethod
    def valid_model_names(cls, value):
        # Check before whitespace normalization can collapse two distinct JSON keys.
        if isinstance(value, dict):
            seen = set()
            for key in value:
                if (not isinstance(key, str) or not 1 <= len(key.strip()) <= 200
                        or any(category(char) == "Cc" for char in key)):
                    raise ValueError("模型名称格式无效")
                name = key.strip().lower()
                if name in seen:
                    raise ValueError("模型名称不能重复")
                seen.add(name)
        return value


class PriceBasis(Input):
    # 价格比较基准, set by the administrator and prefilled with nothing: how many site credits
    # one yuan buys (credits_per_cny) and what one US dollar costs in yuan (cny_per_usd). Each
    # value is a finite Decimal above zero; either may be left out, and a comparison needs both.
    credits_per_cny: Decimal | None = Field(default=None, gt=0, le=1_000_000_000, max_digits=20, decimal_places=8)
    cny_per_usd: Decimal | None = Field(default=None, gt=0, le=1_000_000_000, max_digits=20, decimal_places=8)

    @field_validator("credits_per_cny", "cny_per_usd")
    @classmethod
    def plain_notation(cls, value):
        # "1e2" is stored and shown as 100, not as an exponent the page would print verbatim.
        return Decimal(format(value, "f")) if value is not None else None


class Session(Input):
    token: str = Field(min_length=1, max_length=8192)


class Connection(Input):
    url: str = Field(min_length=1, max_length=2048)
    admin_key: str = Field(min_length=1, max_length=8192, repr=False)
    helper_url: str = Field(default="", max_length=2048)

    @field_validator("url")
    @classmethod
    def valid_url(cls, value):
        from .config import _url
        return _url(value, "服务地址")

    @field_validator("helper_url")
    @classmethod
    def valid_helper_url(cls, value):
        from .config import _url
        return _url(value, "助手地址", False)


class Benchmark(Input):
    model: str = Field(min_length=1, max_length=150)
    api_key: str = Field(min_length=1, max_length=4096)
    api_format: Literal["chat", "responses"] = "chat"


class BenchmarkSelection(Input):
    model: str = Field(min_length=1, max_length=150)
    key_id: int = Field(gt=0)
    group_id: int = Field(gt=0)
    api_format: Literal["chat", "responses"] = "chat"


class RankReward(Input):
    rank: int = Field(ge=1, le=3)
    amount: Decimal = Field(default=Decimal("0"), ge=0, le=1000000, max_digits=13, decimal_places=6)


class Automation(Input):
    # Two types: monthly balance rewards, and the live list tint for users whose balance has fallen below
    # today's spend. The retired near-expiry multiplier is not accepted: legacy stored rows stay inert.
    name: str = Field(min_length=1, max_length=100)
    type: Literal["monthly_rewards", "balance_below_usage"]
    enabled: bool = False
    timezone: str = "Asia/Shanghai"
    mode: Literal["automatic", "approval"] = "automatic"
    economical_enabled: bool = Field(default=True, strict=True)
    rewards: list[RankReward] = Field(default_factory=lambda: [RankReward(rank=n) for n in (1, 2, 3)], min_length=3, max_length=3)
    color: Tone = "green"

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        return Schedule.valid_zone(value)

    @model_validator(mode="after")
    def valid_automation(self):
        if self.type == "monthly_rewards":
            if {r.rank for r in self.rewards} != {1, 2, 3}:
                raise ValueError("奖励名次必须为第 1、2、3 名且不能重复")
            if self.enabled and not any(r.amount > 0 for r in self.rewards):
                raise ValueError("启用月度奖励前请至少设置一个大于零的奖励金额")
        return self


# Fields that belong to one automation type only; the other type's rows do not carry them.
AUTOMATION_FIELDS = {
    "monthly_rewards": ("name", "type", "enabled", "timezone", "mode", "rewards", "economical_enabled"),
    "balance_below_usage": ("name", "type", "enabled", "timezone", "color"),
}


class MonthlyRewardClaim(Input):
    month: str = Field(pattern=r"^\d{4}-(?:0[1-9]|1[0-2])$")
    award_id: str = Field(min_length=1, max_length=64)


def _exchange_text(value):
    if isinstance(value, str) and any(category(char) == "Cc" for char in value):
        raise ValueError("兑换信息不能包含控制字符")
    return value


ExchangeText = Annotated[str, BeforeValidator(_exchange_text)]


class SubscriptionOfferInput(Input):
    id: str | None = Field(default=None, max_length=64, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    group_id: int = Field(gt=0, lt=2**63)
    title: ExchangeText = Field(default="", max_length=80)
    description: ExchangeText = Field(default="", max_length=240)
    validity_days: int = Field(ge=1, le=3650)
    price: Decimal = Field(gt=0, le=1000000, max_digits=13, decimal_places=6)
    enabled: bool = True


class SubscriptionExchangeSettings(Input):
    enabled: bool = False
    offers: list[SubscriptionOfferInput] = Field(default_factory=list, max_length=32)


class SubscriptionExchangeQuoteRequest(Input):
    offer_id: str = Field(min_length=1, max_length=64)


class SubscriptionExchangeRedeemRequest(Input):
    quote_token: str = Field(min_length=16, max_length=128)
    confirm_reset: bool = False


class SubscriptionExchangeReconcileRequest(Input):
    action: Literal["retry_grant", "restore_old", "retry_revoke_and_grant", "mark_resolved"]
    note: ExchangeText = Field(default="", max_length=200)
