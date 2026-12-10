from datetime import datetime, time, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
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
from models.payment import Payment, Refund
from models.sales import Sale
from routes.invoice_pdf import generate_payment_receipt_pdf

payments_bp = Blueprint("payments", __name__, url_prefix="/payments")

TWO_PLACES = Decimal("0.01")
REFUND_METHODS = {"CASH", "UPI", "DEBIT_CARD", "CREDIT_CARD"}


def _q2(val):
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _generate_refund_number():
    """Generate a unique refund number REF-YYYYMMDD-XXXX."""
    today_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    prefix = f"REF-{today_str}-"
    existing_count = (
        db.session.query(func.count(Refund.id))
        .filter(Refund.refund_number.like(f"{prefix}%"))
        .scalar()
        or 0
    )
    seq = existing_count + 1
    while True:
        candidate = f"{prefix}{seq:04d}"
        if not Refund.query.filter_by(refund_number=candidate).first():
            return candidate
        seq += 1


@payments_bp.route("/")
def index():
    """Centralized Transaction History with search, filters, and collection summary."""
    q = (request.args.get("q") or "").strip()
    payment_method = (request.args.get("payment_method") or "").strip().upper()
    status_filter = (request.args.get("status") or "all").strip().upper()
    payment_type = (request.args.get("payment_type") or "all").strip().upper()
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()
    page = request.args.get("page", 1, type=int)

    query = Payment.query.outerjoin(Sale).outerjoin(Customer)

    if q:
        like_term = f"%{q}%"
        query = query.filter(
            or_(
                Payment.payment_number.ilike(like_term),
                Payment.reference_number.ilike(like_term),
                Sale.invoice_number.ilike(like_term),
                Customer.name.ilike(like_term),
                Customer.phone.ilike(like_term),
            )
        )

    if payment_method:
        query = query.filter(Payment.payment_method == payment_method)

    if status_filter in ("ACTIVE", "REVERSED"):
        query = query.filter(Payment.status == status_filter)

    if payment_type in ("SALE_RECEIPT", "CUSTOMER_CREDIT_PAYMENT"):
        query = query.filter(Payment.payment_type == payment_type)

    if date_from:
        try:
            dt_from = datetime.combine(
                datetime.strptime(date_from, "%Y-%m-%d").date(),
                time.min,
                tzinfo=timezone.utc,
            )
            query = query.filter(Payment.payment_date >= dt_from)
        except ValueError:
            flash("Invalid start date format.", "warning")

    if date_to:
        try:
            dt_to = datetime.combine(
                datetime.strptime(date_to, "%Y-%m-%d").date(),
                time.max,
                tzinfo=timezone.utc,
            )
            query = query.filter(Payment.payment_date <= dt_to)
        except ValueError:
            flash("Invalid end date format.", "warning")

    pagination = query.order_by(
        Payment.payment_date.desc(), Payment.id.desc()
    ).paginate(page=page, per_page=15, error_out=False)

    # Summary totals across active payments & refunds
    active_collected = (
        db.session.query(func.coalesce(func.sum(Payment.amount), Decimal("0.00")))
        .filter(
            Payment.status == "ACTIVE",
            Payment.payment_type.in_(["SALE_RECEIPT", "CUSTOMER_CREDIT_PAYMENT"]),
        )
        .scalar()
    )
    total_refunded = (
        db.session.query(func.coalesce(func.sum(Refund.amount), Decimal("0.00")))
        .scalar()
    )
    cash_total = (
        db.session.query(func.coalesce(func.sum(Payment.amount), Decimal("0.00")))
        .filter(
            Payment.status == "ACTIVE",
            Payment.payment_method == "CASH",
            Payment.payment_type.in_(["SALE_RECEIPT", "CUSTOMER_CREDIT_PAYMENT"]),
        )
        .scalar()
    )
    upi_total = (
        db.session.query(func.coalesce(func.sum(Payment.amount), Decimal("0.00")))
        .filter(
            Payment.status == "ACTIVE",
            Payment.payment_method == "UPI",
            Payment.payment_type.in_(["SALE_RECEIPT", "CUSTOMER_CREDIT_PAYMENT"]),
        )
        .scalar()
    )
    card_total = (
        db.session.query(func.coalesce(func.sum(Payment.amount), Decimal("0.00")))
        .filter(
            Payment.status == "ACTIVE",
            Payment.payment_method.in_(["DEBIT_CARD", "CREDIT_CARD", "CARD"]),
            Payment.payment_type.in_(["SALE_RECEIPT", "CUSTOMER_CREDIT_PAYMENT"]),
        )
        .scalar()
    )

    recent_refunds = (
        Refund.query.order_by(Refund.refund_date.desc(), Refund.id.desc())
        .limit(15)
        .all()
    )

    return render_template(
        "payments.html",
        active_nav="payments",
        payments=pagination.items,
        pagination=pagination,
        recent_refunds=recent_refunds,
        q=q,
        payment_method=payment_method,
        status_filter=status_filter,
        payment_type=payment_type,
        date_from=date_from,
        date_to=date_to,
        summary={
            "total_collected": _q2(active_collected or 0),
            "total_refunded": _q2(total_refunded or 0),
            "net_collected": _q2((active_collected or 0) - (total_refunded or 0)),
            "cash_total": _q2(cash_total or 0),
            "upi_total": _q2(upi_total or 0),
            "card_total": _q2(card_total or 0),
        },
    )


@payments_bp.route("/<int:payment_id>")
def detail(payment_id):
    """View complete payment details, refunds, and refund form."""
    payment = Payment.query.get_or_404(payment_id)
    refunds = payment.refunds.order_by(Refund.refund_date.desc()).all()
    return render_template(
        "payment_detail.html",
        active_nav="payments",
        payment=payment,
        refunds=refunds,
        refund_idempotency_key=uuid.uuid4().hex,
    )


@payments_bp.route("/<int:payment_id>/refund", methods=["POST"])
def create_refund(payment_id):
    """Record a controlled refund against an active payment without deleting the original."""
    payment = Payment.query.get_or_404(payment_id)
    amount_raw = (request.form.get("amount") or "").strip()
    refund_method = (request.form.get("refund_method") or "").strip().upper()
    reference_number = (request.form.get("reference_number") or "").strip() or None
    reason = (request.form.get("reason") or "").strip()
    idempotency_key = (request.form.get("idempotency_key") or "").strip() or None

    try:
        if idempotency_key:
            existing = Refund.query.filter_by(idempotency_key=idempotency_key).first()
            if existing:
                flash(
                    f"Duplicate refund submission ignored. Refund #{existing.refund_number} was already recorded.",
                    "info",
                )
                return redirect(url_for("payments.detail", payment_id=payment.id))

        if payment.status != "ACTIVE":
            raise ValueError("Cannot refund a reversed payment.")
        if not reason:
            raise ValueError("Refund reason is required.")
        if refund_method not in REFUND_METHODS:
            raise ValueError("Please select a valid refund method.")

        try:
            amount = _q2(Decimal(amount_raw))
        except (InvalidOperation, ValueError):
            raise ValueError("Refund amount must be a valid number.")

        if amount <= Decimal("0.00"):
            raise ValueError("Refund amount must be greater than 0.")

        refundable = payment.refundable_amount
        if amount > refundable:
            raise ValueError(
                f"Refund amount ({amount}) exceeds refundable remaining balance ({refundable})."
            )

        refund_number = _generate_refund_number()
        refund = Refund(
            refund_number=refund_number,
            original_payment_id=payment.id,
            sale_id=payment.sale_id,
            customer_id=payment.customer_id,
            amount=amount,
            refund_method=refund_method,
            reference_number=reference_number,
            reason=reason,
            idempotency_key=idempotency_key,
        )
        db.session.add(refund)

        # Update linked Sale or Customer Ledger consistently
        if payment.sale_id:
            sale = db.session.get(Sale, payment.sale_id)
            if sale and sale.paid_amount >= amount:
                sale.paid_amount = _q2(sale.paid_amount - amount)

        if payment.payment_type == "CUSTOMER_CREDIT_PAYMENT" and payment.customer_id:
            customer = db.session.get(Customer, payment.customer_id)
            if customer:
                new_bal = _q2(customer.current_balance + amount)
                customer.current_balance = new_bal
                db.session.add(
                    CustomerLedger(
                        customer_id=customer.id,
                        entry_type="ADJUSTMENT",
                        debit=amount,
                        credit=Decimal("0.00"),
                        balance_after=new_bal,
                        reference_type="refund",
                        reference_id=payment.id,
                        reference_number=refund_number,
                        notes=f"Refund {refund_number} against {payment.payment_number}: {reason}",
                    )
                )

        db.session.commit()
        flash(f"Refund {refund_number} of {amount} recorded.", "success")
    except ValueError as err:
        db.session.rollback()
        flash(str(err), "danger")
    except IntegrityError:
        db.session.rollback()
        flash("Duplicate refund submission detected.", "warning")
    except SQLAlchemyError as err:
        db.session.rollback()
        flash(f"Database error while recording refund: {err}", "danger")

    return redirect(url_for("payments.detail", payment_id=payment.id))


@payments_bp.route("/<int:payment_id>/receipt")
def receipt(payment_id):
    """Display print-ready HTML payment receipt for any payment."""
    payment = Payment.query.get_or_404(payment_id)
    return render_template(
        "payment_receipt.html",
        active_nav="payments",
        payment=payment,
    )


@payments_bp.route("/<int:payment_id>/receipt/pdf")
def receipt_pdf(payment_id):
    """Download ReportLab PDF payment receipt."""
    payment = Payment.query.get_or_404(payment_id)
    pdf_bytes = generate_payment_receipt_pdf(payment, current_app.config)
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{payment.payment_number}_receipt.pdf"'
        },
    )

