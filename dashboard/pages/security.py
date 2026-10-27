"""
Account security (3.1): the signed-in user's TOTP MFA, and for owners the
SSO administration (verified domains, identity providers, enforcement,
break-glass owners, SCIM tokens and group -> role mapping).
"""

import streamlit as st

from dashboard import api


def render_security() -> None:
    st.title("Security")
    _render_mfa()

    if api.is_owner():
        st.divider()
        _render_sso_admin()


# ============================================================
# MFA (every user)
# ============================================================

def _render_mfa() -> None:
    st.subheader("Two-step verification (TOTP)")
    status = api.get("/auth/mfa", cached=False)

    if status["enabled"]:
        st.success(f"On. {status['recovery_codes_remaining']} recovery codes left.")

        with st.expander("New recovery codes / turn off"):
            with st.form("mfa_regenerate"):
                password = st.text_input("Password", type="password", key="mfa_regen_pw")
                code = st.text_input("Current code", key="mfa_regen_code")

                if st.form_submit_button("Replace recovery codes"):
                    try:
                        codes = api.post("/auth/mfa/recovery-codes", {"password": password, "code": code.strip()})
                        _show_codes(codes["recovery_codes"])
                    except api.ApiError as exc:
                        api.show_error(exc)

            with st.form("mfa_disable"):
                password = st.text_input("Password", type="password", key="mfa_off_pw")
                code = st.text_input("Current code or a recovery code", key="mfa_off_code")

                if st.form_submit_button("Turn off two-step verification"):
                    value = code.strip()
                    body = {"password": password, ("code" if value.isdigit() else "recovery_code"): value}

                    try:
                        api.post("/auth/mfa/disable", body)
                        st.success("Two-step verification is off. Sign in again.")
                        api.clear_session()
                        st.rerun()
                    except api.ApiError as exc:
                        api.show_error(exc)
        return

    st.caption("Protect your password sign-in with an authenticator app (Microsoft Authenticator, Google Authenticator, 1Password...).")

    if status["pending"] or st.session_state.get("mfa_enrolment"):
        enrolment = st.session_state.get("mfa_enrolment")

        if enrolment:
            st.markdown("Add this account to your authenticator app (open the link on your phone, or type the key):")
            st.code(enrolment["otpauth_uri"], language=None)
            st.code(enrolment["secret"], language=None)

        with st.form("mfa_activate"):
            code = st.text_input("6-digit code from the app")

            if st.form_submit_button("Turn on", type="primary"):
                try:
                    codes = api.post("/auth/mfa/activate", {"code": code.strip()})
                    st.session_state.pop("mfa_enrolment", None)
                    _show_codes(codes["recovery_codes"])
                    st.info("Your other sessions were signed out.")
                except api.ApiError as exc:
                    api.show_error(exc)

    with st.form("mfa_enroll"):
        password = st.text_input("Password", type="password")

        if st.form_submit_button("Set up a new authenticator"):
            try:
                st.session_state.mfa_enrolment = api.post("/auth/mfa/enroll", {"password": password})
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)


def _show_codes(codes) -> None:
    st.warning("Save these recovery codes now; they are shown only once. Each works one time.")
    st.code("\n".join(codes), language=None)


# ============================================================
# SSO ADMINISTRATION (owners)
# ============================================================

def _render_sso_admin() -> None:
    st.subheader("Single sign-on and provisioning")
    st.caption("Setup guide: docs/security/sso.md (Entra ID, Okta, Google Workspace, SAML; SCIM).")
    domains_tab, idp_tab, enforce_tab, scim_tab = st.tabs(["Domains", "Identity providers", "Enforcement", "SCIM"])

    with domains_tab:
        for row in api.get("/sso/domains", cached=False):
            cols = st.columns([3, 2, 1])
            cols[0].markdown(f"**{row['domain']}** " + ("(verified)" if row["verified"] else "(not verified)"))

            if not row["verified"]:
                cols[0].caption(f"TXT {row['txt_record_name']} = {row['txt_record_value']}")

                if cols[1].button("Check DNS", key=f"verify_{row['id']}"):
                    try:
                        api.post(f"/sso/domains/{row['id']}/verify")
                        st.rerun()
                    except api.ApiError as exc:
                        api.show_error(exc)

            if cols[2].button("Remove", key=f"del_domain_{row['id']}"):
                api.delete(f"/sso/domains/{row['id']}")
                st.rerun()

        with st.form("add_domain"):
            domain = st.text_input("Email domain (e.g. example.com)")

            if st.form_submit_button("Add domain"):
                try:
                    api.post("/sso/domains", {"domain": domain})
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

    with idp_tab:
        for config in api.get("/sso/configs", cached=False):
            with st.expander(f"{config['name']} ({config['protocol']}){'' if config['is_active'] else ' - inactive'}"):
                st.json({k: v for k, v in config.items() if k not in ("id", "name")})

                if st.button("Delete", key=f"del_cfg_{config['id']}"):
                    api.delete(f"/sso/configs/{config['id']}")
                    st.rerun()

        with st.form("add_idp"):
            protocol = st.selectbox("Protocol", ["OIDC", "SAML"])
            name = st.text_input("Name", value="Company IdP")
            issuer = st.text_input("Issuer (OIDC issuer URL / SAML IdP entity id)")
            client_id = st.text_input("OIDC client id")
            client_secret = st.text_input("OIDC client secret", type="password")
            metadata = st.text_area("SAML IdP metadata XML (fills the rest for SAML)")
            role = st.selectbox("Role for users created at first sign-in", ["VIEWER", "BUYER", "ADMIN"])
            jit = st.checkbox("Create users at first sign-in (otherwise SCIM or the Users page)")

            if st.form_submit_button("Add identity provider"):
                body = {"protocol": protocol, "name": name, "default_role": role, "jit_provisioning": jit}

                if protocol == "OIDC":
                    body.update({"issuer": issuer, "client_id": client_id, "client_secret": client_secret or None})
                else:
                    body.update({"metadata_xml": metadata, **({"issuer": issuer} if issuer else {})})

                try:
                    api.post("/sso/configs", body)
                    st.rerun()
                except api.ApiError as exc:
                    api.show_error(exc)

    with enforce_tab:
        status = api.get("/sso/enforcement", cached=False)
        st.write(f"SSO enforced: **{'yes' if status['enforced'] else 'no'}** · active providers: {status['active_configs']}")
        st.caption("Break-glass owners (password + MFA allowed while SSO is enforced): "
                   + (", ".join(str(i) for i in status["break_glass_owner_ids"]) or "none"))
        me = api.current_user()

        if st.button("Make me a break-glass owner (needs MFA on)"):
            try:
                api.put(f"/sso/break-glass/{me['id']}", {"enabled": True})
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)

        label = "Stop enforcing SSO" if status["enforced"] else "Enforce SSO for everyone else"

        if st.button(label, type="primary"):
            try:
                api.put("/sso/enforcement", {"enforce": not status["enforced"]})
                st.rerun()
            except api.ApiError as exc:
                api.show_error(exc)

    with scim_tab:
        for token in api.get("/sso/scim-tokens", cached=False):
            cols = st.columns([3, 1])
            cols[0].write(f"{token['name']} · {token['prefix']} · {token['status']}")

            if token["status"] == "ACTIVE" and cols[1].button("Revoke", key=f"revoke_scim_{token['id']}"):
                api.delete(f"/sso/scim-tokens/{token['id']}")
                st.rerun()

        with st.form("scim_token"):
            name = st.text_input("Token name", value="IdP provisioning")

            if st.form_submit_button("Create SCIM token"):
                try:
                    created = api.post("/sso/scim-tokens", {"name": name})
                    st.warning("Copy the token now; it is shown only once.")
                    st.code(f"SCIM URL: {created['scim_base_url']}\nToken: {created['token']}", language=None)
                except api.ApiError as exc:
                    api.show_error(exc)

        st.markdown("**Groups pushed by the IdP** (members of an ADMIN group become ADMIN, others VIEWER)")

        for group in api.get("/sso/scim-groups", cached=False):
            options = ["(no role)", "VIEWER", "BUYER", "ADMIN"]
            current = options.index(group["role"]) if group["role"] in options else 0
            choice = st.selectbox(f"{group['display_name']} ({group['members']} members)", options, index=current,
                                  key=f"group_role_{group['id']}")

            if options.index(choice) != current:
                api.patch(f"/sso/scim-groups/{group['id']}", {"role": None if choice == "(no role)" else choice})
                st.rerun()
