from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import CheckConstraint
from models import db


def utc_now():
    return datetime.now(timezone.utc)


class Payment(db.Model):
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)
    payment_number = db.Column(db.String(50), nullable=False, unique=True, index=True)
    payment_type = db.Column(
        db.String(30), nullable=False, index=True
    )  # SALE_RECEIPT, CUSTOMER_CREDIT_PAYMENT, SUPPLIER_PAYMENT
    sale_id = db.Column(
        db.Integer,
        db.ForeignKey("sales.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    purchase_id = db.Column(
        db.Integer,
        db.ForeignKey("purchases.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    payment_method = db.Column(
        db.String(20), nullable=False, default="CASH", index=True
    )  # CASH, UPI, DEBIT_CARD, CREDIT_CARD, CARD, BANK_TRANSFER, CUSTOMER_CREDIT
    reference_number = db.Column(db.String(80), nullable=True)
    verified_manually = db.Column(db.Boolean, nullable=False, default=False)
    status = db.Column(
        db.String(20), nullable=False, default="ACTIVE", index=True
    )  # ACTIVE, REVERSED
    idempotency_key = db.Column(db.String(64), nullable=True, unique=True, index=True)
    payment_date = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    sale = db.relationship("Sale", back_populates="payments")
    customer = db.relationship("Customer", back_populates="payments")
    purchase = db.relationship("Purchase", back_populates="payments")
    refunds = db.relationship(
        "Refund", back_populates="original_payment", lazy="dynamic"
    )

    @property
    def refunded_amount(self):
        total = sum((Decimal(r.amount) for r in self.refunds.all()), Decimal("0.00"))
        return total

    @property
    def refundable_amount(self):
        if self.status != "ACTIVE":
            return Decimal("0.00")
        rem = Decimal(self.amount) - self.refunded_amount
        return rem if rem > Decimal("0.00") else Decimal("0.00")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_payment_amount_pos"),
        CheckConstraint(
            "payment_type IN ('SALE_RECEIPT', 'CUSTOMER_CREDIT_PAYMENT', 'SUPPLIER_PAYMENT')",
            name="ck_payment_type",
        ),
        CheckConstraint(
            "payment_method IN ('CASH', 'UPI', 'DEBIT_CARD', 'CREDIT_CARD', 'CARD', 'BANK_TRANSFER', 'CUSTOMER_CREDIT')",
            name="ck_payment_method",
        ),
        CheckConstraint(
            "status IN ('ACTIVE', 'REVERSED')",
            name="ck_payment_status",
        ),
    )

    def __repr__(self):
        return f"<Payment {self.payment_number} {self.amount}>"


class Refund(db.Model):
    __tablename__ = "refunds"

    id = db.Column(db.Integer, primary_key=True)
    refund_number = db.Column(db.String(50), nullable=False, unique=True, index=True)
    original_payment_id = db.Column(
        db.Integer,
        db.ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    sale_id = db.Column(
        db.Integer,
        db.ForeignKey("sales.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    refund_method = db.Column(
        db.String(20), nullable=False, default="CASH"
    )  # CASH, UPI, DEBIT_CARD, CREDIT_CARD
    reference_number = db.Column(db.String(80), nullable=True)
    reason = db.Column(db.String(255), nullable=False)
    idempotency_key = db.Column(db.String(64), nullable=True, unique=True, index=True)
    refund_date = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    original_payment = db.relationship("Payment", back_populates="refunds")
    sale = db.relationship("Sale")
    customer = db.relationship("Customer")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_refund_amount_pos"),
        CheckConstraint(
            "refund_method IN ('CASH', 'UPI', 'DEBIT_CARD', 'CREDIT_CARD')",
            name="ck_refund_method",
        ),
    )

    def __repr__(self):
        return f"<Refund {self.refund_number} {self.amount}>"


class Expense(db.Model):
    __tablename__ = "expenses"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(150), nullable=False)
    category = db.Column(db.String(60), nullable=False, index=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    expense_date = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    payment_method = db.Column(
        db.String(20), nullable=False, default="CASH"
    )  # CASH, CARD, UPI, BANK_TRANSFER
    notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_expense_amount_pos"),
        CheckConstraint(
            "payment_method IN ('CASH', 'CARD', 'UPI', 'BANK_TRANSFER')",
            name="ck_expense_payment_method",
        ),
    )

    def __repr__(self):
        return f"<Expense {self.title} {self.amount}>"

