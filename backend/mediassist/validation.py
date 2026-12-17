"""Validation shared by every place that takes Patient contact details: the
Patient's own profile (MA-05), the Receptionist's Patient screens (MA-11) and the
Admin's Staff screens (MA-12)."""

import re

MIN_AGE, MAX_AGE = 0, 120
MIN_NAME, MAX_NAME = 2, 120

_SEPARATORS = re.compile(r"[\s\-()]")
_MOBILE = re.compile(r"03\d{9}")
_CNIC = re.compile(r"\d{13}")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def normalize_phone(value: str) -> str:
    """A Pakistani mobile number as 03XXXXXXXXX.

    Accepts 03001234567, 0300-1234567, 0300 1234567, +92 300 1234567, +923001234567,
    923001234567 and 0092 300 1234567. Raises ValueError otherwise.
    """
    digits = _SEPARATORS.sub("", value.strip())
    if digits.startswith("+92"):
        digits = "0" + digits[3:]
    elif digits.startswith("0092"):
        digits = "0" + digits[4:]
    elif digits.startswith("92") and len(digits) == 12:
        digits = "0" + digits[2:]
    if not _MOBILE.fullmatch(digits):
        raise ValueError("Enter a Pakistani mobile number, like 0300 1234567 or +92 300 1234567.")
    return digits


def clean_name(value: str) -> str:
    name = " ".join(value.split())
    if not MIN_NAME <= len(name) <= MAX_NAME:
        raise ValueError(f"Enter a name of {MIN_NAME} to {MAX_NAME} characters.")
    return name


def check_age(value: int) -> int:
    if not MIN_AGE <= value <= MAX_AGE:
        raise ValueError(f"Enter an age from {MIN_AGE} to {MAX_AGE}.")
    return value


def normalize_cnic(value: str) -> str:
    """A CNIC as XXXXX-XXXXXXX-X. Accepts the 13 digits with or without dashes or spaces."""
    digits = _SEPARATORS.sub("", value.strip())
    if not _CNIC.fullmatch(digits):
        raise ValueError("Enter the 13-digit CNIC, like 42101-1234567-1.")
    return f"{digits[:5]}-{digits[5:12]}-{digits[12]}"


def clean_email(value: str) -> str:
    """A plausible email, lower-cased. Firebase checks it again when the account is made."""
    email = value.strip().lower()
    if len(email) > 254 or not _EMAIL.fullmatch(email):
        raise ValueError("Enter an email address, like name@example.com.")
    return email


def clean_specialty(value: str) -> str:
    specialty = " ".join(value.split())
    if not 2 <= len(specialty) <= 80:
        raise ValueError("Enter a specialty of 2 to 80 characters.")
    return specialty
