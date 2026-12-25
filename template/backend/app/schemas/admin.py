"""Admin-only schemas — workspace stats."""

from __future__ import annotations

from pydantic import Field

from app.schemas.base import BaseSchema


class AdminStats(BaseSchema):
    """Workspace-wide aggregate metrics shown on /admin overview."""

    total_users: int
    active_users_24h: int
    total_conversations: int
    total_messages: int
    credits_charged_30d: int = Field(
        default=0,
        description="Total credits debited in the last 30 days. 0 when billing disabled.",
    )
    mrr_cents: int = Field(
        default=0,
        description="Monthly recurring revenue in cents. 0 when billing disabled.",
    )
