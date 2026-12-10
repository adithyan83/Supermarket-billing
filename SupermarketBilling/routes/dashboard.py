from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from flask import Blueprint, render_template
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from models import db
from models.customer import Customer, CustomerLedger
from models.payment import Payment, Refund
from models.product import Product
from models.purchase import Purchase, Supplier
from models.sales import Sale

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
def index():
    """Render the main POS dashboard using live SQLite database metrics."""
    db_error = None
    stats = {
        "todays_sales": Decimal("0.00"),
        "todays_bills": 0,
        "todays_collections": Decimal("0.00"),
        "todays_cash": Decimal("0.00"),
        "todays_upi": Decimal("0.00"),
        "todays_card": Decimal("0.00"),
        "todays_credit_sales": Decimal("0.00"),
        "todays_refunds": Decimal("0.00"),
        "todays_purchases": Decimal("0.00"),
        "month_purchases": Decimal("0.00"),
        "outstanding_supplier_payables": Decimal("0.00"),
        "active_suppliers": 0,
        "total_products": 0,
        "total_customers": 0,
        "low_stock_count": 0,
        "out_of_stock_count": 0,
        "inventory_value": Decimal("0.00"),
        "outstanding_credit": Decimal("0.00"),
        "customers_with_balance": 0,
    }
    low_stock_products = []
    recent_transactions = []
    recent_credit_transactions = []
    recent_purchases = []
    chart_data = {
        "trend_labels": [],
        "trend_values": [],
        "payment_labels": ["Cash", "UPI", "Cards", "Credit Sales"],
        "payment_values": [0.0, 0.0, 0.0, 0.0],
    }

    try:
        now_utc = datetime.now(timezone.utc)
        start_of_today = datetime.combine(now_utc.date(), time.min, tzinfo=timezone.utc)
        end_of_today = datetime.combine(now_utc.date(), time.max, tzinfo=timezone.utc)

        todays_sales_row = (
            db.session.query(
                func.coalesce(func.sum(Sale.total_amount), Decimal("0.00")),
                func.count(Sale.id),
            )
            .filter(
                Sale.sale_date >= start_of_today,
                Sale.sale_date <= end_of_today,
                Sale.status == "COMPLETED",
            )
            .first()
        )
        if todays_sales_row:
            stats["todays_sales"] = Decimal(todays_sales_row[0] or 0)
            stats["todays_bills"] = int(todays_sales_row[1] or 0)

        stats["todays_credit_sales"] = Decimal(
            db.session.query(func.coalesce(func.sum(Sale.due_amount), Decimal("0.00")))
            .filter(
                Sale.sale_date >= start_of_today,
                Sale.sale_date <= end_of_today,
                Sale.status == "COMPLETED",
            )
            .scalar()
            or 0
        )

        today_pay_base = Payment.query.filter(
            Payment.payment_date >= start_of_today,
            Payment.payment_date <= end_of_today,
            Payment.status == "ACTIVE",
            Payment.payment_type.in_(["SALE_RECEIPT", "CUSTOMER_CREDIT_PAYMENT"]),
        )
        stats["todays_collections"] = Decimal(
            today_pay_base.with_entities(
                func.coalesce(func.sum(Payment.amount), Decimal("0.00"))
            ).scalar()
            or 0
        )
        stats["todays_cash"] = Decimal(
            today_pay_base.filter(Payment.payment_method == "CASH")
            .with_entities(func.coalesce(func.sum(Payment.amount), Decimal("0.00")))
            .scalar()
            or 0
        )
        stats["todays_upi"] = Decimal(
            today_pay_base.filter(Payment.payment_method == "UPI")
            .with_entities(func.coalesce(func.sum(Payment.amount), Decimal("0.00")))
            .scalar()
            or 0
        )
        stats["todays_card"] = Decimal(
            today_pay_base.filter(
                Payment.payment_method.in_(["DEBIT_CARD", "CREDIT_CARD", "CARD"])
            )
            .with_entities(func.coalesce(func.sum(Payment.amount), Decimal("0.00")))
            .scalar()
            or 0
        )
        stats["todays_refunds"] = Decimal(
            db.session.query(func.coalesce(func.sum(Refund.amount), Decimal("0.00")))
            .filter(
                Refund.refund_date >= start_of_today,
                Refund.refund_date <= end_of_today,
            )
            .scalar()
            or 0
        )

        stats["total_products"] = (
            db.session.query(func.count(Product.id))
            .filter(Product.is_active.is_(True))
            .scalar()
            or 0
        )

        stats["total_customers"] = (
            db.session.query(func.count(Customer.id))
            .filter(Customer.is_active.is_(True))
            .scalar()
            or 0
        )

        low_stock_query = Product.query.filter(
            Product.is_active.is_(True),
            Product.stock_qty <= Product.reorder_level,
        ).order_by(Product.stock_qty.asc())

        stats["low_stock_count"] = low_stock_query.count()
        low_stock_products = low_stock_query.limit(8).all()

        stats["out_of_stock_count"] = (
            db.session.query(func.count(Product.id))
            .filter(Product.is_active.is_(True), Product.stock_qty <= 0)
            .scalar()
            or 0
        )

        inv_val = (
            db.session.query(
                func.coalesce(
                    func.sum(Product.stock_qty * Product.cost_price), Decimal("0.00")
                )
            )
            .filter(Product.is_active.is_(True))
            .scalar()
        )
        stats["inventory_value"] = Decimal(inv_val or 0)

        outstanding = (
            db.session.query(
                func.coalesce(func.sum(Customer.current_balance), Decimal("0.00"))
            )
            .filter(Customer.is_active.is_(True), Customer.current_balance > 0)
            .scalar()
        )
        stats["outstanding_credit"] = Decimal(outstanding or 0)

        stats["customers_with_balance"] = (
            db.session.query(func.count(Customer.id))
            .filter(Customer.is_active.is_(True), Customer.current_balance > 0)
            .scalar()
            or 0
        )

        recent_transactions = (
            Sale.query.order_by(Sale.sale_date.desc()).limit(10).all()
        )

        recent_credit_transactions = (
            CustomerLedger.query.order_by(
                CustomerLedger.created_at.desc(), CustomerLedger.id.desc()
            )
            .limit(8)
            .all()
        )

        start_of_month = datetime.combine(
            now_utc.date().replace(day=1), time.min, tzinfo=timezone.utc
        )
        stats["todays_purchases"] = Decimal(
            db.session.query(
                func.coalesce(func.sum(Purchase.total_amount), Decimal("0.00"))
            )
            .filter(
                Purchase.purchase_date >= start_of_today,
                Purchase.purchase_date <= end_of_today,
                Purchase.status == "COMPLETED",
            )
            .scalar()
            or 0
        )
        stats["month_purchases"] = Decimal(
            db.session.query(
                func.coalesce(func.sum(Purchase.total_amount), Decimal("0.00"))
            )
            .filter(
                Purchase.purchase_date >= start_of_month,
                Purchase.purchase_date <= end_of_today,
                Purchase.status == "COMPLETED",
            )
            .scalar()
            or 0
        )
        stats["outstanding_supplier_payables"] = Decimal(
            db.session.query(
                func.coalesce(func.sum(Supplier.current_balance), Decimal("0.00"))
            )
            .filter(Supplier.is_active.is_(True), Supplier.current_balance > 0)
            .scalar()
            or 0
        )
        stats["active_suppliers"] = (
            db.session.query(func.count(Supplier.id))
            .filter(Supplier.is_active.is_(True))
            .scalar()
            or 0
        )
        recent_purchases = (
            Purchase.query.order_by(Purchase.purchase_date.desc(), Purchase.id.desc())
            .limit(5)
            .all()
        )

        # 7-day sales trend for Dashboard Chart.js
        trend_labels = []
        trend_values = []
        for offset in range(6, -1, -1):
            d = now_utc.date() - timedelta(days=offset)
            d_start = datetime.combine(d, time.min, tzinfo=timezone.utc)
            d_end = datetime.combine(d, time.max, tzinfo=timezone.utc)
            day_sum = (
                db.session.query(
                    func.coalesce(func.sum(Sale.total_amount), Decimal("0.00"))
                )
                .filter(
                    Sale.sale_date >= d_start,
                    Sale.sale_date <= d_end,
                    Sale.status == "COMPLETED",
                )
                .scalar()
                or 0
            )
            trend_labels.append(d.strftime("%b %d"))
            trend_values.append(float(day_sum))

        chart_data = {
            "trend_labels": trend_labels,
            "trend_values": trend_values,
            "payment_labels": ["Cash", "UPI", "Cards", "Credit Sales"],
            "payment_values": [
                float(stats["todays_cash"]),
                float(stats["todays_upi"]),
                float(stats["todays_card"]),
                float(stats["todays_credit_sales"]),
            ],
        }
    except SQLAlchemyError as exc:
        db_error = f"Database error while loading dashboard metrics: {exc}"

    return render_template(
        "dashboard.html",
        active_nav="dashboard",
        stats=stats,
        low_stock_products=low_stock_products,
        recent_transactions=recent_transactions,
        recent_credit_transactions=recent_credit_transactions,
        recent_purchases=recent_purchases,
        chart_data=chart_data,
        db_error=db_error,
    )

