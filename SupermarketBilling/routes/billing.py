from collections import defaultdict
from datetime import datetime, time, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import uuid
from flask import (
    Blueprint,
    Response,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from models import db
from models.customer import Customer, CustomerLedger
from models.payment import Payment
from models.product import Category, Product, StockMovement
from models.sales import Sale, SaleItem
from routes.invoice_pdf import generate_invoice_pdf

billing_bp = Blueprint("billing", __name__, url_prefix="/billing")

TWO_PLACES = Decimal("0.01")
THREE_PLACES = Decimal("0.001")
VALID_METHODS = {"CASH", "UPI", "DEBIT_CARD", "CREDIT_CARD", "CUSTOMER_CREDIT"}


def _q2(val):
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _q3(val):
    return Decimal(val).quantize(THREE_PLACES, rounding=ROUND_HALF_UP)


def _to_decimal(val, field_name):
    try:
        return Decimal(str(val))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"Invalid numeric value for {field_name}.")


def _generate_invoice_number():
    """Generate a unique invoice number like INV-20261208-0001."""
    today_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    prefix = f"INV-{today_str}-"
    existing_count = (
        db.session.query(func.count(Sale.id))
        .filter(Sale.invoice_number.like(f"{prefix}%"))
        .scalar()
        or 0
    )
    seq = existing_count + 1
    while True:
        candidate = f"{prefix}{seq:04d}"
        if not Sale.query.filter_by(invoice_number=candidate).first():
            return candidate
        seq += 1


def _generate_payment_number():
    """Generate a unique payment number like PAY-20261208-0001."""
    today_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    prefix = f"PAY-{today_str}-"
    existing_count = (
        db.session.query(func.count(Payment.id))
        .filter(Payment.payment_number.like(f"{prefix}%"))
        .scalar()
        or 0
    )
    seq = existing_count + 1
    while True:
        candidate = f"{prefix}{seq:04d}"
        if not Payment.query.filter_by(payment_number=candidate).first():
            return candidate
        seq += 1


# ---------------------------------------------------------------------------
# POS Billing Screen & APIs
# ---------------------------------------------------------------------------


@billing_bp.route("/")
def index():
    """Render the POS billing counter screen."""
    customers = (
        Customer.query.filter(Customer.is_active.is_(True))
        .order_by(Customer.name.asc())
        .all()
    )
    categories = (
        Category.query.filter(Category.is_active.is_(True))
        .order_by(Category.name.asc())
        .all()
    )
    return render_template(
        "billing.html",
        active_nav="billing",
        customers=customers,
        categories=categories,
        idempotency_key=uuid.uuid4().hex,
    )


@billing_bp.route("/api/products")
def api_search_products():
    """Fast JSON product lookup by barcode, SKU, name, or category."""
    q = (request.args.get("q") or "").strip()
    category_id = request.args.get("category_id", type=int)

    base_q = Product.query.filter(Product.is_active.is_(True))
    if category_id:
        base_q = base_q.filter(Product.category_id == category_id)

    if not q:
        products = (
            base_q.filter(Product.stock_qty > 0)
            .order_by(Product.name.asc())
            .limit(18)
            .all()
        )
    else:
        exact_barcode = base_q.filter(Product.barcode == q).first()
        if exact_barcode:
            products = [exact_barcode]
        else:
            like_term = f"%{q}%"
            products = (
                base_q.filter(
                    or_(
                        Product.name.ilike(like_term),
                        Product.barcode.ilike(like_term),
                        Product.sku.ilike(like_term),
                    )
                )
                .order_by(Product.name.asc())
                .limit(18)
                .all()
            )

    return jsonify(
        [
            {
                "id": p.id,
                "sku": p.sku,
                "barcode": p.barcode or "",
                "name": p.name,
                "category": p.category.name if p.category else "",
                "unit": p.unit,
                "selling_price": str(_q2(p.selling_price)),
                "tax_rate": str(_q2(p.tax_rate)),
                "stock_qty": str(_q3(p.stock_qty)),
            }
            for p in products
        ]
    )


@billing_bp.route("/api/customers", methods=["POST"])
def api_quick_add_customer():
    """Quickly create a customer from the POS billing screen."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    phone = (data.get("phone") or "").strip() or None
    address = (data.get("address") or "").strip() or None
    email = (data.get("email") or "").strip() or None
    credit_limit_raw = data.get("credit_limit", "0")

    try:
        if not name:
            raise ValueError("Customer name is required.")
        if phone:
            digits = "".join(ch for ch in phone if ch.isdigit())
            if len(digits) < 7 or len(digits) > 15:
                raise ValueError("Phone number must contain between 7 and 15 digits.")
        credit_limit = _q2(_to_decimal(credit_limit_raw, "Credit limit"))
        if credit_limit < 0:
            raise ValueError("Credit limit cannot be negative.")
        if phone and Customer.query.filter_by(phone=phone).first():
            raise ValueError(f"A customer with phone '{phone}' already exists.")

        customer = Customer(
            name=name,
            phone=phone,
            address=address,
            email=email,
            credit_limit=credit_limit,
        )
        db.session.add(customer)
        db.session.commit()
        return jsonify(
            {
                "success": True,
                "customer": {
                    "id": customer.id,
                    "name": customer.name,
                    "phone": customer.phone or "",
                    "credit_limit": str(_q2(customer.credit_limit)),
                    "current_balance": str(_q2(customer.current_balance)),
                },
            }
        )
    except ValueError as err:
        db.session.rollback()
        return jsonify({"success": False, "error": str(err)}), 400
    except SQLAlchemyError as err:
        db.session.rollback()
        return jsonify({"success": False, "error": f"Database error: {err}"}), 500


@billing_bp.route("/checkout", methods=["POST"])
def checkout():
    """Complete a POS sale atomically with Decimal GST, split payments, and stock updates."""
    payload = request.get_json(silent=True) or {}
    raw_items = payload.get("items") or []
    raw_payments = payload.get("payments") or []
    customer_id = payload.get("customer_id")
    bill_discount_raw = payload.get("bill_discount", "0")
    tax_mode = (
        payload.get("tax_mode")
        or ("INCLUSIVE" if current_app.config.get("TAX_INCLUSIVE", True) else "EXCLUSIVE")
    ).upper()
    notes = (payload.get("notes") or "").strip() or None
    idempotency_key = (payload.get("idempotency_key") or "").strip() or None

    try:
        if idempotency_key:
            existing_sale = Sale.query.filter_by(idempotency_key=idempotency_key).first()
            if existing_sale:
                return jsonify(
                    {
                        "success": True,
                        "duplicate_prevented": True,
                        "sale_id": existing_sale.id,
                        "invoice_number": existing_sale.invoice_number,
                        "invoice_url": url_for("billing.view_invoice", sale_id=existing_sale.id),
                        "pdf_url": url_for("billing.download_invoice_pdf", sale_id=existing_sale.id),
                    }
                )

        if not raw_items:
            raise ValueError("Cannot complete billing with an empty cart.")
        if tax_mode not in ("INCLUSIVE", "EXCLUSIVE"):
            raise ValueError("Invalid tax mode.")

        bill_discount = _q2(_to_decimal(bill_discount_raw, "Bill discount"))
        if bill_discount < 0:
            raise ValueError("Bill discount cannot be negative.")

        customer = None
        if customer_id:
            customer = Customer.query.filter_by(id=int(customer_id), is_active=True).first()
            if not customer:
                raise ValueError("Selected customer was not found.")

        # 1. Validate products, stock, and line calculations
        prepared_items = []
        seen_pids = set()
        items_gross_subtotal = Decimal("0.00")
        item_discount_total = Decimal("0.00")
        after_item_disc_total = Decimal("0.00")

        for entry in raw_items:
            pid = int(entry.get("product_id", 0))
            if pid in seen_pids:
                raise ValueError("Duplicate product entry in cart payload.")
            seen_pids.add(pid)

            product = Product.query.filter_by(id=pid, is_active=True).first()
            if not product:
                raise ValueError(f"Product ID {pid} not found or inactive.")

            qty = _q3(_to_decimal(entry.get("quantity"), f"Quantity for {product.name}"))
            if qty <= 0:
                raise ValueError(f"Quantity for '{product.name}' must be greater than 0.")
            if qty > product.stock_qty:
                raise ValueError(
                    f"Insufficient stock for '{product.name}'. Available: {product.stock_qty} {product.unit}, requested: {qty}."
                )

            unit_price = _q2(product.selling_price)
            tax_rate = _q2(product.tax_rate)
            gross_line = _q2(unit_price * qty)
            item_disc = _q2(
                _to_decimal(entry.get("discount", "0"), f"Discount for {product.name}")
            )
            if item_disc < 0 or item_disc > gross_line:
                raise ValueError(
                    f"Item discount for '{product.name}' must be between 0 and {gross_line}."
                )

            after_item_disc = gross_line - item_disc
            items_gross_subtotal += gross_line
            item_discount_total += item_disc
            after_item_disc_total += after_item_disc

            prepared_items.append(
                {
                    "product": product,
                    "qty": qty,
                    "unit_price": unit_price,
                    "tax_rate": tax_rate,
                    "item_disc": item_disc,
                    "after_item_disc": after_item_disc,
                }
            )

        if bill_discount > after_item_disc_total:
            raise ValueError(
                f"Bill discount ({bill_discount}) cannot exceed subtotal after item discounts ({after_item_disc_total})."
            )

        # 2. Distribute bill discount proportionally across items & compute GST
        remaining_bill_disc = bill_discount
        total_tax = Decimal("0.00")
        grand_total = Decimal("0.00")

        for idx, item in enumerate(prepared_items):
            if bill_discount > 0 and after_item_disc_total > 0:
                if idx == len(prepared_items) - 1:
                    share_bill_disc = remaining_bill_disc
                else:
                    share_bill_disc = _q2(
                        bill_discount * item["after_item_disc"] / after_item_disc_total
                    )
                    remaining_bill_disc -= share_bill_disc
            else:
                share_bill_disc = Decimal("0.00")

            net_base = item["after_item_disc"] - share_bill_disc
            rate = item["tax_rate"]

            if tax_mode == "INCLUSIVE":
                taxable_val = _q2(net_base / (Decimal("1") + rate / Decimal("100")))
                tax_amt = net_base - taxable_val
                line_total = net_base
            else:
                tax_amt = _q2(net_base * rate / Decimal("100"))
                line_total = net_base + tax_amt

            item["tax_amount"] = tax_amt
            item["line_total"] = line_total
            total_tax += tax_amt
            grand_total += line_total

        total_discount = item_discount_total + bill_discount

        # 3. Validate payments & split allocation
        if not raw_payments:
            raise ValueError("Please add at least one payment method.")

        parsed_payments = []
        allocated_total = Decimal("0.00")
        credit_amount = Decimal("0.00")
        paid_amount = Decimal("0.00")

        for p_entry in raw_payments:
            method = (p_entry.get("method") or "").strip().upper()
            if method not in VALID_METHODS:
                raise ValueError(f"Unsupported payment method: {method}")

            amt = _q2(_to_decimal(p_entry.get("amount"), f"{method} amount"))
            if amt <= 0:
                raise ValueError(f"Payment amount for {method} must be greater than 0.")

            ref = (p_entry.get("reference") or "").strip() or None
            verified_manually = bool(p_entry.get("verified_manually", False))

            if method == "UPI" and not verified_manually:
                raise ValueError(
                    "UPI payment requires manual verification in the shop's UPI app before completing the bill."
                )

            if method == "CUSTOMER_CREDIT":
                if not customer:
                    raise ValueError(
                        "Customer Credit requires selecting a registered customer."
                    )
                credit_amount += amt
            else:
                paid_amount += amt

            allocated_total += amt
            parsed_payments.append(
                {
                    "method": method,
                    "amount": amt,
                    "reference": ref,
                    "verified_manually": verified_manually,
                }
            )

        if allocated_total != grand_total:
            raise ValueError(
                f"Total payment allocation ({allocated_total}) must exactly match Grand Total ({grand_total})."
            )

        if credit_amount > 0 and customer and customer.credit_limit > 0:
            projected_balance = _q2(customer.current_balance + credit_amount)
            if projected_balance > customer.credit_limit:
                raise ValueError(
                    f"Customer credit limit exceeded. Limit: {customer.credit_limit}, projected balance: {projected_balance}."
                )

        if credit_amount == Decimal("0.00"):
            payment_status = "PAID"
        elif paid_amount == Decimal("0.00"):
            payment_status = "CREDIT"
        else:
            payment_status = "PARTIAL"

        # 4. Persist Sale, SaleItems, StockMovements, Payments, and CustomerLedger atomically
        invoice_number = _generate_invoice_number()
        sale = Sale(
            invoice_number=invoice_number,
            customer_id=customer.id if customer else None,
            subtotal=items_gross_subtotal,
            item_discount_total=item_discount_total,
            bill_discount_amount=bill_discount,
            discount_amount=total_discount,
            tax_amount=total_tax,
            tax_mode=tax_mode,
            total_amount=grand_total,
            paid_amount=paid_amount,
            due_amount=credit_amount,
            payment_status=payment_status,
            status="COMPLETED",
            idempotency_key=idempotency_key,
            notes=notes,
        )
        db.session.add(sale)
        db.session.flush()

        for item in prepared_items:
            prod = item["product"]
            prev_stock = _q3(prod.stock_qty)
            new_stock = _q3(prev_stock - item["qty"])
            prod.stock_qty = new_stock

            sale_item = SaleItem(
                sale_id=sale.id,
                product_id=prod.id,
                product_name_snapshot=prod.name,
                barcode_snapshot=prod.barcode,
                unit_snapshot=prod.unit,
                unit_price=item["unit_price"],
                cost_price_snapshot=_q2(prod.cost_price),
                tax_rate_snapshot=item["tax_rate"],
                quantity=item["qty"],
                discount_amount=item["item_disc"],
                tax_amount=item["tax_amount"],
                line_total=item["line_total"],
            )
            db.session.add(sale_item)

            movement = StockMovement(
                product_id=prod.id,
                movement_type="SALE",
                previous_qty=prev_stock,
                quantity_change=-item["qty"],
                balance_after=new_stock,
                reference_type="sale",
                reference_id=sale.id,
                notes=f"POS Sale {invoice_number}",
            )
            db.session.add(movement)

        for p_row in parsed_payments:
            if p_row["method"] == "CUSTOMER_CREDIT":
                continue
            pay = Payment(
                payment_number=_generate_payment_number(),
                payment_type="SALE_RECEIPT",
                sale_id=sale.id,
                customer_id=customer.id if customer else None,
                amount=p_row["amount"],
                payment_method=p_row["method"],
                reference_number=p_row["reference"],
                verified_manually=p_row["verified_manually"],
                status="ACTIVE",
                notes=f"Payment for {invoice_number}",
            )
            db.session.add(pay)

        if credit_amount > 0 and customer:
            new_cust_bal = _q2(customer.current_balance + credit_amount)
            customer.current_balance = new_cust_bal
            ledger = CustomerLedger(
                customer_id=customer.id,
                entry_type="CREDIT_SALE",
                debit=credit_amount,
                credit=Decimal("0.00"),
                balance_after=new_cust_bal,
                reference_type="sale",
                reference_id=sale.id,
                reference_number=invoice_number,
                notes=f"Credit sale {invoice_number}",
            )
            db.session.add(ledger)

        db.session.commit()
        return jsonify(
            {
                "success": True,
                "sale_id": sale.id,
                "invoice_number": sale.invoice_number,
                "invoice_url": url_for("billing.view_invoice", sale_id=sale.id),
                "pdf_url": url_for("billing.download_invoice_pdf", sale_id=sale.id),
            }
        )

    except ValueError as err:
        db.session.rollback()
        return jsonify({"success": False, "error": str(err)}), 400
    except IntegrityError as err:
        db.session.rollback()
        return jsonify({"success": False, "error": f"Integrity error: {err}"}), 409
    except SQLAlchemyError as err:
        db.session.rollback()
        return jsonify({"success": False, "error": f"Database error: {err}"}), 500


# ---------------------------------------------------------------------------
# Invoice View, PDF Download & Printing
# ---------------------------------------------------------------------------


@billing_bp.route("/invoice/<int:sale_id>")
def view_invoice(sale_id):
    """Display a print-ready HTML invoice with PDF download options."""
    sale = Sale.query.get_or_404(sale_id)
    gst_buckets = defaultdict(lambda: {"taxable": Decimal("0.00"), "tax": Decimal("0.00")})
    for item in sale.items:
        rate = _q2(item.tax_rate_snapshot)
        tax_amt = _q2(item.tax_amount)
        line_total = _q2(item.line_total)
        gst_buckets[rate]["taxable"] += line_total - tax_amt
        gst_buckets[rate]["tax"] += tax_amt

    gst_breakdown = sorted(gst_buckets.items(), key=lambda kv: kv[0])
    payments = sale.payments.order_by(Payment.id.asc()).all()

    return render_template(
        "invoice.html",
        active_nav="billing",
        sale=sale,
        payments=payments,
        gst_breakdown=gst_breakdown,
    )


@billing_bp.route("/invoice/<int:sale_id>/pdf")
def download_invoice_pdf(sale_id):
    """Generate and serve the ReportLab PDF invoice (A4 or 80mm receipt)."""
    sale = Sale.query.get_or_404(sale_id)
    layout = (request.args.get("layout") or "a4").lower()
    if layout not in ("a4", "receipt"):
        layout = "a4"

    pdf_bytes = generate_invoice_pdf(sale, current_app.config, layout=layout)
    disposition = "inline" if request.args.get("inline") == "1" else "attachment"
    filename = f"{sale.invoice_number}_{layout}.pdf"

    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Billing History & Sale Cancellation
# ---------------------------------------------------------------------------


@billing_bp.route("/history")
def history():
    """Searchable, filterable billing history."""
    q = (request.args.get("q") or "").strip()
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()
    payment_method = (request.args.get("payment_method") or "").strip().upper()
    status_filter = (request.args.get("status") or "all").strip().upper()
    page = request.args.get("page", 1, type=int)

    query = Sale.query.outerjoin(Customer)

    if q:
        like_term = f"%{q}%"
        query = query.filter(
            or_(
                Sale.invoice_number.ilike(like_term),
                Customer.name.ilike(like_term),
                Customer.phone.ilike(like_term),
            )
        )

    if date_from:
        try:
            dt_from = datetime.combine(
                datetime.strptime(date_from, "%Y-%m-%d").date(),
                time.min,
                tzinfo=timezone.utc,
            )
            query = query.filter(Sale.sale_date >= dt_from)
        except ValueError:
            flash("Invalid start date format.", "warning")

    if date_to:
        try:
            dt_to = datetime.combine(
                datetime.strptime(date_to, "%Y-%m-%d").date(),
                time.max,
                tzinfo=timezone.utc,
            )
            query = query.filter(Sale.sale_date <= dt_to)
        except ValueError:
            flash("Invalid end date format.", "warning")

    if payment_method:
        if payment_method == "CUSTOMER_CREDIT":
            query = query.filter(Sale.due_amount > 0)
        else:
            query = query.filter(
                Sale.payments.any(Payment.payment_method == payment_method)
            )

    if status_filter in ("COMPLETED", "CANCELLED"):
        query = query.filter(Sale.status == status_filter)

    pagination = query.order_by(Sale.sale_date.desc(), Sale.id.desc()).paginate(
        page=page, per_page=15, error_out=False
    )

    return render_template(
        "billing_history.html",
        active_nav="billing",
        sales=pagination.items,
        pagination=pagination,
        q=q,
        date_from=date_from,
        date_to=date_to,
        payment_method=payment_method,
        status_filter=status_filter,
    )


@billing_bp.route("/history/<int:sale_id>/cancel", methods=["POST"])
def cancel_sale(sale_id):
    """Cancel a completed sale, restore stock, reverse financial entries, and keep invoice."""
    sale = Sale.query.get_or_404(sale_id)
    reason = (request.form.get("reason") or "").strip()

    try:
        if sale.status == "CANCELLED":
            raise ValueError(f"Invoice {sale.invoice_number} is already cancelled.")
        if not reason:
            raise ValueError("Cancellation reason is required.")

        sale.status = "CANCELLED"
        sale.cancelled_at = datetime.now(timezone.utc)
        sale.cancellation_reason = reason

        # Restore stock & log RETURN movements
        for item in sale.items:
            product = Product.query.get(item.product_id)
            if product:
                prev_stock = _q3(product.stock_qty)
                new_stock = _q3(prev_stock + item.quantity)
                product.stock_qty = new_stock
                db.session.add(
                    StockMovement(
                        product_id=product.id,
                        movement_type="RETURN",
                        previous_qty=prev_stock,
                        quantity_change=_q3(item.quantity),
                        balance_after=new_stock,
                        reference_type="sale_cancellation",
                        reference_id=sale.id,
                        notes=f"Cancelled {sale.invoice_number}: {reason}",
                    )
                )

        # Reverse active payments
        for pay in sale.payments.all():
            if pay.status == "ACTIVE":
                pay.status = "REVERSED"
                pay.notes = f"{pay.notes or ''} | Reversed on cancellation: {reason}".strip(
                    " |"
                )

        # Reverse customer credit balance if any
        if sale.due_amount > 0 and sale.customer_id:
            customer = Customer.query.get(sale.customer_id)
            if customer:
                new_bal = _q2(customer.current_balance - sale.due_amount)
                customer.current_balance = new_bal
                db.session.add(
                    CustomerLedger(
                        customer_id=customer.id,
                        entry_type="ADJUSTMENT",
                        debit=Decimal("0.00"),
                        credit=_q2(sale.due_amount),
                        balance_after=new_bal,
                        reference_type="sale_cancellation",
                        reference_id=sale.id,
                        reference_number=sale.invoice_number,
                        notes=f"Reversal for cancelled {sale.invoice_number}: {reason}",
                    )
                )

        db.session.commit()
        flash(
            f"Invoice {sale.invoice_number} cancelled. Stock restored and payment records reversed.",
            "warning",
        )
    except ValueError as err:
        db.session.rollback()
        flash(str(err), "danger")
    except SQLAlchemyError as err:
        db.session.rollback()
        flash(f"Database error while cancelling sale: {err}", "danger")

    return redirect(url_for("billing.history"))
