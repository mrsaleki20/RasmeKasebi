"""محاسبات مستقل فاکتور فروش؛ بدون وابستگی به رابط کاربری یا پایگاه داده."""
from decimal import Decimal, ROUND_HALF_UP

ZERO = Decimal("0")


def _decimal(value, label):
    try:
        result = Decimal(str(value))
    except Exception:
        raise ValueError("مقدار «{}» معتبر نیست.".format(label))
    if not result.is_finite():
        raise ValueError("مقدار «{}» معتبر نیست.".format(label))
    return result


def _money(value):
    return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calculate_sales_invoice(lines, document_discount_minor=0, freight_minor=0):
    """Calculate sales amounts; output VAT is charged after all discounts."""
    if not lines:
        raise ValueError("فاکتور فروش باید حداقل یک ردیف داشته باشد.")
    prepared, gross_total, line_discounts = [], 0, 0
    for index, line in enumerate(lines, 1):
        product_id = str(line.get("product_id") or "").strip()
        quantity = _decimal(line.get("quantity"), "مقدار ردیف {}".format(index))
        pricing_quantity = _decimal(line.get("pricing_quantity", quantity), "مبنای قیمت ردیف {}".format(index))
        price = int(line.get("unit_price_minor", 0))
        discount = int(line.get("line_discount_minor", 0) or 0)
        rate = _decimal(line.get("vat_rate_snapshot", 0), "نرخ مالیات")
        category = line.get("tax_category", "taxable")
        if not product_id or quantity <= ZERO or pricing_quantity <= ZERO or price < 0 or discount < 0 or rate < ZERO:
            raise ValueError("مشخصات ردیف فروش معتبر نیست.")
        if category not in ("taxable", "exempt", "out_of_scope"):
            raise ValueError("طبقه مالیاتی ردیف معتبر نیست.")
        gross = _money(pricing_quantity * price)
        if discount > gross:
            raise ValueError("تخفیف ردیف نمی‌تواند از مبلغ ناخالص بیشتر باشد.")
        post_line = gross - discount
        gross_total += gross
        line_discounts += discount
        prepared.append({**line, "gross_minor": gross, "post_line_discount_minor": post_line,
                         "vat_rate_snapshot": rate, "tax_category": category})

    invoice_discount = int(document_discount_minor or 0)
    freight = int(freight_minor or 0)
    distributable = sum(row["post_line_discount_minor"] for row in prepared)
    if invoice_discount < 0 or invoice_discount > distributable:
        raise ValueError("تخفیف کل فاکتور معتبر نیست.")
    if freight < 0:
        raise ValueError("هزینه حمل نمی‌تواند منفی باشد.")

    allocated = [0] * len(prepared)
    fractions = []
    if invoice_discount and distributable:
        for index, row in enumerate(prepared):
            raw = Decimal(invoice_discount) * Decimal(row["post_line_discount_minor"]) / Decimal(distributable)
            base = int(raw.to_integral_value(rounding="ROUND_FLOOR"))
            allocated[index] = base
            fractions.append((raw - Decimal(base), index))
        for _fraction, index in sorted(fractions, reverse=True)[:invoice_discount - sum(allocated)]:
            allocated[index] += 1

    result_lines, vat_total, taxable_basis = [], 0, 0
    for index, row in enumerate(prepared):
        basis = row["post_line_discount_minor"] - allocated[index]
        vat = _money(Decimal(basis) * row["vat_rate_snapshot"] / Decimal("100")) if row["tax_category"] == "taxable" else 0
        vat_total += vat
        taxable_basis += basis if row["tax_category"] == "taxable" else 0
        row.update({"document_discount_allocated_minor": allocated[index],
                    "net_tax_basis_minor": basis, "vat_amount_minor": vat})
        row.pop("post_line_discount_minor", None)
        result_lines.append(row)
    net_before_vat = gross_total - line_discounts - invoice_discount + freight
    return {"lines": result_lines, "gross_minor": gross_total,
            "line_discount_minor": line_discounts, "document_discount_minor": invoice_discount,
            "freight_minor": freight, "taxable_basis_minor": taxable_basis,
            "vat_amount_minor": vat_total, "output_vat_minor": vat_total,
            "net_before_vat_minor": net_before_vat,
            "final_amount_minor": net_before_vat + vat_total}
