from routes.auth import auth_bp
from routes.backups import backups_bp
from routes.dashboard import dashboard_bp
from routes.billing import billing_bp
from routes.products import products_bp
from routes.customers import customers_bp
from routes.purchases import purchases_bp
from routes.payments import payments_bp
from routes.reports import reports_bp


def register_blueprints(app):
    """Register all application route blueprints."""
    app.register_blueprint(auth_bp)
    app.register_blueprint(backups_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(billing_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(customers_bp)
    app.register_blueprint(purchases_bp)
    app.register_blueprint(payments_bp)
    app.register_blueprint(reports_bp)

