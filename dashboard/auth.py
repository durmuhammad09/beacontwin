"""
Sign-in and registration screen.
"""

import streamlit as st

from dashboard import api


def render_login() -> None:
    _, center, _ = st.columns([1, 1.3, 1])

    with center:
        st.markdown(
            """
            <div class="sc-brand" style="text-align:center;padding-top:3rem">
                <div class="sc-brand-title" style="font-size:1.8rem!important">Supply Chain</div>
                <div class="sc-brand-subtitle" style="font-size:0.9rem!important">
                    Digital Twin Control Tower
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        # 3.1: back from the identity provider (one-time code in the URL, never a token).
        params = st.query_params

        if params.get("sso_code"):
            code = params.get("sso_code")
            st.query_params.clear()

            try:
                api.sso_exchange(code)
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)

        if params.get("sso_error"):
            st.error(f"Single sign-on did not complete ({params.get('sso_error')}). Try again or contact your administrator.")

        # 3.1: second step for users with MFA.
        if api.mfa_pending():
            _render_mfa_step()
            return

        sign_in, sso_tab, create = st.tabs(["Sign in", "Sign in with SSO", "Create company account"])

        with sso_tab:
            _render_sso()

        with sign_in:
            with st.form("login_form"):
                email = st.text_input("Email")
                password = st.text_input("Password", type="password")
                submitted = st.form_submit_button("Sign in", type="primary", width="stretch")

            if submitted:
                if not email or not password:
                    st.error("Enter your email and password.")
                else:
                    try:
                        api.login(email.strip(), password)  # may start the MFA step instead
                        st.rerun()
                    except api.ApiError as exc:
                        api.show_error(exc)

        with create:
            st.caption(
                "Creates a new company workspace with you as its owner. "
                "To join an existing company, ask its owner or admin to add you."
            )

            with st.form("register_form"):
                company = st.text_input("Company name")
                email = st.text_input("Work email")
                password = st.text_input(
                    "Password",
                    type="password",
                    help="At least 10 characters, including a letter and a number.",
                )
                confirm = st.text_input("Confirm password", type="password")
                submitted = st.form_submit_button("Create account", type="primary", width="stretch")

            if submitted:
                if password != confirm:
                    st.error("Passwords do not match.")
                else:
                    try:
                        api.register(company.strip(), email.strip(), password)
                        st.rerun()
                    except api.ApiError as exc:
                        api.show_error(exc)


def _render_mfa_step() -> None:
    st.markdown("#### Two-step verification")
    st.caption("Enter the 6-digit code from your authenticator app, or one of your recovery codes.")

    with st.form("mfa_form"):
        code = st.text_input("Code")
        submitted = st.form_submit_button("Verify", type="primary", width="stretch")

    if submitted:
        value = code.strip()

        try:
            if value.replace(" ", "").isdigit():
                api.mfa_verify(code=value.replace(" ", ""))
            else:
                api.mfa_verify(recovery_code=value)
            st.rerun()
        except api.ApiError as exc:
            if exc.status == 401 and "expired" in exc.message.lower():
                st.session_state.pop("mfa_token", None)
            api.show_error(exc)

    if st.button("Cancel", width="stretch"):
        st.session_state.pop("mfa_token", None)
        st.rerun()


def _render_sso() -> None:
    st.caption("If your company signs in with Microsoft Entra ID, Okta, Google Workspace or another identity provider.")

    with st.form("sso_form"):
        email = st.text_input("Work email")
        submitted = st.form_submit_button("Continue", type="primary", width="stretch")

    if submitted and email.strip():
        try:
            found = api.sso_discover(email.strip())
        except api.ApiError as exc:
            api.show_error(exc)
            return

        if found.get("sso") and found.get("start_url"):
            st.link_button("Continue to your identity provider", found["start_url"], type="primary", width="stretch")
        else:
            st.info("Single sign-on is not set up for this email domain. Sign in with your password instead.")
