from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import CheckConstraint
from models import db


def utc_now():
    return datetime.now(timezone.utc)


class Supplier(db.Model):
    __tablename__ = "suppliers"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False, index=True)
    contact_person = db.Column(db.String(120), nullable=True)
    phone = db.Column(db.String(25), nullable=True, unique=True, index=True)
    email = db.Column(db.String(120), nullable=True)
    address = db.Column(db.String(255), nullable=True)
    gst_number = db.Column(db.String(50), nullable=True)
    notes = db.Column(db.String(255), nullable=True)
    current_balance = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )  # Positive = amount owed to supplier
    is_active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    purchases = db.relationship("Purchase", back_populates="supplier", lazy="dynamic")
    supplier_payments = db.relationship(
        "SupplierPayment", back_populates="supplier", lazy="dynamic"
    )
    ledger_entries = db.relationship(
        "SupplierLedger",
        back_populates="supplier",
        lazy="dynamic",
        order_by="SupplierLedger.created_at.desc()",
    )

    __table_args__ = (
        CheckConstraint("current_balance >= 0", name="ck_supplier_balance_nonneg"),
    )

    def __repr__(self):
        return f"<Supplier {self.name}>"


class Purchase(db.Model):
    __tablename__ = "purchases"

    id = db.Column(db.Integer, primary_key=True)
    purchase_number = db.Column(db.String(50), nullable=False, unique=True, index=True)
    supplier_id = db.Column(
        db.Integer,
        db.ForeignKey("suppliers.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    supplier_invoice_number = db.Column(db.String(64), nullable=True, index=True)
    purchase_date = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    subtotal = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    discount_amount = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )
    tax_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    total_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    paid_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    due_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    payment_status = db.Column(
        db.String(20), nullable=False, default="UNPAID", index=True
    )  # PAID, PARTIAL, UNPAID
    status = db.Column(
        db.String(20), nullable=False, default="COMPLETED", index=True
    )  # COMPLETED, CANCELLED
    cancelled_at = db.Column(db.DateTime(timezone=True), nullable=True)
    cancellation_reason = db.Column(db.String(255), nullable=True)
    idempotency_key = db.Column(db.String(64), nullable=True, unique=True, index=True)
    notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    supplier = db.relationship("Supplier", back_populates="purchases")
    items = db.relationship(
        "PurchaseItem",
        back_populates="purchase",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    supplier_payments = db.relationship(
        "SupplierPayment", back_populates="purchase", lazy="dynamic"
    )
    payments = db.relationship("Payment", back_populates="purchase", lazy="dynamic")

    __table_args__ = (
        CheckConstraint("subtotal >= 0", name="ck_purchase_subtotal_nonneg"),
        CheckConstraint("discount_amount >= 0", name="ck_purchase_discount_nonneg"),
        CheckConstraint("tax_amount >= 0", name="ck_purchase_tax_nonneg"),
        CheckConstraint("total_amount >= 0", name="ck_purchase_total_nonneg"),
        CheckConstraint("paid_amount >= 0", name="ck_purchase_paid_nonneg"),
        CheckConstraint("due_amount >= 0", name="ck_purchase_due_nonneg"),
        CheckConstraint(
            "payment_status IN ('PAID', 'PARTIAL', 'UNPAID')",
            name="ck_purchase_payment_status",
        ),
        CheckConstraint(
            "status IN ('COMPLETED', 'CANCELLED')",
            name="ck_purchase_status",
        ),
    )

    def __repr__(self):
        return f"<Purchase {self.purchase_number}>"


class PurchaseItem(db.Model):
    __tablename__ = "purchase_items"

    id = db.Column(db.Integer, primary_key=True)
    purchase_id = db.Column(
        db.Integer,
        db.ForeignKey("purchases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    # Historical snapshots preserve product name & cost at time of purchase
    product_name_snapshot = db.Column(db.String(150), nullable=False)
    unit_snapshot = db.Column(db.String(20), nullable=False, default="pcs")
    unit_cost = db.Column(db.Numeric(12, 2), nullable=False)
    tax_rate_snapshot = db.Column(
        db.Numeric(5, 2), nullable=False, default=Decimal("0.00")
    )
    discount_amount = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )
    tax_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    quantity = db.Column(db.Numeric(12, 3), nullable=False)
    line_total = db.Column(db.Numeric(12, 2), nullable=False)

    purchase = db.relationship("Purchase", back_populates="items")
    product = db.relationship("Product", back_populates="purchase_items")

    __table_args__ = (
        CheckConstraint("unit_cost >= 0", name="ck_purchase_item_unit_cost_nonneg"),
        CheckConstraint("quantity > 0", name="ck_purchase_item_quantity_pos"),
        CheckConstraint("discount_amount >= 0", name="ck_purchase_item_discount_nonneg"),
        CheckConstraint("tax_amount >= 0", name="ck_purchase_item_tax_nonneg"),
        CheckConstraint("line_total >= 0", name="ck_purchase_item_total_nonneg"),
    )

    def __repr__(self):
        return f"<PurchaseItem purchase={self.purchase_id} product={self.product_id}>"


class SupplierPayment(db.Model):
    __tablename__ = "supplier_payments"

    id = db.Column(db.Integer, primary_key=True)
    payment_number = db.Column(db.String(50), nullable=False, unique=True, index=True)
    supplier_id = db.Column(
        db.Integer,
        db.ForeignKey("suppliers.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    purchase_id = db.Column(
        db.Integer,
        db.ForeignKey("purchases.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    payment_method = db.Column(
        db.String(20), nullable=False, default="CASH", index=True
    )  # CASH, UPI, BANK_TRANSFER, CHEQUE
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    reference_number = db.Column(db.String(80), nullable=True)
    payment_date = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    status = db.Column(
        db.String(20), nullable=False, default="ACTIVE", index=True
    )  # ACTIVE, REVERSED
    idempotency_key = db.Column(db.String(64), nullable=True, unique=True, index=True)
    notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    supplier = db.relationship("Supplier", back_populates="supplier_payments")
    purchase = db.relationship("Purchase", back_populates="supplier_payments")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_spay_amount_pos"),
        CheckConstraint(
            "payment_method IN ('CASH', 'UPI', 'BANK_TRANSFER', 'CHEQUE')",
            name="ck_spay_method",
        ),
        CheckConstraint("status IN ('ACTIVE', 'REVERSED')", name="ck_spay_status"),
    )

    def __repr__(self):
        return f"<SupplierPayment {self.payment_number} {self.amount}>"


class SupplierLedger(db.Model):
    __tablename__ = "supplier_ledger"

    id = db.Column(db.Integer, primary_key=True)
    supplier_id = db.Column(
        db.Integer,
        db.ForeignKey("suppliers.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    entry_type = db.Column(
        db.String(30), nullable=False, index=True
    )  # PURCHASE, PAYMENT, REFUND, ADJUSTMENT
    debit = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )  # Decreases amount owed (payments/adjustments)
    credit = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )  # Increases amount owed (purchases)
    balance_after = db.Column(db.Numeric(12, 2), nullable=False)
    reference_type = db.Column(db.String(30), nullable=True)
    reference_id = db.Column(db.Integer, nullable=True)
    reference_number = db.Column(db.String(50), nullable=True, index=True)
    notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )

    supplier = db.relationship("Supplier", back_populates="ledger_entries")

    __table_args__ = (
        CheckConstraint("debit >= 0", name="ck_sledger_debit_nonneg"),
        CheckConstraint("credit >= 0", name="ck_sledger_credit_nonneg"),
        CheckConstraint(
            "entry_type IN ('PURCHASE', 'PAYMENT', 'REFUND', 'ADJUSTMENT')",
            name="ck_sledger_entry_type",
        ),
    )

    def __repr__(self):
        return f"<SupplierLedger supplier={self.supplier_id} type={self.entry_type}>"
