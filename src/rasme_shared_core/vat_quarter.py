"""Internal Jalali-quarter VAT aggregation; no tax-authority integration."""
from collections import defaultdict

VALID_TYPES = {"purchase_invoice", "purchase_return", "sales_invoice", "sales_return"}
PROFORMA_TYPES = {"purchase_proforma", "sales_proforma"}


def jalali_quarter(month):
    month = int(month)
    if month < 1 or month > 12:
        raise ValueError("ماه شمسی باید بین ۱ تا ۱۲ باشد.")
    return (month - 1) // 3 + 1


def build_quarter_vat_report(documents, jalali_year, quarter, taxpayer_type, economic_code):
    """Aggregate posted invoices/returns only; returns reduce the period in which posted.

    Each document: {type, status, jalali_year, jalali_month, document_no, lines:[...]}
    Each line: {tax_category: taxable|exempt|out_of_scope, net_amount_minor,
                vat_amount_minor, input_credit_eligible (purchase only)}

    All line amounts are positive snapshots. Return documents are subtracted.
    Proformas and drafts are intentionally excluded. This is an internal report,
    not a submission or an official determination by a tax authority.
    """
    year = int(jalali_year)
    quarter = int(quarter)
    if quarter not in (1, 2, 3, 4):
        raise ValueError("فصل باید بین ۱ تا ۴ باشد.")
    if taxpayer_type not in ("حقیقی", "حقوقی"):
        raise ValueError("نوع مؤدی باید حقیقی یا حقوقی باشد.")

    totals = defaultdict(int)
    included = []
    excluded_proforma = 0
    excluded_draft = 0
    excluded_other_period = 0
    for doc in documents:
        doc_type = doc.get("type")
        if doc_type in PROFORMA_TYPES:
            excluded_proforma += 1
            continue
        if doc_type not in VALID_TYPES:
            continue
        if doc.get("status") != "posted":
            excluded_draft += 1
            continue
        doc_year = int(doc.get("jalali_year") or 0)
        doc_month = int(doc.get("jalali_month") or 0)
        if doc_year != year or jalali_quarter(doc_month) != quarter:
            excluded_other_period += 1
            continue

        is_purchase = doc_type in ("purchase_invoice", "purchase_return")
        is_return = doc_type in ("purchase_return", "sales_return")
        family = "purchase" if is_purchase else "sales"
        movement = "return" if is_return else "invoice"
        sign = -1 if is_return else 1
        doc_number = str(doc.get("document_no") or doc.get("id") or "")
        included.append(doc_number)

        for line in doc.get("lines") or []:
            category = line.get("tax_category", "taxable")
            if category not in ("taxable", "exempt", "out_of_scope"):
                raise ValueError("طبقه مالیاتی ردیف معتبر نیست.")
            net = int(line.get("net_amount_minor", 0) or 0)
            vat = int(line.get("vat_amount_minor", 0) or 0)
            if net < 0 or vat < 0:
                raise ValueError("مبالغ مبنای گزارش باید غیرمنفی باشند.")
            totals["{0}_{1}_{2}".format(family, movement, category)] += net
            totals["{0}_{1}_{2}_signed".format(family, movement, category)] += sign * net
            if category == "taxable":
                if is_purchase:
                    eligible = bool(line.get("input_credit_eligible", True))
                    key = "purchase_vat_credit" if eligible else "purchase_vat_noncredit"
                    totals[key + "_" + movement] += vat
                else:
                    totals["sales_vat_output_" + movement] += vat

    purchase_vat_credit = totals["purchase_vat_credit_invoice"] - totals["purchase_vat_credit_return"]
    sales_vat_output = totals["sales_vat_output_invoice"] - totals["sales_vat_output_return"]
    net_vat = sales_vat_output - purchase_vat_credit

    def net(family, category):
        return totals["{0}_invoice_{1}".format(family, category)] - totals["{0}_return_{1}".format(family, category)]

    return {
        "jalali_year": year,
        "quarter": quarter,
        "taxpayer_type": taxpayer_type,
        "economic_code": str(economic_code or "").strip(),
        "purchase_taxable_base": net("purchase", "taxable"),
        "purchase_exempt_base": net("purchase", "exempt"),
        "purchase_out_of_scope_base": net("purchase", "out_of_scope"),
        "purchase_invoices_taxable_base": totals["purchase_invoice_taxable"],
        "purchase_returns_taxable_base": totals["purchase_return_taxable"],
        "purchase_vat_credit_before_returns": totals["purchase_vat_credit_invoice"],
        "purchase_vat_credit_reversed": totals["purchase_vat_credit_return"],
        "purchase_vat_credit": purchase_vat_credit,
        "purchase_vat_noncredit": totals["purchase_vat_noncredit_invoice"] - totals["purchase_vat_noncredit_return"],
        "sales_taxable_base": net("sales", "taxable"),
        "sales_exempt_base": net("sales", "exempt"),
        "sales_out_of_scope_base": net("sales", "out_of_scope"),
        "sales_invoices_taxable_base": totals["sales_invoice_taxable"],
        "sales_returns_taxable_base": totals["sales_return_taxable"],
        "sales_vat_output_before_returns": totals["sales_vat_output_invoice"],
        "sales_vat_reversed": totals["sales_vat_output_return"],
        "sales_vat_output": sales_vat_output,
        "net_vat_payable_minor": max(0, net_vat),
        "net_vat_credit_minor": max(0, -net_vat),
        "included_document_numbers": tuple(included),
        "excluded_proforma_count": excluded_proforma,
        "excluded_draft_count": excluded_draft,
        "excluded_other_period_count": excluded_other_period,
        "is_internal_management_report": True,
        "tax_authority_submission_performed": False,
    }
