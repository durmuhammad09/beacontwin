"""
Data residency (3.2): the region this stack serves.

Each regional stack (e.g. "eu" in Frankfurt, "na" in Toronto) runs the same
code against its OWN database, storage, backups and providers, with
DEPLOYMENT_REGION set to its region. Every company is stamped with the region
it was registered in (companies.region); a stack refuses to serve a company of
another region (see core/privacy.py and docs/deployment.md).
"""

import os
import re

DEFAULT_REGION = "na"

# Short lowercase code: "eu", "na", "uk", "ca", "eu-west"...
REGION_PATTERN = re.compile(r"^[a-z]{2,8}(-[a-z0-9]{1,8})?$")


def deployment_region() -> str:
    """This stack's region (DEPLOYMENT_REGION, default "na"). RuntimeError on a malformed value."""

    value = (os.getenv("DEPLOYMENT_REGION") or DEFAULT_REGION).strip().lower()

    if not REGION_PATTERN.match(value):
        raise RuntimeError("DEPLOYMENT_REGION must be a short region code such as eu, na, uk or ca.")

    return value
