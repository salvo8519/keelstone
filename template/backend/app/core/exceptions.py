"""Application exceptions.

Domain exceptions with HTTP status codes for the hybrid approach.
These exceptions are caught by exception handlers and converted to proper HTTP responses.
"""

from typing import Any


class AppException(Exception):
    """Base exception for all application errors.

    Attributes:
        message: Human-readable error message.
        code: Machine-readable error code for clients.
        status_code: HTTP status code to return.
        details: Additional error details (e.g., field names, IDs). ``None`` when not provided.
    """

    message: str = "An error occurred"
    code: str = "APP_ERROR"
    status_code: int = 500

    def __init__(
        self,
        message: str | None = None,
        code: str | None = None,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ):
        self.message = message or self.__class__.message
        self.code = code or self.__class__.code
        self.details = details
        # Keelstone: response headers, such as Retry-After on 429.
        self.headers = headers
        super().__init__(self.message)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(message={self.message!r}, code={self.code!r})"


class NotFoundError(AppException):
    """Resource not found (404)."""

    message = "Resource not found"
    code = "NOT_FOUND"
    status_code = 404


class AlreadyExistsError(AppException):
    """Resource already exists (409)."""

    message = "Resource already exists"
    code = "ALREADY_EXISTS"
    status_code = 409


class ConflictError(AppException):
    """Keelstone: the request conflicts with the current state of the resource (409)."""

    message = "The request conflicts with the current state"
    code = "CONFLICT"
    status_code = 409


class ValidationError(AppException):
    """Validation error (422)."""

    message = "Validation error"
    code = "VALIDATION_ERROR"
    status_code = 422


class AuthenticationError(AppException):
    """Authentication failed (401)."""

    message = "Authentication failed"
    code = "AUTHENTICATION_ERROR"
    status_code = 401


class AuthorizationError(AppException):
    """Authorization failed - insufficient permissions (403)."""

    message = "Insufficient permissions"
    code = "AUTHORIZATION_ERROR"
    status_code = 403


class RateLimitError(AppException):
    """Rate limit exceeded (429)."""

    message = "Rate limit exceeded"
    code = "RATE_LIMIT_EXCEEDED"
    status_code = 429


class BudgetExhaustedError(AppException):
    """Keelstone (#88): the organization has used its monthly token budget (429). New work that
    calls a model for it (a search, an ingestion, a sync) is refused until the budget renews,
    named in ``details["resets_at"]``, or is raised. The code of the agent chat's refusal
    (``budget_exhausted``), upper case as every code of the API."""

    message = "This organization has used its monthly token budget"
    code = "BUDGET_EXHAUSTED"
    status_code = 429


class BadRequestError(AppException):
    """Bad request (400)."""

    message = "Bad request"
    code = "BAD_REQUEST"
    status_code = 400


class PaymentRequiredError(AppException):
    """Payment required — seat or usage limit reached (402)."""

    message = "Payment required"
    code = "PAYMENT_REQUIRED"
    status_code = 402


class ExternalServiceError(AppException):
    """External service unavailable (503)."""

    message = "External service unavailable"
    code = "EXTERNAL_SERVICE_ERROR"
    status_code = 503


class StoreUnavailableError(ExternalServiceError):
    """Keelstone: a store that a security decision depends on does not answer (503).

    The rate limiter's counters and the refresh token records live in Redis. Without them a
    password check could not be limited and a session could not be checked or ended, so the
    request is refused instead of decided blind. ``Retry-After`` tells clients when to try
    again; the code names the store (``RATE_LIMIT_UNAVAILABLE``, ``SESSION_STORE_UNAVAILABLE``).
    """

    RETRY_AFTER_SECONDS = 30

    def __init__(self, message: str, code: str, details: dict[str, Any] | None = None):
        super().__init__(
            message=message,
            code=code,
            details=details,
            headers={"Retry-After": str(self.RETRY_AFTER_SECONDS)},
        )


class DatabaseBusyError(ExternalServiceError):
    """Keelstone: a statement of the request waited for a lock, or ran, longer than the API
    allows (``DB_LOCK_TIMEOUT_MS``, ``DB_STATEMENT_TIMEOUT_MS``): 503 with ``Retry-After``, so a
    client tries again instead of taking it for a failure of its session."""

    RETRY_AFTER_SECONDS = 5

    def __init__(self) -> None:
        super().__init__(
            message="The service is busy right now. Try again in a few seconds.",
            code="DATABASE_BUSY",
            headers={"Retry-After": str(self.RETRY_AFTER_SECONDS)},
        )


class DatabaseConflictError(ConflictError):
    """Keelstone: the database stopped the request because it waited for a change that waited for
    it (a deadlock, SQLSTATE 40P01): 409, nothing was changed, and the client may try again."""

    def __init__(self) -> None:
        super().__init__(
            message="The change conflicted with another one in progress. Try again.",
            code="DATABASE_CONFLICT",
        )


class DatabaseError(AppException):
    """Database error (500)."""

    message = "Database error"
    code = "DATABASE_ERROR"
    status_code = 500


class InternalError(AppException):
    """Internal server error (500)."""

    message = "Internal server error"
    code = "INTERNAL_ERROR"
    status_code = 500
