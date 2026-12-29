"""Pure calculations for sale packaging; no UI or database dependency."""
from decimal import Decimal, ROUND_HALF_UP

ZERO = Decimal("0")


def dec(value, field_name):
    try:
        result = Decimal(str(value))
    except Exception:
        raise ValueError("مقدار معتبر برای «{0}» وارد کنید.".format(field_name))
    if not result.is_finite():
        raise ValueError("مقدار «{0}» معتبر نیست.".format(field_name))
    return result


def calculate_packaged_sale(total_weight, gross_weight_per_pack, tare_weight_per_pack,
                             unit_price_minor, quantity_basis="gross_including_tare"):
    """Calculate sales packs, tare and net inventory deduction.

    gross_weight_per_pack is the filled package weight including the empty
    container. tare_weight_per_pack is the empty container's weight.
    quantity_basis:
      - gross_including_tare: total_weight includes every container.
      - net_product: total_weight is product-only net weight.
    Amount is priced per output sales package; inventory deduction is always
    the net product weight, never the empty packaging.
    """
    total = dec(total_weight, "وزن کل")
    gross_pack = dec(gross_weight_per_pack, "وزن هر بسته پُر")
    tare_pack = dec(tare_weight_per_pack, "وزن ظرف خالی هر بسته")
    if total <= ZERO or gross_pack <= ZERO:
        raise ValueError("وزن کل و وزن هر بسته باید بیشتر از صفر باشند.")
    if tare_pack < ZERO or tare_pack >= gross_pack:
        raise ValueError("وزن ظرف باید صفر یا کمتر از وزن بسته پُر باشد.")
    net_pack = gross_pack - tare_pack
    if quantity_basis == "gross_including_tare":
        pack_count_exact = total / gross_pack
        total_gross = total
        total_tare = pack_count_exact * tare_pack
        net_product = total - total_tare
    elif quantity_basis == "net_product":
        pack_count_exact = total / net_pack
        net_product = total
        total_tare = pack_count_exact * tare_pack
        total_gross = net_product + total_tare
    else:
        raise ValueError("مبنای وزن فروش معتبر نیست.")

    # Allow fractional pack counts only when the package unit permits it; caller
    # can enforce integer packages for boxes/cartons.
    pack_count = pack_count_exact.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    unit_price = int(unit_price_minor)
    if unit_price < 0:
        raise ValueError("قیمت هر بسته نمی‌تواند منفی باشد.")
    amount = int((pack_count * Decimal(unit_price)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return {
        "pack_count": pack_count,
        "gross_weight": total_gross,
        "tare_weight": total_tare,
        "net_product_weight": net_product,
        "gross_weight_per_pack": gross_pack,
        "tare_weight_per_pack": tare_pack,
        "net_product_per_pack": net_pack,
        "unit_price_minor": unit_price,
        "line_amount_minor": amount,
        "quantity_basis": quantity_basis,
    }


def split_packaged_sale_across_sources(pack_count, net_product_per_pack, allocations):
    """Validate a package-count split across inventory sources.

    allocations: [{source_id, package_count}]. Returns per-source package and
    net-weight quantities. It never allocates full source stock implicitly.
    """
    requested = dec(pack_count, "تعداد بسته فروش")
    net_per = dec(net_product_per_pack, "وزن خالص هر بسته")
    if requested <= ZERO or net_per <= ZERO:
        raise ValueError("تعداد بسته و وزن خالص هر بسته باید مثبت باشند.")
    normalized = []
    total = ZERO
    seen = set()
    for row in allocations:
        source_id = str(row.get("source_id") or "").strip()
        count = dec(row.get("package_count", 0), "تعداد بسته تخصیص‌یافته")
        if not source_id or source_id in seen:
            raise ValueError("منبع موجودی نامعتبر یا تکراری است.")
        if count < ZERO:
            raise ValueError("تعداد بسته تخصیص‌یافته نمی‌تواند منفی باشد.")
        seen.add(source_id)
        total += count
        normalized.append({
            "source_id": source_id,
            "package_count": count,
            "net_product_weight": count * net_per,
        })
    if total != requested:
        raise ValueError("جمع بسته‌های تخصیص‌یافته باید دقیقاً با تعداد بسته فروش برابر باشد.")
    return normalized
