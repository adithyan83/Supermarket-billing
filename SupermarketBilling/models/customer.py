from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import CheckConstraint
from models import db


def utc_now():
    return datetime.now(timezone.utc)


class Customer(db.Model):
    __tablename__ = "customers"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False, index=True)
    phone = db.Column(db.String(25), nullable=True, unique=True, index=True)
    email = db.Column(db.String(120), nullable=True)
    address = db.Column(db.String(255), nullable=True)
    credit_limit = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    current_balance = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )  # Positive = customer owes the store
    is_active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    sales = db.relationship("Sale", back_populates="customer", lazy="dynamic")
    ledger_entries = db.relationship(
        "CustomerLedger",
        back_populates="customer",
        lazy="dynamic",
        order_by="CustomerLedger.created_at.desc()",
    )
    payments = db.relationship("Payment", back_populates="customer", lazy="dynamic")

    __table_args__ = (
        CheckConstraint("credit_limit >= 0", name="ck_customer_credit_limit_nonneg"),
        CheckConstraint("current_balance >= 0", name="ck_customer_balance_nonneg"),
    )

    def __repr__(self):
        return f"<Customer {self.name}>"


class CustomerLedger(db.Model):
    __tablename__ = "customer_ledger"

    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    entry_type = db.Column(
        db.String(30), nullable=False, index=True
    )  # CREDIT_SALE, PAYMENT, ADJUSTMENT, OPENING
    debit = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    credit = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    balance_after = db.Column(db.Numeric(12, 2), nullable=False)
    reference_type = db.Column(db.String(30), nullable=True)
    reference_id = db.Column(db.Integer, nullable=True)
    reference_number = db.Column(db.String(50), nullable=True, index=True)
    notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )

    customer = db.relationship("Customer", back_populates="ledger_entries")

    __table_args__ = (
        CheckConstraint("debit >= 0", name="ck_ledger_debit_nonneg"),
        CheckConstraint("credit >= 0", name="ck_ledger_credit_nonneg"),
        CheckConstraint(
            "entry_type IN ('CREDIT_SALE', 'PAYMENT', 'ADJUSTMENT', 'OPENING')",
            name="ck_ledger_entry_type",
        ),
    )

    def __repr__(self):
        return f"<CustomerLedger customer={self.customer_id} type={self.entry_type}>"

