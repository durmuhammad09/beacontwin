"""
Country and customs-code helpers for tariffs (3.6): ISO 3166-1 alpha-2 codes
with English names, HS (Harmonized System) code normalisation, and finding a
country in free text for the assistant.

Codes follow the same style as core.currencies: normalise() returns the clean
value or raises ValueError. Update COUNTRIES when ISO 3166 changes (XK,
Kosovo, is user-assigned but widely used on customs forms, so it is included).
"""

import re
from typing import Optional


COUNTRIES = {
    "AD": "Andorra", "AE": "United Arab Emirates", "AF": "Afghanistan", "AG": "Antigua and Barbuda",
    "AI": "Anguilla", "AL": "Albania", "AM": "Armenia", "AO": "Angola", "AQ": "Antarctica", "AR": "Argentina",
    "AS": "American Samoa", "AT": "Austria", "AU": "Australia", "AW": "Aruba", "AX": "Aland Islands",
    "AZ": "Azerbaijan", "BA": "Bosnia and Herzegovina", "BB": "Barbados", "BD": "Bangladesh", "BE": "Belgium",
    "BF": "Burkina Faso", "BG": "Bulgaria", "BH": "Bahrain", "BI": "Burundi", "BJ": "Benin",
    "BL": "Saint Barthelemy", "BM": "Bermuda", "BN": "Brunei", "BO": "Bolivia", "BQ": "Bonaire",
    "BR": "Brazil", "BS": "Bahamas", "BT": "Bhutan", "BV": "Bouvet Island", "BW": "Botswana", "BY": "Belarus",
    "BZ": "Belize", "CA": "Canada", "CC": "Cocos Islands", "CD": "Democratic Republic of the Congo",
    "CF": "Central African Republic", "CG": "Republic of the Congo", "CH": "Switzerland", "CI": "Ivory Coast",
    "CK": "Cook Islands", "CL": "Chile", "CM": "Cameroon", "CN": "China", "CO": "Colombia", "CR": "Costa Rica",
    "CU": "Cuba", "CV": "Cape Verde", "CW": "Curacao", "CX": "Christmas Island", "CY": "Cyprus",
    "CZ": "Czech Republic", "DE": "Germany", "DJ": "Djibouti", "DK": "Denmark", "DM": "Dominica",
    "DO": "Dominican Republic", "DZ": "Algeria", "EC": "Ecuador", "EE": "Estonia", "EG": "Egypt",
    "EH": "Western Sahara", "ER": "Eritrea", "ES": "Spain", "ET": "Ethiopia", "FI": "Finland", "FJ": "Fiji",
    "FK": "Falkland Islands", "FM": "Micronesia", "FO": "Faroe Islands", "FR": "France", "GA": "Gabon",
    "GB": "United Kingdom", "GD": "Grenada", "GE": "Georgia", "GF": "French Guiana", "GG": "Guernsey",
    "GH": "Ghana", "GI": "Gibraltar", "GL": "Greenland", "GM": "Gambia", "GN": "Guinea", "GP": "Guadeloupe",
    "GQ": "Equatorial Guinea", "GR": "Greece", "GS": "South Georgia", "GT": "Guatemala", "GU": "Guam",
    "GW": "Guinea-Bissau", "GY": "Guyana", "HK": "Hong Kong", "HM": "Heard Island", "HN": "Honduras",
    "HR": "Croatia", "HT": "Haiti", "HU": "Hungary", "ID": "Indonesia", "IE": "Ireland", "IL": "Israel",
    "IM": "Isle of Man", "IN": "India", "IO": "British Indian Ocean Territory", "IQ": "Iraq", "IR": "Iran",
    "IS": "Iceland", "IT": "Italy", "JE": "Jersey", "JM": "Jamaica", "JO": "Jordan", "JP": "Japan",
    "KE": "Kenya", "KG": "Kyrgyzstan", "KH": "Cambodia", "KI": "Kiribati", "KM": "Comoros",
    "KN": "Saint Kitts and Nevis", "KP": "North Korea", "KR": "South Korea", "KW": "Kuwait",
    "KY": "Cayman Islands", "KZ": "Kazakhstan", "LA": "Laos", "LB": "Lebanon", "LC": "Saint Lucia",
    "LI": "Liechtenstein", "LK": "Sri Lanka", "LR": "Liberia", "LS": "Lesotho", "LT": "Lithuania",
    "LU": "Luxembourg", "LV": "Latvia", "LY": "Libya", "MA": "Morocco", "MC": "Monaco", "MD": "Moldova",
    "ME": "Montenegro", "MF": "Saint Martin", "MG": "Madagascar", "MH": "Marshall Islands",
    "MK": "North Macedonia", "ML": "Mali", "MM": "Myanmar", "MN": "Mongolia", "MO": "Macao",
    "MP": "Northern Mariana Islands", "MQ": "Martinique", "MR": "Mauritania", "MS": "Montserrat", "MT": "Malta",
    "MU": "Mauritius", "MV": "Maldives", "MW": "Malawi", "MX": "Mexico", "MY": "Malaysia", "MZ": "Mozambique",
    "NA": "Namibia", "NC": "New Caledonia", "NE": "Niger", "NF": "Norfolk Island", "NG": "Nigeria",
    "NI": "Nicaragua", "NL": "Netherlands", "NO": "Norway", "NP": "Nepal", "NR": "Nauru", "NU": "Niue",
    "NZ": "New Zealand", "OM": "Oman", "PA": "Panama", "PE": "Peru", "PF": "French Polynesia",
    "PG": "Papua New Guinea", "PH": "Philippines", "PK": "Pakistan", "PL": "Poland",
    "PM": "Saint Pierre and Miquelon", "PN": "Pitcairn Islands", "PR": "Puerto Rico", "PS": "Palestine",
    "PT": "Portugal", "PW": "Palau", "PY": "Paraguay", "QA": "Qatar", "RE": "Reunion", "RO": "Romania",
    "RS": "Serbia", "RU": "Russia", "RW": "Rwanda", "SA": "Saudi Arabia", "SB": "Solomon Islands",
    "SC": "Seychelles", "SD": "Sudan", "SE": "Sweden", "SG": "Singapore", "SH": "Saint Helena",
    "SI": "Slovenia", "SJ": "Svalbard and Jan Mayen", "SK": "Slovakia", "SL": "Sierra Leone",
    "SM": "San Marino", "SN": "Senegal", "SO": "Somalia", "SR": "Suriname", "SS": "South Sudan",
    "ST": "Sao Tome and Principe", "SV": "El Salvador", "SX": "Sint Maarten", "SY": "Syria", "SZ": "Eswatini",
    "TC": "Turks and Caicos Islands", "TD": "Chad", "TF": "French Southern Territories", "TG": "Togo",
    "TH": "Thailand", "TJ": "Tajikistan", "TK": "Tokelau", "TL": "Timor-Leste", "TM": "Turkmenistan",
    "TN": "Tunisia", "TO": "Tonga", "TR": "Turkey", "TT": "Trinidad and Tobago", "TV": "Tuvalu",
    "TW": "Taiwan", "TZ": "Tanzania", "UA": "Ukraine", "UG": "Uganda", "UM": "United States Minor Outlying Islands",
    "US": "United States", "UY": "Uruguay", "UZ": "Uzbekistan", "VA": "Vatican City",
    "VC": "Saint Vincent and the Grenadines", "VE": "Venezuela", "VG": "British Virgin Islands",
    "VI": "US Virgin Islands", "VN": "Vietnam", "VU": "Vanuatu", "WF": "Wallis and Futuna", "WS": "Samoa",
    "XK": "Kosovo", "YE": "Yemen", "YT": "Mayotte", "ZA": "South Africa", "ZM": "Zambia", "ZW": "Zimbabwe",
}

# Common alternative names, matched in free text (lower case).
ALIASES = {
    "usa": "US", "u.s.": "US", "u.s.a.": "US", "america": "US", "united states of america": "US",
    "uk": "GB", "u.k.": "GB", "britain": "GB", "great britain": "GB", "england": "GB",
    "uae": "AE", "emirates": "AE", "korea": "KR", "republic of korea": "KR", "czechia": "CZ",
    "viet nam": "VN", "holland": "NL", "turkiye": "TR", "russian federation": "RU", "prc": "CN",
    "mainland china": "CN", "cote d'ivoire": "CI", "burma": "MM", "swaziland": "SZ", "macedonia": "MK",
    "macau": "MO", "taiwan, china": "TW", "east timor": "TL",
}

_BY_NAME = {name.lower(): code for code, name in COUNTRIES.items()}
_BY_NAME.update(ALIASES)


def normalise(value: Optional[str], field: str = "country") -> Optional[str]:
    """Upper-cased ISO 3166-1 alpha-2 code, None for empty, ValueError for anything else."""

    if value is None:
        return None

    code = str(value).strip().upper()

    if not code:
        return None

    if code not in COUNTRIES:
        raise ValueError(f"{field} must be a 2-letter ISO 3166 country code, e.g. CN, US, DE.")

    return code


def name_of(code: Optional[str]) -> Optional[str]:
    return COUNTRIES.get(code) if code else None


def find_in_text(text: str) -> Optional[str]:
    """
    A country named in free text ("tariffs on Vietnam", "from CN"): the longest
    country name wins; a bare 2-letter code only counts when written in
    capitals ("CN"), so words such as "in", "it" or "us" are not countries.
    """

    lowered = " " + re.sub(r"\s+", " ", str(text or "").lower()) + " "
    best, best_length = None, 0

    for name, code in _BY_NAME.items():
        if len(name) > best_length and re.search(r"(?<![a-z])" + re.escape(name) + r"(?![a-z])", lowered):
            best, best_length = code, len(name)

    if best:
        return best

    for token in re.findall(r"(?<![A-Za-z])([A-Z]{2})(?![A-Za-z])", str(text or "")):
        if token in COUNTRIES:
            return token

    return None


# ------------------------------------------------------------
# HS codes
# ------------------------------------------------------------

HS_MIN, HS_MAX = 4, 10
HS_PREFIX_MIN = 2


def _digits(value, field: str, low: int) -> Optional[str]:
    if value is None:
        return None

    text = re.sub(r"[.\s]", "", str(value))

    if not text:
        return None

    if not text.isascii() or not text.isdigit() or not low <= len(text) <= HS_MAX:
        raise ValueError(f"{field} must be {low} to {HS_MAX} digits (dots and spaces are ignored), e.g. 8501.10.")

    return text


def normalise_hs(value: Optional[str]) -> Optional[str]:
    """A product's HS code as 4 to 10 digits; dots and spaces are removed."""

    return _digits(value, "hs_code", HS_MIN)


def normalise_hs_prefix(value: Optional[str]) -> Optional[str]:
    """A duty rate's HS code prefix: 2 to 10 digits (a chapter, heading, subheading or tariff line)."""

    return _digits(value, "hs_code_prefix", HS_PREFIX_MIN)
