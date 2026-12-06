"""The role of a user has one enum, shared by the database model and the API (Keelstone)."""

from app.db.models.user import UserRole as ModelRole
from app.schemas.user import UserCreate, UserRole, UserUpdate


def test_the_api_role_is_the_model_role() -> None:
    assert UserRole is ModelRole


def test_a_role_from_the_api_is_a_model_role() -> None:
    """``UserService.create`` hands the role of the request to the model unchanged."""
    created = UserCreate.model_validate({"email": "ops@example.com", "password": "password123", "role": "admin"})
    assert created.role is ModelRole.ADMIN
    assert UserUpdate.model_validate({"role": "user"}).role is ModelRole.USER
