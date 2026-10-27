"""
Integrations: connect an ERP or a CSV drop folder, enter credentials (write
only: the fields are never pre-filled), test the connection, sync now, edit
the field mappings and read the run history with its errors.
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import page_header, require_admin_notice


STATUS_ICONS = {"SUCCEEDED": "🟢", "PARTIAL": "🟡", "FAILED": "🔴", "RUNNING": "🔵"}


def _get(path: str):
    try:
        return api.get(path, cached=False)
    except api.ApiError as exc:
        api.show_error(exc)
        return None


def _call(method, path: str, payload=None, success: str = "Done."):
    try:
        result = method(path, json=payload) if payload is not None else method(path)
    except api.ApiError as exc:
        api.show_error(exc)
        return None

    st.success(success)
    return result if result is not None else True


def _create(types: list):
    available = [t for t in types if t["available"]]

    if not available:
        st.info("No connector is available on this server.")
        return

    with st.form("create_integration"):
        kind = st.selectbox("Connector", available, format_func=lambda t: t["label"])
        name = st.text_input("Name", max_chars=100)
        options = {f["name"]: st.text_input(f["label"], help=f["description"] or None) for f in kind["option_fields"]}

        if st.form_submit_button("Create integration"):
            settings = {"options": {k: v for k, v in options.items() if v}}

            if _call(api.post, "/integrations", {"type": kind["type"], "name": name, "settings": settings}, "Created."):
                st.rerun()


def _credentials(integration: dict, kind: dict):
    fields = kind["credential_fields"]

    if not fields:
        st.caption("This connector needs no credentials.")
        return

    st.caption("Credentials are stored encrypted and never shown again. Leave a field empty to keep its current value.")

    with st.form(f"credentials_{integration['id']}"):
        values = {}

        for field in fields:
            is_set = field["name"] in integration["credential_fields_set"]
            values[field["name"]] = st.text_input(
                f"{field['label']}{' (set)' if is_set else ' (not set)'}", type="password", value="",
                key=f"cred_{integration['id']}_{field['name']}",
            )

        remove = st.multiselect("Remove", integration["credential_fields_set"])

        if st.form_submit_button("Save credentials"):
            payload = {k: v for k, v in values.items() if v}
            payload.update({k: None for k in remove})

            if not payload:
                st.warning("Nothing to save.")
            elif _call(api.put, f"/integrations/{integration['id']}/credentials", {"credentials": payload}, "Credentials saved."):
                st.rerun()


def _settings(integration: dict, kind: dict, can_edit: bool):
    settings = integration["settings"]
    entities = list(kind["entities"])

    with st.form(f"settings_{integration['id']}"):
        chosen = st.multiselect("Entities to sync", entities, default=settings.get("entities", entities))
        interval = st.number_input(
            "Sync every N minutes (0 = manual only)", min_value=0, max_value=10080,
            value=int(settings.get("sync_interval_minutes", 0)), step=15,
        )
        locations = st.text_input(
            "Only these locations (external ids, comma separated; empty = all)", value=", ".join(settings.get("locations", [])),
        )
        options = {
            f["name"]: st.text_input(f["label"], value=settings.get("options", {}).get(f["name"], ""))
            for f in kind["option_fields"]
        }

        st.markdown("**Field mappings** (our field → column / field name in the source; empty = same name)")
        mappings = {}

        for entity in chosen or entities:
            with st.expander(entity.replace("_", " ").title()):
                current = settings.get("mappings", {}).get(entity, {})
                mappings[entity] = {
                    f["name"]: st.text_input(
                        f"{f['label']}{' *' if f['required'] else ''}", value=current.get(f["name"], ""),
                        help=f["description"] or None, key=f"map_{integration['id']}_{entity}_{f['name']}",
                    )
                    for f in kind["entities"][entity]
                }

        if st.form_submit_button("Save settings", disabled=not can_edit):
            payload = {
                "entities": chosen or entities, "sync_interval_minutes": int(interval),
                "locations": [x.strip() for x in locations.split(",") if x.strip()],
                "options": {k: v for k, v in options.items() if v},
                "mappings": {e: {k: v for k, v in m.items() if v} for e, m in mappings.items() if any(m.values())},
            }

            if _call(api.patch, f"/integrations/{integration['id']}", {"settings": payload}, "Settings saved."):
                st.rerun()


def _runs(integration_id: int):
    runs = _get(f"/integrations/{integration_id}/runs") or []

    if not runs:
        st.info("No syncs yet.")
        return

    rows = []

    for run in runs:
        totals = {k: sum(c.get(k, 0) for c in (run["counts"] or {}).values()) for k in ("created", "updated", "unchanged", "failed")}
        rows.append({
            "Started": run["started_at"], "Status": f"{STATUS_ICONS.get(run['status'], '')} {run['status']}",
            "Trigger": run["trigger"].title(), "Created": totals["created"], "Updated": totals["updated"],
            "Unchanged": totals["unchanged"], "Failed": totals["failed"],
            "Seconds": round((run["duration_ms"] or 0) / 1000, 1),
        })

    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    failed = [r for r in runs if r["errors_total"]]

    if failed:
        run = st.selectbox("Errors of run", failed, format_func=lambda r: f"{r['started_at']} ({r['errors_total']})")
        st.caption(f"{run['errors_total']} error(s); the first {len(run['errors'])} are listed.")
        st.dataframe(pd.DataFrame(run["errors"]), width="stretch", hide_index=True)


def render_integrations():
    page_header(
        "Integrations", "Sync suppliers, products, locations, stock, demand and purchase orders from your ERP.",
        location_aware=False,
    )
    can_edit = require_admin_notice()
    types = _get("/integration-types") or []
    by_type = {t["type"]: t for t in types}
    rows = _get("/integrations") or []

    if not rows:
        st.info("No integrations yet.")

    for integration in rows:
        kind = by_type.get(integration["type"])

        if kind is None:
            continue

        last = integration.get("last_run")
        status = f"{STATUS_ICONS.get(last['status'], '')} {last['status']}" if last else "never synced"

        with st.expander(f"{integration['name']} ({kind['label']}) · {integration['status']} · {status}"):
            if can_edit:
                c1, c2, c3 = st.columns(3)

                if c1.button("Test connection", key=f"test_{integration['id']}", width="stretch"):
                    result = _call(api.post, f"/integrations/{integration['id']}/test", None, "Tested.")

                    if isinstance(result, dict):
                        (st.success if result["ok"] else st.error)(result["message"])

                if c2.button("Sync now", key=f"sync_{integration['id']}", width="stretch"):
                    if _call(api.post, f"/integrations/{integration['id']}/sync", None, "Sync started; refresh to see the result."):
                        st.rerun()

                paused = integration["status"] == "PAUSED"

                if c3.button("Resume" if paused else "Pause", key=f"pause_{integration['id']}", width="stretch"):
                    _call(api.patch, f"/integrations/{integration['id']}", {"status": "ACTIVE" if paused else "PAUSED"}, "Updated.")
                    st.rerun()

            tabs = st.tabs(["Runs", "Settings and mappings", "Credentials", "Delete"])

            with tabs[0]:
                _runs(integration["id"])

            with tabs[1]:
                _settings(integration, kind, can_edit)

            with tabs[2]:
                if can_edit:
                    _credentials(integration, kind)

            with tabs[3]:
                st.caption("Deletes the integration and its run history. Synced records stay.")

                if can_edit and st.button("Delete integration", key=f"delete_{integration['id']}"):
                    if _call(api.delete, f"/integrations/{integration['id']}", None, "Deleted."):
                        st.rerun()

    if can_edit:
        st.subheader("Add an integration")
        _create(types)
