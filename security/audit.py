"""
Audit logging service.
"""

import json
import logging

from database.models import AuditLog
from database.session import SessionLocal


logger = logging.getLogger(
    "supply_chain_digital_twin.audit"
)


def create_audit_log(
    *,
    company_id=None,
    user_id=None,
    action="REQUEST",
    method="GET",
    path="/",
    status_code=None,
    ip_address=None,
    user_agent=None,
    details=None,
):
    """
    Store a security/business audit event.
    """

    db = SessionLocal()

    try:
        if details is not None:
            if not isinstance(details, str):
                details = json.dumps(
                    details,
                    default=str,
                )

        log = AuditLog(
            company_id=company_id,
            user_id=user_id,
            action=action,
            method=method,
            path=path,
            status_code=status_code,
            ip_address=ip_address,
            user_agent=user_agent,
            details=details,
        )

        db.add(log)
        db.commit()

    except Exception:
        db.rollback()

        logger.exception(
            "Failed to create audit log"
        )

    finally:
        db.close()
