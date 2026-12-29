"""Backward-compatible aliases; all requests now use Zohal, never Finnotech."""
from rasme_shared_core.zohal_inquiries import (
    ZohalInquiryService, ZohalInquiryError, load_local_token, save_local_token,
)

FinnotechInquiryError = ZohalInquiryError


def load_local_credentials(data_directory):
    try:
        token = load_local_token(data_directory)
    except Exception:
        token = ""
    return {"api_token": token, "configured": bool(token)}


def save_local_credentials(data_directory, credentials):
    return save_local_token(data_directory, (credentials or {}).get("api_token", ""))


class FinnotechChequeInquiryService(ZohalInquiryService):
    """Legacy import name only; public methods map to Zohal operations."""
    def __init__(self, credentials=None, opener=None):
        value = (credentials or {}).get("api_token") or (credentials or {}).get("token") or ""
        super(FinnotechChequeInquiryService, self).__init__(value, opener=opener)

    def sayad_serial_inquiry(self, sayad_id):
        return self.sayad_cheque(sayad_id)

    def back_cheques(self, national_id):
        return self.bounced_cheques(national_id)

    def transfer_chain(self, sayad_id, cheque_type=None, national_id=None):
        return self.sayad_chain(sayad_id)

    def cheque_status(self, sayad_id, national_id=None):
        return self.cheque_submitted(sayad_id)
