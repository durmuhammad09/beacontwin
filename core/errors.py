"""
Domain errors raised by core/ and translated to HTTP status codes in main.py.
"""


class NotFoundError(Exception):
    """A record does not exist in the caller's company (HTTP 404)."""


class ConflictError(Exception):
    """The request conflicts with the current state of the data (HTTP 409)."""


class PaymentRequiredError(Exception):
    """A plan limit is reached or the subscription has ended (HTTP 402, with an upgrade message)."""


class AccessRefusedError(Exception):
    """
    The company may not be served here (HTTP 403): it belongs to another
    data-residency region, or it is locked while its deletion is pending (3.2).
    """
