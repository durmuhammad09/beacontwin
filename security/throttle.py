"""
Per-account sign-in throttling (3.12), shared by the main app and the supplier portal.

After FREE_FAILURES wrong passwords in a row, sign-in is refused for 1, 2, 4, 8 and then at most
MAX_LOCK_MINUTES minutes. Callers do not count failures while refused (nobody can keep extending the
delay), answer with the same generic message (no account discovery), and reset on success.
"""

FREE_FAILURES = 5
MAX_LOCK_MINUTES = 15


def lock_minutes(failures: int) -> int:
    """Minutes sign-in is refused after this many consecutive failures (0 below the threshold)."""

    if failures < FREE_FAILURES:
        return 0

    return min(2 ** (failures - FREE_FAILURES), MAX_LOCK_MINUTES)
