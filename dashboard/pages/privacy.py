"""
Privacy (3.2, owners): download all company data, retention settings, and
account deletion (scheduled after a grace period, cancellable until then).
"""

from datetime import datetime

import streamlit as st

from dashboard import api


RETENTION_FIELDS = (
    ("audit_log_retention_days", "Audit log"),
    ("demand_history_retention_days", "Demand history"),
    ("alert_retention_days", "Resolved alerts and notification log"),
)


def render_privacy() -> None:
    st.title("Privacy")

    if not api.is_owner():
        st.info("Only the account owner can export data or delete the account.")
        return

    deletion = api.get("/privacy/delete-account", cached=False)

    if deletion["pending"]:
        st.error(
            f"This account is scheduled for deletion on {_day(deletion['scheduled_for'])}. "
            "Until then only owners can sign in, and the data is read-only."
        )

    _render_export()
    st.divider()
    _render_retention()
    st.divider()
    _render_deletion(deletion)


def _day(value) -> str:
    return str(value)[:10] if value else "-"


def _render_export() -> None:
    st.subheader("Export all company data")
    st.caption(
        "A ZIP with every record of your company as JSON and CSV (one file per table) and a manifest. Passwords, "
        "MFA secrets, API keys, tokens and integration credentials are never included. It contains personal data "
        "(user emails, audit-log IP addresses): store it securely."
    )

    if st.button("Prepare export"):
        try:
            with st.spinner("Building the export..."):
                st.session_state.privacy_export = api.post_bytes("/privacy/export")
        except api.ApiError as exc:
            api.show_error(exc)

    data = st.session_state.get("privacy_export")

    if data:
        st.download_button(
            "Download ZIP", data=data, file_name=f"company-export-{datetime.now():%Y%m%d-%H%M}.zip",
            mime="application/zip", on_click=lambda: st.session_state.pop("privacy_export", None),
        )


def _render_retention() -> None:
    st.subheader("Data retention")
    settings = api.get("/privacy/settings", cached=False)
    minimums = settings["minimums"]
    st.caption(
        f"Data region: **{settings['region']}**. Older rows are deleted every night; leave a box at 0 to keep "
        "everything. Audit-log IP addresses are shortened (IPv4 /24, IPv6 /48) and browser details removed after "
        "the masking period."
    )

    with st.form("privacy_retention"):
        values = {}

        for field, label in RETENTION_FIELDS:
            values[field] = st.number_input(
                f"{label}: keep for days (0 = forever, minimum {minimums[field]})",
                min_value=0, max_value=3650, value=settings[field] or 0, step=30,
            )

        values["ip_mask_after_days"] = st.number_input(
            "Mask audit-log IP addresses after days", min_value=1, max_value=365, value=settings["ip_mask_after_days"],
        )

        if st.form_submit_button("Save retention"):
            body = {k: (v or None) if k != "ip_mask_after_days" else v for k, v in values.items()}

            try:
                api.put("/privacy/settings", body)
                st.success("Saved.")
            except api.ApiError as exc:
                api.show_error(exc)


def _render_deletion(deletion: dict) -> None:
    st.subheader("Delete the account")

    if deletion["pending"]:
        st.write(f"Requested {_day(deletion['requested_at'])}; everything is deleted on {_day(deletion['scheduled_for'])}.")
        st.caption(deletion["backup_note"])

        if st.button("Cancel the deletion", type="primary"):
            try:
                api.post("/privacy/delete-account/cancel")
                st.success("The deletion is cancelled; the account is back to normal.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)
        return

    st.caption(
        f"Deletes the company, all its users and every record after a {deletion['grace_days']}-day grace period. "
        "During the grace period only owners can sign in (read-only) and can cancel. Export your data first. "
        f"Backups rotate out {deletion['backup_retention_days']} days later. This cannot be undone afterwards."
    )

    with st.form("privacy_delete"):
        phrase = deletion["confirmation_phrase"]
        typed = st.text_input(f'Type "{phrase}" to confirm')
        password = st.text_input("Your password", type="password")
        code = st.text_input("MFA code or recovery code (if two-step verification is on)")

        if st.form_submit_button("Schedule account deletion"):
            body = {"password": password, "confirmation": typed}
            value = code.strip()

            if value:
                body["code" if value.isdigit() else "recovery_code"] = value

            try:
                api.post("/privacy/delete-account", body)
                st.warning("Deletion scheduled. Other users are signed out of the account now.")
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)
