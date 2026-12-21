# SPDX-License-Identifier: Apache-2.0
"""Checksum validators used to cut false positives (Luhn, IBAN mod-97, IP address scopes)."""

from __future__ import annotations

import ipaddress

# ISO 13616 IBAN lengths by country (SWIFT IBAN registry).
IBAN_LENGTHS: dict[str, int] = {
    "AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22, "BH": 22, "BI": 27,
    "BR": 29, "BY": 28, "CH": 21, "CR": 22, "CY": 28, "CZ": 24, "DE": 22, "DJ": 27, "DK": 18, "DO": 28,
    "EE": 20, "EG": 29, "ES": 24, "FI": 18, "FK": 18, "FO": 18, "FR": 27, "GB": 22, "GE": 22, "GI": 23,
    "GL": 18, "GR": 27, "GT": 28, "HR": 21, "HU": 28, "IE": 22, "IL": 23, "IQ": 23, "IS": 26, "IT": 27,
    "JO": 30, "KW": 30, "KZ": 20, "LB": 28, "LC": 32, "LI": 21, "LT": 20, "LU": 20, "LV": 21, "LY": 25,
    "MC": 27, "MD": 24, "ME": 22, "MK": 19, "MN": 20, "MR": 27, "MT": 31, "MU": 30, "NI": 28, "NL": 18,
    "NO": 15, "OM": 23, "PK": 24, "PL": 28, "PS": 29, "PT": 25, "QA": 29, "RO": 24, "RS": 22, "RU": 33,
    "SA": 24, "SC": 31, "SD": 18, "SE": 24, "SI": 19, "SK": 24, "SM": 27, "SO": 23, "ST": 25, "SV": 28,
    "TL": 23, "TN": 24, "TR": 26, "UA": 29, "VA": 22, "VG": 24, "XK": 20, "YE": 30,
}  # fmt: skip


def luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or len(digits) < 2:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def plausible_card_number(digits: str) -> bool:
    """13-19 digit PAN with a known issuer prefix and a valid Luhn checksum."""
    n = len(digits)
    if not (13 <= n <= 19) or not digits.isdigit() or len(set(digits)) == 1:
        return False
    two = int(digits[:2])
    three = int(digits[:3])
    four = int(digits[:4])
    six = int(digits[:6])
    issuer = (
        digits[0] == "4"  # Visa
        or 51 <= two <= 55
        or 2221 <= four <= 2720  # Mastercard
        or two in (34, 37)  # Amex
        or four == 6011
        or two == 65
        or 644 <= three <= 649  # Discover
        or 3528 <= four <= 3589  # JCB
        or two in (36, 38, 39)
        or 300 <= three <= 305  # Diners
        or two == 62  # UnionPay
        or 622126 <= six <= 622925
        or two in (50, 56, 57, 58, 63, 67)  # Maestro
    )
    return issuer and luhn_valid(digits)


def iban_valid(candidate: str) -> bool:
    value = candidate.replace(" ", "").upper()
    country = value[:2]
    expected = IBAN_LENGTHS.get(country)
    if expected is None or len(value) != expected or not value[2:4].isdigit() or not value.isalnum():
        return False
    rearranged = value[4:] + value[:4]
    numeric = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(numeric) % 97 == 1


def is_public_ip(candidate: str) -> bool:
    """True for globally routable addresses (personal data); loopback, private, link-local,
    documentation and reserved ranges are infrastructure, not personal data."""
    try:
        addr = ipaddress.ip_address(candidate.split("%", 1)[0])
    except ValueError:
        return False
    return bool(addr.is_global) and not addr.is_multicast
