"""Core application configuration and utilities.

Keelstone: ``settings`` is loaded on first use, not when the package is imported, so a module of
``app.core`` that needs no settings (``app.core.secret_rules``) can be imported without them.
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import settings

__all__ = ["settings"]


def __getattr__(name: str) -> Any:
    if name == "settings":
        from .config import settings

        return settings
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
