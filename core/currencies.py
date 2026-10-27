"""
ISO 4217 currency codes accepted for prices, costs and FX rates.

Active circulating currencies (ISO 4217 list, 2025 edition). Fund codes
(BOV, CHE, CHW, CLF, COU, MXV, USN, UYI, UYW), precious metals, SDR/basket
units and test codes (XTS, XXX) are deliberately excluded: they are not
used to price goods. Withdrawn codes are excluded (e.g. HRK -> EUR in 2023,
SLL -> SLE, ZWL -> ZWG in 2024, ANG -> XCG in 2025).

Update this list when ISO 4217 amendments introduce or withdraw a currency.
"""

from typing import Optional


ISO_4217 = frozenset(
    """
    AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD
    CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP
    GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD
    KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN
    NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP
    SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VED VES
    VND VUV WST XAF XCD XCG XOF XPF YER ZAR ZMW ZWG
    """.split()
)


def normalise(code: Optional[str]) -> Optional[str]:
    """Upper-cased, trimmed code, or ValueError if it is not a valid ISO 4217 currency."""

    if code is None:
        return None

    value = str(code).strip().upper()

    if not value:
        return None

    if value not in ISO_4217:
        raise ValueError(f"'{value}' is not a valid ISO 4217 currency code (e.g. USD, EUR, CAD).")

    return value


def is_valid(code: Optional[str]) -> bool:
    return code is not None and str(code).strip().upper() in ISO_4217
