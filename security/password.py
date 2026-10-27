"""
Secure password hashing utilities.

Passwords are never stored directly.
Argon2 is used to create and verify password hashes.
"""

from pwdlib import PasswordHash


password_hash = PasswordHash.recommended()

# A fixed hash used to spend the same time verifying when the
# email does not exist, so response timing does not reveal accounts.
_DUMMY_HASH = password_hash.hash("timing-equaliser-not-a-real-password")

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 128


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return password_hash.verify(plain_password, hashed_password)
    except Exception:
        return False


def burn_verification_time(plain_password: str) -> None:
    verify_password(plain_password, _DUMMY_HASH)


def password_problems(password: str) -> list:
    """
    Return a list of human-readable problems (empty if acceptable).
    """

    problems = []

    if len(password) < MIN_PASSWORD_LENGTH:
        problems.append(f"at least {MIN_PASSWORD_LENGTH} characters")

    if len(password) > MAX_PASSWORD_LENGTH:
        problems.append(f"at most {MAX_PASSWORD_LENGTH} characters")

    if not any(c.isalpha() for c in password):
        problems.append("at least one letter")

    if not any(c.isdigit() for c in password):
        problems.append("at least one number")

    return problems
