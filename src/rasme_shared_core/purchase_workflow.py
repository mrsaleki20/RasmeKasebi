"""Purchase invoice and purchase return calculations; UI/database independent."""
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

ZERO = Decimal("0")


def _decimal(value, label):
    try:
        result = Decimal(str(value))
    except Exception:
        raise ValueError("مقدار «{0}» معتبر نیست.".format(label))
    if not result.is_finite():
        raise ValueError("مقدار «{0}» معتبر نیست.".format(label))
    return result


def _money(value):
    return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calculate_purchase_invoice(lines, document_discount_minor=0, freight_minor=0):
    """Calculate a purchase invoice with VAT after line and global discounts.

    Lines are assumed owned purchases, never consignment receipts.
    Tax categories: taxable, exempt, out_of_scope. VAT rate is snapshotted per line.
    Global discount is distributed proportionally over post-line-discount values.
    """
    if not lines:
        raise ValueError("فاکتور خرید باید حداقل یک ردیف داشته باشد.")
    prepared = []
    gross_total = 0
    line_discounts = 0
    for index, line in enumerate(lines, 1):
        product_id = str(line.get("product_id") or "").strip()
        # ``quantity`` remains the legacy/package quantity.  New purchase rows
        # provide an explicit price basis (actual measured weight) so prices
        # are never multiplied by carton/sack/pack counts.
        quantity = _decimal(line.get("quantity"), "مقدار ردیف {0}".format(index))
        pricing_quantity = _decimal(
            line.get("pricing_quantity", quantity),
            "مقدار مبنای قیمت ردیف {0}".format(index),
        )
        pricing_unit_code = str(line.get("pricing_unit_code") or line.get("unit_code") or "").strip()
        unit_price = int(line.get("unit_price_minor", 0))
        discount = int(line.get("line_discount_minor", 0) or 0)
        rate = _decimal(line.get("vat_rate_snapshot", 0), "نرخ مالیات")
        category = line.get("tax_category", "taxable")
        if (not product_id or quantity <= ZERO or pricing_quantity <= ZERO or
                unit_price < 0 or discount < 0 or rate < ZERO):
            raise ValueError("مشخصات ردیف خرید معتبر نیست.")
        if category not in ("taxable", "exempt", "out_of_scope"):
            raise ValueError("طبقه مالیاتی ردیف معتبر نیست.")
        gross = _money(pricing_quantity * unit_price)
        if discount > gross:
            raise ValueError("تخفیف ردیف نمی‌تواند از مبلغ ناخالص بیشتر باشد.")
        post_line_discount = gross - discount
        gross_total += gross
        line_discounts += discount
        prepared.append({
            "product_id": product_id, "quantity": quantity,
            "unit_code": str(line.get("unit_code") or "").strip(),
            "pricing_quantity": pricing_quantity,
            "pricing_unit_code": pricing_unit_code,
            "unit_price_minor": unit_price, "gross_minor": gross,
            "discount_minor": discount, "post_line_discount_minor": post_line_discount,
            "tax_category": category, "vat_rate_snapshot": rate,
            "input_credit_eligible": bool(line.get("input_credit_eligible", True)) and category == "taxable",
        })
    invoice_discount = int(document_discount_minor or 0)
    freight = int(freight_minor or 0)
    distributable = sum(row["post_line_discount_minor"] for row in prepared)
    if invoice_discount < 0 or invoice_discount > distributable:
        raise ValueError("تخفیف کل فاکتور معتبر نیست.")
    if freight < 0:
        raise ValueError("هزینه حمل نمی‌تواند منفی باشد.")

    # Largest-remainder allocation keeps distributed line discounts exactly equal
    # to the document discount, avoiding rounding drift across invoice rows.
    allocated = [0] * len(prepared)
    fractions = []
    if invoice_discount and distributable:
        for index, row in enumerate(prepared):
            raw = Decimal(invoice_discount) * Decimal(row["post_line_discount_minor"]) / Decimal(distributable)
            base = int(raw.to_integral_value(rounding="ROUND_FLOOR"))
            allocated[index] = base
            fractions.append((raw - Decimal(base), index))
        remainder = invoice_discount - sum(allocated)
        for _fraction, index in sorted(fractions, reverse=True)[:remainder]:
            allocated[index] += 1

    normalized = []
    vat_total = 0
    input_vat_credit = 0
    input_vat_noncredit = 0
    taxable_basis = 0
    for index, row in enumerate(prepared):
        basis = row["post_line_discount_minor"] - allocated[index]
        vat = _money(Decimal(basis) * row["vat_rate_snapshot"] / Decimal("100")) if row["tax_category"] == "taxable" else 0
        eligible = row["input_credit_eligible"]
        if row["tax_category"] == "taxable":
            if eligible:
                input_vat_credit += vat
            else:
                input_vat_noncredit += vat
        taxable_basis += basis if row["tax_category"] == "taxable" else 0
        vat_total += vat
        row.update({
            "document_discount_allocated_minor": allocated[index],
            "net_tax_basis_minor": basis,
            "vat_amount_minor": vat,
            "input_credit_eligible": eligible,
        })
        row.pop("post_line_discount_minor", None)
        normalized.append(row)

    net_before_vat = gross_total - line_discounts - invoice_discount + freight
    return {
        "lines": normalized,
        "gross_minor": gross_total,
        "line_discount_minor": line_discounts,
        "document_discount_minor": invoice_discount,
        "freight_minor": freight,
        "taxable_basis_minor": taxable_basis,
        "vat_amount_minor": vat_total,
        "input_vat_credit_minor": input_vat_credit,
        "input_vat_noncredit_minor": input_vat_noncredit,
        "net_before_vat_minor": net_before_vat,
        "final_amount_minor": net_before_vat + vat_total,
    }


def calculate_purchase_return(original_line, returned_quantity, prior_returned_quantity=0):
    """Compute a proportional purchase return credit, guarded against over-return."""
    original_qty = _decimal(original_line.get("quantity"), "مقدار اصلی")
    returned = _decimal(returned_quantity, "مقدار برگشتی")
    prior = _decimal(prior_returned_quantity, "مقدار برگشتی قبلی")
    if original_qty <= ZERO or returned <= ZERO or prior < ZERO:
        raise ValueError("مقادیر برگشت از خرید معتبر نیستند.")
    if prior + returned > original_qty:
        raise ValueError("مقدار برگشتی از مقدار خریداری‌شده بیشتر است.")
    # Calculate the incremental share between the rounded cumulative totals.
    # This prevents repeated partial returns from accumulating rounding drift.
    previous_ratio = prior / original_qty
    cumulative_ratio = (prior + returned) / original_qty
    original_net = Decimal(int(original_line.get("net_tax_basis_minor", 0)))
    original_vat = Decimal(int(original_line.get("vat_amount_minor", 0)))
    net_credit = _money(original_net * cumulative_ratio) - _money(original_net * previous_ratio)
    vat_credit = _money(original_vat * cumulative_ratio) - _money(original_vat * previous_ratio)
    if original_line.get("tax_category", "taxable") != "taxable":
        vat_credit = 0
    eligible = bool(original_line.get("input_credit_eligible", True))
    return {
        "returned_quantity": returned,
        "remaining_returnable_quantity": original_qty - prior - returned,
        "net_credit_minor": net_credit,
        "vat_credit_minor": vat_credit,
        "input_credit_reversal_minor": vat_credit if eligible else 0,
        "supplier_credit_minor": net_credit + vat_credit,
    }
