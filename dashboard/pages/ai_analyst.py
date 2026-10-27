"""
AI analyst chat.
"""

import pandas as pd
import streamlit as st

from dashboard import api
from dashboard.components import create_figure, risk_label, show_chart, with_risk_labels


SUGGESTIONS = [
    "What should we do this week?",
    "Which products will run out first?",
    "What should I reorder?",
    "Which supplier is the riskiest?",
]


def render_ai_analyst():
    st.title("🤖 Supply Chain AI Analyst")
    st.caption(
        "Answers are computed from your company's live data. Name a location (code, name or city) "
        "for a location answer, e.g. \"Stock of P001 in Toronto\"; otherwise answers cover the network. "
        "Name a product (code or name) for product-specific answers, e.g. "
        "\"What if the supplier for P001 is delayed 10 days?\""
    )

    history = st.session_state.setdefault("ai_chat_history", [])

    if not history:
        cols = st.columns(len(SUGGESTIONS))

        for col, suggestion in zip(cols, SUGGESTIONS, strict=True):
            if col.button(suggestion, width="stretch"):
                st.session_state.ai_pending_query = suggestion
                st.rerun()

    for message in history:
        with st.chat_message(message["role"]):
            if message["role"] == "user":
                st.write(message["content"])
            else:
                render_answer(message["content"])

    typed = st.chat_input("Ask about your supply chain...")
    query = st.session_state.pop("ai_pending_query", None) or typed

    if query:
        ask(query)

    if history and st.button("Clear conversation"):
        st.session_state.ai_chat_history = []
        st.rerun()


def ask(query: str):
    history = st.session_state.ai_chat_history
    history.append({"role": "user", "content": query})

    with st.chat_message("user"):
        st.write(query)

    with st.chat_message("assistant"):
        with st.spinner("Analyzing..."):
            try:
                # Generous timeout: optional local-LLM narration can be slow on CPU.
                result = api.post("/multi-agent", {"query": query}, timeout=300)["result"]
            except api.ApiError as exc:
                result = {"error": exc.message}

        history.append({"role": "assistant", "content": result})
        render_answer(result)


def _table(rows, columns: dict, risk_columns=()):
    if not rows:
        return

    df = pd.DataFrame(rows)
    df = with_risk_labels(df, *risk_columns)
    available = [c for c in columns if c in df.columns]
    st.dataframe(df[available].rename(columns=columns), width="stretch", hide_index=True)


def render_answer(data: dict):
    if "error" in data:
        st.error(data["error"])
        return

    st.markdown(data.get("response", ""))

    results = data.get("results") or {}

    llm_info = data.get("llm") or {}

    if data.get("provider") not in (None, "rules"):
        model = f" ({llm_info['model']})" if llm_info.get("model") else ""
        tools_used = ", ".join(dict.fromkeys(llm_info.get("tools_used") or []))
        st.caption(
            f"Narrated by {data['provider']}{model} from computed facts; every number was checked against them."
            + (f" Tools used: {tools_used}." if tools_used else "")
        )
    elif llm_info.get("fallback_reason"):
        st.caption("Rule-based answer (the AI narration was unavailable or could not be verified).")

    if not results:
        return

    intent, result = next(iter(results.items()))
    st.caption(f"Agent: {result.get('agent', intent)}")

    with st.expander("Details", expanded=intent in ("simulation", "forecast", "replenishment", "alternatives")):
        if intent in ("inventory", "stockout", "risk"):
            _table(
                result.get("products"),
                {
                    "product_code": "Code",
                    "product_name": "Product",
                    "inventory": "Inventory",
                    "daily_demand": "Daily Demand",
                    "coverage_days": "Coverage (days)",
                    "supplier_name": "Supplier",
                    "lead_time": "Lead Time",
                    "overall_risk": "Risk",
                    "stockout_reason": "Why",
                },
                ("overall_risk",),
            )

        elif intent == "supplier":
            _table(
                result.get("suppliers"),
                {
                    "supplier_name": "Supplier",
                    "location": "Location",
                    "lead_time": "Lead Time",
                    "reliability": "Reliability",
                    "products_supplied": "Products",
                    "risk": "Risk",
                    "reason": "Why",
                },
                ("risk",),
            )

        elif intent == "replenishment":
            _table(
                result.get("rows"),
                {
                    "product_code": "Code",
                    "product_name": "Product",
                    "inventory_position": "Position",
                    "reorder_point": "Reorder Point",
                    "recommended_order_qty": "Order Qty",
                    "estimated_order_cost": "Est. Cost",
                    "action": "Action",
                },
            )

        elif intent == "forecast":
            for item in result.get("products", []):
                fig = create_figure(f"{item['product']} ({item['method'].replace('_', ' ')})", height=260)
                fig.add_scatter(
                    x=[r["day"] for r in item["forecast"]],
                    y=[r["predicted_demand"] for r in item["forecast"]],
                    mode="lines+markers",
                    line={"color": "#a78bfa"},
                    name="Forecast",
                )
                show_chart(fig)

        elif intent == "simulation" and result.get("daily"):
            fig = create_figure("Projected inventory", height=300)
            fig.add_scatter(
                x=[r["day"] for r in result["daily"]],
                y=[r["inventory"] for r in result["daily"]],
                mode="lines",
                line={"color": "#38bdf8", "width": 3},
                name="Inventory",
            )
            show_chart(fig)
            st.caption(f"Risk {risk_label(result['risk'])} · fill rate {result['fill_rate']:.1%}")

        elif intent == "alternatives":
            _table(
                result.get("alternative_suppliers"),
                {
                    "supplier_name": "Supplier",
                    "lead_time": "Lead Time",
                    "reliability": "Reliability",
                    "risk": "Risk",
                    "score": "Score",
                },
                ("risk",),
            )

        elif intent == "planning":
            for recommendation in result.get("recommendations", []):
                st.markdown(f"- {recommendation}")

            _table(
                result.get("top_risks"),
                {
                    "product_code": "Code",
                    "product_name": "Product",
                    "coverage_days": "Coverage (days)",
                    "overall_risk": "Risk",
                    "stockout_reason": "Why",
                },
                ("overall_risk",),
            )
