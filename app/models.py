from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, Money, Rate

ZERO = Decimal("0.00")


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class PartyFields:
    """Name and contact fields shared by borrowers and investors (see services/parties.py). `name` is the display
    name used everywhere and is rebuilt from these on save."""
    party_type: Mapped[str] = mapped_column(String(12), default="individual")  # individual | entity
    first_name: Mapped[str] = mapped_column(String(100), default="")  # the person, or an entity's contact
    middle_name: Mapped[str] = mapped_column(String(100), default="")
    last_name: Mapped[str] = mapped_column(String(100), default="")
    suffix: Mapped[str] = mapped_column(String(20), default="")
    entity_name: Mapped[str] = mapped_column(String(200), default="")
    entity_type: Mapped[str] = mapped_column(String(40), default="")
    formation_state: Mapped[str] = mapped_column(String(20), default="")
    contact_title: Mapped[str] = mapped_column(String(100), default="")
    mobile_phone: Mapped[str] = mapped_column(String(50), default="")
    # the emailed portal link (portal_invite_token) is an invite or a password reset, and expires
    portal_token_expires: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    portal_last_login: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def is_entity(self) -> bool:
        return self.party_type == "entity"

    @property
    def greeting_name(self) -> str:
        """First name to open a letter or email with; falls back to the display name."""
        return self.first_name or self.name


class Borrower(PartyFields, Base):
    __tablename__ = "borrowers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    co_borrower: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(50), default="")
    address1: Mapped[str] = mapped_column(String(200), default="")
    address2: Mapped[str] = mapped_column(String(200), default="")
    city: Mapped[str] = mapped_column(String(100), default="")
    state: Mapped[str] = mapped_column(String(20), default="")
    zip: Mapped[str] = mapped_column(String(20), default="")
    tin_enc: Mapped[str] = mapped_column(Text, default="")
    tin_last4: Mapped[str] = mapped_column(String(4), default="")
    email_statements: Mapped[bool] = mapped_column(Boolean, default=True)
    portal_password_hash: Mapped[str] = mapped_column(String(200), default="")
    portal_invite_token: Mapped[str] = mapped_column(String(80), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    external_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    loans: Mapped[list["Loan"]] = relationship(back_populates="borrower")

    @property
    def address_lines(self):
        csz = " ".join(x for x in [f"{self.city}," if self.city else "", self.state, self.zip] if x)
        return [x for x in [self.address1, self.address2, csz] if x]


PAYMENT_TYPES = {"pi": "P&I — fully amortizing", "balloon": "P&I with balloon at maturity",
                 "io": "Interest only — balloon at maturity"}


class Loan(Base):
    __tablename__ = "loans"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_number: Mapped[str] = mapped_column(String(40), unique=True)
    borrower_id: Mapped[int] = mapped_column(ForeignKey("borrowers.id"))
    status: Mapped[str] = mapped_column(String(20), default="active")  # active|paid_off|charged_off|inactive|archived
    loan_type: Mapped[str] = mapped_column(String(40), default="Commercial")
    collateral: Mapped[str] = mapped_column(Text, default="")

    # Terms
    original_principal: Mapped[Decimal] = mapped_column(Money)
    note_rate: Mapped[Decimal] = mapped_column(Rate)  # annual, decimal (0.105 = 10.5%)
    interest_method: Mapped[str] = mapped_column(String(12), default="30/360")  # 30/360|actual/365|actual/360
    amort_type: Mapped[str] = mapped_column(String(20), default="amortizing")  # amortizing|interest_only
    term_months: Mapped[int] = mapped_column(Integer)
    amort_months: Mapped[int] = mapped_column(Integer)  # > term_months => balloon
    funding_date: Mapped[date] = mapped_column(Date)
    first_payment_date: Mapped[date] = mapped_column(Date)
    maturity_date: Mapped[date] = mapped_column(Date)
    pi_payment: Mapped[Decimal] = mapped_column(Money)
    escrow_payment: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    late_fee_type: Mapped[str] = mapped_column(String(10), default="pct")  # pct|flat
    late_fee_value: Mapped[Decimal] = mapped_column(Rate, default=Decimal("0.05"))
    late_fee_min: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    grace_days: Mapped[int] = mapped_column(Integer, default=10)
    prepay_penalty_pct: Mapped[Decimal] = mapped_column(Rate, default=Decimal("0"))
    prepay_penalty_months: Mapped[int] = mapped_column(Integer, default=0)
    servicing_fee_rate: Mapped[Decimal] = mapped_column(Rate, default=Decimal("0"))
    excess_to_principal: Mapped[bool] = mapped_column(Boolean, default=True)
    # scheduled = fixed installments; adb = monthly bill of interest on the average daily balance
    billing_method: Mapped[str] = mapped_column(String(12), default="scheduled")
    commitment: Mapped[Decimal] = mapped_column(Money, default=ZERO)  # total facility incl. draws
    source: Mapped[str] = mapped_column(String(20), default="")  # "" | tmo
    external_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    frozen: Mapped[bool] = mapped_column(Boolean, default=False)  # archived import: read-only snapshot
    paid_off_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Boarding snapshot (state at the point the loan entered this system)
    board_date: Mapped[date] = mapped_column(Date)
    board_principal: Mapped[Decimal] = mapped_column(Money)
    board_next_due: Mapped[date] = mapped_column(Date)
    board_interest_from: Mapped[date] = mapped_column(Date)
    board_escrow: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    board_suspense: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    board_unpaid_late: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    board_unpaid_interest: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    board_unpaid_fees: Mapped[Decimal] = mapped_column(Money, default=ZERO)

    # Current state (derived by replaying transactions — see services.servicing.rebuild)
    principal_balance: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    next_due_date: Mapped[date] = mapped_column(Date)
    accrual_from: Mapped[date] = mapped_column(Date)
    accrued_interest: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    adb_accum: Mapped[Decimal] = mapped_column(Rate, default=Decimal(0))  # unbilled balance-days (ADB loans)
    reserve_balance: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    escrow_balance: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    suspense_balance: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    unpaid_late_fees: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    unpaid_fees: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    late_fee_through: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_payment_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_payment_amount: Mapped[Decimal] = mapped_column(Money, default=ZERO)

    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    borrower: Mapped[Borrower] = relationship(back_populates="loans")
    transactions: Mapped[list["Transaction"]] = relationship(back_populates="loan", order_by="Transaction.effective_date")
    escrow_items: Mapped[list["EscrowItem"]] = relationship(back_populates="loan", cascade="all, delete-orphan")
    participations: Mapped[list["Participation"]] = relationship(back_populates="loan", cascade="all, delete-orphan")
    properties: Mapped[list["Property"]] = relationship(back_populates="loan", cascade="all, delete-orphan")
    policies: Mapped[list["InsurancePolicy"]] = relationship(back_populates="loan", cascade="all, delete-orphan")
    budget_lines: Mapped[list["BudgetLine"]] = relationship(back_populates="loan", cascade="all, delete-orphan",
                                                            order_by="BudgetLine.sort")
    draw_requests: Mapped[list["DrawRequest"]] = relationship(back_populates="loan", cascade="all, delete-orphan",
                                                              order_by="DrawRequest.id")
    ach_authorizations: Mapped[list["AchAuthorization"]] = relationship(back_populates="loan")

    @property
    def is_balloon(self):
        return self.amort_type == "amortizing" and self.amort_months > self.term_months

    @property
    def payment_type(self) -> str:
        """pi (fully amortizing P&I) | balloon (P&I, balance due at maturity) | io (interest only)."""
        if self.amort_type == "interest_only":
            return "io"
        return "balloon" if self.is_balloon else "pi"

    @property
    def payment_type_label(self) -> str:
        return PAYMENT_TYPES.get(self.payment_type, "")


class Transaction(Base):
    __tablename__ = "transactions"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"), index=True)
    # payment | late_fee | fee | waiver | draw | escrow_disbursement | adjustment | reversal
    type: Mapped[str] = mapped_column(String(30))
    effective_date: Mapped[date] = mapped_column(Date, index=True)
    amount: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    method: Mapped[str] = mapped_column(String(20), default="")  # check|ach|wire|cash|portal|other
    reference: Mapped[str] = mapped_column(String(100), default="")
    memo: Mapped[str] = mapped_column(Text, default="")
    is_payoff: Mapped[bool] = mapped_column(Boolean, default=False)

    # Allocation / effect (signed, from the loan's perspective)
    principal: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    interest: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    escrow: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    late_fee: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    fees: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    suspense: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    installments: Mapped[int] = mapped_column(Integer, default=0)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # first due date paid / fee due date
    principal_after: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    reserve: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)  # finance charge cycle start
    adb: Mapped[Decimal] = mapped_column(Money, default=ZERO)  # average daily balance of the cycle
    investor_id: Mapped[int | None] = mapped_column(ForeignKey("investors.id"), nullable=True)
    historical: Mapped[bool] = mapped_column(Boolean, default=False)  # imported; never replayed
    source_code: Mapped[str] = mapped_column(String(20), default="")
    external_id: Mapped[str] = mapped_column(String(64), default="")

    reversed: Mapped[bool] = mapped_column(Boolean, default=False)
    reversal_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("transactions.id", deferrable=True, initially="DEFERRED"), nullable=True
    )
    created_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    loan: Mapped[Loan] = relationship(back_populates="transactions")


class EscrowItem(Base):
    __tablename__ = "escrow_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"))
    kind: Mapped[str] = mapped_column(String(30), default="Property tax")
    payee: Mapped[str] = mapped_column(String(200), default="")
    amount: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    frequency: Mapped[str] = mapped_column(String(20), default="annual")  # annual|semiannual|quarterly|monthly
    next_due: Mapped[date | None] = mapped_column(Date, nullable=True)
    policy_number: Mapped[str] = mapped_column(String(100), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    loan: Mapped[Loan] = relationship(back_populates="escrow_items")

    @property
    def annual_amount(self):
        mult = {"annual": 1, "semiannual": 2, "quarterly": 4, "monthly": 12}.get(self.frequency, 1)
        return self.amount * mult


class AchAuthorization(Base):
    __tablename__ = "ach_authorizations"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"))
    account_name: Mapped[str] = mapped_column(String(100))
    routing: Mapped[str] = mapped_column(String(9))
    account_enc: Mapped[str] = mapped_column(Text)
    account_last4: Mapped[str] = mapped_column(String(4))
    account_type: Mapped[str] = mapped_column(String(10), default="checking")
    recurring: Mapped[bool] = mapped_column(Boolean, default=True)
    amount_mode: Mapped[str] = mapped_column(String(10), default="regular")  # regular|fixed
    fixed_amount: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    draft_day: Mapped[int] = mapped_column(Integer, default=1)
    sec_code: Mapped[str] = mapped_column(String(3), default="PPD")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    authorized_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    authorized_via: Mapped[str] = mapped_column(String(100), default="signed form")
    loan: Mapped[Loan] = relationship(back_populates="ach_authorizations")


class AchBatch(Base):
    __tablename__ = "ach_batches"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))  # debit|credit
    effective_date: Mapped[date] = mapped_column(Date)
    file_name: Mapped[str] = mapped_column(String(100))
    content: Mapped[str] = mapped_column(Text)
    entry_count: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    status: Mapped[str] = mapped_column(String(20), default="generated")  # generated|sent|settled|void
    notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # deposit notices sent
    created_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    entries: Mapped[list["AchEntry"]] = relationship(back_populates="batch")


class AchEntry(Base):
    __tablename__ = "ach_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("ach_batches.id"), nullable=True)  # null = queued
    kind: Mapped[str] = mapped_column(String(10), default="debit")
    loan_id: Mapped[int | None] = mapped_column(ForeignKey("loans.id"), nullable=True)
    investor_id: Mapped[int | None] = mapped_column(ForeignKey("investors.id"), nullable=True)
    authorization_id: Mapped[int | None] = mapped_column(ForeignKey("ach_authorizations.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(100), default="")
    routing: Mapped[str] = mapped_column(String(9), default="")
    account_enc: Mapped[str] = mapped_column(Text, default="")
    account_last4: Mapped[str] = mapped_column(String(4), default="")
    account_type: Mapped[str] = mapped_column(String(10), default="checking")
    sec_code: Mapped[str] = mapped_column(String(3), default="PPD")
    amount: Mapped[Decimal] = mapped_column(Money)
    requested_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    trace_number: Mapped[str] = mapped_column(String(15), default="")
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|pending|posted|returned|paid|cancelled
    return_code: Mapped[str] = mapped_column(String(10), default="")
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="recurring")  # recurring|portal|manual|distribution|capital
    memo: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    batch: Mapped[AchBatch | None] = relationship(back_populates="entries")
    loan: Mapped[Loan | None] = relationship()


class Statement(Base):
    __tablename__ = "statements"
    __table_args__ = (UniqueConstraint("loan_id", "statement_date", name="uq_statements_loan_date"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"), index=True)
    statement_date: Mapped[date] = mapped_column(Date)
    period_start: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    amount_due: Mapped[Decimal] = mapped_column(Money)
    principal_balance: Mapped[Decimal] = mapped_column(Money)
    pdf_path: Mapped[str] = mapped_column(String(300))
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    email_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    loan: Mapped[Loan] = relationship()


class Investor(PartyFields, Base):
    __tablename__ = "investors"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(200), default="")
    address1: Mapped[str] = mapped_column(String(200), default="")
    address2: Mapped[str] = mapped_column(String(200), default="")
    city: Mapped[str] = mapped_column(String(100), default="")
    state: Mapped[str] = mapped_column(String(20), default="")
    zip: Mapped[str] = mapped_column(String(20), default="")
    routing: Mapped[str] = mapped_column(String(9), default="")
    account_enc: Mapped[str] = mapped_column(Text, default="")
    account_last4: Mapped[str] = mapped_column(String(4), default="")
    account_type: Mapped[str] = mapped_column(String(10), default="checking")
    sec_code: Mapped[str] = mapped_column(String(3), default="PPD")
    # how often distributions are paid out; "" = the company default (setting distribution_frequency)
    distribution_frequency: Mapped[str] = mapped_column(String(12), default="")
    bank_updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    bank_updated_by: Mapped[str] = mapped_column(String(200), default="")
    # a bank change made in the investor portal, waiting for staff approval
    pending_routing: Mapped[str] = mapped_column(String(9), default="")
    pending_account_enc: Mapped[str] = mapped_column(Text, default="")
    pending_last4: Mapped[str] = mapped_column(String(4), default="")
    pending_type: Mapped[str] = mapped_column(String(10), default="checking")
    pending_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    pending_from: Mapped[str] = mapped_column(String(100), default="")
    phone: Mapped[str] = mapped_column(String(50), default="")
    tin_enc: Mapped[str] = mapped_column(Text, default="")
    tin_last4: Mapped[str] = mapped_column(String(4), default="")
    send_1099: Mapped[bool] = mapped_column(Boolean, default=True)
    email_statements: Mapped[bool] = mapped_column(Boolean, default=True)
    portal_password_hash: Mapped[str] = mapped_column(String(200), default="")
    portal_invite_token: Mapped[str] = mapped_column(String(80), default="")
    external_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    participations: Mapped[list["Participation"]] = relationship(back_populates="investor")


class Participation(Base):
    __tablename__ = "participations"
    __table_args__ = (UniqueConstraint("loan_id", "investor_id", name="uq_participation_loan_investor"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"))
    investor_id: Mapped[int] = mapped_column(ForeignKey("investors.id"))
    # Two modes: fixed percentage (pct) or dollar funding (board_amount + funding events, share floats
    # with the balance). lender_rate = the investor's yield; the difference to the note rate is our spread.
    pct: Mapped[Decimal | None] = mapped_column(Rate, nullable=True)  # 0.25 = 25%
    board_amount: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    lender_rate: Mapped[Decimal | None] = mapped_column(Rate, nullable=True)
    balance: Mapped[Decimal] = mapped_column(Money, default=ZERO)  # derived
    external_id: Mapped[str] = mapped_column(String(64), default="")
    # lock-up: the investor can't request a return of funds in the portal before this date (None = any time)
    locked_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    # ended: the investor left the loan on this date without transferring to another investor. A percentage
    # share stops for payments on or after it; a dollar position was paid back (or settled outside LoanServ).
    # The row stays so distribution history, statements and 1099s are unchanged.
    ended_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    loan: Mapped[Loan] = relationship(back_populates="participations")
    investor: Mapped[Investor] = relationship(back_populates="participations")


    @property
    def active(self) -> bool:
        return self.ended_on is None

    def is_locked(self, on: date | None = None) -> bool:
        return bool(self.locked_until and self.locked_until > (on or date.today()))


class Distribution(Base):
    __tablename__ = "distributions"
    id: Mapped[int] = mapped_column(primary_key=True)
    investor_id: Mapped[int] = mapped_column(ForeignKey("investors.id"), index=True)
    loan_id: Mapped[int | None] = mapped_column(ForeignKey("loans.id"), nullable=True, index=True)
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"), nullable=True)
    effective_date: Mapped[date] = mapped_column(Date, index=True)
    other: Mapped[Decimal] = mapped_column(Money, default=ZERO)  # late charges, fees, misc passed through
    taxable: Mapped[Decimal] = mapped_column(Money, default=ZERO)  # 1099-INT income (by paid date)
    reference: Mapped[str] = mapped_column(String(60), default="")
    code: Mapped[str] = mapped_column(String(20), default="")
    historical: Mapped[bool] = mapped_column(Boolean, default=False)
    principal: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    interest: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    servicing_fee: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    net: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    paid_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    ach_entry_id: Mapped[int | None] = mapped_column(ForeignKey("ach_entries.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    investor: Mapped[Investor] = relationship()
    loan: Mapped[Loan] = relationship()


class EmailLog(Base):
    __tablename__ = "email_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    to: Mapped[str] = mapped_column(String(300))
    subject: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(30))
    loan_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20))
    error: Mapped[str] = mapped_column(Text, default="")
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    actor: Mapped[str] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(80))
    entity: Mapped[str] = mapped_column(String(40), default="")
    entity_id: Mapped[str] = mapped_column(String(40), default="")
    detail: Mapped[str] = mapped_column(Text, default="")


class ActivityEvent(Base):
    """The activity ledger: one entry per saved unit of work, linked to whoever did it.
    Entries are chained by hash (each one covers the one before), so changing or removing one shows up."""
    __tablename__ = "activity_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)  # UTC, to the microsecond
    actor: Mapped[str] = mapped_column(String(200), default="", index=True)  # shown name: email, borrower, System…
    actor_kind: Mapped[str] = mapped_column(String(20), default="system")  # staff|borrower|investor|visitor|system
    actor_id: Mapped[str] = mapped_column(String(40), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    device: Mapped[str] = mapped_column(String(300), default="")
    request: Mapped[str] = mapped_column(String(300), default="")  # e.g. POST /loans/3/payment
    request_id: Mapped[str] = mapped_column(String(32), default="", index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    loan_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # first loan touched
    changes_count: Mapped[int] = mapped_column(Integer, default=0)
    prev_hash: Mapped[str] = mapped_column(String(64), default="")
    hash: Mapped[str] = mapped_column(String(64), default="")


class ActivityChange(Base):
    """One record created, edited or deleted within an activity entry, with the fields that changed."""
    __tablename__ = "activity_changes"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("activity_events.id"), index=True)
    op: Mapped[str] = mapped_column(String(10))  # create|update|delete|bulk
    entity: Mapped[str] = mapped_column(String(40), index=True)  # table name
    entity_id: Mapped[str] = mapped_column(String(40), default="")
    label: Mapped[str] = mapped_column(String(200), default="")
    loan_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    fields: Mapped[str] = mapped_column(Text, default="{}")  # JSON {field: [before, after]}


class FundingEvent(Base):
    """Changes to an investor's funded amount in a loan other than borrower principal repayments:
    initial funding, draws they funded, transfers between investors, returns of capital."""
    __tablename__ = "funding_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"), index=True)
    investor_id: Mapped[int] = mapped_column(ForeignKey("investors.id"), index=True)
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"), nullable=True)
    effective_date: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(20))  # fund|draw|transfer|paydown|adjust
    amount: Mapped[Decimal] = mapped_column(Money)  # signed: + increases the investor's balance
    reference: Mapped[str] = mapped_column(String(100), default="")
    memo: Mapped[str] = mapped_column(Text, default="")
    historical: Mapped[bool] = mapped_column(Boolean, default=False)
    external_id: Mapped[str] = mapped_column(String(64), default="")
    created_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    investor: Mapped[Investor] = relationship()
    loan: Mapped[Loan] = relationship()


class BudgetLine(Base):
    __tablename__ = "budget_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"), index=True)
    category: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(300), default="")
    amount: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    loan: Mapped[Loan] = relationship(back_populates="budget_lines")
    allocations: Mapped[list["DrawAllocation"]] = relationship(back_populates="line")

    @property
    def disbursed(self):
        return sum((a.amount for a in self.allocations if a.draw.status == "funded"), ZERO)

    @property
    def pending(self):
        return sum((a.amount for a in self.allocations if a.draw.status in ("requested", "approved")), ZERO)


class DrawRequest(Base):
    __tablename__ = "draw_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"), index=True)
    number: Mapped[int] = mapped_column(Integer, default=1)
    requested_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="requested")  # requested|approved|funded|rejected
    inspection_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    inspector: Mapped[str] = mapped_column(String(200), default="")
    pct_complete: Mapped[Decimal | None] = mapped_column(Rate, nullable=True)
    fee: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    notes: Mapped[str] = mapped_column(Text, default="")
    decided_by: Mapped[str] = mapped_column(String(200), default="")
    funded_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"), nullable=True)
    created_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    loan: Mapped[Loan] = relationship(back_populates="draw_requests")
    allocations: Mapped[list["DrawAllocation"]] = relationship(back_populates="draw", cascade="all, delete-orphan")

    @property
    def amount(self):
        return sum((a.amount for a in self.allocations), ZERO)


class DrawAllocation(Base):
    __tablename__ = "draw_allocations"
    id: Mapped[int] = mapped_column(primary_key=True)
    draw_id: Mapped[int] = mapped_column(ForeignKey("draw_requests.id"))
    line_id: Mapped[int] = mapped_column(ForeignKey("budget_lines.id"))
    amount: Mapped[Decimal] = mapped_column(Money)
    draw: Mapped[DrawRequest] = relationship(back_populates="allocations")
    line: Mapped[BudgetLine] = relationship(back_populates="allocations")


class BillingCycle(Base):
    """Imported TMO line-of-credit billing history (live ADB bills are finance_charge transactions)."""
    __tablename__ = "billing_cycles"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"), index=True)
    start: Mapped[date] = mapped_column(Date)
    end: Mapped[date] = mapped_column(Date)
    days: Mapped[int] = mapped_column(Integer, default=0)
    apr: Mapped[Decimal] = mapped_column(Rate, default=Decimal(0))
    balance_beg: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    balance_end: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    adb: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    finance_charge: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    current_payment: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    past_due: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    late_charge: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    external_id: Mapped[str] = mapped_column(String(64), default="")


class Property(Base):
    __tablename__ = "properties"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"), index=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    street: Mapped[str] = mapped_column(String(200), default="")
    city: Mapped[str] = mapped_column(String(100), default="")
    state: Mapped[str] = mapped_column(String(20), default="")
    zip: Mapped[str] = mapped_column(String(20), default="")
    county: Mapped[str] = mapped_column(String(100), default="")
    apn: Mapped[str] = mapped_column(String(100), default="")
    property_type: Mapped[str] = mapped_column(String(60), default="")
    occupancy: Mapped[str] = mapped_column(String(60), default="")
    value: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    appraisal_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    primary: Mapped[bool] = mapped_column(Boolean, default=True)
    external_id: Mapped[str] = mapped_column(String(64), default="")
    loan: Mapped[Loan] = relationship(back_populates="properties")

    @property
    def address(self):
        return ", ".join(x for x in [self.street, self.city, f"{self.state} {self.zip}".strip()] if x)


class InsurancePolicy(Base):
    __tablename__ = "insurance_policies"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"), index=True)
    property_id: Mapped[int | None] = mapped_column(ForeignKey("properties.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(100), default="Hazard")
    carrier: Mapped[str] = mapped_column(String(200), default="")
    policy_number: Mapped[str] = mapped_column(String(100), default="")
    insured_name: Mapped[str] = mapped_column(String(200), default="")
    agent_name: Mapped[str] = mapped_column(String(200), default="")
    agent_phone: Mapped[str] = mapped_column(String(50), default="")
    agent_email: Mapped[str] = mapped_column(String(200), default="")
    coverage: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    expiration: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    notified_for: Mapped[date | None] = mapped_column(Date, nullable=True)  # expiration date last notified
    external_id: Mapped[str] = mapped_column(String(64), default="")
    loan: Mapped[Loan] = relationship(back_populates="policies")


class TrustAccount(Base):
    __tablename__ = "trust_accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    bank_name: Mapped[str] = mapped_column(String(200), default="")
    routing: Mapped[str] = mapped_column(String(9), default="")
    account_enc: Mapped[str] = mapped_column(Text, default="")
    account_last4: Mapped[str] = mapped_column(String(4), default="")
    opening_balance: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    statement_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    statement_balance: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    external_id: Mapped[str] = mapped_column(String(64), default="")


class TrustEntry(Base):
    __tablename__ = "trust_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("trust_accounts.id"), index=True)
    entry_date: Mapped[date] = mapped_column(Date, index=True)
    kind: Mapped[str] = mapped_column(String(20))  # deposit|disbursement|adjustment
    amount: Mapped[Decimal] = mapped_column(Money)  # signed: + into trust
    reference: Mapped[str] = mapped_column(String(100), default="")
    payee: Mapped[str] = mapped_column(String(200), default="")
    memo: Mapped[str] = mapped_column(Text, default="")
    cleared: Mapped[bool] = mapped_column(Boolean, default=False)
    cleared_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="manual")  # manual|auto|tmo
    loan_id: Mapped[int | None] = mapped_column(ForeignKey("loans.id"), nullable=True)
    investor_id: Mapped[int | None] = mapped_column(ForeignKey("investors.id"), nullable=True)
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"), nullable=True)
    external_id: Mapped[str] = mapped_column(String(64), default="")
    created_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    account: Mapped[TrustAccount] = relationship()


class LoanNote(Base):
    __tablename__ = "loan_notes"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("loans.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=now)
    author: Mapped[str] = mapped_column(String(200), default="")
    text: Mapped[str] = mapped_column(Text)


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int | None] = mapped_column(ForeignKey("loans.id"), nullable=True, index=True)
    investor_id: Mapped[int | None] = mapped_column(ForeignKey("investors.id"), nullable=True, index=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    file_name: Mapped[str] = mapped_column(String(300), default="")
    path: Mapped[str] = mapped_column(String(500), default="")  # absolute path when the file is present
    doc_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="upload")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    category: Mapped[str] = mapped_column(String(40), default="")  # see services/loan_docs.CATEGORIES
    size: Mapped[int] = mapped_column(Integer, default=0)
    uploaded_by: Mapped[str] = mapped_column(String(200), default="")
    share_borrower: Mapped[bool] = mapped_column(Boolean, default=False)  # shown in the borrower portal
    share_investors: Mapped[bool] = mapped_column(Boolean, default=False)  # shown to investors in this loan
    shared_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    loan: Mapped["Loan | None"] = relationship(foreign_keys=[loan_id], viewonly=True)


class ImportRun(Base):
    __tablename__ = "import_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(20), default="tmo")
    file_name: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(20), default="running")  # running|done|error
    log: Mapped[str] = mapped_column(Text, default="")
    started_by: Mapped[str] = mapped_column(String(200), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class InvestorStatement(Base):
    __tablename__ = "investor_statements"
    __table_args__ = (UniqueConstraint("investor_id", "period_start", "period_end", name="uq_investor_statements_period"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    investor_id: Mapped[int] = mapped_column(ForeignKey("investors.id"), index=True)
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    opening: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    closing: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    net: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    pdf_path: Mapped[str] = mapped_column(String(300), default="")
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    email_error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    investor: Mapped[Investor] = relationship()


class NotificationTemplate(Base):
    __tablename__ = "notification_templates"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(40), default="")  # system templates: deposit_notice
    name: Mapped[str] = mapped_column(String(200))
    audience: Mapped[str] = mapped_column(String(20), default="borrower")  # borrower|investor
    subject: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    system: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Notification(Base):
    """One send: a mass notification or a set of deposit notices."""
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), default="mass")  # mass|deposit
    audience: Mapped[str] = mapped_column(String(20))  # borrower|investor
    subject: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    audience_desc: Mapped[str] = mapped_column(String(300), default="")
    ach_batch_id: Mapped[int | None] = mapped_column(ForeignKey("ach_batches.id"), nullable=True)
    attachment_path: Mapped[str] = mapped_column(String(500), default="")
    show_in_portal: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(20), default="sending")  # sending|done
    created_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    recipients: Mapped[list["NotificationRecipient"]] = relationship(back_populates="notification",
                                                                     cascade="all, delete-orphan",
                                                                     order_by="NotificationRecipient.name")

    def count(self, status):
        return sum(1 for r in self.recipients if r.status == status)


class NotificationRecipient(Base):
    __tablename__ = "notification_recipients"
    id: Mapped[int] = mapped_column(primary_key=True)
    notification_id: Mapped[int] = mapped_column(ForeignKey("notifications.id"), index=True)
    borrower_id: Mapped[int | None] = mapped_column(ForeignKey("borrowers.id"), nullable=True, index=True)
    investor_id: Mapped[int | None] = mapped_column(ForeignKey("investors.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(300), default="")
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    amount: Mapped[Decimal] = mapped_column(Money, default=ZERO)  # deposit notices
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|sent|failed|no_email
    error: Mapped[str] = mapped_column(Text, default="")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notification: Mapped[Notification] = relationship(back_populates="recipients")


class ServiceRequest(Base):
    """A request made in a portal: a borrower asking for a payoff statement, or an investor asking for
    capital back. Staff work it from the Requests page; the outcome (a payoff letter, a return of
    capital) is recorded on the request so both sides can see it."""
    __tablename__ = "service_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # payoff | capital_return
    status: Mapped[str] = mapped_column(String(20), default="new")  # new | in_progress | completed | declined | cancelled
    borrower_id: Mapped[int | None] = mapped_column(ForeignKey("borrowers.id"), nullable=True)
    investor_id: Mapped[int | None] = mapped_column(ForeignKey("investors.id"), nullable=True)
    loan_id: Mapped[int | None] = mapped_column(ForeignKey("loans.id"), nullable=True)  # None = all positions
    requested_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # payoff good-through / return date
    amount: Mapped[Decimal | None] = mapped_column(Money, nullable=True)  # capital return; None = full balance
    method: Mapped[str] = mapped_column(String(10), default="")  # capital return: ach | check | wire
    reason: Mapped[str] = mapped_column(String(100), default="")
    contact_name: Mapped[str] = mapped_column(String(200), default="")
    contact_email: Mapped[str] = mapped_column(String(200), default="")  # third party (title / closing agent)
    contact_phone: Mapped[str] = mapped_column(String(50), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    staff_notes: Mapped[str] = mapped_column(Text, default="")
    response: Mapped[str] = mapped_column(Text, default="")  # shown to the requester (decline reason etc.)
    document_path: Mapped[str] = mapped_column(String(500), default="")
    result_amount: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    submitted_from: Mapped[str] = mapped_column(String(100), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    handled_by: Mapped[str] = mapped_column(String(200), default="")
    handled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    borrower = relationship("Borrower")
    investor = relationship("Investor")
    loan = relationship("Loan")

    @property
    def is_open(self) -> bool:
        return self.status in ("new", "in_progress")

    @property
    def who(self):
        return self.borrower or self.investor


from sqlalchemy import event  # noqa: E402


@event.listens_for(Borrower, "before_insert")
@event.listens_for(Investor, "before_insert")
def _split_name_on_insert(mapper, connection, target):
    """Records created with only `name` (imports, quick-add forms) get the name parts filled in."""
    from .services.parties import guess
    guess(target)
