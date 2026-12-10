from decimal import Decimal, InvalidOperation
from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from models import db
from models.product import Category, Product, StockMovement

products_bp = Blueprint("products", __name__)


def _parse_decimal(value, field_name, min_val=Decimal("0"), max_val=None):
    """Parse a form string into Decimal and validate bounds."""
    raw = (value or "").strip()
    if not raw:
        raise ValueError(f"{field_name} is required.")
    try:
        dec = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"{field_name} must be a valid number.")
    if dec < min_val:
        raise ValueError(f"{field_name} cannot be less than {min_val}.")
    if max_val is not None and dec > max_val:
        raise ValueError(f"{field_name} cannot exceed {max_val}.")
    return dec


def _generate_sku():
    """Generate a unique sequential SKU such as PRD-0001."""
    max_id = db.session.query(func.coalesce(func.max(Product.id), 0)).scalar() or 0
    candidate_num = max_id + 1
    while True:
        sku = f"PRD-{candidate_num:04d}"
        if not Product.query.filter_by(sku=sku).first():
            return sku
        candidate_num += 1


# ---------------------------------------------------------------------------
# Product Management Routes
# ---------------------------------------------------------------------------


@products_bp.route("/products")
def index():
    """List, search, and filter active products."""
    q = (request.args.get("q") or "").strip()
    category_id = request.args.get("category_id", type=int)
    stock_filter = (request.args.get("stock") or "all").strip()
    page = request.args.get("page", 1, type=int)

    query = Product.query.filter(Product.is_active.is_(True))

    if q:
        like_term = f"%{q}%"
        query = query.filter(
            or_(
                Product.name.ilike(like_term),
                Product.barcode.ilike(like_term),
                Product.sku.ilike(like_term),
            )
        )

    if category_id:
        query = query.filter(Product.category_id == category_id)

    if stock_filter == "low":
        query = query.filter(
            Product.stock_qty > 0, Product.stock_qty <= Product.reorder_level
        )
    elif stock_filter == "out":
        query = query.filter(Product.stock_qty <= 0)

    pagination = query.order_by(
        Product.created_at.desc(), Product.id.desc()
    ).paginate(page=page, per_page=10, error_out=False)
    products = pagination.items
    categories = (
        Category.query.filter(Category.is_active.is_(True))
        .order_by(Category.name.asc())
        .all()
    )

    return render_template(
        "products.html",
        active_nav="products",
        products=products,
        pagination=pagination,
        categories=categories,
        q=q,
        selected_category_id=category_id,
        stock_filter=stock_filter,
    )


@products_bp.route("/products/add", methods=["GET", "POST"])
def add_product():
    """Create a new product with validation and optional opening stock movement."""
    categories = (
        Category.query.filter(Category.is_active.is_(True))
        .order_by(Category.name.asc())
        .all()
    )

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        barcode = (request.form.get("barcode") or "").strip() or None
        sku = (request.form.get("sku") or "").strip() or None
        category_id = request.form.get("category_id", type=int)
        unit = (request.form.get("unit") or "pcs").strip() or "pcs"

        try:
            if not name:
                raise ValueError("Product name is required.")
            if not category_id:
                raise ValueError("Please select a category.")
            category = Category.query.filter_by(id=category_id, is_active=True).first()
            if not category:
                raise ValueError("Selected category does not exist.")

            cost_price = _parse_decimal(
                request.form.get("cost_price"), "Purchase price", Decimal("0")
            )
            selling_price = _parse_decimal(
                request.form.get("selling_price"), "Selling price", Decimal("0")
            )
            tax_rate = _parse_decimal(
                request.form.get("tax_rate", "0"),
                "GST percentage",
                Decimal("0"),
                Decimal("100"),
            )
            stock_qty = _parse_decimal(
                request.form.get("stock_qty", "0"), "Available stock", Decimal("0")
            )
            reorder_level = _parse_decimal(
                request.form.get("reorder_level", "10"),
                "Minimum stock level",
                Decimal("0"),
            )

            if barcode:
                existing_barcode = Product.query.filter_by(barcode=barcode).first()
                if existing_barcode:
                    raise ValueError(
                        f"Barcode '{barcode}' is already assigned to '{existing_barcode.name}'."
                    )

            if sku:
                existing_sku = Product.query.filter_by(sku=sku).first()
                if existing_sku:
                    raise ValueError(f"SKU '{sku}' already exists.")
            else:
                sku = _generate_sku()

            product = Product(
                sku=sku,
                barcode=barcode,
                name=name,
                category_id=category_id,
                unit=unit,
                cost_price=cost_price,
                selling_price=selling_price,
                tax_rate=tax_rate,
                stock_qty=stock_qty,
                reorder_level=reorder_level,
            )
            db.session.add(product)
            db.session.flush()

            if stock_qty > 0:
                movement = StockMovement(
                    product_id=product.id,
                    movement_type="ADJUSTMENT",
                    previous_qty=Decimal("0.000"),
                    quantity_change=stock_qty,
                    balance_after=stock_qty,
                    reference_type="opening_stock",
                    reference_id=product.id,
                    notes="Initial opening stock on product creation",
                )
                db.session.add(movement)

            db.session.commit()
            flash(f"Product '{product.name}' added successfully.", "success")
            return redirect(url_for("products.index"))

        except ValueError as err:
            db.session.rollback()
            flash(str(err), "danger")
        except IntegrityError:
            db.session.rollback()
            flash("A product with the same SKU or barcode already exists.", "danger")
        except SQLAlchemyError as err:
            db.session.rollback()
            flash(f"Database error: {err}", "danger")

        return render_template(
            "product_form.html",
            active_nav="products",
            mode="add",
            product=None,
            form_data=request.form,
            categories=categories,
        )

    return render_template(
        "product_form.html",
        active_nav="products",
        mode="add",
        product=None,
        form_data={},
        categories=categories,
    )


@products_bp.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
def edit_product(product_id):
    """Edit an existing product's metadata and pricing."""
    product = Product.query.filter_by(id=product_id, is_active=True).first_or_404()
    categories = (
        Category.query.filter(Category.is_active.is_(True))
        .order_by(Category.name.asc())
        .all()
    )

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        barcode = (request.form.get("barcode") or "").strip() or None
        sku = (request.form.get("sku") or "").strip()
        category_id = request.form.get("category_id", type=int)
        unit = (request.form.get("unit") or "pcs").strip() or "pcs"

        try:
            if not name:
                raise ValueError("Product name is required.")
            if not sku:
                raise ValueError("SKU is required.")
            if not category_id:
                raise ValueError("Please select a category.")
            category = Category.query.filter_by(id=category_id, is_active=True).first()
            if not category:
                raise ValueError("Selected category does not exist.")

            cost_price = _parse_decimal(
                request.form.get("cost_price"), "Purchase price", Decimal("0")
            )
            selling_price = _parse_decimal(
                request.form.get("selling_price"), "Selling price", Decimal("0")
            )
            tax_rate = _parse_decimal(
                request.form.get("tax_rate", "0"),
                "GST percentage",
                Decimal("0"),
                Decimal("100"),
            )
            reorder_level = _parse_decimal(
                request.form.get("reorder_level", "10"),
                "Minimum stock level",
                Decimal("0"),
            )

            if barcode:
                dup_barcode = Product.query.filter(
                    Product.barcode == barcode, Product.id != product.id
                ).first()
                if dup_barcode:
                    raise ValueError(
                        f"Barcode '{barcode}' is already assigned to '{dup_barcode.name}'."
                    )

            dup_sku = Product.query.filter(
                Product.sku == sku, Product.id != product.id
            ).first()
            if dup_sku:
                raise ValueError(f"SKU '{sku}' is already assigned to another product.")

            product.name = name
            product.barcode = barcode
            product.sku = sku
            product.category_id = category_id
            product.unit = unit
            product.cost_price = cost_price
            product.selling_price = selling_price
            product.tax_rate = tax_rate
            product.reorder_level = reorder_level

            db.session.commit()
            flash(f"Product '{product.name}' updated successfully.", "success")
            return redirect(url_for("products.index"))

        except ValueError as err:
            db.session.rollback()
            flash(str(err), "danger")
        except IntegrityError:
            db.session.rollback()
            flash("A product with the same SKU or barcode already exists.", "danger")
        except SQLAlchemyError as err:
            db.session.rollback()
            flash(f"Database error: {err}", "danger")

        return render_template(
            "product_form.html",
            active_nav="products",
            mode="edit",
            product=product,
            form_data=request.form,
            categories=categories,
        )

    return render_template(
        "product_form.html",
        active_nav="products",
        mode="edit",
        product=product,
        form_data={},
        categories=categories,
    )


@products_bp.route("/products/<int:product_id>/delete", methods=["POST"])
def delete_product(product_id):
    """Delete an unused product, or archive it if referenced in sales/purchases."""
    product = Product.query.filter_by(id=product_id, is_active=True).first_or_404()

    try:
        has_sales = product.sale_items.first() is not None
        has_purchases = product.purchase_items.first() is not None

        if has_sales or has_purchases:
            product.is_active = False
            db.session.commit()
            flash(
                f"Product '{product.name}' has transaction history and was archived instead of permanently deleted.",
                "warning",
            )
        else:
            StockMovement.query.filter_by(product_id=product.id).delete()
            db.session.delete(product)
            db.session.commit()
            flash(f"Product '{product.name}' deleted successfully.", "success")
    except SQLAlchemyError as err:
        db.session.rollback()
        flash(f"Could not delete product: {err}", "danger")

    return redirect(url_for("products.index"))


# ---------------------------------------------------------------------------
# Category Management Routes
# ---------------------------------------------------------------------------


@products_bp.route("/categories", methods=["GET", "POST"])
def categories():
    """List and create product categories."""
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        description = (request.form.get("description") or "").strip() or None

        try:
            if not name:
                raise ValueError("Category name is required.")

            existing = Category.query.filter(
                func.lower(Category.name) == name.lower()
            ).first()
            if existing:
                if not existing.is_active:
                    existing.is_active = True
                    existing.description = description
                    db.session.commit()
                    flash(f"Category '{existing.name}' reactivated.", "success")
                    return redirect(url_for("products.categories"))
                raise ValueError(f"Category '{name}' already exists.")

            cat = Category(name=name, description=description)
            db.session.add(cat)
            db.session.commit()
            flash(f"Category '{cat.name}' added successfully.", "success")
            return redirect(url_for("products.categories"))
        except ValueError as err:
            db.session.rollback()
            flash(str(err), "danger")
        except SQLAlchemyError as err:
            db.session.rollback()
            flash(f"Database error: {err}", "danger")

    category_list = (
        Category.query.filter(Category.is_active.is_(True))
        .order_by(Category.name.asc())
        .all()
    )
    counts = dict(
        db.session.query(Product.category_id, func.count(Product.id))
        .filter(Product.is_active.is_(True))
        .group_by(Product.category_id)
        .all()
    )

    return render_template(
        "categories.html",
        active_nav="products",
        categories=category_list,
        product_counts=counts,
    )


@products_bp.route("/categories/<int:category_id>/edit", methods=["POST"])
def edit_category(category_id):
    """Update a category name or description."""
    cat = Category.query.filter_by(id=category_id, is_active=True).first_or_404()
    name = (request.form.get("name") or "").strip()
    description = (request.form.get("description") or "").strip() or None

    try:
        if not name:
            raise ValueError("Category name is required.")
        dup = Category.query.filter(
            func.lower(Category.name) == name.lower(), Category.id != cat.id
        ).first()
        if dup:
            raise ValueError(f"Category '{name}' already exists.")

        cat.name = name
        cat.description = description
        db.session.commit()
        flash(f"Category '{cat.name}' updated.", "success")
    except ValueError as err:
        db.session.rollback()
        flash(str(err), "danger")
    except SQLAlchemyError as err:
        db.session.rollback()
        flash(f"Database error: {err}", "danger")

    return redirect(url_for("products.categories"))


@products_bp.route("/categories/<int:category_id>/delete", methods=["POST"])
def delete_category(category_id):
    """Delete a category, reassigning its products if a target category is provided."""
    cat = Category.query.filter_by(id=category_id, is_active=True).first_or_404()
    reassign_to_id = request.form.get("reassign_to_id", type=int)

    try:
        assigned_count = Product.query.filter_by(category_id=cat.id).count()
        if assigned_count > 0:
            if not reassign_to_id or reassign_to_id == cat.id:
                flash(
                    f"Cannot delete '{cat.name}' because {assigned_count} product(s) are assigned to it. Reassign them first.",
                    "danger",
                )
                return redirect(url_for("products.categories"))

            target = Category.query.filter_by(
                id=reassign_to_id, is_active=True
            ).first()
            if not target:
                flash("Selected target category for reassignment does not exist.", "danger")
                return redirect(url_for("products.categories"))

            Product.query.filter_by(category_id=cat.id).update(
                {"category_id": target.id}
            )
            db.session.delete(cat)
            db.session.commit()
            flash(
                f"Reassigned {assigned_count} product(s) to '{target.name}' and deleted '{cat.name}'.",
                "success",
            )
        else:
            db.session.delete(cat)
            db.session.commit()
            flash(f"Category '{cat.name}' deleted.", "success")
    except SQLAlchemyError as err:
        db.session.rollback()
        flash(f"Database error: {err}", "danger")

    return redirect(url_for("products.categories"))


# ---------------------------------------------------------------------------
# Inventory & Stock Movement Routes
# ---------------------------------------------------------------------------


@products_bp.route("/inventory")
def inventory():
    """Display current stock, low-stock alerts, and stock movement history."""
    q = (request.args.get("q") or "").strip()
    category_id = request.args.get("category_id", type=int)
    stock_filter = (request.args.get("stock") or "all").strip()
    movement_type = (request.args.get("movement_type") or "all").strip()

    product_query = Product.query.filter(Product.is_active.is_(True))
    if q:
        like_term = f"%{q}%"
        product_query = product_query.filter(
            or_(
                Product.name.ilike(like_term),
                Product.barcode.ilike(like_term),
                Product.sku.ilike(like_term),
            )
        )
    if category_id:
        product_query = product_query.filter(Product.category_id == category_id)
    if stock_filter == "low":
        product_query = product_query.filter(
            Product.stock_qty > 0, Product.stock_qty <= Product.reorder_level
        )
    elif stock_filter == "out":
        product_query = product_query.filter(Product.stock_qty <= 0)
    elif stock_filter == "ok":
        product_query = product_query.filter(Product.stock_qty > Product.reorder_level)

    products = product_query.order_by(Product.stock_qty.asc(), Product.name.asc()).all()
    all_active_products = (
        Product.query.filter(Product.is_active.is_(True))
        .order_by(Product.name.asc())
        .all()
    )
    categories = (
        Category.query.filter(Category.is_active.is_(True))
        .order_by(Category.name.asc())
        .all()
    )

    # Summary inventory metrics across all active products
    total_skus = len(all_active_products)
    low_stock_count = sum(
        1 for p in all_active_products if p.stock_qty <= p.reorder_level
    )
    out_of_stock_count = sum(1 for p in all_active_products if p.stock_qty <= 0)
    total_stock_value = sum(
        (p.stock_qty * p.cost_price for p in all_active_products), Decimal("0.00")
    )

    movement_query = StockMovement.query.join(Product)
    if q:
        like_term = f"%{q}%"
        movement_query = movement_query.filter(
            or_(
                Product.name.ilike(like_term),
                Product.barcode.ilike(like_term),
                Product.sku.ilike(like_term),
                StockMovement.notes.ilike(like_term),
            )
        )
    if movement_type != "all":
        movement_query = movement_query.filter(
            StockMovement.movement_type == movement_type
        )

    movements = (
        movement_query.order_by(StockMovement.created_at.desc(), StockMovement.id.desc())
        .limit(50)
        .all()
    )

    return render_template(
        "inventory.html",
        active_nav="inventory",
        products=products,
        all_products=all_active_products,
        categories=categories,
        movements=movements,
        q=q,
        selected_category_id=category_id,
        stock_filter=stock_filter,
        movement_type=movement_type,
        summary={
            "total_skus": total_skus,
            "low_stock_count": low_stock_count,
            "out_of_stock_count": out_of_stock_count,
            "total_stock_value": total_stock_value,
        },
    )


@products_bp.route("/inventory/adjust", methods=["POST"])
def adjust_stock():
    """Perform a manual stock-in or stock-out adjustment and log a StockMovement."""
    product_id = request.form.get("product_id", type=int)
    direction = (request.form.get("direction") or "").strip().lower()
    reason = (request.form.get("notes") or "").strip()

    try:
        if not product_id:
            raise ValueError("Please select a product.")
        product = Product.query.filter_by(id=product_id, is_active=True).first()
        if not product:
            raise ValueError("Selected product was not found.")

        qty = _parse_decimal(
            request.form.get("quantity"), "Quantity", Decimal("0.001")
        )
        if direction not in ("in", "out"):
            raise ValueError("Invalid adjustment direction.")
        if not reason:
            raise ValueError("Adjustment reason is required for audit tracking.")

        previous_qty = product.stock_qty
        delta = qty if direction == "in" else -qty
        new_balance = previous_qty + delta
        if new_balance < 0:
            raise ValueError(
                f"Cannot reduce stock below 0. Available stock for '{product.name}' is {previous_qty} {product.unit}."
            )

        product.stock_qty = new_balance
        movement = StockMovement(
            product_id=product.id,
            movement_type="ADJUSTMENT",
            previous_qty=previous_qty,
            quantity_change=delta,
            balance_after=new_balance,
            reference_type="manual_adjustment",
            reference_id=product.id,
            notes=reason,
        )
        db.session.add(movement)
        db.session.commit()

        action_label = "added to" if direction == "in" else "deducted from"
        flash(
            f"{qty} {product.unit} {action_label} '{product.name}'. New stock: {new_balance} {product.unit}.",
            "success",
        )
    except ValueError as err:
        db.session.rollback()
        flash(str(err), "danger")
    except SQLAlchemyError as err:
        db.session.rollback()
        flash(f"Database error during stock adjustment: {err}", "danger")

    return redirect(url_for("products.inventory"))
