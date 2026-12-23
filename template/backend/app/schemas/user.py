"""User schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, EmailStr, Field, field_validator

# Keelstone: the role is the model's enum, one source for the database and the API.
from app.db.models.user import UserRole
from app.schemas.base import BaseSchema, StoredText, TimestampSchema


def _supported_locale(value: str | None) -> str | None:
    """Keelstone: a language code accepted by the API (app/core/i18n.py), or ValueError."""
    if value is None:
        return None
    from app.core.i18n import SUPPORTED_LANGUAGES, supported

    code = supported(value)
    if code is None:
        raise ValueError(f"unsupported language; use one of: {', '.join(SUPPORTED_LANGUAGES)}")
    return code


class UserBase(BaseSchema):
    """Base user schema."""

    email: EmailStr = Field(max_length=255)
    full_name: StoredText | None = Field(default=None, max_length=255)
    is_active: bool = True

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.lower()


class UserRegister(BaseSchema):
    """Self-registration (Keelstone, from the official template): no role, no status.

    Upstream registered with ``UserCreate``, so anyone could send ``"role": "admin"``.
    """

    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=255)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.lower()


class RegistrationAccepted(BaseSchema):
    """The answer to every registration.

    The same body for a new and a known address, so the answer does not tell whether an
    address has an account; the owner of a known address is told by e-mail.
    """

    message: str = "Registration received. If the address is new, you can sign in now; otherwise check your e-mail."


class UserCreate(UserBase):
    """Schema for creating a user (administrators)."""

    password: str = Field(min_length=8, max_length=128)
    role: UserRole = UserRole.USER


class UserUpdate(BaseSchema):
    """Schema for updating a user."""

    email: EmailStr | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, min_length=8, max_length=128)
    full_name: StoredText | None = Field(default=None, max_length=255)
    is_active: bool | None = None
    role: UserRole | None = None
    onboarding_completed_at: datetime | None = Field(
        default=None,
        description="Set to a timestamp to mark onboarding complete; null to reset.",
    )

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str | None) -> str | None:
        return v.lower() if v is not None else None


class UserUpdateMe(BaseSchema):
    """Fields a user may change on their own profile (Keelstone, from the official template).

    Password, role, account status and e-mail address are excluded: the password changes
    through ``UpdatePassword``, which requires the current one; the address through
    ``EmailChangeRequest``, confirmed by a link sent to it; role and status are for
    administrators. Any other field is refused (422) rather than ignored, so a client that
    still sends ``email`` learns that the address did not change.
    """

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, max_length=255)
    onboarding_completed_at: datetime | None = Field(
        default=None,
        description="Set to a timestamp to mark onboarding complete; null to reset.",
    )
    locale: str | None = Field(
        default=None, description="Preferred language, one of the supported languages."
    )

    @field_validator("locale")
    @classmethod
    def supported_locale(cls, v: str | None) -> str | None:
        return _supported_locale(v)


class EmailChangeRequest(BaseSchema):
    """Keelstone: a new e-mail address for the caller's account, pending until confirmed.

    The caller proves their identity again: with the current password when the account has
    one; an account without a password (single sign-on only) needs a recent sign-in instead.
    """

    email: EmailStr = Field(max_length=255)
    current_password: str | None = Field(
        default=None,
        max_length=128,
        description="The current password; required when the account has one.",
    )

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.lower()


class EmailChangeAccepted(BaseSchema):
    """The answer to every e-mail change request: nothing changes until the link is followed.

    The same body whether or not the address can be used, so it does not tell which addresses
    have an account.
    """

    message: str = (
        "If the address can be used, a confirmation link has been sent to it. "
        "The address changes once it is confirmed."
    )


class IdentityProof(BaseSchema):
    """Keelstone: the caller proves their identity again (``UserService.confirm_identity``).

    The current password when the account has one; an account without a password (single
    sign-on only) sends no body and needs a recent sign-in instead.
    """

    current_password: str | None = Field(
        default=None,
        max_length=128,
        description="The current password; required when the account has one.",
    )


class AccountDeletion(IdentityProof):
    """Keelstone: the caller's proof of identity for deleting an account."""


# Keelstone: why a deletion request is refused (409), in the documentation of the routes.
DELETION_CONFLICTS = (
    "The account is an administrator's, is deactivated, or is the only owner of organizations "
    "with other members (details.reason)."
)


class AccountDeletionScheduled(BaseSchema):
    """Keelstone: the answer to a deletion request (202). The account is deactivated now and
    purged after the grace period; until then an administrator can cancel the deletion."""

    status: Literal["scheduled"] = "scheduled"
    user_id: UUID
    requested_at: datetime = Field(description="When the deletion was requested.")
    purge_after: datetime = Field(
        description="From this time the account and its data are purged (by the next run of the worker)."
    )


class UpdatePassword(BaseSchema):
    """Own password change: the current password is required (from the official template)."""

    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class UserRead(UserBase, TimestampSchema):
    """Schema for reading a user."""

    id: UUID
    role: UserRole = UserRole.USER
    avatar_url: str | None = None
    onboarding_completed_at: datetime | None = None
    locale: str | None = None
    # Keelstone: set while the deletion of the account is scheduled (it is inactive meanwhile).
    deletion_requested_at: datetime | None = None


class UserMe(UserRead):
    """Keelstone: the caller's own record, with what only its user needs to know."""

    has_password: bool = Field(
        default=False,
        description="The account has a password (accounts of single sign-on only have none).",
    )


class UserInDB(UserRead):
    """User schema with hashed password (internal use)."""

    hashed_password: str


class AdminUserRead(BaseSchema):
    """Minimal user info for admin endpoints."""

    id: UUID
    email: str
    full_name: str | None = None
    role: str = "user"
    is_active: bool = True
    is_app_admin: bool = False
    conversation_count: int = 0
    created_at: datetime


class AdminUserList(BaseSchema):
    """Paginated list of users for admin."""

    items: list[AdminUserRead]
    total: int


class ImpersonateResponse(BaseSchema):
    """Response schema for admin user impersonation."""

    access_token: str
    token_type: str
    impersonated_user_id: str
    impersonated_by: str
    expires_in: int
