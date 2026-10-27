import streamlit as st


def load_styles():

    st.markdown(
        """
        <style>

        /* =========================================================
           GLOBAL APP
           ========================================================= */

        .stApp {
            background: #080b12 !important;
        }

        .main {
            background: #080b12 !important;
        }

        .block-container {
            padding-top: 1.5rem !important;
            padding-bottom: 2rem !important;
            max-width: 1500px !important;
        }

        h1,
        h2,
        h3,
        h4 {
            color: #f8fafc !important;
            font-weight: 700 !important;
        }

        p,
        label {
            color: #cbd5e1;
        }


        /* =========================================================
           SIDEBAR - REMOVE TOP EMPTY SPACE
           ========================================================= */

        section[data-testid="stSidebar"] {
            background: #0b0f17 !important;
            border-right: 1px solid #1e293b !important;
        }

        section[data-testid="stSidebar"] > div {
            padding-top: 0 !important;
        }

        section[data-testid="stSidebar"] [data-testid="stSidebarContent"] {
            padding-top: 0 !important;
        }

        section[data-testid="stSidebar"] [data-testid="stSidebarUserContent"] {
            padding-top: 0.6rem !important;
        }


        /* =========================================================
           SUPPLY CHAIN BRAND
           ========================================================= */

        .sc-brand {
            margin-top: 0 !important;
            padding: 0.2rem 0.35rem 1.1rem 0.35rem !important;
        }

        .sc-brand-title {
            color: #f8fafc !important;
            font-family:
                Inter,
                "Segoe UI",
                Arial,
                sans-serif !important;
            font-size: 1.18rem !important;
            font-weight: 750 !important;
            line-height: 1.2 !important;
            letter-spacing: -0.025em !important;
        }

        .sc-brand-subtitle {
            color: #64748b !important;
            font-family:
                Inter,
                "Segoe UI",
                Arial,
                sans-serif !important;
            font-size: 0.70rem !important;
            font-weight: 500 !important;
            margin-top: 0.3rem !important;
            line-height: 1.3 !important;
        }


        /* =========================================================
           NAVIGATION TITLE
           ========================================================= */

        .sc-nav-title {
            color: #64748b !important;
            font-family:
                Inter,
                "Segoe UI",
                Arial,
                sans-serif !important;

            font-size: 0.65rem !important;
            font-weight: 750 !important;
            letter-spacing: 0.13em !important;

            margin: 0.15rem 0 0.45rem 0.35rem !important;
            padding: 0 !important;
        }


        /* =========================================================
           REMOVE STREAMLIT RADIO LABEL CONTAINER SPACING
           ========================================================= */

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"] {
            margin-top: 0 !important;
            padding-top: 0 !important;
        }

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"] > label {
            display: none !important;
        }

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"] [role="radiogroup"] {
            gap: 0.18rem !important;
            margin: 0 !important;
            padding: 0 !important;
        }


        /* =========================================================
           NAVIGATION ITEMS
           ========================================================= */

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"]
        [role="radiogroup"] > label {

            position: relative !important;

            display: flex !important;
            align-items: center !important;

            width: 100% !important;
            min-height: 40px !important;

            box-sizing: border-box !important;

            margin: 0 !important;
            padding: 0.5rem 0.7rem !important;

            border-radius: 7px !important;
            border: 1px solid transparent !important;

            background: transparent !important;

            cursor: pointer !important;

            transition:
                background-color 0.15s ease,
                border-color 0.15s ease !important;
        }


        /* =========================================================
           HIDE RADIO CIRCLE / CHECK MARK
           ========================================================= */

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"]
        [role="radiogroup"] > label > div:first-child {

            width: 0 !important;
            min-width: 0 !important;
            max-width: 0 !important;

            margin: 0 !important;
            padding: 0 !important;

            overflow: hidden !important;
            opacity: 0 !important;
            visibility: hidden !important;
        }

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"]
        [role="radiogroup"] > label input {

            position: absolute !important;

            width: 0 !important;
            height: 0 !important;

            opacity: 0 !important;
            pointer-events: none !important;
        }


        /* =========================================================
           NAVIGATION TEXT
           ========================================================= */

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"]
        [role="radiogroup"] > label p {

            color: #94a3b8 !important;

            font-family:
                Inter,
                "Segoe UI",
                Arial,
                sans-serif !important;

            font-size: 0.86rem !important;
            font-weight: 550 !important;

            letter-spacing: 0.005em !important;

            line-height: 1.25 !important;

            margin: 0 !important;
            padding: 0 !important;
        }


        /* =========================================================
           HOVER
           ========================================================= */

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"]
        [role="radiogroup"] > label:hover {

            background: #111827 !important;
            border-color: #1e293b !important;
        }

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"]
        [role="radiogroup"] > label:hover p {

            color: #e2e8f0 !important;
        }


        /* =========================================================
           ACTIVE ITEM
           ========================================================= */

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"]
        [role="radiogroup"] > label:has(input:checked) {

            background: #172033 !important;
            border-color: #26364f !important;
        }

        section[data-testid="stSidebar"]
        div[data-testid="stRadio"]
        [role="radiogroup"] > label:has(input:checked) p {

            color: #f8fafc !important;
            font-weight: 650 !important;
        }


        /* =========================================================
           BOTTOM SPACE
           ========================================================= */

        .sc-bottom-space {
            height: 1.2rem !important;
        }


        /* =========================================================
           REFRESH BUTTON
           ========================================================= */

        section[data-testid="stSidebar"]
        .stButton > button {

            background: #111827 !important;

            color: #cbd5e1 !important;

            border: 1px solid #263244 !important;

            border-radius: 7px !important;

            font-family:
                Inter,
                "Segoe UI",
                Arial,
                sans-serif !important;

            font-size: 0.78rem !important;
            font-weight: 600 !important;

            min-height: 36px !important;
        }

        section[data-testid="stSidebar"]
        .stButton > button:hover {

            background: #172033 !important;
            border-color: #334155 !important;
            color: #f8fafc !important;
        }


        /* =========================================================
           FOOTER
           ========================================================= */

        .sc-footer {

            display: flex !important;

            justify-content: space-between !important;
            align-items: center !important;

            margin-top: 0.65rem !important;
            padding: 0.65rem 0.2rem 0 0.2rem !important;

            border-top: 1px solid #1e293b !important;

            color: #475569 !important;

            font-family:
                Inter,
                "Segoe UI",
                Arial,
                sans-serif !important;

            font-size: 0.64rem !important;
            font-weight: 500 !important;
        }


        /* =========================================================
           METRICS
           ========================================================= */

        div[data-testid="stMetric"] {

            background: #0f141e !important;

            border: 1px solid #1e293b !important;

            border-radius: 10px !important;

            padding: 1rem !important;
        }

        div[data-testid="stMetricLabel"] {
            color: #64748b !important;
        }

        div[data-testid="stMetricValue"] {
            color: #f8fafc !important;
            font-weight: 700 !important;
        }


        /* =========================================================
           INPUTS
           ========================================================= */

        input,
        textarea {

            background: #0f141e !important;

            color: #f8fafc !important;

            border-color: #263244 !important;
        }


        /* =========================================================
           SELECT BOX
           ========================================================= */

        div[data-baseweb="select"] > div {

            background: #0f141e !important;

            border-color: #263244 !important;
        }


        /* =========================================================
           DATAFRAME
           ========================================================= */

        div[data-testid="stDataFrame"] {

            border: 1px solid #1e293b !important;

            border-radius: 8px !important;
        }


        /* =========================================================
           HIDE STREAMLIT DEFAULT UI
           ========================================================= */

        #MainMenu {
            visibility: hidden !important;
        }

        footer {
            visibility: hidden !important;
        }

        header[data-testid="stHeader"] {
            background: transparent !important;
        }

        </style>
        """,
        unsafe_allow_html=True,
    )
