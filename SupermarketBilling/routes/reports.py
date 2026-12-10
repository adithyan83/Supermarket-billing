from collections import defaultdict
import csv
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from io import StringIO
from flask import Blueprint, Response, current_app, render_template, request
from sqlalchemy import func, or_

from models import db
from models.customer import Customer, CustomerLedger
from models.payment import Payment, Refund
from models.product import Category, Product, StockMovement
from models.purchase import Purchase, PurchaseItem, Supplier, SupplierPayment
from models.sales import Sale, SaleItem
from routes.invoice_pdf import generate_report_pdf

reports_bp = Blueprint("reports", __name__, url_prefix="/reports")

TWO_PLACES = Decimal("0.01")


def _q2(val):
    return Decimal(val or 0).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _cur():
    sym = current_app.config.get("CURRENCY_SYMBOL", "₹")
    return "Rs." if sym == "₹" else sym


def _resolve_date_range(preset, date_from_str, date_to_str):
    """Resolve preset or custom date range into UTC start/end datetimes and label."""
    now_utc = datetime.now(timezone.utc)
    today = now_utc.date()
    preset = (preset or "month").lower()

    if preset == "today":
        start_d, end_d = today, today
        label = f"Today ({today})"
    elif preset == "yesterday":
        yest = today - timedelta(days=1)
        start_d, end_d = yest, yest
        label = f"Yesterday ({yest})"
    elif preset == "week":
        start_d = today - timedelta(days=today.weekday())
        end_d = today
        label = f"This Week ({start_d} to {end_d})"
    elif preset == "year":
        start_d = today.replace(month=1, day=1)
        end_d = today
        label = f"This Year ({start_d} to {end_d})"
    elif preset == "custom" and (date_from_str or date_to_str):
        start_d = (
            datetime.strptime(date_from_str, "%Y-%m-%d").date()
            if date_from_str
            else today.replace(day=1)
        )
        end_d = (
            datetime.strptime(date_to_str, "%Y-%m-%d").date()
            if date_to_str
            else today
        )
        label = f"{start_d} to {end_d}"
    else:
        preset = "month"
        start_d = today.replace(day=1)
        end_d = today
        label = f"This Month ({start_d} to {end_d})"

    dt_start = datetime.combine(start_d, time.min, tzinfo=timezone.utc)
    dt_end = datetime.combine(end_d, time.max, tzinfo=timezone.utc)
    return (
        preset,
        start_d.strftime("%Y-%m-%d"),
        end_d.strftime("%Y-%m-%d"),
        dt_start,
        dt_end,
        label,
    )


def _csv_response(filename, headers, rows):
    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# 1. Sales Reports
# ---------------------------------------------------------------------------


@reports_bp.route("/")
@reports_bp.route("/sales")
def sales():
    preset, d_from, d_to, dt_start, dt_end, period_label = _resolve_date_range(
        request.args.get("preset", "month"),
        request.args.get("date_from", ""),
        request.args.get("date_to", ""),
    )

    completed_sales = (
        Sale.query.filter(
            Sale.status == "COMPLETED",
            Sale.sale_date >= dt_start,
            Sale.sale_date <= dt_end,
        )
        .order_by(Sale.sale_date.asc())
        .all()
    )

    total_invoices = len(completed_sales)
    gross_sales = _q2(sum((Decimal(s.subtotal) for s in completed_sales), Decimal("0.00")))
    total_discounts = _q2(
        sum((Decimal(s.discount_amount) for s in completed_sales), Decimal("0.00"))
    )
    total_gst = _q2(sum((Decimal(s.tax_amount) for s in completed_sales), Decimal("0.00")))
    billed_total = _q2(sum((Decimal(s.total_amount) for s in completed_sales), Decimal("0.00")))
    credit_sales = _q2(sum((Decimal(s.due_amount) for s in completed_sales), Decimal("0.00")))
    avg_invoice = _q2(billed_total / total_invoices) if total_invoices else Decimal("0.00")

    # Payment method totals for sales in period
    sale_ids = [s.id for s in completed_sales]
    cash_sales = upi_sales = card_sales = Decimal("0.00")
    if sale_ids:
        pay_rows = (
            db.session.query(
                Payment.payment_method,
                func.coalesce(func.sum(Payment.amount), Decimal("0.00")),
            )
            .filter(
                Payment.sale_id.in_(sale_ids),
                Payment.status == "ACTIVE",
                Payment.payment_type == "SALE_RECEIPT",
            )
            .group_by(Payment.payment_method)
            .all()
        )
        for method, amt in pay_rows:
            amt_d = _q2(amt)
            if method == "CASH":
                cash_sales += amt_d
            elif method == "UPI":
                upi_sales += amt_d
            elif method in ("DEBIT_CARD", "CREDIT_CARD", "CARD"):
                card_sales += amt_d

    total_refunds = _q2(
        db.session.query(func.coalesce(func.sum(Refund.amount), Decimal("0.00")))
        .filter(Refund.refund_date >= dt_start, Refund.refund_date <= dt_end)
        .scalar()
        or 0
    )
    net_sales = _q2(billed_total - total_refunds)

    # Daily / Weekly / Monthly summaries + Category & Product rankings
    daily_map = defaultdict(lambda: {"count": 0, "total": Decimal("0.00")})
    weekly_map = defaultdict(lambda: {"count": 0, "total": Decimal("0.00")})
    monthly_map = defaultdict(lambda: {"count": 0, "total": Decimal("0.00")})

    for s in completed_sales:
        day_k = s.sale_date.strftime("%Y-%m-%d")
        wk_k = s.sale_date.strftime("%Y-W%W")
        mo_k = s.sale_date.strftime("%Y-%m")
        amt = Decimal(s.total_amount)
        daily_map[day_k]["count"] += 1
        daily_map[day_k]["total"] += amt
        weekly_map[wk_k]["count"] += 1
        weekly_map[wk_k]["total"] += amt
        monthly_map[mo_k]["count"] += 1
        monthly_map[mo_k]["total"] += amt

    prod_sales = defaultdict(lambda: {"name": "", "qty": Decimal("0.000"), "revenue": Decimal("0.00")})
    cat_sales = defaultdict(Decimal)
    for s in completed_sales:
        for item in s.items:
            p = prod_sales[item.product_id]
            p["name"] = item.product_name_snapshot
            p["qty"] += Decimal(item.quantity)
            p["revenue"] += Decimal(item.line_total)
            cat_name = item.product.category.name if item.product and item.product.category else "Uncategorized"
            cat_sales[cat_name] += Decimal(item.line_total)

    best_selling = sorted(prod_sales.values(), key=lambda x: x["qty"], reverse=True)[:10]
    least_selling = sorted(prod_sales.values(), key=lambda x: x["qty"])[:10]

    export_fmt = (request.args.get("export") or "").lower()
    if export_fmt in ("csv", "pdf"):
        cur = _cur()
        headers = ["Invoice #", "Date", "Customer", "Subtotal", "Discount", "GST", "Total", "Paid", "Credit"]
        rows = [
            [
                s.invoice_number,
                s.sale_date.strftime("%Y-%m-%d %H:%M"),
                s.customer.name if s.customer else "Walk-in",
                f"{Decimal(s.subtotal):.2f}",
                f"{Decimal(s.discount_amount):.2f}",
                f"{Decimal(s.tax_amount):.2f}",
                f"{Decimal(s.total_amount):.2f}",
                f"{Decimal(s.paid_amount):.2f}",
                f"{Decimal(s.due_amount):.2f}",
            ]
            for s in completed_sales
        ]
        if export_fmt == "csv":
            return _csv_response(f"sales_report_{d_from}_to_{d_to}.csv", headers, rows)
        summary_pairs = [
            ("Total Invoices", str(total_invoices)),
            ("Gross Sales", f"{cur} {gross_sales:.2f}"),
            ("Discounts", f"{cur} {total_discounts:.2f}"),
            ("GST Collected", f"{cur} {total_gst:.2f}"),
            ("Billed Total", f"{cur} {billed_total:.2f}"),
            ("Refunds", f"{cur} {total_refunds:.2f}"),
            ("Net Sales", f"{cur} {net_sales:.2f}"),
            ("Avg Invoice", f"{cur} {avg_invoice:.2f}"),
        ]
        pdf_bytes = generate_report_pdf(
            "Sales Report", period_label, summary_pairs, headers, rows, current_app.config
        )
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="sales_report_{d_from}_to_{d_to}.pdf"'},
        )

    chart_data = {
        "daily_labels": sorted(daily_map.keys()),
        "daily_values": [float(daily_map[k]["total"]) for k in sorted(daily_map.keys())],
        "payment_labels": ["Cash", "UPI", "Card", "Customer Credit"],
        "payment_values": [float(cash_sales), float(upi_sales), float(card_sales), float(credit_sales)],
        "top_product_labels": [p["name"] for p in best_selling[:6]],
        "top_product_values": [float(p["revenue"]) for p in best_selling[:6]],
        "category_labels": list(cat_sales.keys()),
        "category_values": [float(v) for v in cat_sales.values()],
    }

    return render_template(
        "reports_sales.html",
        active_nav="reports",
        report_tab="sales",
        preset=preset,
        date_from=d_from,
        date_to=d_to,
        period_label=period_label,
        metrics={
            "total_invoices": total_invoices,
            "gross_sales": gross_sales,
            "billed_total": billed_total,
            "avg_invoice": avg_invoice,
            "total_discounts": total_discounts,
            "total_gst": total_gst,
            "cash_sales": cash_sales,
            "upi_sales": upi_sales,
            "card_sales": card_sales,
            "credit_sales": credit_sales,
            "total_refunds": total_refunds,
            "net_sales": net_sales,
        },
        daily_summary=sorted(daily_map.items(), reverse=True),
        weekly_summary=sorted(weekly_map.items(), reverse=True),
        monthly_summary=sorted(monthly_map.items(), reverse=True),
        best_selling=best_selling,
        least_selling=least_selling,
        chart_data=chart_data,
    )


# ---------------------------------------------------------------------------
# 2. Financial Reports
# ---------------------------------------------------------------------------


@reports_bp.route("/financial")
def financial():
    preset, d_from, d_to, dt_start, dt_end, period_label = _resolve_date_range(
        request.args.get("preset", "month"),
        request.args.get("date_from", ""),
        request.args.get("date_to", ""),
    )

    completed_sales = Sale.query.filter(
        Sale.status == "COMPLETED",
        Sale.sale_date >= dt_start,
        Sale.sale_date <= dt_end,
    ).all()

    gross_sales = _q2(sum((Decimal(s.subtotal) for s in completed_sales), Decimal("0.00")))
    discounts = _q2(sum((Decimal(s.discount_amount) for s in completed_sales), Decimal("0.00")))
    billed_sales = _q2(sum((Decimal(s.total_amount) for s in completed_sales), Decimal("0.00")))
    refunds = _q2(
        db.session.query(func.coalesce(func.sum(Refund.amount), Decimal("0.00")))
        .filter(Refund.refund_date >= dt_start, Refund.refund_date <= dt_end)
        .scalar()
        or 0
    )
    net_sales = _q2(billed_sales - refunds)

    actual_collections = _q2(
        db.session.query(func.coalesce(func.sum(Payment.amount), Decimal("0.00")))
        .filter(
            Payment.payment_date >= dt_start,
            Payment.payment_date <= dt_end,
            Payment.status == "ACTIVE",
            Payment.payment_type.in_(["SALE_RECEIPT", "CUSTOMER_CREDIT_PAYMENT"]),
        )
        .scalar()
        or 0
    )
    outstanding_customer_credit = _q2(
        db.session.query(func.coalesce(func.sum(Customer.current_balance), Decimal("0.00")))
        .filter(Customer.is_active.is_(True), Customer.current_balance > 0)
        .scalar()
        or 0
    )

    # Purchases & Supplier Payments
    total_purchases = _q2(
        db.session.query(func.coalesce(func.sum(Purchase.total_amount), Decimal("0.00")))
        .filter(
            Purchase.status == "COMPLETED",
            Purchase.purchase_date >= dt_start,
            Purchase.purchase_date <= dt_end,
        )
        .scalar()
        or 0
    )
    total_supplier_payments = _q2(
        db.session.query(func.coalesce(func.sum(SupplierPayment.amount), Decimal("0.00")))
        .filter(
            SupplierPayment.status == "ACTIVE",
            SupplierPayment.payment_date >= dt_start,
            SupplierPayment.payment_date <= dt_end,
        )
        .scalar()
        or 0
    )
    outstanding_supplier_balances = _q2(
        db.session.query(func.coalesce(func.sum(Supplier.current_balance), Decimal("0.00")))
        .filter(Supplier.is_active.is_(True), Supplier.current_balance > 0)
        .scalar()
        or 0
    )

    # Estimated Gross Profit using historical cost_price_snapshot (not current cost_price)
    prod_profit = defaultdict(
        lambda: {"name": "", "qty": Decimal("0.000"), "rev_ex_gst": Decimal("0.00"), "cogs": Decimal("0.00"), "profit": Decimal("0.00")}
    )
    total_rev_ex_gst = Decimal("0.00")
    total_cogs = Decimal("0.00")
    for s in completed_sales:
        for item in s.items:
            rev_ex = _q2(Decimal(item.line_total) - Decimal(item.tax_amount))
            cogs = _q2(Decimal(item.cost_price_snapshot) * Decimal(item.quantity))
            prof = _q2(rev_ex - cogs)
            total_rev_ex_gst += rev_ex
            total_cogs += cogs
            row = prod_profit[item.product_id]
            row["name"] = item.product_name_snapshot
            row["qty"] += Decimal(item.quantity)
            row["rev_ex_gst"] += rev_ex
            row["cogs"] += cogs
            row["profit"] += prof

    estimated_gross_profit = _q2(total_rev_ex_gst - total_cogs)
    profit_rows = sorted(prod_profit.values(), key=lambda x: x["profit"], reverse=True)

    # Monthly Purchase vs Sales comparison (last 6 months or current period)
    monthly_sales = defaultdict(Decimal)
    monthly_pur = defaultdict(Decimal)
    for s in completed_sales:
        monthly_sales[s.sale_date.strftime("%Y-%m")] += Decimal(s.total_amount)
    for p in Purchase.query.filter(
        Purchase.status == "COMPLETED",
        Purchase.purchase_date >= dt_start,
        Purchase.purchase_date <= dt_end,
    ).all():
        monthly_pur[p.purchase_date.strftime("%Y-%m")] += Decimal(p.total_amount)
    months_sorted = sorted(set(monthly_sales.keys()) | set(monthly_pur.keys()))

    export_fmt = (request.args.get("export") or "").lower()
    if export_fmt in ("csv", "pdf"):
        cur = _cur()
        headers = ["Product", "Qty Sold", "Net Revenue (Ex-GST)", "Historical COGS", "Est. Gross Profit"]
        rows = [
            [
                r["name"],
                f"{r['qty']:.2f}",
                f"{r['rev_ex_gst']:.2f}",
                f"{r['cogs']:.2f}",
                f"{r['profit']:.2f}",
            ]
            for r in profit_rows
        ]
        if export_fmt == "csv":
            return _csv_response(f"financial_report_{d_from}_to_{d_to}.csv", headers, rows)
        summary_pairs = [
            ("Gross Sales", f"{cur} {gross_sales:.2f}"),
            ("Net Sales", f"{cur} {net_sales:.2f}"),
            ("Actual Collections", f"{cur} {actual_collections:.2f}"),
            ("Total Purchases", f"{cur} {total_purchases:.2f}"),
            ("Supplier Payments", f"{cur} {total_supplier_payments:.2f}"),
            ("Est. Gross Profit", f"{cur} {estimated_gross_profit:.2f}"),
        ]
        pdf_bytes = generate_report_pdf(
            "Financial & Profit Report", period_label, summary_pairs, headers, rows, current_app.config
        )
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="financial_report_{d_from}_to_{d_to}.pdf"'},
        )

    chart_data = {
        "months": months_sorted,
        "monthly_sales": [float(monthly_sales[m]) for m in months_sorted],
        "monthly_purchases": [float(monthly_pur[m]) for m in months_sorted],
        "credit_vs_collections": [float(actual_collections), float(outstanding_customer_credit)],
    }

    return render_template(
        "reports_financial.html",
        active_nav="reports",
        report_tab="financial",
        preset=preset,
        date_from=d_from,
        date_to=d_to,
        period_label=period_label,
        metrics={
            "gross_sales": gross_sales,
            "discounts": discounts,
            "refunds": refunds,
            "net_sales": net_sales,
            "actual_collections": actual_collections,
            "outstanding_customer_credit": outstanding_customer_credit,
            "total_purchases": total_purchases,
            "total_supplier_payments": total_supplier_payments,
            "outstanding_supplier_balances": outstanding_supplier_balances,
            "total_rev_ex_gst": _q2(total_rev_ex_gst),
            "total_cogs": _q2(total_cogs),
            "estimated_gross_profit": estimated_gross_profit,
        },
        profit_rows=profit_rows,
        chart_data=chart_data,
    )


# ---------------------------------------------------------------------------
# 3. Inventory Reports
# ---------------------------------------------------------------------------


@reports_bp.route("/inventory")
def inventory():
    product_id = request.args.get("product_id", type=int)
    category_id = request.args.get("category_id", type=int)
    stock_filter = (request.args.get("stock") or "all").lower()
    preset, d_from, d_to, dt_start, dt_end, period_label = _resolve_date_range(
        request.args.get("preset", "month"),
        request.args.get("date_from", ""),
        request.args.get("date_to", ""),
    )

    query = Product.query.filter(Product.is_active.is_(True))
    if product_id:
        query = query.filter(Product.id == product_id)
    if category_id:
        query = query.filter(Product.category_id == category_id)
    if stock_filter == "low":
        query = query.filter(Product.stock_qty > 0, Product.stock_qty <= Product.reorder_level)
    elif stock_filter == "out":
        query = query.filter(Product.stock_qty <= 0)
    elif stock_filter == "ok":
        query = query.filter(Product.stock_qty > Product.reorder_level)

    products = query.order_by(Product.stock_qty.asc(), Product.name.asc()).all()
    total_products = len(products)
    total_qty = sum((Decimal(p.stock_qty) for p in products), Decimal("0.000"))
    est_value = _q2(sum((Decimal(p.stock_qty) * Decimal(p.cost_price) for p in products), Decimal("0.00")))
    low_stock = [p for p in products if p.stock_qty > 0 and p.stock_qty <= p.reorder_level]
    out_of_stock = [p for p in products if p.stock_qty <= 0]

    mov_query = StockMovement.query.filter(
        StockMovement.created_at >= dt_start, StockMovement.created_at <= dt_end
    )
    if product_id:
        mov_query = mov_query.filter(StockMovement.product_id == product_id)
    movements = mov_query.order_by(StockMovement.created_at.desc()).limit(50).all()

    recently_purchased = (
        PurchaseItem.query.join(Purchase)
        .filter(Purchase.status == "COMPLETED", Purchase.purchase_date >= dt_start, Purchase.purchase_date <= dt_end)
        .order_by(Purchase.purchase_date.desc())
        .limit(15)
        .all()
    )

    sold_qty_map = dict(
        db.session.query(SaleItem.product_id, func.coalesce(func.sum(SaleItem.quantity), Decimal("0.000")))
        .join(Sale)
        .filter(Sale.status == "COMPLETED", Sale.sale_date >= dt_start, Sale.sale_date <= dt_end)
        .group_by(SaleItem.product_id)
        .all()
    )
    velocity_rows = [
        {"product": p, "sold_qty": Decimal(sold_qty_map.get(p.id, 0))} for p in products
    ]
    fast_moving = sorted(velocity_rows, key=lambda x: x["sold_qty"], reverse=True)[:10]
    slow_moving = sorted(velocity_rows, key=lambda x: x["sold_qty"])[:10]

    export_fmt = (request.args.get("export") or "").lower()
    if export_fmt in ("csv", "pdf"):
        cur = _cur()
        headers = ["SKU", "Product", "Category", "Stock Qty", "Reorder Level", "Cost Price", "Stock Value"]
        rows = [
            [
                p.sku,
                p.name,
                p.category.name if p.category else "",
                f"{Decimal(p.stock_qty):.2f} {p.unit}",
                f"{Decimal(p.reorder_level):.2f}",
                f"{Decimal(p.cost_price):.2f}",
                f"{_q2(Decimal(p.stock_qty) * Decimal(p.cost_price)):.2f}",
            ]
            for p in products
        ]
        if export_fmt == "csv":
            return _csv_response(f"inventory_report_{d_from}_to_{d_to}.csv", headers, rows)
        summary_pairs = [
            ("Total Products", str(total_products)),
            ("Total Stock Units", f"{total_qty:.2f}"),
            ("Est. Inventory Value", f"{cur} {est_value:.2f}"),
            ("Low-Stock Items", str(len(low_stock))),
            ("Out-of-Stock Items", str(len(out_of_stock))),
        ]
        pdf_bytes = generate_report_pdf(
            "Inventory Report", period_label, summary_pairs, headers, rows, current_app.config
        )
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="inventory_report_{d_from}_to_{d_to}.pdf"'},
        )

    return render_template(
        "reports_inventory.html",
        active_nav="reports",
        report_tab="inventory",
        preset=preset,
        date_from=d_from,
        date_to=d_to,
        period_label=period_label,
        products=products,
        all_products=Product.query.filter_by(is_active=True).order_by(Product.name.asc()).all(),
        categories=Category.query.filter_by(is_active=True).order_by(Category.name.asc()).all(),
        selected_product_id=product_id,
        selected_category_id=category_id,
        stock_filter=stock_filter,
        summary={
            "total_products": total_products,
            "total_qty": total_qty,
            "est_value": est_value,
            "low_stock_count": len(low_stock),
            "out_of_stock_count": len(out_of_stock),
        },
        movements=movements,
        recently_purchased=recently_purchased,
        fast_moving=fast_moving,
        slow_moving=slow_moving,
    )


# ---------------------------------------------------------------------------
# 4. Customer Reports
# ---------------------------------------------------------------------------


@reports_bp.route("/customers")
def customers():
    customer_id = request.args.get("customer_id", type=int)
    preset, d_from, d_to, dt_start, dt_end, period_label = _resolve_date_range(
        request.args.get("preset", "month"),
        request.args.get("date_from", ""),
        request.args.get("date_to", ""),
    )

    all_customers = Customer.query.filter_by(is_active=True).order_by(Customer.name.asc()).all()
    total_customers = len(all_customers)
    with_credit = [c for c in all_customers if c.current_balance > 0]
    total_outstanding = _q2(sum((Decimal(c.current_balance) for c in with_credit), Decimal("0.00")))

    sale_q = Sale.query.filter(
        Sale.status == "COMPLETED",
        Sale.customer_id.isnot(None),
        Sale.sale_date >= dt_start,
        Sale.sale_date <= dt_end,
    )
    repay_q = Payment.query.filter(
        Payment.payment_type == "CUSTOMER_CREDIT_PAYMENT",
        Payment.status == "ACTIVE",
        Payment.payment_date >= dt_start,
        Payment.payment_date <= dt_end,
    )
    if customer_id:
        sale_q = sale_q.filter(Sale.customer_id == customer_id)
        repay_q = repay_q.filter(Payment.customer_id == customer_id)

    customer_sales = sale_q.order_by(Sale.sale_date.desc()).all()
    customer_repayments = repay_q.order_by(Payment.payment_date.desc()).all()

    top_map = defaultdict(lambda: {"customer": None, "count": 0, "total": Decimal("0.00")})
    for s in customer_sales:
        entry = top_map[s.customer_id]
        entry["customer"] = s.customer
        entry["count"] += 1
        entry["total"] += Decimal(s.total_amount)
    top_customers = sorted(top_map.values(), key=lambda x: x["total"], reverse=True)[:15]

    export_fmt = (request.args.get("export") or "").lower()
    if export_fmt in ("csv", "pdf"):
        cur = _cur()
        headers = ["Customer", "Phone", "Bills", "Purchase Total", "Current Outstanding"]
        rows = [
            [
                r["customer"].name,
                r["customer"].phone or "",
                str(r["count"]),
                f"{r['total']:.2f}",
                f"{Decimal(r['customer'].current_balance):.2f}",
            ]
            for r in top_customers
        ]
        if export_fmt == "csv":
            return _csv_response(f"customer_report_{d_from}_to_{d_to}.csv", headers, rows)
        summary_pairs = [
            ("Registered Customers", str(total_customers)),
            ("With Outstanding Credit", str(len(with_credit))),
            ("Total Outstanding Credit", f"{cur} {total_outstanding:.2f}"),
        ]
        pdf_bytes = generate_report_pdf(
            "Customer Report", period_label, summary_pairs, headers, rows, current_app.config
        )
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="customer_report_{d_from}_to_{d_to}.pdf"'},
        )

    return render_template(
        "reports_customers.html",
        active_nav="reports",
        report_tab="customers",
        preset=preset,
        date_from=d_from,
        date_to=d_to,
        period_label=period_label,
        all_customers=all_customers,
        selected_customer_id=customer_id,
        summary={
            "total_customers": total_customers,
            "with_credit_count": len(with_credit),
            "total_outstanding": total_outstanding,
        },
        top_customers=top_customers,
        customer_sales=customer_sales,
        customer_repayments=customer_repayments,
    )


# ---------------------------------------------------------------------------
# 5. Supplier Reports
# ---------------------------------------------------------------------------


@reports_bp.route("/suppliers")
def suppliers():
    supplier_id = request.args.get("supplier_id", type=int)
    preset, d_from, d_to, dt_start, dt_end, period_label = _resolve_date_range(
        request.args.get("preset", "month"),
        request.args.get("date_from", ""),
        request.args.get("date_to", ""),
    )

    all_suppliers = Supplier.query.filter_by(is_active=True).order_by(Supplier.name.asc()).all()
    total_suppliers = len(all_suppliers)
    total_outstanding = _q2(
        sum((Decimal(s.current_balance) for s in all_suppliers if s.current_balance > 0), Decimal("0.00"))
    )

    pur_q = Purchase.query.filter(
        Purchase.status == "COMPLETED",
        Purchase.purchase_date >= dt_start,
        Purchase.purchase_date <= dt_end,
    )
    spay_q = SupplierPayment.query.filter(
        SupplierPayment.status == "ACTIVE",
        SupplierPayment.payment_date >= dt_start,
        SupplierPayment.payment_date <= dt_end,
    )
    if supplier_id:
        pur_q = pur_q.filter(Purchase.supplier_id == supplier_id)
        spay_q = spay_q.filter(SupplierPayment.supplier_id == supplier_id)

    purchases = pur_q.order_by(Purchase.purchase_date.desc()).all()
    supplier_payments = spay_q.order_by(SupplierPayment.payment_date.desc()).all()

    total_pur_amt = _q2(sum((Decimal(p.total_amount) for p in purchases), Decimal("0.00")))
    total_spay_amt = _q2(sum((Decimal(sp.amount) for sp in supplier_payments), Decimal("0.00")))

    sup_map = defaultdict(lambda: {"supplier": None, "count": 0, "total": Decimal("0.00")})
    for p in purchases:
        entry = sup_map[p.supplier_id]
        entry["supplier"] = p.supplier
        entry["count"] += 1
        entry["total"] += Decimal(p.total_amount)
    supplier_summary = sorted(sup_map.values(), key=lambda x: x["total"], reverse=True)

    export_fmt = (request.args.get("export") or "").lower()
    if export_fmt in ("csv", "pdf"):
        cur = _cur()
        headers = ["Supplier", "Phone", "Purchases", "Total Purchased", "Outstanding Balance"]
        rows = [
            [
                r["supplier"].name,
                r["supplier"].phone or "",
                str(r["count"]),
                f"{r['total']:.2f}",
                f"{Decimal(r['supplier'].current_balance):.2f}",
            ]
            for r in supplier_summary
        ]
        if export_fmt == "csv":
            return _csv_response(f"supplier_report_{d_from}_to_{d_to}.csv", headers, rows)
        summary_pairs = [
            ("Registered Suppliers", str(total_suppliers)),
            ("Total Purchases (Period)", f"{cur} {total_pur_amt:.2f}"),
            ("Payments Made (Period)", f"{cur} {total_spay_amt:.2f}"),
            ("Total Outstanding Payables", f"{cur} {total_outstanding:.2f}"),
        ]
        pdf_bytes = generate_report_pdf(
            "Supplier Report", period_label, summary_pairs, headers, rows, current_app.config
        )
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="supplier_report_{d_from}_to_{d_to}.pdf"'},
        )

    return render_template(
        "reports_suppliers.html",
        active_nav="reports",
        report_tab="suppliers",
        preset=preset,
        date_from=d_from,
        date_to=d_to,
        period_label=period_label,
        all_suppliers=all_suppliers,
        selected_supplier_id=supplier_id,
        summary={
            "total_suppliers": total_suppliers,
            "total_purchased": total_pur_amt,
            "total_paid": total_spay_amt,
            "total_outstanding": total_outstanding,
        },
        supplier_summary=supplier_summary,
        purchases=purchases,
        supplier_payments=supplier_payments,
    )


# ---------------------------------------------------------------------------
# 6. Centralized Transaction Report
# ---------------------------------------------------------------------------


@reports_bp.route("/transactions")
def transactions():
    q = (request.args.get("q") or "").strip()
    tx_type = (request.args.get("tx_type") or "all").upper()
    payment_method = (request.args.get("payment_method") or "").strip().upper()
    preset, d_from, d_to, dt_start, dt_end, period_label = _resolve_date_range(
        request.args.get("preset", "month"),
        request.args.get("date_from", ""),
        request.args.get("date_to", ""),
    )

    records = []

    if tx_type in ("ALL", "SALE"):
        for s in Sale.query.filter(Sale.sale_date >= dt_start, Sale.sale_date <= dt_end).all():
            records.append(
                {
                    "dt": s.sale_date,
                    "type": "SALE",
                    "ref": s.invoice_number,
                    "party": s.customer.name if s.customer else "Walk-in Customer",
                    "method": s.payment_status,
                    "ext_ref": "",
                    "amount": Decimal(s.total_amount),
                    "status": s.status,
                }
            )

    if tx_type in ("ALL", "PAYMENT", "REPAYMENT"):
        for p in Payment.query.filter(Payment.payment_date >= dt_start, Payment.payment_date <= dt_end).all():
            t = "REPAYMENT" if p.payment_type == "CUSTOMER_CREDIT_PAYMENT" else "PAYMENT"
            if tx_type == "REPAYMENT" and t != "REPAYMENT":
                continue
            if tx_type == "PAYMENT" and t != "PAYMENT":
                continue
            records.append(
                {
                    "dt": p.payment_date,
                    "type": t,
                    "ref": p.payment_number,
                    "party": p.customer.name if p.customer else "Walk-in Customer",
                    "method": p.payment_method,
                    "ext_ref": p.reference_number or "",
                    "amount": Decimal(p.amount),
                    "status": p.status,
                }
            )

    if tx_type in ("ALL", "REFUND"):
        for r in Refund.query.filter(Refund.refund_date >= dt_start, Refund.refund_date <= dt_end).all():
            records.append(
                {
                    "dt": r.refund_date,
                    "type": "REFUND",
                    "ref": r.refund_number,
                    "party": r.customer.name if r.customer else "Walk-in Customer",
                    "method": r.refund_method,
                    "ext_ref": r.reference_number or "",
                    "amount": -Decimal(r.amount),
                    "status": "COMPLETED",
                }
            )

    if tx_type in ("ALL", "PURCHASE"):
        for p in Purchase.query.filter(Purchase.purchase_date >= dt_start, Purchase.purchase_date <= dt_end).all():
            records.append(
                {
                    "dt": p.purchase_date,
                    "type": "PURCHASE",
                    "ref": p.purchase_number,
                    "party": p.supplier.name,
                    "method": p.payment_status,
                    "ext_ref": p.supplier_invoice_number or "",
                    "amount": Decimal(p.total_amount),
                    "status": p.status,
                }
            )

    if tx_type in ("ALL", "SUPPLIER_PAYMENT"):
        for sp in SupplierPayment.query.filter(SupplierPayment.payment_date >= dt_start, SupplierPayment.payment_date <= dt_end).all():
            records.append(
                {
                    "dt": sp.payment_date,
                    "type": "SUPPLIER_PAYMENT",
                    "ref": sp.payment_number,
                    "party": sp.supplier.name,
                    "method": sp.payment_method,
                    "ext_ref": sp.reference_number or "",
                    "amount": Decimal(sp.amount),
                    "status": sp.status,
                }
            )

    if payment_method:
        records = [r for r in records if r["method"] == payment_method]

    if q:
        ql = q.lower()
        records = [
            r
            for r in records
            if ql in r["ref"].lower()
            or ql in r["party"].lower()
            or ql in r["ext_ref"].lower()
        ]

    records.sort(key=lambda x: x["dt"], reverse=True)

    export_fmt = (request.args.get("export") or "").lower()
    if export_fmt in ("csv", "pdf"):
        headers = ["Date & Time", "Type", "Reference #", "Party", "Method", "Ext Ref", "Amount", "Status"]
        rows = [
            [
                r["dt"].strftime("%Y-%m-%d %H:%M"),
                r["type"],
                r["ref"],
                r["party"],
                r["method"],
                r["ext_ref"] or "-",
                f"{r['amount']:.2f}",
                r["status"],
            ]
            for r in records
        ]
        if export_fmt == "csv":
            return _csv_response(f"transactions_report_{d_from}_to_{d_to}.csv", headers, rows)
        pdf_bytes = generate_report_pdf(
            "Centralized Transaction Report",
            period_label,
            [("Total Records", str(len(records)))],
            headers,
            rows,
            current_app.config,
        )
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="transactions_report_{d_from}_to_{d_to}.pdf"'},
        )

    return render_template(
        "reports_transactions.html",
        active_nav="reports",
        report_tab="transactions",
        preset=preset,
        date_from=d_from,
        date_to=d_to,
        period_label=period_label,
        q=q,
        tx_type=tx_type,
        payment_method=payment_method,
        records=records,
    )
