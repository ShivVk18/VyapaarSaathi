"""
Phone number normalisation (libphonenumber). One canonical form, E.164
("+919876543210"), for every comparison between a provider's sender number
and a retailer's stored number.

Retailer phones are stored as they were entered ("9876543210",
"+919876543210", "09876543210"...), so a lookup matches every stored
spelling of the same E.164 number.
"""

import phonenumbers

from src.core.config import settings


class InvalidPhoneNumber(ValueError):
    pass


def normalize_phone(raw: str, region: str | None = None) -> str:
    """E.164 form of a phone number, or InvalidPhoneNumber."""
    try:
        number = phonenumbers.parse(raw, region or settings.PHONE_DEFAULT_REGION)
    except phonenumbers.NumberParseException as exc:
        raise InvalidPhoneNumber(str(exc)) from None
    if not phonenumbers.is_valid_number(number):
        raise InvalidPhoneNumber("not a valid phone number")
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def stored_forms(e164: str) -> set[str]:
    """Spellings under which the same number may be stored on a retailer."""
    number = phonenumbers.parse(e164)
    national = str(number.national_number)
    country = str(number.country_code)
    return {e164, e164.lstrip("+"), national, f"0{national}", f"{country}{national}"}


def mask_phone(value: str) -> str:
    """For logs and staff notifications: keep the last four digits only."""
    digits = [c for c in value if c.isdigit()]
    return "*" * max(len(digits) - 4, 0) + "".join(digits[-4:])
