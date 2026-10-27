"""
The OpenAPI export that feeds the web client's generated types (scripts/export_openapi.py).
"""

import json

from scripts.export_openapi import build


def test_export_builds_a_complete_schema_without_a_server_or_database():
    document = json.loads(build())

    assert document["openapi"].startswith("3.")
    assert document["info"]["version"]

    for path in ("/auth/login", "/auth/refresh", "/auth/mfa/verify", "/auth/sso/exchange", "/business-intelligence", "/inventory-risk"):
        assert path in document["paths"]


def test_export_is_deterministic():
    assert build() == build()


def test_fingerprint_reports_added_and_removed_endpoints_and_fields_but_not_formatting():
    from scripts.export_openapi import fingerprint

    base = {
        "paths": {"/a": {"get": {"parameters": [{"in": "query", "name": "x"}]}}},
        "components": {"schemas": {"S": {"properties": {"id": {}, "name": {}}, "required": ["id"]}}},
    }
    same_but_reordered = {
        "paths": {"/a": {"get": {"parameters": [{"name": "x", "in": "query", "schema": {"type": "string"}}], "summary": "changed text"}}},
        "components": {"schemas": {"S": {"required": ["id"], "properties": {"name": {"title": "Name"}, "id": {}}}}},
    }
    assert fingerprint(base) == fingerprint(same_but_reordered)

    new_field = json.loads(json.dumps(base))
    new_field["components"]["schemas"]["S"]["properties"]["extra"] = {}
    assert fingerprint(base) != fingerprint(new_field)

    new_endpoint = json.loads(json.dumps(base))
    new_endpoint["paths"]["/b"] = {"post": {}}
    assert fingerprint(base) != fingerprint(new_endpoint)
