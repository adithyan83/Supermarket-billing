from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import CheckConstraint
from models import db


def utc_now():
    return datetime.now(timezone.utc)


class Sale(db.Model):
    __tablename__ = "sales"

    id = db.Column(db.Integer, primary_key=True)
    invoice_number = db.Column(db.String(50), nullable=False, unique=True, index=True)
    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    sale_date = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    subtotal = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    item_discount_total = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )
    bill_discount_amount = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )
    discount_amount = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )
    tax_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    tax_mode = db.Column(
        db.String(15), nullable=False, default="INCLUSIVE"
    )  # INCLUSIVE or EXCLUSIVE
    total_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    paid_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    due_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    payment_status = db.Column(
        db.String(20), nullable=False, default="PAID", index=True
    )  # PAID, PARTIAL, CREDIT
    status = db.Column(
        db.String(20), nullable=False, default="COMPLETED", index=True
    )  # COMPLETED, CANCELLED
    cancelled_at = db.Column(db.DateTime(timezone=True), nullable=True)
    cancellation_reason = db.Column(db.String(255), nullable=True)
    idempotency_key = db.Column(db.String(64), nullable=True, unique=True, index=True)
    notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    customer = db.relationship("Customer", back_populates="sales")
    items = db.relationship(
        "SaleItem",
        back_populates="sale",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    payments = db.relationship("Payment", back_populates="sale", lazy="dynamic")

    __table_args__ = (
        CheckConstraint("subtotal >= 0", name="ck_sale_subtotal_nonneg"),
        CheckConstraint("discount_amount >= 0", name="ck_sale_discount_nonneg"),
        CheckConstraint("tax_amount >= 0", name="ck_sale_tax_nonneg"),
        CheckConstraint("total_amount >= 0", name="ck_sale_total_nonneg"),
        CheckConstraint("paid_amount >= 0", name="ck_sale_paid_nonneg"),
        CheckConstraint("due_amount >= 0", name="ck_sale_due_nonneg"),
        CheckConstraint(
            "payment_status IN ('PAID', 'PARTIAL', 'CREDIT')",
            name="ck_sale_payment_status",
        ),
        CheckConstraint(
            "status IN ('COMPLETED', 'CANCELLED')",
            name="ck_sale_status",
        ),
        CheckConstraint(
            "tax_mode IN ('INCLUSIVE', 'EXCLUSIVE')",
            name="ck_sale_tax_mode",
        ),
    )

    def __repr__(self):
        return f"<Sale {self.invoice_number}>"


class SaleItem(db.Model):
    __tablename__ = "sale_items"

    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(
        db.Integer,
        db.ForeignKey("sales.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    # Historical snapshots preserve product name & pricing at time of transaction
    product_name_snapshot = db.Column(db.String(150), nullable=False)
    barcode_snapshot = db.Column(db.String(64), nullable=True)
    unit_snapshot = db.Column(db.String(20), nullable=False, default="pcs")
    unit_price = db.Column(db.Numeric(12, 2), nullable=False)
    cost_price_snapshot = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )
    tax_rate_snapshot = db.Column(
        db.Numeric(5, 2), nullable=False, default=Decimal("0.00")
    )
    quantity = db.Column(db.Numeric(12, 3), nullable=False)
    discount_amount = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )
    tax_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    line_total = db.Column(db.Numeric(12, 2), nullable=False)

    sale = db.relationship("Sale", back_populates="items")
    product = db.relationship("Product", back_populates="sale_items")

    __table_args__ = (
        CheckConstraint("unit_price >= 0", name="ck_sale_item_unit_price_nonneg"),
        CheckConstraint("cost_price_snapshot >= 0", name="ck_sale_item_cost_nonneg"),
        CheckConstraint("quantity > 0", name="ck_sale_item_quantity_pos"),
        CheckConstraint("discount_amount >= 0", name="ck_sale_item_discount_nonneg"),
        CheckConstraint("tax_amount >= 0", name="ck_sale_item_tax_nonneg"),
        CheckConstraint("line_total >= 0", name="ck_sale_item_total_nonneg"),
    )

    def __repr__(self):
        return f"<SaleItem sale={self.sale_id} product={self.product_id}>"

