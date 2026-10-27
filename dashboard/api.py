"""
FastAPI client for the Streamlit dashboard.

- Sends the user's access token on every request.
- On 401, refreshes the session once and retries.
- Caches GET responses per browser session (never across users).
"""

import time
from typing import Any, Optional

import requests
import streamlit as st

from dashboard.config import API_URL, CACHE_TTL_SECONDS


class ApiError(Exception):
    def __init__(self, status: int, message: str, errors: Optional[list] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.errors = errors or []


# ============================================================
# SESSION
# ============================================================

def is_logged_in() -> bool:
    return bool(st.session_state.get("access_token"))


def current_user() -> dict:
    return st.session_state.get("user") or {}


def is_admin() -> bool:
    return current_user().get("role") in ("OWNER", "ADMIN")


def is_owner() -> bool:
    return current_user().get("role") == "OWNER"


def store_session(tokens: dict) -> None:
    st.session_state.access_token = tokens["access_token"]
    st.session_state.refresh_token = tokens["refresh_token"]
    st.session_state.user = tokens["user"]
    clear_cache()


def clear_session() -> None:
    for key in ("access_token", "refresh_token", "user", "ai_chat_history", "location_id", "location_label"):
        st.session_state.pop(key, None)

    clear_cache()


def clear_cache() -> None:
    st.session_state["_api_cache"] = {}


# ============================================================
# ERRORS
# ============================================================

def _parse_error(response: requests.Response) -> ApiError:
    try:
        body = response.json()
    except ValueError:
        return ApiError(response.status_code, f"HTTP {response.status_code}: {response.text[:300]}")

    detail = body.get("detail") if isinstance(body, dict) else body
    errors = []

    if isinstance(body, dict) and isinstance(body.get("errors"), list):
        errors = [
            f"{e.get('field')}: {e.get('message')}" if isinstance(e, dict) else str(e)
            for e in body["errors"]
        ]

    if isinstance(detail, dict):
        errors = errors or [str(e) for e in detail.get("errors", [])]
        message = "Request was rejected."
    elif isinstance(detail, list):
        errors = errors or [str(e) for e in detail]
        message = "Request was rejected."
    else:
        message = str(detail or f"HTTP {response.status_code}")

    if response.status_code == 429:
        message = "Too many requests. Please wait a moment and try again."

    return ApiError(response.status_code, message, errors)


def show_error(exc: Exception) -> None:
    if isinstance(exc, ApiError):
        st.error(exc.message)

        for error in exc.errors[:25]:
            st.caption(f"• {error}")

        if len(exc.errors) > 25:
            st.caption(f"…and {len(exc.errors) - 25} more.")
    else:
        st.error(str(exc))


# ============================================================
# REQUESTS
# ============================================================

def _refresh() -> bool:
    token = st.session_state.get("refresh_token")

    if not token:
        return False

    try:
        response = requests.post(f"{API_URL}/auth/refresh", json={"refresh_token": token}, timeout=15)
    except requests.RequestException:
        return False

    if response.status_code != 200:
        return False

    store_session(response.json())
    return True


def request(
    method: str,
    path: str,
    json: Any = None,
    params: Optional[dict] = None,
    timeout: int = 60,
    authenticated: bool = True,
    _retry: bool = True,
) -> Any:
    headers = {}

    if authenticated and st.session_state.get("access_token"):
        headers["Authorization"] = f"Bearer {st.session_state.access_token}"

    try:
        response = requests.request(
            method,
            f"{API_URL}{path}",
            json=json,
            params=params,
            headers=headers,
            timeout=timeout,
        )
    except requests.ConnectionError:
        raise ApiError(0, f"Cannot reach the API at {API_URL}. Is the backend running?")
    except requests.Timeout:
        raise ApiError(0, "The request timed out. Please try again.")

    if response.status_code == 401 and authenticated:
        if _retry and _refresh():
            return request(method, path, json, params, timeout, authenticated, _retry=False)

        clear_session()
        raise ApiError(401, "Your session has expired. Please sign in again.")

    if response.status_code >= 400:
        raise _parse_error(response)

    if response.status_code == 204 or not response.content:
        return None

    return _numbers(response.json())


# The API sends money and quantities as exact decimal strings ("19.9900").
# The dashboard only displays them, so they become floats for tables and
# charts. Matched by field name, never by looking at the text, so a product
# code such as "1001.0000" is never turned into a number.
DECIMAL_FIELDS = frozenset(
    """
    price unit_cost standard_cost unit_cost_base inventory_value inventory_value_at_price
    inventory on_hand reserved available safety_stock_override daily_demand quantity
    inventory_position on_order safety_stock reorder_point order_up_to recommended_order_qty
    unrounded_order_qty recommended_purchase_qty estimated_order_cost moq order_multiple uom_factor
    compare_qty effective_unit_cost unit_cost_vs_current rate rate_to_base
    estimated_annual_spend single_source_spend total_estimated_annual_spend lost_revenue
    on_hand_units stock_value total_inventory_units total_inventory_value total_inventory_value_at_price
    open_order_value working_capital total_daily_demand current_daily_demand balance_after counted_quantity
    at_risk_quantity at_risk_value expected_use quantity_at_risk value_at_risk expired_quantity waste_cost
    independent_demand dependent_demand quantity_per scrap_rate gross_quantity extended_quantity total_quantity
    shortage buildable_units quantity_per_unit component_buildable_units
    revenue_at_risk open_order_quantity blocked_open_quantity transferred_quantity
    freight insurance duty other_fees landed_cost customs_value fx_rate duty_rate_percent rate_percent
    freight_per_unit insurance_percent other_fees_per_unit landed_extra_base landed_before landed_after delta_per_unit
    duty_rate_before duty_rate_after margin_before margin_after annual_demand annual_cost_before annual_cost_after
    annual_cost_delta annual_margin_delta annual_margin_before annual_margin_after annual_saving_if_switched
    saving_per_unit annual_saving increase_percent_points rate_multiplier
    """.split()
)


def _numbers(value: Any) -> Any:
    if isinstance(value, list):
        return [_numbers(v) for v in value]

    if isinstance(value, dict):
        return {
            k: (_to_float(v) if k in DECIMAL_FIELDS and isinstance(v, str) else _numbers(v))
            for k, v in value.items()
        }

    return value


def _to_float(text: str):
    try:
        return float(text)
    except ValueError:
        return text


def get_text(path: str, params: Optional[dict] = None, timeout: int = 300) -> str:
    """A non-JSON GET (e.g. a CSV export), with the user's token. Not cached."""

    headers = {"Authorization": f"Bearer {st.session_state.access_token}"} if st.session_state.get("access_token") else {}

    try:
        response = requests.get(f"{API_URL}{path}", params=params, headers=headers, timeout=timeout)
    except requests.RequestException:
        raise ApiError(0, f"Cannot reach the API at {API_URL}.")

    if response.status_code >= 400:
        raise _parse_error(response)

    return response.text


def get_bytes(path: str, params: Optional[dict] = None, timeout: int = 120) -> bytes:
    """A GET answered with a file (3.8: the ROI PDF), with the user's token. Not cached."""

    headers = {"Authorization": f"Bearer {st.session_state.access_token}"} if st.session_state.get("access_token") else {}

    try:
        response = requests.get(f"{API_URL}{path}", params=params, headers=headers, timeout=timeout)
    except requests.RequestException:
        raise ApiError(0, f"Cannot reach the API at {API_URL}.")

    if response.status_code >= 400:
        raise _parse_error(response)

    return response.content


def post_bytes(path: str, timeout: int = 600) -> bytes:
    """A POST answered with a file (3.2: the company data export), with the user's token. Not cached."""

    headers = {"Authorization": f"Bearer {st.session_state.access_token}"} if st.session_state.get("access_token") else {}

    try:
        response = requests.post(f"{API_URL}{path}", headers=headers, timeout=timeout)
    except requests.RequestException:
        raise ApiError(0, f"Cannot reach the API at {API_URL}.")

    if response.status_code >= 400:
        raise _parse_error(response)

    return response.content


def get(path: str, params: Optional[dict] = None, cached: bool = True) -> Any:
    if not cached:
        return request("GET", path, params=params)

    cache = st.session_state.setdefault("_api_cache", {})
    key = (path, tuple(sorted((params or {}).items())))
    hit = cache.get(key)

    if hit and time.time() - hit[0] < CACHE_TTL_SECONDS:
        return hit[1]

    data = request("GET", path, params=params)
    cache[key] = (time.time(), data)
    return data


def post(path: str, json: Any = None, timeout: int = 120) -> Any:
    result = request("POST", path, json=json, timeout=timeout)

    if not path.startswith(("/simulate", "/forecast", "/multi-agent", "/find-", "/network/disruption", "/tariff-scenarios")):
        clear_cache()

    return result


def put(path: str, json: Any = None) -> Any:
    result = request("PUT", path, json=json)
    clear_cache()
    return result


def patch(path: str, json: Any = None) -> Any:
    result = request("PATCH", path, json=json)
    clear_cache()
    return result


def delete(path: str) -> Any:
    result = request("DELETE", path)
    clear_cache()
    return result


# ============================================================
# AUTH CALLS
# ============================================================

def login(email: str, password: str) -> None:
    result = request("POST", "/auth/login", json={"email": email, "password": password}, authenticated=False)

    # 3.1: users with MFA get a second step (render_login asks for the code).
    if result.get("mfa_required"):
        st.session_state.mfa_token = result["mfa_token"]
        return

    store_session(result)


def mfa_pending() -> bool:
    return bool(st.session_state.get("mfa_token"))


def mfa_verify(code: Optional[str] = None, recovery_code: Optional[str] = None) -> None:
    body = {"mfa_token": st.session_state.get("mfa_token", ""), "code": code or None, "recovery_code": recovery_code or None}
    tokens = request("POST", "/auth/mfa/verify", json=body, authenticated=False)
    st.session_state.pop("mfa_token", None)
    store_session(tokens)


def sso_discover(email: str) -> dict:
    return request("POST", "/auth/sso/discover", json={"email": email}, authenticated=False)


def sso_exchange(code: str) -> None:
    store_session(request("POST", "/auth/sso/exchange", json={"code": code}, authenticated=False))


def register(company_name: str, email: str, password: str) -> None:
    store_session(
        request(
            "POST",
            "/auth/register",
            json={"company_name": company_name, "email": email, "password": password},
            authenticated=False,
        )
    )


def logout() -> None:
    token = st.session_state.get("refresh_token")

    try:
        if token:
            request("POST", "/auth/logout", json={"refresh_token": token}, _retry=False)
    except ApiError:
        pass

    clear_session()
