from flask import (
    Blueprint,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from models import db
from models.user import User

auth_bp = Blueprint("auth", __name__)

VALID_ROLES = {"ADMIN", "CASHIER", "INVENTORY_MANAGER"}


def seed_default_users():
    """Seed initial Admin, Cashier, and Inventory Manager accounts if users table is empty."""
    if User.query.count() > 0:
        return
    defaults = [
        ("admin", "Store Administrator", "admin123", "ADMIN"),
        ("cashier", "Counter Cashier", "cashier123", "CASHIER"),
        ("inventory", "Inventory Manager", "inventory123", "INVENTORY_MANAGER"),
    ]
    for username, full_name, pwd, role in defaults:
        u = User(username=username, full_name=full_name, role=role)
        u.set_password(pwd)
        db.session.add(u)
    db.session.commit()


def is_route_allowed(role, path, method):
    """Check whether a given role is permitted to access the requested path."""
    if role == "ADMIN":
        return True

    # Always allowed when authenticated
    if path in ("/", "/logout"):
        return True

    if role == "CASHIER":
        # Restricted destructive / admin actions
        if "/cancel" in path or "/refund" in path:
            return False
        allowed_prefixes = ("/billing", "/customers", "/payments")
        return path.startswith(allowed_prefixes)

    if role == "INVENTORY_MANAGER":
        if "/cancel" in path:
            return False
        allowed_prefixes = ("/products", "/categories", "/inventory", "/purchases")
        return path.startswith(allowed_prefixes)

    return False


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate a user and start a session."""
    if session.get("user_id"):
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""

        user = User.query.filter(
            func.lower(User.username) == username.lower(), User.is_active.is_(True)
        ).first()

        if not user or not user.check_password(password):
            flash("Invalid username or password.", "danger")
            return render_template("login.html")

        session["user_id"] = user.id
        session["username"] = user.username
        session["role"] = user.role
        flash(f"Welcome back, {user.full_name} ({user.role.replace('_', ' ')}).", "success")
        next_url = request.args.get("next")
        if next_url and next_url.startswith("/"):
            return redirect(next_url)
        return redirect(url_for("dashboard.index"))

    return render_template("login.html")


@auth_bp.route("/logout")
def logout():
    """Clear the active user session."""
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/users", methods=["GET", "POST"])
def users():
    """Admin-only user & role management."""
    if g.current_user and g.current_user.role != "ADMIN":
        flash("Access denied: Admin privileges required.", "danger")
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()
        full_name = (request.form.get("full_name") or "").strip()
        password = request.form.get("password") or ""
        role = (request.form.get("role") or "CASHIER").strip().upper()

        try:
            if not username or not full_name:
                raise ValueError("Username and full name are required.")
            if len(password) < 6:
                raise ValueError("Password must be at least 6 characters.")
            if role not in VALID_ROLES:
                raise ValueError("Invalid role selected.")
            if User.query.filter(func.lower(User.username) == username).first():
                raise ValueError(f"Username '{username}' already exists.")

            new_user = User(username=username, full_name=full_name, role=role)
            new_user.set_password(password)
            db.session.add(new_user)
            db.session.commit()
            flash(f"User '{username}' created with role {role}.", "success")
            return redirect(url_for("auth.users"))
        except ValueError as err:
            db.session.rollback()
            flash(str(err), "danger")
        except SQLAlchemyError as err:
            db.session.rollback()
            flash(f"Database error: {err}", "danger")

    user_list = User.query.order_by(User.id.asc()).all()
    return render_template("users.html", active_nav="users", users=user_list)


@auth_bp.route("/users/<int:user_id>/toggle", methods=["POST"])
def toggle_user(user_id):
    """Enable or disable a non-self user account."""
    if g.current_user and g.current_user.role != "ADMIN":
        flash("Access denied: Admin privileges required.", "danger")
        return redirect(url_for("dashboard.index"))

    user = User.query.get_or_404(user_id)
    if g.current_user and user.id == g.current_user.id:
        flash("You cannot deactivate your own account.", "warning")
        return redirect(url_for("auth.users"))

    user.is_active = not user.is_active
    db.session.commit()
    flash(
        f"User '{user.username}' {'activated' if user.is_active else 'deactivated'}.",
        "info",
    )
    return redirect(url_for("auth.users"))

