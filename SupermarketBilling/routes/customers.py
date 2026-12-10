from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
import uuid
from flask import (
    Blueprint,
    Response,
    current_app,
    flash,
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
from models.sales import Sale
from routes.invoice_pdf import generate_repayment_receipt_pdf

customers_bp = Blueprint("customers", __name__, url_prefix="/customers")

TWO_PLACES = Decimal("0.01")
REPAYMENT_METHODS = {"CASH", "UPI", "DEBIT_CARD", "CREDIT_CARD"}


def _q2(val):
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _validate_phone(phone):
    """Validate optional phone number (7-15 digits)."""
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
    """Validate optional email address."""
    cleaned = (email or "").strip()
    if not cleaned:
        return None
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", cleaned):
        raise ValueError("Please enter a valid email address.")
    return cleaned


def _parse_decimal(raw, field_name, min_val=Decimal("0.00")):
    text_val = (raw or "").strip()
    if not text_val:
        raise ValueError(f"{field_name} is required.")
    try:
        dec = _q2(Decimal(text_val))
    except InvalidOperation:
        raise ValueError(f"{field_name} must be a valid number.")
    if dec < min_val:
        raise ValueError(f"{field_name} cannot be less than {min_val}.")
    return dec


def _generate_repayment_number():
    """Generate a unique payment receipt number PAY-YYYYMMDD-XXXX."""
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
# Customer Directory, Add & Edit
# ---------------------------------------------------------------------------


@customers_bp.route("/")
def index():
    """Searchable, paginated customer directory with credit balance summary."""
    q = (request.args.get("q") or "").strip()
    credit_filter = (request.args.get("credit") or "all").strip().lower()
    page = request.args.get("page", 1, type=int)

    query = Customer.query.filter(Customer.is_active.is_(True))

    if q:
        like_term = f"%{q}%"
        filters = [
            Customer.name.ilike(like_term),
            Customer.phone.ilike(like_term),
        ]
        if q.isdigit():
            filters.append(Customer.id == int(q))
        query = query.filter(or_(*filters))

    if credit_filter == "with_balance":
        query = query.filter(Customer.current_balance > 0)
    elif credit_filter == "clear":
        query = query.filter(Customer.current_balance == 0)

    pagination = query.order_by(
        Customer.current_balance.desc(), Customer.name.asc()
    ).paginate(page=page, per_page=15, error_out=False)

    total_customers = (
        db.session.query(func.count(Customer.id))
        .filter(Customer.is_active.is_(True))
        .scalar()
        or 0
    )
    customers_with_balance = (
        db.session.query(func.count(Customer.id))
        .filter(Customer.is_active.is_(True), Customer.current_balance > 0)
        .scalar()
        or 0
    )
    total_outstanding = (
        db.session.query(
            func.coalesce(func.sum(Customer.current_balance), Decimal("0.00"))
        )
        .filter(Customer.is_active.is_(True), Customer.current_balance > 0)
        .scalar()
    )

    return render_template(
        "customers.html",
        active_nav="customers",
        customers=pagination.items,
        pagination=pagination,
        q=q,
        credit_filter=credit_filter,
        summary={
            "total_customers": total_customers,
            "customers_with_balance": customers_with_balance,
            "total_outstanding": _q2(total_outstanding or 0),
        },
    )


@customers_bp.route("/add", methods=["GET", "POST"])
def add_customer():
    """Register a new customer."""
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        address = (request.form.get("address") or "").strip() or None

        try:
            if not name:
                raise ValueError("Full name is required.")
            phone = _validate_phone(request.form.get("phone"))
            email = _validate_email(request.form.get("email"))
            credit_limit = _parse_decimal(
                request.form.get("credit_limit", "0"), "Credit limit", Decimal("0.00")
            )

            if phone:
                dup = Customer.query.filter_by(phone=phone).first()
                if dup:
                    raise ValueError(
                        f"A customer with phone '{phone}' already exists ({dup.name})."
                    )

            customer = Customer(
                name=name,
                phone=phone,
                email=email,
                address=address,
                credit_limit=credit_limit,
            )
            db.session.add(customer)
            db.session.commit()
            flash(f"Customer '{customer.name}' registered successfully.", "success")
            return redirect(url_for("customers.profile", customer_id=customer.id))
        except ValueError as err:
            db.session.rollback()
            flash(str(err), "danger")
        except IntegrityError:
            db.session.rollback()
            flash("A customer with this phone number already exists.", "danger")
        except SQLAlchemyError as err:
            db.session.rollback()
            flash(f"Database error: {err}", "danger")

        return render_template(
            "customer_form.html",
            active_nav="customers",
            mode="add",
            customer=None,
            form_data=request.form,
        )

    return render_template(
        "customer_form.html",
        active_nav="customers",
        mode="add",
        customer=None,
        form_data={},
    )


@customers_bp.route("/<int:customer_id>/edit", methods=["GET", "POST"])
def edit_customer(customer_id):
    """Edit existing customer details."""
    customer = Customer.query.filter_by(id=customer_id, is_active=True).first_or_404()

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        address = (request.form.get("address") or "").strip() or None

        try:
            if not name:
                raise ValueError("Full name is required.")
            phone = _validate_phone(request.form.get("phone"))
            email = _validate_email(request.form.get("email"))
            credit_limit = _parse_decimal(
                request.form.get("credit_limit", "0"), "Credit limit", Decimal("0.00")
            )

            if phone:
                dup = Customer.query.filter(
                    Customer.phone == phone, Customer.id != customer.id
                ).first()
                if dup:
                    raise ValueError(
                        f"Phone '{phone}' is already assigned to '{dup.name}'."
                    )

            customer.name = name
            customer.phone = phone
            customer.email = email
            customer.address = address
            customer.credit_limit = credit_limit
            db.session.commit()
            flash(f"Customer '{customer.name}' updated successfully.", "success")
            return redirect(url_for("customers.profile", customer_id=customer.id))
        except ValueError as err:
            db.session.rollback()
            flash(str(err), "danger")
        except IntegrityError:
            db.session.rollback()
            flash("Phone number is already assigned to another customer.", "danger")
        except SQLAlchemyError as err:
            db.session.rollback()
            flash(f"Database error: {err}", "danger")

        return render_template(
            "customer_form.html",
            active_nav="customers",
            mode="edit",
            customer=customer,
            form_data=request.form,
        )

    return render_template(
        "customer_form.html",
        active_nav="customers",
        mode="edit",
        customer=customer,
        form_data={},
    )


# ---------------------------------------------------------------------------
# Customer Profile, Ledger, Purchase History & Payment History
# ---------------------------------------------------------------------------


@customers_bp.route("/<int:customer_id>")
def profile(customer_id):
    """View individual customer profile, ledger, purchases, and payments."""
    customer = Customer.query.filter_by(id=customer_id, is_active=True).first_or_404()

    ledger_entries = (
        CustomerLedger.query.filter_by(customer_id=customer.id)
        .order_by(CustomerLedger.created_at.desc(), CustomerLedger.id.desc())
        .all()
    )
    purchases = (
        Sale.query.filter_by(customer_id=customer.id)
        .order_by(Sale.sale_date.desc(), Sale.id.desc())
        .all()
    )
    payments = (
        Payment.query.filter_by(customer_id=customer.id)
        .order_by(Payment.payment_date.desc(), Payment.id.desc())
        .all()
    )

    return render_template(
        "customer_profile.html",
        active_nav="customers",
        customer=customer,
        ledger_entries=ledger_entries,
        purchases=purchases,
        payments=payments,
    )


# ---------------------------------------------------------------------------
# Credit Repayment Interface & Receipt
# ---------------------------------------------------------------------------


@customers_bp.route("/repayments", methods=["GET", "POST"])
def repayments():
    """Dedicated credit repayment interface and recent repayment history."""
    selected_customer_id = request.args.get("customer_id", type=int)
    q = (request.args.get("q") or "").strip()

    if request.method == "POST":
        customer_id = request.form.get("customer_id", type=int)
        method = (request.form.get("payment_method") or "").strip().upper()
        reference = (request.form.get("reference_number") or "").strip() or None
        notes = (request.form.get("notes") or "").strip() or None
        verified_manually = request.form.get("verified_manually") == "on"
        idempotency_key = (request.form.get("idempotency_key") or "").strip() or None

        try:
            if idempotency_key:
                existing_pay = Payment.query.filter_by(
                    idempotency_key=idempotency_key
                ).first()
                if existing_pay:
                    flash(
                        f"Duplicate submission prevented. Receipt #{existing_pay.payment_number} was already recorded.",
                        "info",
                    )
                    return redirect(
                        url_for("customers.repayment_receipt", payment_id=existing_pay.id)
                    )

            if not customer_id:
                raise ValueError("Please select a customer.")
            customer = Customer.query.filter_by(
                id=customer_id, is_active=True
            ).first()
            if not customer:
                raise ValueError("Selected customer was not found.")

            amount = _parse_decimal(
                request.form.get("amount"), "Repayment amount", Decimal("0.01")
            )
            if method not in REPAYMENT_METHODS:
                raise ValueError("Please select a valid payment method.")
            if method == "UPI" and not verified_manually:
                raise ValueError(
                    "UPI repayment requires manual verification in the shop's UPI app."
                )

            current_bal = _q2(customer.current_balance)
            if current_bal <= Decimal("0.00"):
                raise ValueError(
                    f"'{customer.name}' has no outstanding credit balance."
                )
            if amount > current_bal:
                raise ValueError(
                    f"Repayment amount ({amount}) cannot exceed outstanding balance ({current_bal})."
                )

            new_balance = _q2(current_bal - amount)
            payment_number = _generate_repayment_number()

            payment = Payment(
                payment_number=payment_number,
                payment_type="CUSTOMER_CREDIT_PAYMENT",
                customer_id=customer.id,
                amount=amount,
                payment_method=method,
                reference_number=reference,
                verified_manually=verified_manually,
                status="ACTIVE",
                idempotency_key=idempotency_key,
                notes=notes or f"Credit repayment from {customer.name}",
            )
            db.session.add(payment)
            db.session.flush()

            customer.current_balance = new_balance
            ledger = CustomerLedger(
                customer_id=customer.id,
                entry_type="PAYMENT",
                debit=Decimal("0.00"),
                credit=amount,
                balance_after=new_balance,
                reference_type="payment",
                reference_id=payment.id,
                reference_number=payment_number,
                notes=notes or f"Credit repayment ({method.replace('_', ' ')})",
            )
            db.session.add(ledger)
            db.session.commit()

            flash(
                f"Repayment of {amount} recorded for '{customer.name}'. Receipt #{payment_number}.",
                "success",
            )
            return redirect(
                url_for("customers.repayment_receipt", payment_id=payment.id)
            )
        except ValueError as err:
            db.session.rollback()
            flash(str(err), "danger")
            selected_customer_id = customer_id
        except SQLAlchemyError as err:
            db.session.rollback()
            flash(f"Database error during repayment: {err}", "danger")
            selected_customer_id = customer_id

    cust_query = Customer.query.filter(
        Customer.is_active.is_(True), Customer.current_balance > 0
    )
    if q:
        like_term = f"%{q}%"
        filters = [Customer.name.ilike(like_term), Customer.phone.ilike(like_term)]
        if q.isdigit():
            filters.append(Customer.id == int(q))
        cust_query = cust_query.filter(or_(*filters))

    credit_customers = cust_query.order_by(
        Customer.current_balance.desc(), Customer.name.asc()
    ).all()

    recent_repayments = (
        Payment.query.filter_by(payment_type="CUSTOMER_CREDIT_PAYMENT")
        .order_by(Payment.payment_date.desc(), Payment.id.desc())
        .limit(25)
        .all()
    )

    return render_template(
        "repayments.html",
        active_nav="customers",
        credit_customers=credit_customers,
        recent_repayments=recent_repayments,
        selected_customer_id=selected_customer_id,
        q=q,
        idempotency_key=uuid.uuid4().hex,
    )


@customers_bp.route("/repayments/<int:payment_id>/receipt")
def repayment_receipt(payment_id):
    """Display print-ready payment receipt for a credit repayment."""
    payment = Payment.query.filter_by(
        id=payment_id, payment_type="CUSTOMER_CREDIT_PAYMENT"
    ).first_or_404()
    customer = payment.customer

    ledger_entry = CustomerLedger.query.filter_by(
        reference_type="payment", reference_id=payment.id
    ).first()
    new_balance = (
        _q2(ledger_entry.balance_after)
        if ledger_entry
        else _q2(customer.current_balance)
    )
    prev_balance = _q2(new_balance + _q2(payment.amount))

    return render_template(
        "repayment_receipt.html",
        active_nav="customers",
        payment=payment,
        customer=customer,
        prev_balance=prev_balance,
        new_balance=new_balance,
    )


@customers_bp.route("/repayments/<int:payment_id>/receipt/pdf")
def repayment_receipt_pdf(payment_id):
    """Download ReportLab PDF receipt for a credit repayment."""
    payment = Payment.query.filter_by(
        id=payment_id, payment_type="CUSTOMER_CREDIT_PAYMENT"
    ).first_or_404()
    customer = payment.customer

    ledger_entry = CustomerLedger.query.filter_by(
        reference_type="payment", reference_id=payment.id
    ).first()
    new_balance = (
        _q2(ledger_entry.balance_after)
        if ledger_entry
        else _q2(customer.current_balance)
    )
    prev_balance = _q2(new_balance + _q2(payment.amount))

    pdf_bytes = generate_repayment_receipt_pdf(
        payment, customer, prev_balance, new_balance, current_app.config
    )
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{payment.payment_number}_receipt.pdf"'
        },
    )
