"""
Alerts page: the inbox (acknowledge / resolve), the risk trend from the
nightly snapshots, and the alert rules editor.
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import create_figure, empty_chart, load, page_header, require_admin_notice, show_chart


TYPES = {
    "STOCKOUT_WITHIN_DAYS": ("Stockout within N days", "Days of cover", 7.0),
    "BELOW_REORDER_POINT": ("Below reorder point", None, None),
    "PO_OVERDUE": ("Purchase order overdue", "Days late (grace)", 0.0),
    "SUPPLIER_RELIABILITY_DROP": ("Supplier reliability below", "Reliability floor (0-1)", 0.90),
    "FORECAST_SPIKE": ("Demand spike", "Rise over the previous 28 days (0.5 = +50%)", 0.5),
    "EXPIRY_RISK": ("Expiry risk", "Look-ahead days", 30.0),
    "EXTERNAL_EVENT": ("External event (weather, disaster, news)", None, None),
}

SEVERITY_ICONS = {"CRITICAL": "🔴", "WARNING": "🟡", "INFO": "🔵"}


def _trend():
    summary = load("/risk-snapshots/summary", {"days": 90})

    if not summary:
        empty_chart("No nightly snapshots yet. They appear after the first nightly job run.", height=260)
        return

    df = pd.DataFrame(summary)
    df["snapshot_date"] = pd.to_datetime(df["snapshot_date"])
    fig = create_figure("Risk over time (nightly snapshots)", height=320)

    for column, name, color in (
        ("high_risk", "High-risk products", "#ef4444"),
        ("medium_risk", "Medium-risk products", "#f59e0b"),
        ("reorder_now", "Reorder now", "#3b82f6"),
        ("open_alerts", "Open alerts", "#a855f7"),
    ):
        fig.add_scatter(x=df["snapshot_date"], y=df[column], name=name, mode="lines+markers", line={"color": color})

    show_chart(fig)


def _inbox(can_edit: bool):
    status = st.radio("Show", ["LIVE", "OPEN", "ACKNOWLEDGED", "RESOLVED"], horizontal=True,
                      format_func=lambda s: "Open + acknowledged" if s == "LIVE" else s.title())
    rows = load("/alerts", {"status": status, "limit": 500}) or []

    if not rows:
        st.success("No alerts here.")
        return

    df = pd.DataFrame(rows)
    df["severity"] = df["severity"].map(lambda s: f"{SEVERITY_ICONS.get(s, '')} {s}")
    st.dataframe(
        df[["id", "severity", "status", "message", "rule_name", "product_code", "location_code", "created_at",
            "last_seen_at"]].rename(columns={
            "id": "ID", "severity": "Severity", "status": "Status", "message": "Alert", "rule_name": "Rule",
            "product_code": "Product", "location_code": "Location", "created_at": "Raised", "last_seen_at": "Last Seen",
        }),
        width="stretch", hide_index=True,
    )

    if not can_edit or status == "RESOLVED":
        return

    options = {f"#{r['id']} {r['message'][:90]}": r["id"] for r in rows}
    chosen = st.multiselect("Select alerts", list(options))
    c1, c2 = st.columns(2)

    for column, action, label in ((c1, "acknowledge", "Acknowledge"), (c2, "resolve", "Resolve")):
        if column.button(label, disabled=not chosen, width="stretch"):
            try:
                for key in chosen:
                    api.post(f"/alerts/{options[key]}/{action}")
            except api.ApiError as exc:
                api.show_error(exc)
            else:
                st.rerun()

    st.caption("Acknowledged alerts are not notified again and resolve by themselves when the condition clears. "
               "A resolved alert whose condition still holds is raised again at the next nightly run.")


def _rule_form(key: str, rule: dict = None):
    rule = rule or {}
    types = list(TYPES)
    rule_type = rule.get("type") or st.selectbox(
        "Type", types, format_func=lambda t: TYPES[t][0], key=f"{key}_type"
    )
    label, threshold_label, default = TYPES[rule_type]
    name = st.text_input("Name", value=rule.get("name") or label, key=f"{key}_name")
    threshold = None

    if threshold_label:
        threshold = st.number_input(threshold_label, min_value=0.0, value=float(rule.get("threshold") or default),
                                    key=f"{key}_threshold")

    channels = ["NONE", "EMAIL", "SLACK", "TEAMS"]
    channel = st.selectbox("Channel", channels, index=channels.index(rule.get("channel", "NONE")),
                           format_func=lambda c: "In-app only" if c == "NONE" else c.title(), key=f"{key}_channel")
    body = {"name": name, "threshold": threshold, "channel": channel}

    if channel == "EMAIL":
        text = st.text_input("Recipients (comma-separated; your company's users or email domain)",
                             value=", ".join(rule.get("recipients") or []), key=f"{key}_recipients")
        body["recipients"] = [r.strip() for r in text.split(",") if r.strip()]
    elif channel in ("SLACK", "TEAMS"):
        hint = f" (stored: {rule['webhook_url_masked']}; leave empty to keep)" if rule.get("webhook_url_masked") else ""
        url = st.text_input(f"Incoming webhook URL{hint}", type="password", key=f"{key}_url")

        if url:
            body["webhook_url"] = url

    if channel != "NONE":
        body["digest"] = st.checkbox("Daily digest (one message a day instead of one per run)",
                                     value=bool(rule.get("digest")), key=f"{key}_digest")

    return rule_type, body


def _rules(can_edit: bool):
    rules = load("/alert-rules") or []

    if rules:
        st.dataframe(
            pd.DataFrame([{
                "ID": r["id"], "Name": r["name"], "Type": TYPES.get(r["type"], (r["type"],))[0],
                "Threshold": r["threshold"], "Channel": r["channel"], "Digest": r["digest"],
                "Active": r["is_active"], "Open alerts": r["open_alerts"],
            } for r in rules]),
            width="stretch", hide_index=True,
        )
    else:
        st.info("No alert rules yet. Add one below; alerts are raised by the nightly job.")

    if not can_edit:
        return

    with st.expander("Add a rule"):
        rule_type, body = _rule_form("new")

        if st.button("Create rule"):
            try:
                api.post("/alert-rules", json={**body, "type": rule_type})
            except api.ApiError as exc:
                api.show_error(exc)
            else:
                st.rerun()

    if not rules:
        return

    with st.expander("Edit a rule"):
        by_label = {f"#{r['id']} {r['name']}": r for r in rules}
        rule = by_label[st.selectbox("Rule", list(by_label))]
        _, body = _rule_form(f"edit{rule['id']}", rule)
        body["is_active"] = st.checkbox("Active", value=rule["is_active"], key=f"edit{rule['id']}_active")
        c1, c2, c3 = st.columns(3)

        try:
            if c1.button("Save", width="stretch"):
                api.patch(f"/alert-rules/{rule['id']}", json=body)
                st.rerun()

            if c2.button("Send test message", width="stretch", disabled=rule["channel"] == "NONE"):
                result = api.post(f"/alert-rules/{rule['id']}/test")
                (st.success if result["status"] == "SENT" else st.warning)(
                    f"{result['status']}" + (f": {result['error']}" if result.get("error") else "")
                )

            if c3.button("Delete", width="stretch"):
                api.delete(f"/alert-rules/{rule['id']}")
                st.rerun()
        except api.ApiError as exc:
            api.show_error(exc)


def render_alerts():
    page_header(
        "Alerts",
        "Alerts raised by the nightly job from your rules, the risk trend from nightly snapshots, and the rules.",
        location_aware=False,
    )
    can_edit = api.is_admin()

    _trend()

    if can_edit and st.button("Run the nightly job now"):
        try:
            with st.spinner("Running..."):
                run = api.request("POST", "/jobs/run", json={"job": "nightly"}, timeout=600)
            api.clear_cache()
            st.success(f"Run {run['status'].lower()} ({run['run_key']}).")
        except api.ApiError as exc:
            api.show_error(exc)

    tab_inbox, tab_rules = st.tabs(["Inbox", "Rules"])

    with tab_inbox:
        _inbox(can_edit)

    with tab_rules:
        _rules(can_edit)
        if not can_edit:
            require_admin_notice()
