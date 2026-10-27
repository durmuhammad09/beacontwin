"""
Re-encrypt every stored integration credential with the primary key
(INTEGRATIONS_ENCRYPTION_KEY) after a key rotation.

    1. Generate a new key:
       py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    2. Set INTEGRATIONS_ENCRYPTION_KEY=<new key> and INTEGRATIONS_ENCRYPTION_KEY_OLD=<old key>
    3. py scripts/rotate_integration_keys.py
    4. Remove INTEGRATIONS_ENCRYPTION_KEY_OLD and restart the API and worker.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from core import integrations  # noqa: E402
from database.session import SessionLocal  # noqa: E402


def main() -> int:
    integrations.validate_settings()

    with SessionLocal() as db:
        try:
            count = integrations.reencrypt_all(db)
        except (integrations.IntegrationsNotConfigured, integrations.CredentialsUnreadable) as exc:
            print(f"Rotation stopped, nothing changed: {exc}")
            return 1

    print(f"Re-encrypted {count} credential set(s) with the primary key.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
