from datetime import datetime, timezone
from werkzeug.security import check_password_hash, generate_password_hash
from sqlalchemy import CheckConstraint
from models import db


def utc_now():
    return datetime.now(timezone.utc)


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), nullable=False, unique=True, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(
        db.String(30), nullable=False, default="CASHIER", index=True
    )  # ADMIN, CASHIER, INVENTORY_MANAGER
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        CheckConstraint(
            "role IN ('ADMIN', 'CASHIER', 'INVENTORY_MANAGER')",
            name="ck_user_role",
        ),
    )

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def __repr__(self):
        return f"<User {self.username} ({self.role})>"

