import os

BASE_DIR = os.path.abspath(os.path.dirname(__file__))


class Config:
    """Base configuration for the Supermarket Billing application."""

    SECRET_KEY = os.environ.get("SECRET_KEY", "supermarket-pos-local-secret-key")
    DATABASE_DIR = os.path.join(BASE_DIR, "database")
    DATABASE_PATH = os.path.join(DATABASE_DIR, "supermarket.db")
    SQLALCHEMY_DATABASE_URI = f"sqlite:///{DATABASE_PATH}"
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    BACKUP_DIR = os.path.join(BASE_DIR, "backups")

    # Store & POS defaults
    STORE_NAME = os.environ.get("STORE_NAME", "FreshMart Supermarket")
    STORE_ADDRESS = os.environ.get(
        "STORE_ADDRESS", "123 Market Road, Main Bazaar, Bengaluru - 560001"
    )
    STORE_PHONE = os.environ.get("STORE_PHONE", "+91 98765 43210")
    STORE_GSTIN = os.environ.get("STORE_GSTIN", "29ABCDE1234F1Z5")
    CURRENCY_SYMBOL = "₹"
    TAX_INCLUSIVE = True  # True = product selling_price includes GST; False = GST added on top
    DEFAULT_LOW_STOCK_THRESHOLD = 10
    LOGIN_DISABLED = False

