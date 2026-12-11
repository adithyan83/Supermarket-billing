import os
import shutil
from flask import Flask, flash, g, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from config import Config
from models import db
from models.product import Product
from models.user import User
from routes import register_blueprints
from routes.auth import is_route_allowed, seed_default_users
from routes.backups import ensure_daily_backup


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    """Ensure SQLite enforces foreign key constraints on every connection."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def create_app(config_class=Config):
    """Application factory for the Supermarket Billing POS."""
    app = Flask(__name__)
    app.config.from_object(config_class)

    if not os.path.isdir(app.config["DATABASE_DIR"]):
        os.makedirs(app.config["DATABASE_DIR"], exist_ok=True)
    if not os.path.isdir(app.config["BACKUP_DIR"]):
        os.makedirs(app.config["BACKUP_DIR"], exist_ok=True)

    # On Vercel serverless cold start, seed /tmp/supermarket.db from bundled DB if present
    if app.config.get("IS_VERCEL") and not app.config.get("TESTING", False):
        bundled = app.config.get("BUNDLED_DATABASE_PATH")
        target = app.config.get("DATABASE_PATH")
        if bundled and target and os.path.exists(bundled) and not os.path.exists(target):
            shutil.copy2(bundled, target)

    db.init_app(app)
    register_blueprints(app)

    @app.before_request
    def enforce_auth_and_rbac():
        g.current_user = None
        if app.config.get("LOGIN_DISABLED", False):
            return None

        path = request.path
        if path.startswith("/static/") or path in ("/login",):
            return None

        uid = session.get("user_id")
        if not uid:
            if path.startswith("/billing/api/") or path in ("/billing/checkout", "/purchases/create"):
                return jsonify({"success": False, "error": "Authentication required."}), 401
            return redirect(url_for("auth.login", next=path))

        user = db.session.get(User, uid)
        if not user or not user.is_active:
            session.clear()
            return redirect(url_for("auth.login"))

        g.current_user = user
        if not is_route_allowed(user.role, path, request.method):
            if path.startswith("/billing/api/") or path in ("/billing/checkout", "/purchases/create"):
                return jsonify({"success": False, "error": "Access denied for your role."}), 403
            flash("Access denied: you do not have permission to access that section.", "danger")
            return redirect(url_for("dashboard.index"))
        return None

    @app.context_processor
    def inject_globals():
        low_stock_badge = 0
        try:
            low_stock_badge = (
                Product.query.filter(
                    Product.is_active.is_(True),
                    Product.stock_qty <= Product.reorder_level,
                ).count()
            )
        except Exception:
            low_stock_badge = 0

        return {
            "store_name": app.config.get("STORE_NAME", "FreshMart Supermarket"),
            "store_address": app.config.get("STORE_ADDRESS", ""),
            "store_phone": app.config.get("STORE_PHONE", ""),
            "store_gstin": app.config.get("STORE_GSTIN", ""),
            "currency_symbol": app.config.get("CURRENCY_SYMBOL", "₹"),
            "tax_inclusive": app.config.get("TAX_INCLUSIVE", True),
            "current_user": getattr(g, "current_user", None),
            "low_stock_badge": low_stock_badge,
        }

    @app.errorhandler(404)
    def not_found(error):
        return (
            render_template(
                "coming_soon.html",
                active_nav="",
                module_title="Page Not Found (404)",
                module_description="The requested page does not exist. Use the sidebar navigation to return to the Dashboard.",
            ),
            404,
        )

    with app.app_context():
        db.create_all()
        _ensure_schema_updates()
        seed_default_users()
        if not app.config.get("TESTING", False):
            ensure_daily_backup(app)

    return app


def _ensure_schema_updates():
    """Apply safe, non-destructive column/constraint updates to existing SQLite tables."""
    # 1. stock_movements.previous_qty
    sm_cols = [
        row[1]
        for row in db.session.execute(text("PRAGMA table_info(stock_movements)")).fetchall()
    ]
    if "previous_qty" not in sm_cols:
        db.session.execute(
            text(
                "ALTER TABLE stock_movements "
                "ADD COLUMN previous_qty NUMERIC(12, 3) NOT NULL DEFAULT 0"
            )
        )
        db.session.execute(
            text("UPDATE stock_movements SET previous_qty = balance_after - quantity_change")
        )

    # 2. sales new columns
    sale_cols = [
        row[1]
        for row in db.session.execute(text("PRAGMA table_info(sales)")).fetchall()
    ]
    sale_additions = [
        ("item_discount_total", "NUMERIC(12, 2) NOT NULL DEFAULT 0"),
        ("bill_discount_amount", "NUMERIC(12, 2) NOT NULL DEFAULT 0"),
        ("tax_mode", "VARCHAR(15) NOT NULL DEFAULT 'INCLUSIVE'"),
        ("status", "VARCHAR(20) NOT NULL DEFAULT 'COMPLETED'"),
        ("cancelled_at", "DATETIME"),
        ("cancellation_reason", "VARCHAR(255)"),
    ]
    for col_name, col_def in sale_additions:
        if col_name not in sale_cols:
            db.session.execute(text(f"ALTER TABLE sales ADD COLUMN {col_name} {col_def}"))

    # 3. sale_items snapshot columns
    si_cols = [
        row[1]
        for row in db.session.execute(text("PRAGMA table_info(sale_items)")).fetchall()
    ]
    if "barcode_snapshot" not in si_cols:
        db.session.execute(
            text("ALTER TABLE sale_items ADD COLUMN barcode_snapshot VARCHAR(64)")
        )
    if "unit_snapshot" not in si_cols:
        db.session.execute(
            text(
                "ALTER TABLE sale_items ADD COLUMN unit_snapshot VARCHAR(20) NOT NULL DEFAULT 'pcs'"
            )
        )

    # 4. customer_ledger.reference_number
    cl_cols = [
        row[1]
        for row in db.session.execute(text("PRAGMA table_info(customer_ledger)")).fetchall()
    ]
    if "reference_number" not in cl_cols:
        db.session.execute(
            text("ALTER TABLE customer_ledger ADD COLUMN reference_number VARCHAR(50)")
        )

    # 5. idempotency_key on sales and payments (preserve existing rows)
    if "idempotency_key" not in sale_cols:
        db.session.execute(
            text("ALTER TABLE sales ADD COLUMN idempotency_key VARCHAR(64)")
        )
        db.session.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_sales_idempotency_key "
                "ON sales (idempotency_key)"
            )
        )

    pay_cols = [
        row[1]
        for row in db.session.execute(text("PRAGMA table_info(payments)")).fetchall()
    ]
    if "idempotency_key" not in pay_cols:
        db.session.execute(
            text("ALTER TABLE payments ADD COLUMN idempotency_key VARCHAR(64)")
        )
        db.session.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_payments_idempotency_key "
                "ON payments (idempotency_key)"
            )
        )

    # 6. Upgrade empty suppliers / purchases / purchase_items tables if missing new columns
    sup_cols = [
        row[1]
        for row in db.session.execute(text("PRAGMA table_info(suppliers)")).fetchall()
    ]
    sup_count = db.session.execute(text("SELECT COUNT(*) FROM suppliers")).scalar() or 0
    pur_count = db.session.execute(text("SELECT COUNT(*) FROM purchases")).scalar() or 0
    if sup_count == 0 and pur_count == 0 and "current_balance" not in sup_cols:
        db.session.execute(text("PRAGMA foreign_keys=OFF"))
        db.session.execute(text("DROP TABLE IF EXISTS purchase_items"))
        db.session.execute(text("DROP TABLE IF EXISTS purchases"))
        db.session.execute(text("DROP TABLE IF EXISTS suppliers"))
        db.session.execute(text("PRAGMA foreign_keys=ON"))
        db.session.commit()
        db.create_all()
        return

    db.session.commit()


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)

