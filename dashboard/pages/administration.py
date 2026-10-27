"""
Administration: risk settings, sourcing (supplier selection rule, currencies,
concentration limits), users, audit log, password.
"""

from datetime import date

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import load


def _settings_tab():
    settings = load("/settings")

    if settings is None:
        return

    can_edit = api.is_admin()

    if not can_edit:
        st.info("Read-only. Owners and admins can change these thresholds.")

    with st.form("settings_form"):
        st.markdown("#### Supplier risk")
        c1, c2 = st.columns(2)
        high_rel = c1.slider("HIGH if reliability below", 0.0, 1.0, settings["supplier_high_reliability"], 0.01)
        med_rel = c2.slider("MEDIUM if reliability below", 0.0, 1.0, settings["supplier_medium_reliability"], 0.01)
        c3, c4 = st.columns(2)
        high_lt = c3.number_input("HIGH if lead time at least (days)", 0.0, 365.0, settings["supplier_high_lead_time"])
        med_lt = c4.number_input("MEDIUM if lead time at least (days)", 0.0, 365.0, settings["supplier_medium_lead_time"])

        st.markdown("#### Inventory coverage")
        c5, c6, c7 = st.columns(3)
        cov_high = c5.number_input("HIGH if coverage below (days)", 0.0, 365.0, settings["coverage_high_days"])
        cov_med = c6.number_input("MEDIUM if coverage below (days)", 0.0, 365.0, settings["coverage_medium_days"])
        buffer = c7.number_input("Stockout buffer over lead time (days)", 0.0, 60.0, settings["stockout_buffer_days"])

        st.markdown("#### Replenishment policy")
        c8, c9 = st.columns(2)
        service = c8.slider("Target service level", 0.50, 0.999, settings["service_level"], 0.005)
        review = c9.number_input("Review period (days between orders)", 1.0, 90.0, settings["review_period_days"])

        st.markdown("#### Default location")
        sites = {
            f"{loc['code']} — {loc['name']}": loc["id"]
            for loc in (load("/locations") or [])
            if loc["is_active"]
        }
        labels = list(sites)
        current = next((i for i, label in enumerate(labels) if sites[label] == settings.get("default_location_id")), 0)
        default_site = st.selectbox(
            "Stock, orders and demand without a location go here",
            labels,
            index=current,
            disabled=not labels,
        )

        if st.form_submit_button("Save settings", type="primary", disabled=not can_edit):
            try:
                api.put(
                    "/settings",
                    {
                        "supplier_high_reliability": high_rel,
                        "supplier_medium_reliability": med_rel,
                        "supplier_high_lead_time": high_lt,
                        "supplier_medium_lead_time": med_lt,
                        "coverage_high_days": cov_high,
                        "coverage_medium_days": cov_med,
                        "stockout_buffer_days": buffer,
                        "service_level": service,
                        "review_period_days": review,
                        **({"default_location_id": sites[default_site]} if labels else {}),
                    },
                )
                st.success("Settings saved. All risk reports now use the new thresholds.")
            except api.ApiError as exc:
                api.show_error(exc)

    _ai_section(settings, can_edit)


AI_PROVIDER_LABELS = {
    "default": "Server default",
    "none": "Off (rule-based answers only)",
    "ollama": "Ollama (local model)",
    "anthropic": "Anthropic Claude",
    "openai": "OpenAI",
}


def _ai_section(settings: dict, can_edit: bool):
    st.markdown("#### AI analyst")
    st.caption(
        "The AI analyst always computes answers from your data first. An LLM may then rewrite them as prose, "
        "and pick tools for multi-step questions. It receives only your company's computed facts, without "
        "people's names, emails or IP addresses, and any answer with a number that is not in those facts is "
        f"replaced by the rule-based answer. Server default: {settings.get('ai_server_provider', 'none')}."
    )
    options = ["default"] + list(settings.get("ai_available_providers") or ["none"])
    current = settings.get("ai_provider") or "default"

    with st.form("ai_settings_form"):
        choice = st.selectbox(
            "LLM provider", options, index=options.index(current) if current in options else 0,
            format_func=lambda key: AI_PROVIDER_LABELS.get(key, key),
        )
        narration = st.checkbox("Use an LLM to narrate answers", value=settings.get("ai_narration_enabled", True))
        tool_calling = st.checkbox(
            "Let the LLM call tools for multi-step questions", value=settings.get("ai_tool_calling_enabled", True),
        )

        if st.form_submit_button("Save AI settings", disabled=not can_edit):
            try:
                api.put("/settings", {
                    "ai_provider": choice, "ai_narration_enabled": narration, "ai_tool_calling_enabled": tool_calling,
                })
                st.success("Saved. New questions use these AI settings.")
            except api.ApiError as exc:
                api.show_error(exc)


RULES = {
    "PREFERRED": "Preferred supplier (falls back to best score)",
    "CHEAPEST": "Cheapest landed cost (unit cost × order after MOQ / multiple, in base currency)",
    "FASTEST": "Fastest delivery (shortest lead time)",
    "BEST_SCORE": "Best score: 50% reliability, 30% speed, 20% landed cost",
}


def _sourcing_tab():
    settings = load("/settings")

    if settings is None:
        return

    can_edit = api.is_admin()

    if not can_edit:
        st.info("Read-only. Owners and admins can change sourcing settings.")

    with st.form("sourcing_form"):
        st.markdown("#### Supplier selection")
        rule_keys = list(RULES)
        rule = st.radio(
            "When a product has several suppliers, replenishment orders from",
            rule_keys,
            index=rule_keys.index(settings.get("supplier_selection_rule", "PREFERRED")),
            format_func=RULES.get,
        )

        st.markdown("#### Concentration risk")
        c1, c2 = st.columns(2)
        conc_high = c1.slider("HIGH when one supplier has at least this share of spend or SKUs",
                              0.05, 1.0, float(settings.get("concentration_high_share", 0.5)), 0.05)
        conc_med = c2.slider("MEDIUM from this share", 0.05, 1.0, float(settings.get("concentration_medium_share", 0.3)), 0.05)

        if st.form_submit_button("Save sourcing settings", type="primary", disabled=not can_edit):
            try:
                api.put("/settings", {
                    "supplier_selection_rule": rule,
                    "concentration_high_share": conc_high,
                    "concentration_medium_share": conc_med,
                })
                st.success("Saved. Replenishment now uses this rule unless a page overrides it.")
            except api.ApiError as exc:
                api.show_error(exc)

    _fx_section(settings.get("base_currency", "USD"), can_edit)


def _fx_section(base: str, can_edit: bool):
    st.markdown("#### Currencies and exchange rates")
    st.caption(
        f"Reports are in the base currency, **{base}**. Each rate says 1 unit of one currency = rate units of "
        "another, from its date until the next rate. Stock is valued at today's rate; purchase orders at the "
        "rate on their order date. Your own rates win over the global ones (if your operator loads them); "
        "with no rate at all, a value is flagged instead of guessed."
    )

    own = load("/fx-rates", {"scope": "company", "limit": 5000}) or []
    shared = load("/fx-rates", {"scope": "global", "limit": 5000}) or []

    if own:
        st.dataframe(
            pd.DataFrame(own)[["from_currency", "to_currency", "rate", "effective_date", "id"]].rename(columns={
                "from_currency": "From", "to_currency": "To", "rate": "Rate", "effective_date": "Effective From",
                "id": "ID",
            }),
            width="stretch", hide_index=True, height=min(400, 40 + 35 * len(own)),
        )
    else:
        st.info("No company exchange rates yet.")

    if shared:
        latest = pd.DataFrame(shared).sort_values("effective_date").groupby(["from_currency", "to_currency"]).tail(1)
        with st.expander(f"Global rates ({len(shared):,} rows, read-only)"):
            st.dataframe(
                latest[["from_currency", "to_currency", "rate", "effective_date"]].rename(columns={
                    "from_currency": "From", "to_currency": "To", "rate": "Latest Rate", "effective_date": "Date",
                }),
                width="stretch", hide_index=True,
            )

    with st.expander("🔎 Which rate would a report use?"):
        c1, c2, c3 = st.columns(3)
        frm = c1.text_input("From currency", value="EUR", max_chars=3, key="fx_lookup_from")
        to = c2.text_input("To currency", value=base, max_chars=3, key="fx_lookup_to")
        on = c3.date_input("On date", value=date.today(), key="fx_lookup_on")

        if st.button("Look up rate"):
            try:
                found = api.get("/fx-rates/lookup", {"from_currency": frm, "to_currency": to, "on": on.isoformat()},
                                cached=False)
                st.success(
                    f"1 {found['from_currency']} = {found['rate']} {found['to_currency']} "
                    f"({found['source']} rate, {found['path']}, effective {found['effective_date'] or 'always'})."
                )
            except api.ApiError as exc:
                api.show_error(exc)

    if not can_edit:
        return

    with st.expander("➕ Add a rate"):
        with st.form("add_fx_rate", clear_on_submit=True):
            c1, c2, c3, c4 = st.columns(4)
            frm = c1.text_input("From", max_chars=3, help="e.g. EUR")
            to = c2.text_input("To", value=base, max_chars=3)
            rate = c3.text_input("Rate", help="1 From = this many To")
            day = c4.date_input("Effective from", value=date.today())

            if st.form_submit_button("Save rate", type="primary"):
                try:
                    api.post("/fx-rates/bulk", {"items": [{
                        "from_currency": frm.strip().upper(), "to_currency": to.strip().upper(),
                        "rate": rate.strip(), "effective_date": day.isoformat(),
                    }]})
                    st.success("Saved.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

    with st.expander("📥 Import rates from CSV"):
        st.caption("Columns: from_currency, to_currency, rate, effective_date (YYYY-MM-DD). All or nothing.")
        uploaded = st.file_uploader("CSV file", type=["csv"], key="fx_csv")

        if uploaded is not None:
            try:
                df = pd.read_csv(uploaded, dtype=str).fillna("")
                items = [
                    {k: str(r.get(k, "")).strip() for k in ("from_currency", "to_currency", "rate", "effective_date")}
                    for r in df.to_dict(orient="records")
                ]
                st.caption(f"{len(items):,} row(s) read.")

                if st.button("Import rates", type="primary"):
                    result = api.post("/fx-rates/bulk", {"items": items}, timeout=300)
                    st.success(f"Imported: {result['created']:,} created, {result['updated']:,} updated.")
            except api.ApiError as exc:
                api.show_error(exc)
            except Exception as exc:  # unreadable file
                st.error(f"Could not read the file: {exc}")

    if own:
        with st.expander("🗑️ Delete a rate"):
            labels = {f"{r['from_currency']}→{r['to_currency']} {r['rate']} from {r['effective_date']}": r["id"] for r in own}
            label = st.selectbox("Rate", list(labels))

            if st.button("Delete rate"):
                try:
                    api.delete(f"/fx-rates/{labels[label]}")
                    st.success("Deleted.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

    with st.expander("Change base currency"):
        st.caption("Reports switch to the new base right away, using the rates above (inverse or via EUR).")

        with st.form("base_currency_form"):
            new_base = st.text_input("New base currency", value=base, max_chars=3)

            if st.form_submit_button("Change base currency"):
                try:
                    api.put("/settings", {"base_currency": new_base.strip().upper()})
                    st.success("Base currency changed.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)


def _users_tab():
    if not api.is_admin():
        st.info("Only owners and admins can view users.")
        return

    users = load("/users")

    if users is None:
        return

    st.dataframe(
        pd.DataFrame(users)[["id", "email", "role", "is_active", "created_at", "last_login_at"]],
        width="stretch",
        hide_index=True,
    )

    if not api.is_owner():
        st.caption("Only the company owner can add users or change roles.")
        return

    with st.expander("➕ Add user"):
        roles = ["VIEWER", "BUYER", "ADMIN", "OWNER"]

        with st.form("add_user", clear_on_submit=True):
            email = st.text_input("Email")
            password = st.text_input(
                "Temporary password",
                type="password",
                help="At least 10 characters with a letter and a number. Ask the user to change it after signing in.",
            )
            role = st.selectbox("Role", roles)

            if st.form_submit_button("Add user", type="primary"):
                try:
                    api.post("/users", {"email": email, "password": password, "role": role})
                    st.success(f"Added {email}.")
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

    with st.expander("✏️ Change role or deactivate"):
        me = api.current_user().get("id")
        choices = {f"{u['email']} ({u['role']})": u for u in users}
        user = choices[st.selectbox("User", list(choices.keys()))]

        c1, c2 = st.columns(2)
        roles = ["OWNER", "ADMIN", "BUYER", "VIEWER"]
        role = c1.selectbox("Role", roles, index=roles.index(user["role"]))
        active = c2.checkbox("Active", value=user["is_active"], disabled=user["id"] == me)

        if st.button("Update user"):
            try:
                api.patch(f"/users/{user['id']}", {"role": role, "is_active": active})
                st.success("Updated. Deactivated users are signed out everywhere.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)


def _audit_tab():
    if not api.is_admin():
        st.info("Only owners and admins can view the audit log.")
        return

    logs = load("/audit-logs", {"limit": 500})

    if not logs:
        st.info("No audit entries yet.")
        return

    df = pd.DataFrame(logs)
    st.dataframe(
        df[["created_at", "user_id", "method", "path", "status_code", "ip_address"]],
        width="stretch",
        hide_index=True,
        height=480,
    )


def _password_tab():
    with st.form("change_password", clear_on_submit=True):
        current = st.text_input("Current password", type="password")
        new = st.text_input("New password", type="password", help="At least 10 characters with a letter and a number.")
        confirm = st.text_input("Confirm new password", type="password")

        if st.form_submit_button("Change password", type="primary"):
            if new != confirm:
                st.error("New passwords do not match.")
                return

            try:
                api.post("/auth/change-password", {"current_password": current, "new_password": new})
                api.clear_session()
                st.success("Password changed. Please sign in again.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)


def render_administration():
    st.title("⚙️ Administration")

    tabs = st.tabs(["Risk & Policy Settings", "Sourcing", "Users", "Audit Log", "My Password"])

    with tabs[0]:
        _settings_tab()

    with tabs[1]:
        _sourcing_tab()

    with tabs[2]:
        _users_tab()

    with tabs[3]:
        _audit_tab()

    with tabs[4]:
        _password_tab()
