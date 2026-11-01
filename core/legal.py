"""
The published Terms of Service and Privacy Policy (3.12): the web app shows them at /terms and /privacy, and a
self-registering owner must accept them (users.terms_accepted_at / terms_version, migration 0028). Change
TERMS_VERSION to the new effective date whenever either document changes materially.
"""

TERMS_VERSION = "2026-11-02"
