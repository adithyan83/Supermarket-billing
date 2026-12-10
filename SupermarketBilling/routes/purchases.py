from datetime import datetime, time, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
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
from models.product import Product, StockMovement
from models.purchase import (
    Purchase,
    PurchaseItem,
    Supplier,
    SupplierLedger,
    SupplierPayment,
)
from routes.invoice_pdf import generate_purchase_pdf

purchases_bp = Blueprint("purchases", __name__, url_prefix="/purchases")

TWO_PLACES = Decimal("0.01")
THREE_PLACES = Decimal("0.001")
SUPPLIER_PAY_METHODS = {"CASH", "UPI", "BANK_TRANSFER", "CHEQUE"}


def _q2(val):
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _q3(val):
    return Decimal(val).quantize(THREE_PLACES, rounding=ROUND_HALF_UP)


def _to_decimal(val, field_name):
    try:
        return Decimal(str(val))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"Invalid numeric value for {field_name}.")


def _validate_phone(phone):
    cleaned = (phone or "").strip()
    if not cleaned:
        return None
    if not re.fullmatch(r"[0-9+\-\s()]{7,25}", cleaned):
        raise ValueError("Phone number contains invalid characters.")
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    if len(digits) < 7 or len(digits) > 15:
        raise ValueError("Phone number must contain between 7 and 15 digits.")
    return cleaned


def _validate_email(email):
    cleaned = (email or "").strip()
    if not cleaned:
        return None
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", cleaned):
        raise ValueError("Please enter a valid email address.")
    return cleaned


def _generate_purchase_number():
    today_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    prefix = f"PUR-{today_str}-"
    count = (
        db.session.query(func.count(Purchase.id))
        .filter(Purchase.purchase_number.like(f"{prefix}%"))
        .scalar()
        or 0
    )
    seq = count + 1
    while True:
        candidate = f"{prefix}{seq:04d}"
        if not Purchase.query.filter_by(purchase_number=candidate).first():
            return candidate
        seq += 1


def _generate_spay_number():
    today_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    prefix = f"SPAY-{today_str}-"
    count = (
        db.session.query(func.count(SupplierPayment.id))
        .filter(SupplierPayment.payment_number.like(f"{prefix}%"))
        .scalar()
        or 0
    )
    seq = count + 1
    while True:
        candidate = f"{prefix}{seq:04d}"
        if not SupplierPayment.query.filter_by(payment_number=candidate).first():
            return candidate
        seq += 1


# ---------------------------------------------------------------------------
# Purchase History & Details
# ---------------------------------------------------------------------------


@purchases_bp.route("/")
def index():
    """Searchable, filterable Purchase History."""
    q = (request.args.get("q") or "").strip()
    payment_status = (request.args.get("payment_status") or "all").strip().upper()
    status_filter = (request.args.get("status") or "all").strip().upper()
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()
    page = request.args.get("page", 1, type=int)

    query = Purchase.query.join(Supplier)

    if q:
        like_term = f"%{q}%"
        query = query.filter(
            or_(
                Purchase.purchase_number.ilike(like_term),
                Purchase.supplier_invoice_number.ilike(like_term),
                Supplier.name.ilike(like_term),
            )
        )

    if payment_status in ("PAID", "PARTIAL", "UNPAID"):
        query = query.filter(Purchase.payment_status == payment_status)

    if status_filter in ("COMPLETED", "CANCELLED"):
        query = query.filter(Purchase.status == status_filter)

    if date_from:
        try:
            dt_from = datetime.combine(
                datetime.strptime(date_from, "%Y-%m-%d").date(),
                time.min,
                tzinfo=timezone.utc,
            )
            query = query.filter(Purchase.purchase_date >= dt_from)
        except ValueError:
            flash("Invalid start date format.", "warning")

    if date_to:
        try:
            dt_to = datetime.combine(
                datetime.strptime(date_to, "%Y-%m-%d").date(),
                time.max,
                tzinfo=timezone.utc,
            )
            query = query.filter(Purchase.purchase_date <= dt_to)
        except ValueError:
            flash("Invalid end date format.", "warning")

    pagination = query.order_by(
        Purchase.purchase_date.desc(), Purchase.id.desc()
    ).paginate(page=page, per_page=15, error_out=False)

    return render_template(
        "purchases.html",
        active_nav="purchases",
        purchases=pagination.items,
        pagination=pagination,
        q=q,
        payment_status=payment_status,
        status_filter=status_filter,
        date_from=date_from,
        date_to=date_to,
    )


@purchases_bp.route("/new")
def new_purchase():
    """Render the Purchase Entry screen."""
    suppliers = (
        Supplier.query.filter(Supplier.is_active.is_(True))
        .order_by(Supplier.name.asc())
        .all()
    )
    return render_template(
        "purchase_form.html",
        active_nav="purchases",
        suppliers=suppliers,
        idempotency_key=uuid.uuid4().hex,
    )


@purchases_bp.route("/create", methods=["POST"])
def create_purchase():
    """Atomically record a supplier purchase, stock-in movements, and ledger entries."""
    payload = request.get_json(silent=True) or {}
    supplier_id = payload.get("supplier_id")
    supplier_invoice_number = (
        payload.get("supplier_invoice_number") or ""
    ).strip() or None
    bill_discount_raw = payload.get("discount_amount", "0")
    paid_amount_raw = payload.get("paid_amount", "0")
    payment_method = (payload.get("payment_method") or "CASH").strip().upper()
    payment_ref = (payload.get("payment_reference") or "").strip() or None
    notes = (payload.get("notes") or "").strip() or None
    idempotency_key = (payload.get("idempotency_key") or "").strip() or None
    raw_items = payload.get("items") or []

    try:
        if idempotency_key:
            existing = Purchase.query.filter_by(
                idempotency_key=idempotency_key
            ).first()
            if existing:
                return jsonify(
                    {
                        "success": True,
                        "duplicate_prevented": True,
                        "purchase_id": existing.id,
                        "purchase_number": existing.purchase_number,
                        "redirect_url": url_for(
                            "purchases.detail", purchase_id=existing.id
                        ),
                    }
                )

        if not supplier_id:
            raise ValueError("Please select a supplier.")
        supplier = Supplier.query.filter_by(
            id=int(supplier_id), is_active=True
        ).first()
        if not supplier:
            raise ValueError("Selected supplier was not found.")

        if not raw_items:
            raise ValueError("Please add at least one product to the purchase.")

        bill_discount = _q2(_to_decimal(bill_discount_raw, "Purchase discount"))
        if bill_discount < 0:
            raise ValueError("Purchase discount cannot be negative.")

        paid_amount = _q2(_to_decimal(paid_amount_raw, "Initial paid amount"))
        if paid_amount < 0:
            raise ValueError("Initial paid amount cannot be negative.")
        if paid_amount > 0 and payment_method not in SUPPLIER_PAY_METHODS:
            raise ValueError("Invalid payment method.")

        prepared_items = []
        seen_pids = set()
        subtotal = Decimal("0.00")
        item_disc_total = Decimal("0.00")
        total_tax = Decimal("0.00")

        for entry in raw_items:
            pid = int(entry.get("product_id", 0))
            if pid in seen_pids:
                raise ValueError("Duplicate product in purchase items.")
            seen_pids.add(pid)

            product = Product.query.filter_by(id=pid, is_active=True).first()
            if not product:
                raise ValueError(f"Product ID {pid} not found or inactive.")

            qty = _q3(_to_decimal(entry.get("quantity"), f"Quantity for {product.name}"))
            if qty <= 0:
                raise ValueError(f"Quantity for '{product.name}' must be greater than 0.")

            unit_cost = _q2(
                _to_decimal(entry.get("unit_cost"), f"Purchase price for {product.name}")
            )
            if unit_cost < 0:
                raise ValueError(
                    f"Purchase price for '{product.name}' cannot be negative."
                )

            tax_rate = _q2(
                _to_decimal(entry.get("tax_rate", "0"), f"GST % for {product.name}")
            )
            if tax_rate < 0 or tax_rate > Decimal("100"):
                raise ValueError(
                    f"GST percentage for '{product.name}' must be between 0 and 100."
                )

            item_disc = _q2(
                _to_decimal(entry.get("discount", "0"), f"Discount for {product.name}")
            )
            gross = _q2(unit_cost * qty)
            if item_disc < 0 or item_disc > gross:
                raise ValueError(
                    f"Discount for '{product.name}' must be between 0 and {gross}."
                )

            taxable = gross - item_disc
            tax_amt = _q2(taxable * tax_rate / Decimal("100"))
            line_total = taxable + tax_amt

            subtotal += gross
            item_disc_total += item_disc
            total_tax += tax_amt

            prepared_items.append(
                {
                    "product": product,
                    "qty": qty,
                    "unit_cost": unit_cost,
                    "tax_rate": tax_rate,
                    "item_disc": item_disc,
                    "tax_amt": tax_amt,
                    "line_total": line_total,
                    "update_cost_price": bool(entry.get("update_cost_price", False)),
                }
            )

        total_before_bill_disc = sum(
            (i["line_total"] for i in prepared_items), Decimal("0.00")
        )
        if bill_discount > total_before_bill_disc:
            raise ValueError("Purchase discount cannot exceed total item amount.")

        grand_total = _q2(total_before_bill_disc - bill_discount)
        total_discount = _q2(item_disc_total + bill_discount)

        if paid_amount > grand_total:
            raise ValueError(
                f"Initial paid amount ({paid_amount}) cannot exceed Grand Total ({grand_total})."
            )

        due_amount = _q2(grand_total - paid_amount)
        if due_amount == Decimal("0.00"):
            payment_status = "PAID"
        elif paid_amount == Decimal("0.00"):
            payment_status = "UNPAID"
        else:
            payment_status = "PARTIAL"

        purchase_number = _generate_purchase_number()
        purchase = Purchase(
            purchase_number=purchase_number,
            supplier_id=supplier.id,
            supplier_invoice_number=supplier_invoice_number,
            subtotal=subtotal,
            discount_amount=total_discount,
            tax_amount=total_tax,
            total_amount=grand_total,
            paid_amount=paid_amount,
            due_amount=due_amount,
            payment_status=payment_status,
            status="COMPLETED",
            idempotency_key=idempotency_key,
            notes=notes,
        )
        db.session.add(purchase)
        db.session.flush()

        for item in prepared_items:
            prod = item["product"]
            prev_stock = _q3(prod.stock_qty)
            new_stock = _q3(prev_stock + item["qty"])
            prod.stock_qty = new_stock
            if item["update_cost_price"]:
                prod.cost_price = item["unit_cost"]

            db.session.add(
                PurchaseItem(
                    purchase_id=purchase.id,
                    product_id=prod.id,
                    product_name_snapshot=prod.name,
                    unit_snapshot=prod.unit,
                    unit_cost=item["unit_cost"],
                    tax_rate_snapshot=item["tax_rate"],
                    discount_amount=item["item_disc"],
                    tax_amount=item["tax_amt"],
                    quantity=item["qty"],
                    line_total=item["line_total"],
                )
            )
            db.session.add(
                StockMovement(
                    product_id=prod.id,
                    movement_type="PURCHASE",
                    previous_qty=prev_stock,
                    quantity_change=item["qty"],
                    balance_after=new_stock,
                    reference_type="purchase",
                    reference_id=purchase.id,
                    notes=f"Purchase {purchase_number} from {supplier.name}",
                )
            )

        # Ledger entry for the purchase (increases amount owed to supplier)
        bal_after_purchase = _q2(supplier.current_balance + grand_total)
        supplier.current_balance = bal_after_purchase
        db.session.add(
            SupplierLedger(
                supplier_id=supplier.id,
                entry_type="PURCHASE",
                debit=Decimal("0.00"),
                credit=grand_total,
                balance_after=bal_after_purchase,
                reference_type="purchase",
                reference_id=purchase.id,
                reference_number=purchase_number,
                notes=f"Purchase {purchase_number}"
                + (
                    f" (Inv: {supplier_invoice_number})"
                    if supplier_invoice_number
                    else ""
                ),
            )
        )

        # Optional initial supplier payment (decreases amount owed)
        if paid_amount > 0:
            spay_num = _generate_spay_number()
            spay = SupplierPayment(
                payment_number=spay_num,
                supplier_id=supplier.id,
                purchase_id=purchase.id,
                payment_method=payment_method,
                amount=paid_amount,
                reference_number=payment_ref,
                status="ACTIVE",
                notes=f"Initial payment for {purchase_number}",
            )
            db.session.add(spay)
            db.session.flush()

            bal_after_pay = _q2(supplier.current_balance - paid_amount)
            supplier.current_balance = bal_after_pay
            db.session.add(
                SupplierLedger(
                    supplier_id=supplier.id,
                    entry_type="PAYMENT",
                    debit=paid_amount,
                    credit=Decimal("0.00"),
                    balance_after=bal_after_pay,
                    reference_type="supplier_payment",
                    reference_id=spay.id,
                    reference_number=spay_num,
                    notes=f"Payment for {purchase_number} ({payment_method.replace('_', ' ')})",
                )
            )

        db.session.commit()
        return jsonify(
            {
                "success": True,
                "purchase_id": purchase.id,
                "purchase_number": purchase.purchase_number,
                "redirect_url": url_for("purchases.detail", purchase_id=purchase.id),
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


@purchases_bp.route("/<int:purchase_id>")
def detail(purchase_id):
    """Display full purchase details, payment history, and balance."""
    purchase = Purchase.query.get_or_404(purchase_id)
    payments = purchase.supplier_payments.order_by(
        SupplierPayment.payment_date.desc()
    ).all()
    return render_template(
        "purchase_detail.html",
        active_nav="purchases",
        purchase=purchase,
        payments=payments,
        idempotency_key=uuid.uuid4().hex,
    )


@purchases_bp.route("/<int:purchase_id>/pdf")
def purchase_pdf(purchase_id):
    """Download ReportLab PDF purchase report."""
    purchase = Purchase.query.get_or_404(purchase_id)
    pdf_bytes = generate_purchase_pdf(purchase, current_app.config)
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{purchase.purchase_number}.pdf"'
        },
    )


@purchases_bp.route("/<int:purchase_id>/cancel", methods=["POST"])
def cancel_purchase(purchase_id):
    """Cancel a purchase, reverse stock if available, and adjust supplier ledger."""
    purchase = Purchase.query.get_or_404(purchase_id)
    reason = (request.form.get("reason") or "").strip()

    try:
        if purchase.status == "CANCELLED":
            raise ValueError(f"Purchase {purchase.purchase_number} is already cancelled.")
        if not reason:
            raise ValueError("Cancellation reason is required.")

        # Verify stock can be reversed without going negative
        for item in purchase.items:
            prod = db.session.get(Product, item.product_id)
            if prod and prod.stock_qty < item.quantity:
                raise ValueError(
                    f"Cannot cancel purchase: '{prod.name}' only has {prod.stock_qty} {prod.unit} in stock, "
                    f"but {item.quantity} must be reversed."
                )

        purchase.status = "CANCELLED"
        purchase.cancelled_at = datetime.now(timezone.utc)
        purchase.cancellation_reason = reason

        for item in purchase.items:
            prod = db.session.get(Product, item.product_id)
            if prod:
                prev_stock = _q3(prod.stock_qty)
                new_stock = _q3(prev_stock - item.quantity)
                prod.stock_qty = new_stock
                db.session.add(
                    StockMovement(
                        product_id=prod.id,
                        movement_type="ADJUSTMENT",
                        previous_qty=prev_stock,
                        quantity_change=-_q3(item.quantity),
                        balance_after=new_stock,
                        reference_type="purchase_cancellation",
                        reference_id=purchase.id,
                        notes=f"Cancelled purchase {purchase.purchase_number}: {reason}",
                    )
                )

        # Reverse active supplier payments linked to this purchase
        for spay in purchase.supplier_payments.all():
            if spay.status == "ACTIVE":
                spay.status = "REVERSED"
                spay.notes = (
                    f"{spay.notes or ''} | Reversed on cancellation: {reason}".strip(
                        " |"
                    )
                )

        # Reverse remaining unpaid balance owed on this purchase
        supplier = db.session.get(Supplier, purchase.supplier_id)
        if supplier and purchase.due_amount > 0:
            reversal = min(_q2(supplier.current_balance), _q2(purchase.due_amount))
            if reversal > 0:
                new_bal = _q2(supplier.current_balance - reversal)
                supplier.current_balance = new_bal
                db.session.add(
                    SupplierLedger(
                        supplier_id=supplier.id,
                        entry_type="ADJUSTMENT",
                        debit=reversal,
                        credit=Decimal("0.00"),
                        balance_after=new_bal,
                        reference_type="purchase_cancellation",
                        reference_id=purchase.id,
                        reference_number=purchase.purchase_number,
                        notes=f"Cancelled purchase {purchase.purchase_number}: {reason}",
                    )
                )

        db.session.commit()
        flash(
            f"Purchase {purchase.purchase_number} cancelled. Stock reversed and supplier ledger updated.",
            "warning",
        )
    except ValueError as err:
        db.session.rollback()
        flash(str(err), "danger")
    except SQLAlchemyError as err:
        db.session.rollback()
        flash(f"Database error while cancelling purchase: {err}", "danger")

    return redirect(url_for("purchases.detail", purchase_id=purchase.id))


# ---------------------------------------------------------------------------
# Supplier Management
# ---------------------------------------------------------------------------


@purchases_bp.route("/suppliers")
def suppliers():
    """Searchable, paginated supplier directory."""
    q = (request.args.get("q") or "").strip()
    page = request.args.get("page", 1, type=int)

    query = Supplier.query.filter(Supplier.is_active.is_(True))
    if q:
        like_term = f"%{q}%"
        filters = [
            Supplier.name.ilike(like_term),
            Supplier.phone.ilike(like_term),
            Supplier.contact_person.ilike(like_term),
        ]
        if q.isdigit():
            filters.append(Supplier.id == int(q))
        query = query.filter(or_(*filters))

    pagination = query.order_by(
        Supplier.current_balance.desc(), Supplier.name.asc()
    ).paginate(page=page, per_page=15, error_out=False)

    purchase_totals = dict(
        db.session.query(
            Purchase.supplier_id,
            func.coalesce(func.sum(Purchase.total_amount), Decimal("0.00")),
        )
        .filter(Purchase.status == "COMPLETED")
        .group_by(Purchase.supplier_id)
        .all()
    )

    return render_template(
        "suppliers.html",
        active_nav="purchases",
        suppliers=pagination.items,
        pagination=pagination,
        purchase_totals=purchase_totals,
        q=q,
    )


@purchases_bp.route("/suppliers/add", methods=["GET", "POST"])
def add_supplier():
    """Register a new supplier."""
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        contact_person = (request.form.get("contact_person") or "").strip() or None
        address = (request.form.get("address") or "").strip() or None
        gst_number = (request.form.get("gst_number") or "").strip() or None
        notes = (request.form.get("notes") or "").strip() or None

        try:
            if not name:
                raise ValueError("Supplier / business name is required.")
            phone = _validate_phone(request.form.get("phone"))
            email = _validate_email(request.form.get("email"))

            if phone and Supplier.query.filter_by(phone=phone).first():
                raise ValueError(f"A supplier with phone '{phone}' already exists.")
            if Supplier.query.filter(func.lower(Supplier.name) == name.lower()).first():
                raise ValueError(f"A supplier named '{name}' already exists.")

            supplier = Supplier(
                name=name,
                contact_person=contact_person,
                phone=phone,
                email=email,
                address=address,
                gst_number=gst_number,
                notes=notes,
            )
            db.session.add(supplier)
            db.session.commit()
            flash(f"Supplier '{supplier.name}' added successfully.", "success")
            return redirect(url_for("purchases.supplier_profile", supplier_id=supplier.id))
        except ValueError as err:
            db.session.rollback()
            flash(str(err), "danger")
        except IntegrityError:
            db.session.rollback()
            flash("A supplier with this phone number already exists.", "danger")
        except SQLAlchemyError as err:
            db.session.rollback()
            flash(f"Database error: {err}", "danger")

        return render_template(
            "supplier_form.html",
            active_nav="purchases",
            mode="add",
            supplier=None,
            form_data=request.form,
        )

    return render_template(
        "supplier_form.html",
        active_nav="purchases",
        mode="add",
        supplier=None,
        form_data={},
    )


@purchases_bp.route("/suppliers/<int:supplier_id>/edit", methods=["GET", "POST"])
def edit_supplier(supplier_id):
    """Edit an existing supplier."""
    supplier = Supplier.query.filter_by(id=supplier_id, is_active=True).first_or_404()

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        contact_person = (request.form.get("contact_person") or "").strip() or None
        address = (request.form.get("address") or "").strip() or None
        gst_number = (request.form.get("gst_number") or "").strip() or None
        notes = (request.form.get("notes") or "").strip() or None

        try:
            if not name:
                raise ValueError("Supplier / business name is required.")
            phone = _validate_phone(request.form.get("phone"))
            email = _validate_email(request.form.get("email"))

            if phone:
                dup_phone = Supplier.query.filter(
                    Supplier.phone == phone, Supplier.id != supplier.id
                ).first()
                if dup_phone:
                    raise ValueError(
                        f"Phone '{phone}' is already assigned to '{dup_phone.name}'."
                    )

            supplier.name = name
            supplier.contact_person = contact_person
            supplier.phone = phone
            supplier.email = email
            supplier.address = address
            supplier.gst_number = gst_number
            supplier.notes = notes
            db.session.commit()
            flash(f"Supplier '{supplier.name}' updated.", "success")
            return redirect(url_for("purchases.supplier_profile", supplier_id=supplier.id))
        except ValueError as err:
            db.session.rollback()
            flash(str(err), "danger")
        except IntegrityError:
            db.session.rollback()
            flash("Phone number is already assigned to another supplier.", "danger")
        except SQLAlchemyError as err:
            db.session.rollback()
            flash(f"Database error: {err}", "danger")

        return render_template(
            "supplier_form.html",
            active_nav="purchases",
            mode="edit",
            supplier=supplier,
            form_data=request.form,
        )

    return render_template(
        "supplier_form.html",
        active_nav="purchases",
        mode="edit",
        supplier=supplier,
        form_data={},
    )


@purchases_bp.route("/suppliers/<int:supplier_id>")
def supplier_profile(supplier_id):
    """View supplier profile, ledger, purchase history, and payment history."""
    supplier = Supplier.query.filter_by(id=supplier_id, is_active=True).first_or_404()
    purchases = (
        Purchase.query.filter_by(supplier_id=supplier.id)
        .order_by(Purchase.purchase_date.desc(), Purchase.id.desc())
        .all()
    )
    payments = (
        SupplierPayment.query.filter_by(supplier_id=supplier.id)
        .order_by(SupplierPayment.payment_date.desc(), SupplierPayment.id.desc())
        .all()
    )
    ledger_entries = (
        SupplierLedger.query.filter_by(supplier_id=supplier.id)
        .order_by(SupplierLedger.created_at.desc(), SupplierLedger.id.desc())
        .all()
    )
    total_purchased = sum(
        (Decimal(p.total_amount) for p in purchases if p.status == "COMPLETED"),
        Decimal("0.00"),
    )

    return render_template(
        "supplier_profile.html",
        active_nav="purchases",
        supplier=supplier,
        purchases=purchases,
        payments=payments,
        ledger_entries=ledger_entries,
        total_purchased=_q2(total_purchased),
    )


# ---------------------------------------------------------------------------
# Supplier Payments
# ---------------------------------------------------------------------------


@purchases_bp.route("/payments", methods=["GET", "POST"])
def supplier_payments():
    """Record full or partial supplier payments and view payment history."""
    selected_supplier_id = request.args.get("supplier_id", type=int)
    selected_purchase_id = request.args.get("purchase_id", type=int)

    if request.method == "POST":
        supplier_id = request.form.get("supplier_id", type=int)
        purchase_id = request.form.get("purchase_id", type=int) or None
        method = (request.form.get("payment_method") or "").strip().upper()
        amount_raw = (request.form.get("amount") or "").strip()
        reference = (request.form.get("reference_number") or "").strip() or None
        notes = (request.form.get("notes") or "").strip() or None
        idempotency_key = (request.form.get("idempotency_key") or "").strip() or None

        try:
            if idempotency_key:
                existing = SupplierPayment.query.filter_by(
                    idempotency_key=idempotency_key
                ).first()
                if existing:
                    flash(
                        f"Duplicate supplier payment ignored. Payment #{existing.payment_number} already recorded.",
                        "info",
                    )
                    return redirect(url_for("purchases.supplier_payments"))

            if not supplier_id:
                raise ValueError("Please select a supplier.")
            supplier = Supplier.query.filter_by(
                id=supplier_id, is_active=True
            ).first()
            if not supplier:
                raise ValueError("Selected supplier was not found.")

            if method not in SUPPLIER_PAY_METHODS:
                raise ValueError("Please select a valid payment method.")

            amount = _q2(_to_decimal(amount_raw, "Payment amount"))
            if amount <= Decimal("0.00"):
                raise ValueError("Payment amount must be greater than 0.")

            purchase = None
            if purchase_id:
                purchase = Purchase.query.filter_by(
                    id=purchase_id, supplier_id=supplier.id, status="COMPLETED"
                ).first()
                if not purchase:
                    raise ValueError("Selected purchase was not found for this supplier.")
                if amount > purchase.due_amount:
                    raise ValueError(
                        f"Payment amount ({amount}) cannot exceed purchase due amount ({purchase.due_amount})."
                    )

            if amount > supplier.current_balance:
                raise ValueError(
                    f"Payment amount ({amount}) cannot exceed supplier outstanding balance ({supplier.current_balance})."
                )

            spay_num = _generate_spay_number()
            spay = SupplierPayment(
                payment_number=spay_num,
                supplier_id=supplier.id,
                purchase_id=purchase.id if purchase else None,
                payment_method=method,
                amount=amount,
                reference_number=reference,
                status="ACTIVE",
                idempotency_key=idempotency_key,
                notes=notes or f"Payment to {supplier.name}",
            )
            db.session.add(spay)
            db.session.flush()

            if purchase:
                purchase.paid_amount = _q2(purchase.paid_amount + amount)
                purchase.due_amount = _q2(purchase.due_amount - amount)
                purchase.payment_status = (
                    "PAID" if purchase.due_amount == Decimal("0.00") else "PARTIAL"
                )

            new_bal = _q2(supplier.current_balance - amount)
            supplier.current_balance = new_bal
            db.session.add(
                SupplierLedger(
                    supplier_id=supplier.id,
                    entry_type="PAYMENT",
                    debit=amount,
                    credit=Decimal("0.00"),
                    balance_after=new_bal,
                    reference_type="supplier_payment",
                    reference_id=spay.id,
                    reference_number=spay_num,
                    notes=notes
                    or (
                        f"Payment for {purchase.purchase_number}"
                        if purchase
                        else f"Supplier payment ({method.replace('_', ' ')})"
                    ),
                )
            )

            db.session.commit()
            flash(
                f"Supplier payment {spay_num} of {amount} recorded for '{supplier.name}'.",
                "success",
            )
            if purchase:
                return redirect(url_for("purchases.detail", purchase_id=purchase.id))
            return redirect(url_for("purchases.supplier_payments"))
        except ValueError as err:
            db.session.rollback()
            flash(str(err), "danger")
            selected_supplier_id = supplier_id
            selected_purchase_id = purchase_id
        except IntegrityError:
            db.session.rollback()
            flash("Duplicate supplier payment submission detected.", "warning")
        except SQLAlchemyError as err:
            db.session.rollback()
            flash(f"Database error: {err}", "danger")

    suppliers_with_due = (
        Supplier.query.filter(Supplier.is_active.is_(True), Supplier.current_balance > 0)
        .order_by(Supplier.current_balance.desc(), Supplier.name.asc())
        .all()
    )
    unpaid_purchases = (
        Purchase.query.filter(
            Purchase.status == "COMPLETED", Purchase.due_amount > 0
        )
        .order_by(Purchase.purchase_date.desc())
        .all()
    )
    recent_payments = (
        SupplierPayment.query.order_by(
            SupplierPayment.payment_date.desc(), SupplierPayment.id.desc()
        )
        .limit(30)
        .all()
    )

    return render_template(
        "supplier_payments.html",
        active_nav="purchases",
        suppliers_with_due=suppliers_with_due,
        unpaid_purchases=unpaid_purchases,
        recent_payments=recent_payments,
        selected_supplier_id=selected_supplier_id,
        selected_purchase_id=selected_purchase_id,
        idempotency_key=uuid.uuid4().hex,
    )
