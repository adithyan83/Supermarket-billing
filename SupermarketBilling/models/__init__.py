from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

# Import models so SQLAlchemy registers all metadata tables
from models.product import Category, Product, StockMovement  # noqa: E402, F401
from models.customer import Customer, CustomerLedger  # noqa: E402, F401
from models.sales import Sale, SaleItem  # noqa: E402, F401
from models.purchase import (  # noqa: E402, F401
    Supplier,
    Purchase,
    PurchaseItem,
    SupplierPayment,
    SupplierLedger,
)
from models.payment import Payment, Refund, Expense  # noqa: E402, F401
from models.user import User  # noqa: E402, F401

