from collections import defaultdict
from decimal import Decimal
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle


def _pdf_currency(symbol):
    """Map Unicode currency symbols unsupported by Helvetica to ASCII-safe text."""
    if symbol == "₹":
        return "Rs."
    return symbol or "Rs."


def _compute_gst_breakdown(sale):
    """Aggregate taxable value and GST amount by tax rate from sale items."""
    buckets = defaultdict(lambda: {"taxable": Decimal("0.00"), "tax": Decimal("0.00")})
    for item in sale.items:
        rate = Decimal(item.tax_rate_snapshot or 0).quantize(Decimal("0.01"))
        tax_amt = Decimal(item.tax_amount or 0).quantize(Decimal("0.01"))
        line_total = Decimal(item.line_total or 0).quantize(Decimal("0.01"))
        taxable = line_total - tax_amt
        buckets[rate]["taxable"] += taxable
        buckets[rate]["tax"] += tax_amt
    return sorted(buckets.items(), key=lambda kv: kv[0])


def generate_invoice_pdf(sale, store_config, layout="a4"):
    """Generate a PDF invoice (A4 or 80mm receipt) as bytes using ReportLab."""
    if layout == "receipt":
        return _generate_receipt_pdf(sale, store_config)
    return _generate_a4_pdf(sale, store_config)


def _generate_a4_pdf(sale, cfg):
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    cur = _pdf_currency(cfg.get("CURRENCY_SYMBOL", "₹"))

    margin = 16 * mm
    y = height - margin

    # Store Header
    c.setFont("Helvetica-Bold", 16)
    c.drawString(margin, y, cfg.get("STORE_NAME", "FreshMart Supermarket"))
    c.setFont("Helvetica", 9)
    y -= 13
    if cfg.get("STORE_ADDRESS"):
        c.drawString(margin, y, cfg["STORE_ADDRESS"])
        y -= 12
    contact_parts = []
    if cfg.get("STORE_PHONE"):
        contact_parts.append(f"Phone: {cfg['STORE_PHONE']}")
    if cfg.get("STORE_GSTIN"):
        contact_parts.append(f"GSTIN: {cfg['STORE_GSTIN']}")
    if contact_parts:
        c.drawString(margin, y, " | ".join(contact_parts))
        y -= 12

    # Invoice Header (right-aligned)
    top_y = height - margin
    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(width - margin, top_y, "TAX INVOICE")
    c.setFont("Helvetica", 9)
    c.drawRightString(width - margin, top_y - 14, f"Invoice #: {sale.invoice_number}")
    c.drawRightString(
        width - margin,
        top_y - 26,
        f"Date: {sale.sale_date.strftime('%Y-%m-%d %H:%M')}",
    )
    c.drawRightString(
        width - margin,
        top_y - 38,
        f"Tax Mode: {sale.tax_mode} | Status: {sale.status}",
    )

    if sale.status == "CANCELLED":
        c.setFillColor(colors.red)
        c.setFont("Helvetica-Bold", 11)
        c.drawRightString(width - margin, top_y - 52, "CANCELLED INVOICE")
        c.setFillColor(colors.black)

    y = min(y, top_y - 54) - 8
    c.setStrokeColor(colors.HexColor("#cbd5e1"))
    c.line(margin, y, width - margin, y)
    y -= 16

    # Customer Info
    c.setFont("Helvetica-Bold", 9)
    c.drawString(margin, y, "Billed To:")
    c.setFont("Helvetica", 9)
    cust_name = sale.customer.name if sale.customer else "Walk-in Customer"
    c.drawString(margin + 52, y, cust_name)
    if sale.customer and sale.customer.phone:
        c.drawString(margin + 220, y, f"Phone: {sale.customer.phone}")
    y -= 16

    # Items Table
    rows = [["#", "Item", "Qty", "Rate", "Disc", "GST%", "Tax", "Total"]]
    for idx, item in enumerate(sale.items, start=1):
        rows.append(
            [
                str(idx),
                item.product_name_snapshot[:34],
                f"{Decimal(item.quantity):.2f} {item.unit_snapshot}",
                f"{cur} {Decimal(item.unit_price):.2f}",
                f"{cur} {Decimal(item.discount_amount):.2f}",
                f"{Decimal(item.tax_rate_snapshot):.1f}%",
                f"{cur} {Decimal(item.tax_amount):.2f}",
                f"{cur} {Decimal(item.line_total):.2f}",
            ]
        )

    col_widths = [
        8 * mm,
        58 * mm,
        20 * mm,
        22 * mm,
        18 * mm,
        14 * mm,
        18 * mm,
        20 * mm,
    ]
    table = Table(rows, colWidths=col_widths)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )

    _, table_h = table.wrapOn(c, width - 2 * margin, y)
    if y - table_h < 90 * mm:
        table.drawOn(c, margin, max(40 * mm, y - table_h))
        c.showPage()
        y = height - margin
    else:
        table.drawOn(c, margin, y - table_h)
        y = y - table_h - 14

    # Totals & GST Breakdown side-by-side
    gst_rows = [["GST Rate", "Taxable Val", "GST Amt"]]
    for rate, vals in _compute_gst_breakdown(sale):
        gst_rows.append(
            [
                f"{rate:.1f}%",
                f"{cur} {vals['taxable']:.2f}",
                f"{cur} {vals['tax']:.2f}",
            ]
        )

    gst_table = Table(gst_rows, colWidths=[22 * mm, 28 * mm, 28 * mm])
    gst_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    _, gst_h = gst_table.wrapOn(c, 80 * mm, y)
    gst_table.drawOn(c, margin, y - gst_h)

    # Right side summary totals
    sum_x_label = width - margin - 62 * mm
    sum_x_val = width - margin
    sy = y - 6
    c.setFont("Helvetica", 9)
    summary_lines = [
        ("Items Subtotal:", f"{cur} {Decimal(sale.subtotal):.2f}"),
        ("Item Discounts:", f"-{cur} {Decimal(sale.item_discount_total):.2f}"),
        ("Bill Discount:", f"-{cur} {Decimal(sale.bill_discount_amount):.2f}"),
        ("Total GST:", f"{cur} {Decimal(sale.tax_amount):.2f}"),
    ]
    for label, val in summary_lines:
        c.drawString(sum_x_label, sy, label)
        c.drawRightString(sum_x_val, sy, val)
        sy -= 13

    c.setFont("Helvetica-Bold", 11)
    c.drawString(sum_x_label, sy - 2, "Grand Total:")
    c.drawRightString(sum_x_val, sy - 2, f"{cur} {Decimal(sale.total_amount):.2f}")
    sy -= 18

    c.setFont("Helvetica", 9)
    c.drawString(sum_x_label, sy, "Amount Received:")
    c.drawRightString(sum_x_val, sy, f"{cur} {Decimal(sale.paid_amount):.2f}")
    sy -= 13
    if Decimal(sale.due_amount) > 0:
        c.setFont("Helvetica-Bold", 9)
        c.drawString(sum_x_label, sy, "Balance Due (Credit):")
        c.drawRightString(sum_x_val, sy, f"{cur} {Decimal(sale.due_amount):.2f}")
        sy -= 13

    # Payment Breakdown
    py = min(y - gst_h, sy) - 18
    c.setFont("Helvetica-Bold", 9)
    c.drawString(margin, py, "Payment Details:")
    py -= 13
    c.setFont("Helvetica", 8.5)
    payments = sale.payments.all()
    if payments:
        for p in payments:
            ref = f" (Ref: {p.reference_number})" if p.reference_number else ""
            rev = " [REVERSED]" if p.status == "REVERSED" else ""
            c.drawString(
                margin,
                py,
                f"- {p.payment_method.replace('_', ' ')}: {cur} {Decimal(p.amount):.2f}{ref}{rev}",
            )
            py -= 11
    if Decimal(sale.due_amount) > 0:
        c.drawString(
            margin, py, f"- CUSTOMER CREDIT: {cur} {Decimal(sale.due_amount):.2f}"
        )
        py -= 11

    if sale.status == "CANCELLED" and sale.cancellation_reason:
        py -= 6
        c.setFillColor(colors.red)
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(margin, py, f"Cancellation Reason: {sale.cancellation_reason}")
        c.setFillColor(colors.black)

    # Footer
    c.setFont("Helvetica-Oblique", 8)
    c.setFillColor(colors.HexColor("#64748b"))
    c.drawCentredString(width / 2, 14 * mm, "Thank you for shopping with us!")
    c.save()
    return buf.getvalue()


def _generate_receipt_pdf(sale, cfg):
    """Generate an 80mm thermal receipt PDF."""
    width = 80 * mm
    item_count = len(sale.items)
    pay_count = sale.payments.count()
    height = max(145 * mm, (105 + item_count * 10 + pay_count * 6) * mm)

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=(width, height))
    cur = _pdf_currency(cfg.get("CURRENCY_SYMBOL", "₹"))
    m = 5 * mm
    y = height - 8 * mm

    c.setFont("Helvetica-Bold", 11)
    c.drawCentredString(width / 2, y, cfg.get("STORE_NAME", "FreshMart Supermarket"))
    y -= 11
    c.setFont("Helvetica", 7.5)
    if cfg.get("STORE_ADDRESS"):
        c.drawCentredString(width / 2, y, cfg["STORE_ADDRESS"][:46])
        y -= 9
    if cfg.get("STORE_GSTIN"):
        c.drawCentredString(width / 2, y, f"GSTIN: {cfg['STORE_GSTIN']}")
        y -= 9

    c.line(m, y, width - m, y)
    y -= 10
    c.setFont("Helvetica", 7.5)
    c.drawString(m, y, f"Inv: {sale.invoice_number}")
    c.drawRightString(width - m, y, sale.sale_date.strftime("%d-%m-%y %H:%M"))
    y -= 9
    cust_name = sale.customer.name if sale.customer else "Walk-in"
    c.drawString(m, y, f"Cust: {cust_name[:28]}")
    if sale.status == "CANCELLED":
        c.setFont("Helvetica-Bold", 8)
        c.drawRightString(width - m, y, "CANCELLED")
    y -= 8
    c.line(m, y, width - m, y)
    y -= 10

    c.setFont("Helvetica-Bold", 7.5)
    c.drawString(m, y, "Item")
    c.drawRightString(width - 20 * mm, y, "Qty")
    c.drawRightString(width - m, y, "Amt")
    y -= 9
    c.setFont("Helvetica", 7.5)

    for item in sale.items:
        c.drawString(m, y, item.product_name_snapshot[:22])
        c.drawRightString(width - 20 * mm, y, f"{Decimal(item.quantity):.2f}")
        c.drawRightString(width - m, y, f"{Decimal(item.line_total):.2f}")
        y -= 9

    c.line(m, y, width - m, y)
    y -= 10
    c.drawString(m, y, "Subtotal:")
    c.drawRightString(width - m, y, f"{cur} {Decimal(sale.subtotal):.2f}")
    y -= 9
    if Decimal(sale.discount_amount) > 0:
        c.drawString(m, y, "Discount:")
        c.drawRightString(width - m, y, f"-{cur} {Decimal(sale.discount_amount):.2f}")
        y -= 9
    c.drawString(m, y, "GST Included/Added:")
    c.drawRightString(width - m, y, f"{cur} {Decimal(sale.tax_amount):.2f}")
    y -= 10

    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(m, y, "GRAND TOTAL:")
    c.drawRightString(width - m, y, f"{cur} {Decimal(sale.total_amount):.2f}")
    y -= 11

    c.setFont("Helvetica", 7.5)
    for p in sale.payments.all():
        c.drawString(m, y, p.payment_method.replace("_", " "))
        c.drawRightString(width - m, y, f"{cur} {Decimal(p.amount):.2f}")
        y -= 9
    if Decimal(sale.due_amount) > 0:
        c.drawString(m, y, "Customer Credit Due:")
        c.drawRightString(width - m, y, f"{cur} {Decimal(sale.due_amount):.2f}")
        y -= 9

    y -= 4
    c.line(m, y, width - m, y)
    y -= 10
    c.setFont("Helvetica-Oblique", 7.5)
    c.drawCentredString(width / 2, y, "Thank you! Visit Again.")
    c.save()
    return buf.getvalue()


def generate_repayment_receipt_pdf(payment, customer, prev_balance, new_balance, cfg):
    """Generate a ReportLab PDF payment receipt for customer credit repayment."""
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    cur = _pdf_currency(cfg.get("CURRENCY_SYMBOL", "₹"))

    margin = 20 * mm
    y = height - margin

    c.setFont("Helvetica-Bold", 16)
    c.drawString(margin, y, cfg.get("STORE_NAME", "FreshMart Supermarket"))
    c.setFont("Helvetica", 9)
    y -= 13
    if cfg.get("STORE_ADDRESS"):
        c.drawString(margin, y, cfg["STORE_ADDRESS"])
        y -= 12
    if cfg.get("STORE_PHONE"):
        c.drawString(margin, y, f"Phone: {cfg['STORE_PHONE']}")
        y -= 12

    top_y = height - margin
    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(width - margin, top_y, "PAYMENT RECEIPT")
    c.setFont("Helvetica", 9)
    c.drawRightString(width - margin, top_y - 15, f"Receipt #: {payment.payment_number}")
    c.drawRightString(
        width - margin,
        top_y - 28,
        f"Date: {payment.payment_date.strftime('%Y-%m-%d %H:%M')}",
    )

    y = min(y, top_y - 40) - 10
    c.setStrokeColor(colors.HexColor("#cbd5e1"))
    c.line(margin, y, width - margin, y)
    y -= 20

    c.setFont("Helvetica-Bold", 10)
    c.drawString(margin, y, "Received From:")
    c.setFont("Helvetica", 10)
    c.drawString(margin + 95, y, f"{customer.name} (ID: #{customer.id})")
    y -= 15
    if customer.phone:
        c.drawString(margin + 95, y, f"Phone: {customer.phone}")
        y -= 15
    if customer.address:
        c.drawString(margin + 95, y, f"Address: {customer.address}")
        y -= 15

    y -= 10
    rows = [
        ["Description", "Details"],
        ["Payment Method", payment.payment_method.replace("_", " ")],
        ["Reference Number", payment.reference_number or "-"],
        ["Previous Outstanding Balance", f"{cur} {Decimal(prev_balance):.2f}"],
        ["Amount Paid", f"{cur} {Decimal(payment.amount):.2f}"],
        ["Remaining Outstanding Balance", f"{cur} {Decimal(new_balance):.2f}"],
    ]
    if payment.notes:
        rows.append(["Notes", payment.notes])

    table = Table(rows, colWidths=[65 * mm, 105 * mm])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 4), (-1, 4), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    _, th = table.wrapOn(c, width - 2 * margin, y)
    table.drawOn(c, margin, y - th)

    c.setFont("Helvetica-Oblique", 8.5)
    c.setFillColor(colors.HexColor("#64748b"))
    c.drawCentredString(width / 2, 20 * mm, "Thank you for your payment!")
    c.save()
    return buf.getvalue()


def generate_purchase_pdf(purchase, cfg):
    """Generate a ReportLab PDF report for a supplier purchase order/bill."""
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    cur = _pdf_currency(cfg.get("CURRENCY_SYMBOL", "₹"))

    margin = 16 * mm
    y = height - margin

    c.setFont("Helvetica-Bold", 16)
    c.drawString(margin, y, cfg.get("STORE_NAME", "FreshMart Supermarket"))
    c.setFont("Helvetica", 9)
    y -= 13
    if cfg.get("STORE_ADDRESS"):
        c.drawString(margin, y, cfg["STORE_ADDRESS"])
        y -= 12

    top_y = height - margin
    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(width - margin, top_y, "PURCHASE REPORT")
    c.setFont("Helvetica", 9)
    c.drawRightString(width - margin, top_y - 14, f"Ref #: {purchase.purchase_number}")
    if purchase.supplier_invoice_number:
        c.drawRightString(
            width - margin,
            top_y - 26,
            f"Supplier Inv #: {purchase.supplier_invoice_number}",
        )
    c.drawRightString(
        width - margin,
        top_y - 38,
        f"Date: {purchase.purchase_date.strftime('%Y-%m-%d %H:%M')} | {purchase.status}",
    )

    y = min(y, top_y - 46) - 8
    c.setStrokeColor(colors.HexColor("#cbd5e1"))
    c.line(margin, y, width - margin, y)
    y -= 16

    c.setFont("Helvetica-Bold", 9)
    c.drawString(margin, y, "Supplier:")
    c.setFont("Helvetica", 9)
    c.drawString(margin + 52, y, purchase.supplier.name)
    if purchase.supplier.phone:
        c.drawString(margin + 220, y, f"Phone: {purchase.supplier.phone}")
    y -= 16

    rows = [["#", "Product", "Qty", "Cost", "Disc", "GST%", "Tax", "Total"]]
    for idx, item in enumerate(purchase.items, start=1):
        rows.append(
            [
                str(idx),
                item.product_name_snapshot[:34],
                f"{Decimal(item.quantity):.2f} {item.unit_snapshot}",
                f"{cur} {Decimal(item.unit_cost):.2f}",
                f"{cur} {Decimal(item.discount_amount):.2f}",
                f"{Decimal(item.tax_rate_snapshot):.1f}%",
                f"{cur} {Decimal(item.tax_amount):.2f}",
                f"{cur} {Decimal(item.line_total):.2f}",
            ]
        )

    col_widths = [
        8 * mm,
        58 * mm,
        20 * mm,
        22 * mm,
        18 * mm,
        14 * mm,
        18 * mm,
        20 * mm,
    ]
    table = Table(rows, colWidths=col_widths)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    _, table_h = table.wrapOn(c, width - 2 * margin, y)
    table.drawOn(c, margin, max(45 * mm, y - table_h))
    sy = max(45 * mm, y - table_h) - 18

    sum_x_label = width - margin - 62 * mm
    sum_x_val = width - margin
    c.setFont("Helvetica", 9)
    for label, val in [
        ("Subtotal:", f"{cur} {Decimal(purchase.subtotal):.2f}"),
        ("Discount:", f"-{cur} {Decimal(purchase.discount_amount):.2f}"),
        ("Total GST:", f"{cur} {Decimal(purchase.tax_amount):.2f}"),
    ]:
        c.drawString(sum_x_label, sy, label)
        c.drawRightString(sum_x_val, sy, val)
        sy -= 13

    c.setFont("Helvetica-Bold", 11)
    c.drawString(sum_x_label, sy - 2, "Grand Total:")
    c.drawRightString(sum_x_val, sy - 2, f"{cur} {Decimal(purchase.total_amount):.2f}")
    sy -= 18

    c.setFont("Helvetica", 9)
    c.drawString(sum_x_label, sy, "Amount Paid:")
    c.drawRightString(sum_x_val, sy, f"{cur} {Decimal(purchase.paid_amount):.2f}")
    sy -= 13
    c.drawString(sum_x_label, sy, "Outstanding Due:")
    c.drawRightString(sum_x_val, sy, f"{cur} {Decimal(purchase.due_amount):.2f}")

    c.save()
    return buf.getvalue()


def generate_report_pdf(title, period_label, summary_pairs, headers, rows, cfg):
    """Generate a generic multi-page A4 ReportLab PDF for any analytical report."""
    from datetime import datetime, timezone

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    margin = 14 * mm
    usable_w = width - 2 * margin
    y = height - margin

    def draw_header():
        nonlocal y
        y = height - margin
        c.setFont("Helvetica-Bold", 14)
        c.drawString(margin, y, cfg.get("STORE_NAME", "FreshMart Supermarket"))
        c.setFont("Helvetica-Bold", 12)
        c.drawRightString(width - margin, y, title)
        y -= 14
        c.setFont("Helvetica", 8.5)
        c.drawString(margin, y, f"Reporting Period: {period_label}")
        c.drawRightString(
            width - margin,
            y,
            f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        )
        y -= 8
        c.setStrokeColor(colors.HexColor("#cbd5e1"))
        c.line(margin, y, width - margin, y)
        y -= 14

    draw_header()

    if summary_pairs:
        c.setFont("Helvetica-Bold", 9)
        c.drawString(margin, y, "Summary Totals")
        y -= 12
        c.setFont("Helvetica", 8.5)
        for idx, (label, val) in enumerate(summary_pairs):
            col_x = margin if idx % 2 == 0 else margin + usable_w / 2
            c.drawString(col_x, y, f"{label}: {val}")
            if idx % 2 == 1 or idx == len(summary_pairs) - 1:
                y -= 12
        y -= 6

    if headers and rows:
        col_count = len(headers)
        col_w = usable_w / col_count
        chunk_size = 28
        for start in range(0, len(rows), chunk_size):
            chunk = [headers] + rows[start : start + chunk_size]
            tbl = Table(chunk, colWidths=[col_w] * col_count)
            tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                        (
                            "ROWBACKGROUNDS",
                            (0, 1),
                            (-1, -1),
                            [colors.white, colors.HexColor("#f8fafc")],
                        ),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ]
                )
            )
            _, th = tbl.wrapOn(c, usable_w, y)
            if y - th < 18 * mm:
                c.showPage()
                draw_header()
            tbl.drawOn(c, margin, y - th)
            y = y - th - 10
            if start + chunk_size < len(rows):
                c.showPage()
                draw_header()

    c.save()
    return buf.getvalue()


def generate_payment_receipt_pdf(payment, cfg):
    """Generate a ReportLab PDF receipt for any payment (sale receipt or credit repayment)."""
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    cur = _pdf_currency(cfg.get("CURRENCY_SYMBOL", "₹"))

    margin = 20 * mm
    y = height - margin

    c.setFont("Helvetica-Bold", 16)
    c.drawString(margin, y, cfg.get("STORE_NAME", "FreshMart Supermarket"))
    c.setFont("Helvetica", 9)
    y -= 13
    if cfg.get("STORE_ADDRESS"):
        c.drawString(margin, y, cfg["STORE_ADDRESS"])
        y -= 12
    if cfg.get("STORE_PHONE"):
        c.drawString(margin, y, f"Phone: {cfg['STORE_PHONE']}")
        y -= 12

    top_y = height - margin
    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(width - margin, top_y, "PAYMENT RECEIPT")
    c.setFont("Helvetica", 9)
    c.drawRightString(width - margin, top_y - 15, f"Receipt #: {payment.payment_number}")
    c.drawRightString(
        width - margin,
        top_y - 28,
        f"Date: {payment.payment_date.strftime('%Y-%m-%d %H:%M')}",
    )
    c.drawRightString(width - margin, top_y - 40, f"Status: {payment.status}")

    y = min(y, top_y - 48) - 10
    c.setStrokeColor(colors.HexColor("#cbd5e1"))
    c.line(margin, y, width - margin, y)
    y -= 20

    cust_name = payment.customer.name if payment.customer else "Walk-in Customer"
    c.setFont("Helvetica-Bold", 10)
    c.drawString(margin, y, "Customer:")
    c.setFont("Helvetica", 10)
    c.drawString(margin + 75, y, cust_name)
    y -= 16

    rows = [
        ["Field", "Details"],
        ["Receipt Number", payment.payment_number],
        ["Payment Type", payment.payment_type.replace("_", " ")],
        [
            "Related Invoice",
            payment.sale.invoice_number if payment.sale else "-",
        ],
        ["Payment Method", payment.payment_method.replace("_", " ")],
        ["Reference ID", payment.reference_number or "-"],
        ["Amount Received", f"{cur} {Decimal(payment.amount):.2f}"],
    ]
    if payment.customer:
        rows.append(
            [
                "Remaining Customer Balance",
                f"{cur} {Decimal(payment.customer.current_balance):.2f}",
            ]
        )
    if payment.notes:
        rows.append(["Notes", payment.notes])

    table = Table(rows, colWidths=[65 * mm, 105 * mm])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    _, th = table.wrapOn(c, width - 2 * margin, y)
    table.drawOn(c, margin, y - th)

    c.setFont("Helvetica-Oblique", 8.5)
    c.setFillColor(colors.HexColor("#64748b"))
    c.drawCentredString(width / 2, 20 * mm, "Thank you for your payment!")
    c.save()
    return buf.getvalue()


def generate_purchase_pdf(purchase, cfg):
    """Generate a ReportLab PDF report for a supplier purchase order/bill."""
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    cur = _pdf_currency(cfg.get("CURRENCY_SYMBOL", "₹"))

    margin = 16 * mm
    y = height - margin

    c.setFont("Helvetica-Bold", 16)
    c.drawString(margin, y, cfg.get("STORE_NAME", "FreshMart Supermarket"))
    c.setFont("Helvetica", 9)
    y -= 13
    if cfg.get("STORE_ADDRESS"):
        c.drawString(margin, y, cfg["STORE_ADDRESS"])
        y -= 12

    top_y = height - margin
    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(width - margin, top_y, "PURCHASE REPORT")
    c.setFont("Helvetica", 9)
    c.drawRightString(width - margin, top_y - 14, f"Ref #: {purchase.purchase_number}")
    if purchase.supplier_invoice_number:
        c.drawRightString(
            width - margin,
            top_y - 26,
            f"Supplier Inv #: {purchase.supplier_invoice_number}",
        )
    c.drawRightString(
        width - margin,
        top_y - 38,
        f"Date: {purchase.purchase_date.strftime('%Y-%m-%d %H:%M')} | {purchase.status}",
    )

    y = min(y, top_y - 46) - 8
    c.setStrokeColor(colors.HexColor("#cbd5e1"))
    c.line(margin, y, width - margin, y)
    y -= 16

    c.setFont("Helvetica-Bold", 9)
    c.drawString(margin, y, "Supplier:")
    c.setFont("Helvetica", 9)
    c.drawString(margin + 52, y, purchase.supplier.name)
    if purchase.supplier.phone:
        c.drawString(margin + 220, y, f"Phone: {purchase.supplier.phone}")
    y -= 16

    rows = [["#", "Product", "Qty", "Cost", "Disc", "GST%", "Tax", "Total"]]
    for idx, item in enumerate(purchase.items, start=1):
        rows.append(
            [
                str(idx),
                item.product_name_snapshot[:34],
                f"{Decimal(item.quantity):.2f} {item.unit_snapshot}",
                f"{cur} {Decimal(item.unit_cost):.2f}",
                f"{cur} {Decimal(item.discount_amount):.2f}",
                f"{Decimal(item.tax_rate_snapshot):.1f}%",
                f"{cur} {Decimal(item.tax_amount):.2f}",
                f"{cur} {Decimal(item.line_total):.2f}",
            ]
        )

    col_widths = [
        8 * mm,
        58 * mm,
        20 * mm,
        22 * mm,
        18 * mm,
        14 * mm,
        18 * mm,
        20 * mm,
    ]
    table = Table(rows, colWidths=col_widths)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    _, table_h = table.wrapOn(c, width - 2 * margin, y)
    table.drawOn(c, margin, max(45 * mm, y - table_h))
    sy = max(45 * mm, y - table_h) - 18

    sum_x_label = width - margin - 62 * mm
    sum_x_val = width - margin
    c.setFont("Helvetica", 9)
    for label, val in [
        ("Subtotal:", f"{cur} {Decimal(purchase.subtotal):.2f}"),
        ("Discount:", f"-{cur} {Decimal(purchase.discount_amount):.2f}"),
        ("Total GST:", f"{cur} {Decimal(purchase.tax_amount):.2f}"),
    ]:
        c.drawString(sum_x_label, sy, label)
        c.drawRightString(sum_x_val, sy, val)
        sy -= 13

    c.setFont("Helvetica-Bold", 11)
    c.drawString(sum_x_label, sy - 2, "Grand Total:")
    c.drawRightString(sum_x_val, sy - 2, f"{cur} {Decimal(purchase.total_amount):.2f}")
    sy -= 18

    c.setFont("Helvetica", 9)
    c.drawString(sum_x_label, sy, "Amount Paid:")
    c.drawRightString(sum_x_val, sy, f"{cur} {Decimal(purchase.paid_amount):.2f}")
    sy -= 13
    c.drawString(sum_x_label, sy, "Outstanding Due:")
    c.drawRightString(sum_x_val, sy, f"{cur} {Decimal(purchase.due_amount):.2f}")

    c.save()
    return buf.getvalue()


def generate_report_pdf(title, period_label, summary_pairs, headers, rows, cfg):
    """Generate a generic multi-page A4 ReportLab PDF for any analytical report."""
    from datetime import datetime, timezone

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    margin = 14 * mm
    usable_w = width - 2 * margin
    y = height - margin

    def draw_header():
        nonlocal y
        y = height - margin
        c.setFont("Helvetica-Bold", 14)
        c.drawString(margin, y, cfg.get("STORE_NAME", "FreshMart Supermarket"))
        c.setFont("Helvetica-Bold", 12)
        c.drawRightString(width - margin, y, title)
        y -= 14
        c.setFont("Helvetica", 8.5)
        c.drawString(margin, y, f"Reporting Period: {period_label}")
        c.drawRightString(
            width - margin,
            y,
            f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        )
        y -= 8
        c.setStrokeColor(colors.HexColor("#cbd5e1"))
        c.line(margin, y, width - margin, y)
        y -= 14

    draw_header()

    if summary_pairs:
        c.setFont("Helvetica-Bold", 9)
        c.drawString(margin, y, "Summary Totals")
        y -= 12
        c.setFont("Helvetica", 8.5)
        for idx, (label, val) in enumerate(summary_pairs):
            col_x = margin if idx % 2 == 0 else margin + usable_w / 2
            c.drawString(col_x, y, f"{label}: {val}")
            if idx % 2 == 1 or idx == len(summary_pairs) - 1:
                y -= 12
        y -= 6

    if headers and rows:
        col_count = len(headers)
        col_w = usable_w / col_count
        chunk_size = 28
        for start in range(0, len(rows), chunk_size):
            chunk = [headers] + rows[start : start + chunk_size]
            tbl = Table(chunk, colWidths=[col_w] * col_count)
            tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                        (
                            "ROWBACKGROUNDS",
                            (0, 1),
                            (-1, -1),
                            [colors.white, colors.HexColor("#f8fafc")],
                        ),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ]
                )
            )
            _, th = tbl.wrapOn(c, usable_w, y)
            if y - th < 18 * mm:
                c.showPage()
                draw_header()
            tbl.drawOn(c, margin, y - th)
            y = y - th - 10
            if start + chunk_size < len(rows):
                c.showPage()
                draw_header()

    c.save()
    return buf.getvalue()


