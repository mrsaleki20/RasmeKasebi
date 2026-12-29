"""Inventory valuation primitives for owned store stock (IAS-2 compatible methods).

Amounts are integer minor currency units; quantities and unit costs are Decimal.
Consignment stock is deliberately excluded from owned-stock valuation.
"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

FIFO = "FIFO"
MOVING_AVERAGE = "میانگین موزون متحرک"
SUPPORTED_METHODS = (MOVING_AVERAGE, FIFO)


class InventoryValuationError(ValueError):
    pass


def _decimal(value, label):
    try:
        result = Decimal(str(value if value is not None else "0"))
    except (InvalidOperation, TypeError, ValueError):
        raise InventoryValuationError("{} معتبر نیست.".format(label))
    if not result.is_finite():
        raise InventoryValuationError("{} معتبر نیست.".format(label))
    return result


def _money(value):
    return int(_decimal(value, "مبلغ").quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _validated_layers(layers):
    """Normalize and validate every layer before any early-return decision."""
    normalized = []
    for index, layer in enumerate(layers or ()):
        if not hasattr(layer, "get"):
            raise InventoryValuationError("ساختار لایهٔ موجودی معتبر نیست.")
        qty = _decimal(layer.get("quantity", 0), "موجودی")
        cost = _decimal(layer.get("unit_cost_minor", 0), "بهای واحد")
        if qty < 0 or cost < 0:
            raise InventoryValuationError("موجودی و بهای واحد نمی‌توانند منفی باشند.")
        normalized.append({"quantity": qty, "unit_cost_minor": cost,
                           "source_id": str(layer.get("source_id") or ""),
                           "layer_index": index})
    return normalized


def moving_average_unit_cost(layers):
    """Return current weighted-average cost per base unit from remaining layers.

    Each layer is a mapping with ``quantity`` and ``unit_cost_minor``. Empty
    quantities are ignored. Returns Decimal(0) for an empty stock pool.
    """
    quantity = Decimal("0")
    value = Decimal("0")
    for layer in _validated_layers(layers):
        quantity += layer["quantity"]
        value += layer["quantity"] * layer["unit_cost_minor"]
    if quantity <= 0:
        return Decimal("0")
    return value / quantity


def calculate_moving_average_cost(quantity, layers):
    """Calculate COGS for a quantity issued from a moving-average stock pool."""
    qty = _decimal(quantity, "مقدار خروج")
    if qty < 0:
        raise InventoryValuationError("مقدار خروج نمی‌تواند منفی باشد.")
    available = sum((_decimal(x.get("quantity", 0), "موجودی") for x in layers or ()), Decimal("0"))
    if qty > available:
        raise InventoryValuationError("مقدار خروج از موجودی قابل ارزش‌گذاری بیشتر است.")
    unit_cost = moving_average_unit_cost(layers)
    return {"quantity": qty, "unit_cost_minor": unit_cost,
            "cost_minor": _money(qty * unit_cost)}


def calculate_fifo_cost(quantity, layers):
    """Consume oldest remaining layers first; layer order must be oldest-first.

    Each layer needs ``quantity`` and ``unit_cost_minor``. The returned
    allocations are suitable for an immutable COGS audit record.
    """
    remaining = _decimal(quantity, "مقدار خروج")
    if remaining < 0:
        raise InventoryValuationError("مقدار خروج نمی‌تواند منفی باشد.")
    normalized = _validated_layers(layers)
    available = sum((x["quantity"] for x in normalized), Decimal("0"))
    if remaining > available:
        raise InventoryValuationError("مقدار خروج از موجودی قابل ارزش‌گذاری بیشتر است.")
    allocations, total_cost = [], Decimal("0")
    for layer in normalized:
        if remaining <= 0:
            break
        used = min(layer["quantity"], remaining)
        if used:
            value = used * layer["unit_cost_minor"]
            total_cost += value
            allocations.append({"layer_index": layer["layer_index"], "quantity": used,
                                "unit_cost_minor": layer["unit_cost_minor"], "cost_minor": _money(value),
                                "source_id": layer["source_id"]})
            remaining -= used
    total_cost_minor = _money(total_cost)
    # Individual layer rounding can differ from rounding the total. Reconcile
    # the residual to the last allocation so the audit allocations always add up.
    if allocations:
        allocations[-1]["cost_minor"] += total_cost_minor - sum(
            item["cost_minor"] for item in allocations)
    return {"quantity": _decimal(quantity, "مقدار خروج"),
            "cost_minor": total_cost_minor, "allocations": allocations}


def validate_valuation_method(method):
    value = str(method or "").strip()
    if value not in SUPPORTED_METHODS:
        raise InventoryValuationError("روش ارزش‌گذاری باید میانگین موزون متحرک یا FIFO باشد.")
    return value


def summarize_inventory_valuation(rows):
    """Summarize owned-stock quantities and values by product/warehouse."""
    result = {}
    for row in rows or ():
        if str(row.get("source_type") or "") == "امانی":
            continue
        key = (str(row.get("product_id") or ""), str(row.get("warehouse_id") or ""))
        item = result.setdefault(key, {"product_id": key[0], "warehouse_id": key[1],
                                       "quantity": Decimal("0"), "value_minor": 0})
        qty = _decimal(row.get("quantity", 0), "موجودی")
        unit_cost = _decimal(row.get("unit_cost_minor", 0), "بهای واحد")
        if qty < 0 or unit_cost < 0:
            raise InventoryValuationError("موجودی و بهای واحد نمی‌توانند منفی باشند.")
        item["quantity"] += qty
        item["value_minor"] += _money(qty * unit_cost)
    return list(result.values())
