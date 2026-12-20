from sqlalchemy import Column, String, Float, Date, DateTime, Boolean, Integer, ForeignKey, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .database import Base


class BudgetCategory(Base):
    __tablename__ = "budget_categories"
    id = Column(Integer, primary_key=True, autoincrement=True)
    sub_category = Column(String, unique=True, nullable=False, index=True)
    category = Column(String, nullable=False, index=True)
    macro_category = Column(String, nullable=False, index=True)
    is_discretionary = Column(Boolean, default=False)
    is_recurring = Column(Boolean, default=False)
    hide_from_reports = Column(Boolean, default=False)


class PlaidItem(Base):
    """Stores a linked Plaid Item (bank connection)."""
    __tablename__ = "plaid_items"

    item_id = Column(String, primary_key=True)
    access_token = Column(String, nullable=False)
    institution_name = Column(String, nullable=True)
    sync_cursor = Column(String, nullable=True)  # persisted Plaid transactions/sync cursor
    last_synced_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class Account(Base):
    """Stores individual Plaid accounts (credit cards, checking, etc.) within an Item."""
    __tablename__ = "accounts"

    account_id = Column(String, primary_key=True)
    item_id = Column(String, ForeignKey("plaid_items.item_id", ondelete="CASCADE"), nullable=False)
    name = Column(String, nullable=False)
    official_name = Column(String, nullable=True)
    mask = Column(String, nullable=True)       # last-4 digits
    type = Column(String, nullable=True)       # depository | credit | loan | investment
    subtype = Column(String, nullable=True)    # checking | savings | credit card | etc.
    nickname = Column(String, nullable=True)   # user-defined display name
    short_name = Column(String, nullable=True) # short label for filter pills
    is_excluded = Column(Boolean, default=False, nullable=False)  # skip sync (e.g. joint account on second login)
    balance = Column(Float, nullable=True)
    balance_updated_at = Column(DateTime(timezone=True), nullable=True)
    credit_limit = Column(Float, nullable=True)
    statement_balance = Column(Float, nullable=True)
    statement_due_date = Column(Date, nullable=True)
    minimum_payment = Column(Float, nullable=True)
    last_statement_date = Column(Date, nullable=True)
    liabilities_updated_at = Column(DateTime(timezone=True), nullable=True)
    autopay_type = Column(String, nullable=True)           # minimum | statement | full | fixed
    autopay_fixed_amount = Column(Float, nullable=True)
    autopay_timing = Column(String, nullable=True)         # on_due_date | days_before_due | day_of_month
    autopay_timing_value = Column(Integer, nullable=True)  # days before, or day of month


class Transaction(Base):
    __tablename__ = "transactions"

    transaction_id = Column(String, primary_key=True)
    account_id = Column(String, nullable=False)
    item_id = Column(String, nullable=False)
    name = Column(String, nullable=False)
    amount = Column(Float, nullable=False)          # positive = debit, negative = credit
    date = Column(Date, nullable=False)
    category = Column(String, nullable=True)        # Plaid-assigned category
    custom_category = Column(String, nullable=True) # user override
    merchant_name = Column(String, nullable=True)
    institution_name = Column(String, nullable=True)  # denormalized for survivability after item deletion
    pending = Column(Boolean, default=False)
    needs_review = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    budget_sub_category = Column(String, nullable=True)
    notes = Column(Text, nullable=True)
    original_description = Column(String, nullable=True)
    splits = relationship("TransactionSplit", back_populates="transaction", cascade="all, delete-orphan")


class CashflowEntry(Base):
    """User-defined future cashflow events (income or expenses) for projection."""
    __tablename__ = "cashflow_entries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=False)
    date = Column(Date, nullable=False)
    amount = Column(Float, nullable=False)          # positive = income, negative = expense
    notes = Column(String, nullable=True)
    is_recurring = Column(Boolean, default=False)
    recurrence = Column(String, nullable=True)      # weekly | biweekly | semimonthly | monthly | bimonthly | quarterly | yearly
    recurrence_end_date = Column(Date, nullable=True)
    second_day = Column(Integer, nullable=True)     # semimonthly only: the second day of the month (first comes from `date`)
    weekend_adjust = Column(String, nullable=True)  # None | "before" | "after" — shift weekend dates to a business day
    is_estimate = Column(Boolean, default=False, nullable=False)  # True → occurrences start as "forecast" until confirmed
    match_text = Column(String, nullable=True)      # text to find the real checking transaction (e.g. "SERVBANK")
    account_id = Column(String, ForeignKey("accounts.account_id", ondelete="SET NULL"), nullable=True)
    is_autopay = Column(Boolean, default=False, nullable=False)  # legacy; card autopay is now generated, not stored
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class CashflowOverride(Base):
    """Per-occurrence change to a projected cashflow item.

    source_key identifies what generated the occurrence: "entry:<id>", "card:<account_id>" or "promo:<id>".
    occurrence_date is the originally scheduled date, so the override survives edits to amount/date.
    """
    __tablename__ = "cashflow_overrides"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_key = Column(String, nullable=False, index=True)
    occurrence_date = Column(Date, nullable=False)
    status = Column(String, nullable=True)          # None | "confirmed" | "posted" | "skipped"
    amount = Column(Float, nullable=True)           # replaces the projected amount
    date = Column(Date, nullable=True)              # moves the occurrence
    notes = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class AppSetting(Base):
    """Simple key/value settings (e.g. cashflow cushion)."""
    __tablename__ = "app_settings"

    key = Column(String, primary_key=True)
    value = Column(String, nullable=True)


class CategoryKeyword(Base):
    """Keywords used to auto-label transactions with a budget sub-category."""
    __tablename__ = "category_keywords"

    id = Column(Integer, primary_key=True, autoincrement=True)
    budget_category_id = Column(Integer, ForeignKey("budget_categories.id", ondelete="CASCADE"), nullable=False)
    keyword = Column(String, nullable=False)


class AmazonOrder(Base):
    """Parsed Amazon order confirmation email."""
    __tablename__ = "amazon_orders"

    id = Column(Integer, primary_key=True, autoincrement=True)
    order_id = Column(String, unique=True, nullable=False)       # e.g. 113-1234567-8901234
    order_date = Column(Date, nullable=True)
    order_total = Column(Float, nullable=True)
    items = Column(Text, nullable=True)                          # JSON: [{description, quantity}]
    subtotals = Column(Text, nullable=True)                      # JSON: {item_subtotal, shipping, tax}
    gmail_message_id = Column(String, unique=True, nullable=True)
    transaction_id = Column(String, ForeignKey("transactions.transaction_id", ondelete="SET NULL"), nullable=True)
    match_type = Column(String, nullable=True)                   # 'auto' | 'manual'
    suggested_category = Column(String, nullable=True)
    dismissed = Column(Boolean, default=False, nullable=False)
    synced_at = Column(DateTime(timezone=True), server_default=func.now())


class GmailCredential(Base):
    """Stores Gmail OAuth tokens for a user (keyed by login email)."""
    __tablename__ = "gmail_credentials"

    email = Column(String, primary_key=True)          # matches session JWT email
    gmail_address = Column(String, nullable=True)     # actual Gmail address (may differ)
    access_token = Column(String, nullable=False)
    refresh_token = Column(String, nullable=True)
    token_expiry = Column(DateTime(timezone=True), nullable=True)
    connected_at = Column(DateTime(timezone=True), server_default=func.now())


class MerchantSplitTemplate(Base):
    """Reusable percentage-based split templates keyed to a merchant name pattern."""
    __tablename__ = "merchant_split_templates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    merchant_pattern = Column(String, nullable=False)  # case-insensitive contains match, e.g. "amazon"
    name = Column(String, nullable=False)              # display name e.g. "Household + Personal"
    splits = Column(Text, nullable=False)              # JSON: [{"note": "...", "budget_sub_category": "...", "percent": 60}]


class TransactionSplit(Base):
    """User-defined splits of a transaction across multiple categories."""
    __tablename__ = "transaction_splits"

    id = Column(Integer, primary_key=True, autoincrement=True)
    transaction_id = Column(String, ForeignKey("transactions.transaction_id", ondelete="CASCADE"), nullable=False)
    amount = Column(Float, nullable=False)
    category = Column(String, nullable=False)
    note = Column(String, nullable=True)
    budget_sub_category = Column(String, nullable=True)
    transaction = relationship("Transaction", back_populates="splits")


class DismissedDuplicateGroup(Base):
    """Tracks groups of transactions dismissed as non-duplicates so they're hidden from future checks."""
    __tablename__ = "dismissed_duplicate_groups"

    id = Column(Integer, primary_key=True, autoincrement=True)
    transaction_ids = Column(Text, nullable=False)  # JSON: sorted list of transaction IDs
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class PromoBalance(Base):
    """Tracks 0%-interest promotional balances that must be paid off by a deadline."""
    __tablename__ = "promo_balances"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(String, ForeignKey("accounts.account_id", ondelete="CASCADE"), nullable=False)
    description = Column(String, nullable=False)      # e.g. "Home Depot purchase", "Balance transfer"
    current_amount = Column(Float, nullable=False)    # manually updated as payments are made
    promo_end_date = Column(Date, nullable=False)     # 0% period expires — must be paid by this date
    promo_type = Column(String, nullable=False, default="balance_transfer")  # "purchases" | "balance_transfer"
    payoff_plan = Column(String, nullable=False, default="checking")  # "checking" (lump sum) | "rollover" | "none"
    payoff_date = Column(Date, nullable=True)         # planned lump-sum date; default = promo_end_date - 14 days
    notes = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
