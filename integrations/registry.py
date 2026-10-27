"""
Connector registry: connector classes by type ("csv", later "business_central",
"netsuite", "shopify"). The API, the worker and the dashboard only ever see
connectors through it.
"""

from typing import Dict, List, Type

from integrations.base import Connector


_REGISTRY: Dict[str, Type[Connector]] = {}


def register(connector: Type[Connector]) -> Type[Connector]:
    """Register a connector class (usable as a decorator). A type is registered once."""

    if not connector.type or not connector.type.replace("_", "").isalnum() or connector.type != connector.type.lower():
        raise ValueError("A connector type is lower-case letters, digits and underscores.")

    if len(connector.type) > 30:
        raise ValueError("A connector type has at most 30 characters.")

    existing = _REGISTRY.get(connector.type)

    if existing is not None and existing is not connector:
        raise ValueError(f"A connector for type {connector.type} is already registered.")

    _REGISTRY[connector.type] = connector
    return connector


def unregister(type_: str) -> None:
    _REGISTRY.pop(type_, None)


def get(type_: str) -> Type[Connector]:
    try:
        return _REGISTRY[type_]
    except KeyError:
        raise ValueError(f"Unknown integration type '{type_}'.") from None


def all_types() -> List[Type[Connector]]:
    return [_REGISTRY[t] for t in sorted(_REGISTRY)]


def _load_builtin() -> None:
    from integrations import business_central, csv_connector, netsuite, shopify  # noqa: F401  (each registers itself)


_load_builtin()
