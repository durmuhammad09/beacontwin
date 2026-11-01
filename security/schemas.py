from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from security.password import password_problems


Role = Literal["OWNER", "ADMIN", "BUYER", "VIEWER"]  # BUYER: 3.9 purchasing


def _check_password(value: str) -> str:
    problems = password_problems(value)

    if problems:
        raise ValueError("Password must contain " + ", ".join(problems) + ".")

    return value


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., max_length=128)
    company_name: str = Field(..., min_length=2, max_length=200)
    # 3.12: the Terms of Service and Privacy Policy must be accepted (checked in the router; stored with the version).
    accept_terms: bool = False

    check_password = field_validator("password")(_check_password)

    @field_validator("company_name")
    @classmethod
    def strip_company(cls, value: str) -> str:
        value = " ".join(value.split())

        if len(value) < 2:
            raise ValueError("Company name is required.")

        return value


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=10, max_length=2000)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    company_id: int
    email: EmailStr
    role: str
    is_active: bool
    created_at: Optional[datetime] = None
    last_login_at: Optional[datetime] = None
    # 3.1: TOTP MFA on, and allowed to sign in with a password while SSO is enforced.
    mfa_enabled: bool = False
    sso_break_glass: bool = False


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth2 token type name, not a secret
    expires_in: int
    user: UserResponse


class VerificationPending(BaseModel):
    """3.12: sign-up (and resend) answer while the email address is unconfirmed: no tokens."""

    verification_required: bool = True
    email: str


class VerifyEmailRequest(BaseModel):
    token: str = Field(..., min_length=20, max_length=200)


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class ForgotPasswordRequest(BaseModel):
    """3.12: ask for a password reset link (the answer is the same whether or not the address has an account)."""

    email: EmailStr


class ResetPasswordRequest(BaseModel):
    """3.12: the emailed one-time token and the new password."""

    token: str = Field(..., min_length=20, max_length=200)
    new_password: str = Field(..., max_length=128)

    check_password = field_validator("new_password")(_check_password)


class TemporaryPasswordOut(BaseModel):
    """3.12: shown once to the owner, who passes it on; the member should change it after signing in."""

    temporary_password: str


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(..., max_length=128)
    role: Role = "VIEWER"

    check_password = field_validator("password")(_check_password)


class UserUpdate(BaseModel):
    role: Optional[Role] = None
    is_active: Optional[bool] = None


class PasswordChange(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., max_length=128)

    check_password = field_validator("new_password")(_check_password)
