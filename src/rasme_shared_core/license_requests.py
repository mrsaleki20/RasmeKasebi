"""Portable, non-secret activation request files for offline ALMAS licensing."""
import json
import os
import re
import uuid
from datetime import datetime, timezone


REQUEST_FORMAT = "ALMAS-ACTIVATION-REQUEST-1"
BOUND_REQUEST_FORMAT = "ALMAS-ACTIVATION-REQUEST-2"


class ActivationRequestError(Exception):
    pass


def _utc_text(clock=None):
    value = (clock or (lambda: datetime.now(timezone.utc)))()
    if value.tzinfo is None:
        raise ActivationRequestError("زمان درخواست باید دارای منطقه زمانی باشد.")
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_activation_request(product_id, device_id, business_name="", organization_id=None,
                             app_version="", clock=None):
    product_id = str(product_id or "").strip()
    device_id = str(device_id or "").strip().lower()
    if product_id not in ("rasme_kasebi", "almas_retail"):
        raise ActivationRequestError("شناسه محصول معتبر نیست.")
    if not re.match(r"^[0-9a-f]{64}$", device_id):
        raise ActivationRequestError("شناسه دستگاه باید ۶۴ رقم هگزادسیمال باشد.")
    return {
        "format": REQUEST_FORMAT,
        "request_id": uuid.uuid4().hex,
        "product_id": product_id,
        "business_name": str(business_name or "").strip()[:150],
        "organization_id": str(organization_id or "").strip()[:128] or None,
        "device_id": device_id,
        "app_version": str(app_version or "").strip()[:40],
        "requested_at": _utc_text(clock),
    }


def _validate_request_before_save(request):
    if not isinstance(request, dict):
        raise ActivationRequestError("ساختار درخواست فعال‌سازی معتبر نیست.")
    request_format = request.get("format")
    if request_format == REQUEST_FORMAT:
        required = ("request_id", "product_id", "device_id", "requested_at")
        if any(not isinstance(request.get(key), str) or not request[key].strip() for key in required):
            raise ActivationRequestError("اطلاعات اصلی درخواست فعال‌سازی ناقص است.")
        return
    if request_format == BOUND_REQUEST_FORMAT:
        # Generation 2 includes the device public key and signature. Validate
        # both schema and signature before writing; never downgrade to v1.
        try:
            from rasme_shared_core.activation_request import normalize_activation_request
            normalize_activation_request(request)
        except Exception as exc:
            raise ActivationRequestError(
                "درخواست امضاشدهٔ دستگاه معتبر نیست: {}".format(exc)
            ) from exc
        return
    raise ActivationRequestError("نسخه یا قالب فایل درخواست فعال‌سازی پشتیبانی نمی‌شود.")


def save_activation_request(request, path):
    _validate_request_before_save(request)
    target = os.path.abspath(str(path))
    folder = os.path.dirname(target)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    temporary = target + ".tmp"
    with open(temporary, "w", encoding="utf-8") as stream:
        json.dump(request, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        try:
            os.fsync(stream.fileno())
        except OSError:
            pass
    try:
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return target


def load_activation_request(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as stream:
            request = json.load(stream)
    except (IOError, OSError, ValueError):
        raise ActivationRequestError("فایل درخواست فعال‌سازی قابل خواندن نیست.")
    _validate_request_before_save(request)
    if request.get("format") == BOUND_REQUEST_FORMAT:
        # Return the original signed payload intact after validation.
        return request
    required = ("request_id", "product_id", "device_id", "requested_at")
    if any(not isinstance(request.get(key), str) or not request[key].strip() for key in required):
        raise ActivationRequestError("اطلاعات اصلی درخواست فعال‌سازی ناقص است.")
    if request["product_id"] not in ("rasme_kasebi", "almas_retail"):
        raise ActivationRequestError("محصول درخواست در فهرست ALMAS تعریف نشده است.")
    if not re.match(r"^[0-9a-f]{64}$", request["device_id"].lower()):
        raise ActivationRequestError("شناسه دستگاه داخل درخواست معتبر نیست.")
    try:
        requested = request["requested_at"].replace("Z", "+00:00")
        parsed_requested = datetime.fromisoformat(requested)
        if parsed_requested.tzinfo is None:
            raise ValueError("timezone is missing")
    except (TypeError, ValueError):
        raise ActivationRequestError("زمان ثبت درخواست معتبر نیست.")
    request["device_id"] = request["device_id"].lower()
    request["business_name"] = str(request.get("business_name") or "")[:150]
    request["organization_id"] = str(request.get("organization_id") or "").strip() or None
    return request
