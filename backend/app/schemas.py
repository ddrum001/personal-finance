from pydantic import BaseModel
from datetime import date, datetime
from typing import Optional


class LinkTokenResponse(BaseModel):
    link_token: str
    expiration: str


class ExchangeTokenRequest(BaseModel):
    public_token: str
    institution_name: Optional[str] = None


class ExchangeTokenResponse(BaseModel):
    item_id: str
    institution_name: Optional[str]


class AccountOut(BaseModel):
    account_id: str
    item_id: str
    name: str
    official_name: Optional[str]
    mask: Optional[str]
    type: Optional[str]
    subtype: Optional[str]

    model_config = {"from_attributes": True}


class BudgetCategoryOut(BaseModel):
    id: int
    sub_category: str
    category: str
    macro_category: str
    is_discretionary: bool
    is_recurring: bool
    hide_from_reports: bool = False

    model_config = {"from_attributes": True}


class SplitOut(BaseModel):
    id: int
    transaction_id: str
    amount: float
    category: str
    note: Optional[str]
    budget_sub_category: Optional[str] = None
    budget_category: Optional[str] = None
    budget_macro_category: Optional[str] = None

    model_config = {"from_attributes": True}


class TransactionOut(BaseModel):
    transaction_id: str
    account_id: str
    item_id: str
    name: str
    amount: float
    date: date
    category: Optional[str]
    custom_category: Optional[str]
    merchant_name: Optional[str]
    pending: bool
    splits: list[SplitOut] = []
    budget_sub_category: Optional[str] = None
    budget_category: Optional[str] = None
    budget_macro_category: Optional[str] = None
    is_discretionary: Optional[bool] = None
    is_recurring: Optional[bool] = None
    account_name: Optional[str] = None
    account_mask: Optional[str] = None
    account_type: Optional[str] = None
    account_subtype: Optional[str] = None
    institution_name: Optional[str] = None
    needs_review: bool = False
    notes: Optional[str] = None
    original_description: Optional[str] = None

    model_config = {"from_attributes": True}


class CategoryCreate(BaseModel):
    sub_category: Optional[str] = None
    category: str
    macro_category: str
    is_discretionary: bool = False
    is_recurring: bool = False
    keywords: list[str] = []


class KeywordOut(BaseModel):
    id: int
    budget_category_id: int
    keyword: str

    model_config = {"from_attributes": True}


class KeywordCreate(BaseModel):
    keyword: str


class ApplyKeywordsResponse(BaseModel):
    labeled: int
    skipped: int


class CategoryUpdate(BaseModel):
    custom_category: str


class SplitItem(BaseModel):
    amount: float
    category: str
    note: Optional[str] = None
    budget_sub_category: Optional[str] = None


class SplitRequest(BaseModel):
    splits: list[SplitItem]


class SyncFailure(BaseModel):
    institution_name: str
    error_message: str


class SyncResponse(BaseModel):
    added: int
    modified: int
    removed: int
    synced: int = 0
    failed: list[SyncFailure] = []


class CashflowEntryCreate(BaseModel):
    name: str
    date: date
    amount: float
    notes: Optional[str] = None
    is_recurring: bool = False
    recurrence: Optional[str] = None       # weekly | biweekly | semimonthly | monthly | bimonthly | quarterly | yearly
    recurrence_end_date: Optional[date] = None
    second_day: Optional[int] = None
    weekend_adjust: Optional[str] = None   # None | before | after
    is_estimate: bool = False
    match_text: Optional[str] = None
    account_id: Optional[str] = None


class CashflowEntryOut(BaseModel):
    id: int
    name: str
    date: date
    amount: float
    notes: Optional[str]
    is_recurring: bool
    recurrence: Optional[str]
    recurrence_end_date: Optional[date]
    second_day: Optional[int] = None
    weekend_adjust: Optional[str] = None
    is_estimate: bool = False
    match_text: Optional[str] = None
    account_id: Optional[str] = None

    model_config = {"from_attributes": True}


class PromoBalanceCreate(BaseModel):
    account_id: str
    description: str
    current_amount: float
    promo_end_date: date
    promo_type: str = "balance_transfer"
    payoff_plan: str = "checking"          # checking | rollover | none
    payoff_date: Optional[date] = None
    notes: Optional[str] = None


class PromoBalanceOut(BaseModel):
    id: int
    account_id: str
    description: str
    current_amount: float
    promo_end_date: date
    promo_type: str = "balance_transfer"
    payoff_plan: str = "checking"
    payoff_date: Optional[date] = None
    notes: Optional[str]

    model_config = {"from_attributes": True}
