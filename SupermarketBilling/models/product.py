from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import CheckConstraint, Index
from models import db


def utc_now():
    return datetime.now(timezone.utc)


class Category(db.Model):
    __tablename__ = "categories"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True, index=True)
    description = db.Column(db.String(255), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    products = db.relationship("Product", back_populates="category", lazy="dynamic")

    def __repr__(self):
        return f"<Category {self.name}>"


class Product(db.Model):
    __tablename__ = "products"

    id = db.Column(db.Integer, primary_key=True)
    sku = db.Column(db.String(64), nullable=False, unique=True, index=True)
    barcode = db.Column(db.String(64), nullable=True, unique=True, index=True)
    name = db.Column(db.String(150), nullable=False, index=True)
    category_id = db.Column(
        db.Integer,
        db.ForeignKey("categories.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    unit = db.Column(db.String(20), nullable=False, default="pcs")
    cost_price = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    selling_price = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    tax_rate = db.Column(db.Numeric(5, 2), nullable=False, default=Decimal("0.00"))
    stock_qty = db.Column(db.Numeric(12, 3), nullable=False, default=Decimal("0.000"))
    reorder_level = db.Column(db.Numeric(12, 3), nullable=False, default=Decimal("10.000"))
    is_active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    category = db.relationship("Category", back_populates="products")
    stock_movements = db.relationship(
        "StockMovement", back_populates="product", lazy="dynamic"
    )
    sale_items = db.relationship("SaleItem", back_populates="product", lazy="dynamic")
    purchase_items = db.relationship(
        "PurchaseItem", back_populates="product", lazy="dynamic"
    )

    __table_args__ = (
        CheckConstraint("cost_price >= 0", name="ck_product_cost_price_nonneg"),
        CheckConstraint("selling_price >= 0", name="ck_product_selling_price_nonneg"),
        CheckConstraint("tax_rate >= 0", name="ck_product_tax_rate_nonneg"),
        CheckConstraint("stock_qty >= 0", name="ck_product_stock_qty_nonneg"),
        CheckConstraint("reorder_level >= 0", name="ck_product_reorder_nonneg"),
        Index("ix_products_active_stock", "is_active", "stock_qty"),
    )

    def __repr__(self):
        return f"<Product {self.sku} - {self.name}>"


class StockMovement(db.Model):
    __tablename__ = "stock_movements"

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    movement_type = db.Column(
        db.String(20), nullable=False, index=True
    )  # SALE, PURCHASE, ADJUSTMENT, RETURN
    previous_qty = db.Column(
        db.Numeric(12, 3), nullable=False, default=Decimal("0.000")
    )
    quantity_change = db.Column(db.Numeric(12, 3), nullable=False)
    balance_after = db.Column(db.Numeric(12, 3), nullable=False)
    reference_type = db.Column(db.String(30), nullable=True)  # sale, purchase, manual
    reference_id = db.Column(db.Integer, nullable=True)
    notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )

    product = db.relationship("Product", back_populates="stock_movements")

    __table_args__ = (
        CheckConstraint("balance_after >= 0", name="ck_stock_balance_nonneg"),
        CheckConstraint(
            "movement_type IN ('SALE', 'PURCHASE', 'ADJUSTMENT', 'RETURN')",
            name="ck_stock_movement_type",
        ),
    )

    def __repr__(self):
        return f"<StockMovement product={self.product_id} change={self.quantity_change}>"

