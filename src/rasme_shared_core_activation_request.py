# -*- coding: utf-8 -*-
"""Backward-compatible import alias for the signed activation-request parser.

Some legacy launch/build artifacts imported this module without the package dot.
All security validation is delegated to the canonical shared-core implementation.
"""
from rasme_shared_core.activation_request import (
    ActivationRequestError,
    BOUND_REQUEST_FORMAT,
    MAX_ACTIVATION_REQUEST_BYTES,
    load_activation_request_file,
    normalize_activation_request,
)

__all__ = [
    "ActivationRequestError",
    "BOUND_REQUEST_FORMAT",
    "MAX_ACTIVATION_REQUEST_BYTES",
    "load_activation_request_file",
    "normalize_activation_request",
]
