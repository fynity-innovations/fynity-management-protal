"""Indian identifiers: GST state codes, GSTIN / PAN / IFSC / PIN validation."""
from __future__ import annotations

import re

from wtforms.validators import ValidationError

# GST state codes (first two digits of a GSTIN)
STATES: dict[str, str] = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh",
    "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur",
    "15": "Mizoram", "16": "Tripura", "17": "Meghalaya", "18": "Assam", "19": "West Bengal",
    "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu", "27": "Maharashtra", "29": "Karnataka", "30": "Goa",
    "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman and Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh",
    "97": "Other Territory",
}
STATE_CHOICES = [("", "— Select state —")] + sorted(((c, n) for c, n in STATES.items()), key=lambda x: x[1])

GSTIN_RE = re.compile(r"^(\d{2})[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
PAN_RE = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$")
IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
PIN_RE = re.compile(r"^[1-9]\d{5}$")


def clean_upper(value: str | None) -> str | None:
    value = (value or "").strip().upper().replace(" ", "")
    return value or None


def state_from_gstin(gstin: str | None) -> str | None:
    m = GSTIN_RE.match(gstin or "")
    return m.group(1) if m and m.group(1) in STATES else None


def state_name(code: str | None) -> str | None:
    return STATES.get(code or "")


# ------------------------------------------------------------------ WTForms validators (accept blank)

def _pattern_validator(regex: re.Pattern, message: str):
    def _check(form, field):
        value = clean_upper(field.data)
        if value and not regex.match(value):
            raise ValidationError(message)
        field.data = value
    return _check


gstin_validator = _pattern_validator(GSTIN_RE, "Enter a valid 15-character GSTIN (e.g. 37AAKFF9544Q1Z5).")
pan_validator = _pattern_validator(PAN_RE, "Enter a valid PAN (e.g. AAKFF9544Q).")
ifsc_validator = _pattern_validator(IFSC_RE, "Enter a valid 11-character IFSC (e.g. HDFC0002437).")


def pincode_validator(form, field):
    value = (field.data or "").strip()
    if value and not PIN_RE.match(value):
        raise ValidationError("Enter a 6-digit PIN code.")
    field.data = value or None
