"""Suspending a member's access to one organization, against a real database (Keelstone, block B).

A session gives access to every organization of its user, so an organization's owners and
administrators do not end sessions: they suspend a member's access to their own organization. A
suspended member is refused in that organization at once, over HTTP and at the next turn of an
open chat, keeps every other organization and session, and gets the access back when resumed.
The roles follow the removal of members, and every suspension and resumption is audited.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.deps import get_redis
from app.core.config import settings
from app.core.exceptions import AuthorizationError
from app.core.security import get_password_hash
from app.db.models.organization import OrganizationMember, OrgRole
from app.db.models.user import User
from app.db.session import _managed_session
from app.db.tenancy import Principal
from app.main import app
from app.repositories import user_repo
from app.schemas.organization import OrganizationCreate
from app.services.agent import persist_user_turn
from app.services.member import MEMBER_RESUMED, MEMBER_SUSPENDED, MEMBERSHIP_SUSPENDED
from app.services.organization import OrganizationService
from tests.fakes import MemoryRedis
from tests.postgres import (
    SegregatedDatabase,
    acting_as,
    insert_row,
    require_postgres,
    segregated_database,
    serving,
)

pytestmark = pytest.mark.anyio

API = settings.API_V1_STR
PASSWORD = "suspension-password-1"


@pytest.fixture
async def database() -> AsyncIterator[SegregatedDatabase]:
    await require_postgres("member suspension")
    async with segregated_database() as database:
        yield database


@pytest.fixture
async def client(database: SegregatedDatabase) -> AsyncIterator[AsyncClient]:
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    with serving(app, database):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    app.dependency_overrides.clear()


@dataclass
class Team:
    """Organization ``id`` with an owner, an administrator, a member and a viewer, each signed
    in; ``other`` is a second organization of the member."""

    id: uuid.UUID
    other: uuid.UUID
    users: dict[str, User]
    tokens: dict[str, str]

    def headers(self, who: str, organization: uuid.UUID | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.tokens[who]}"}
        if organization is not None:
            headers["X-Organization-Id"] = str(organization)
        return headers


async def _user(database: SegregatedDatabase, email: str) -> User:
    async with database.system() as db:
        user = await user_repo.create(db, email=email, hashed_password=get_password_hash(PASSWORD))
        await OrganizationService(db).create_personal_org(user.id, email)
        await db.commit()
        return user


@pytest.fixture
async def team(client: AsyncClient, database: SegregatedDatabase) -> Team:
    roles = {
        "owner": OrgRole.OWNER,
        "admin": OrgRole.ADMIN,
        "member": OrgRole.MEMBER,
        "viewer": OrgRole.VIEWER,
    }
    users = {name: await _user(database, f"{name}@example.com") for name in [*roles, "outsider"]}
    async with database.system() as db:
        team = await OrganizationService(db).create(
            OrganizationCreate(name="Team"), users["owner"].id
        )
        other = await OrganizationService(db).create(
            OrganizationCreate(name="Other"), users["outsider"].id
        )
        for name, role in roles.items():
            if role is not OrgRole.OWNER:
                db.add(
                    OrganizationMember(
                        organization_id=team.id, user_id=users[name].id, role=role.value
                    )
                )
        db.add(
            OrganizationMember(
                organization_id=other.id, user_id=users["member"].id, role=OrgRole.MEMBER.value
            )
        )
        await db.commit()
    tokens = {}
    for name in users:
        response = await client.post(
            f"{API}/auth/login", data={"username": f"{name}@example.com", "password": PASSWORD}
        )
        assert response.status_code == 200, response.text
        tokens[name] = response.json()["access_token"]
    client.cookies.clear()
    return Team(team.id, other.id, users, tokens)


async def _suspend(
    client: AsyncClient, team: Team, actor: str, target: str, action: str = "suspend"
) -> Any:
    return await client.post(
        f"{API}/orgs/{team.id}/members/{team.users[target].id}/{action}",
        headers=team.headers(actor, team.id),
    )


async def _conversations(
    client: AsyncClient, team: Team, who: str, organization: uuid.UUID | None
) -> int:
    return (
        await client.get(f"{API}/conversations", headers=team.headers(who, organization))
    ).status_code


async def test_a_suspended_member_is_refused_in_that_organization_at_once(client, team) -> None:
    assert await _conversations(client, team, "member", team.id) == 200

    suspended = await _suspend(client, team, "admin", "member")

    assert suspended.status_code == 200, suspended.text
    assert suspended.json()["suspended_at"] is not None
    refused = await client.get(f"{API}/conversations", headers=team.headers("member", team.id))
    assert refused.status_code == 403
    assert refused.json()["code"] == MEMBERSHIP_SUSPENDED
    members = await client.get(
        f"{API}/orgs/{team.id}/members", headers=team.headers("member", team.id)
    )
    assert members.status_code in (403, 404)
    # The member's other organizations and the session itself are untouched.
    assert await _conversations(client, team, "member", team.other) == 200
    assert await _conversations(client, team, "member", None) == 200
    assert (await client.get(f"{API}/auth/me", headers=team.headers("member"))).status_code == 200


async def test_resuming_restores_the_access(client, team) -> None:
    await _suspend(client, team, "owner", "member")

    resumed = await _suspend(client, team, "owner", "member", "resume")

    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["suspended_at"] is None
    assert await _conversations(client, team, "member", team.id) == 200


async def test_a_suspended_member_cannot_reach_the_organization_through_the_database(
    client, team, database
) -> None:
    """Row level security refuses the organization's rows too, whatever the route checks."""
    await _suspend(client, team, "owner", "admin")
    async with database.app() as db:
        with acting_as(Principal(user_id=team.users["admin"].id, organization_id=team.id)):
            visible = await db.scalar(
                text("SELECT count(*) FROM organizations WHERE id = :id"), {"id": team.id}
            )
            peers = await db.scalar(
                text("SELECT count(*) FROM organization_members WHERE organization_id = :id"),
                {"id": team.id},
            )
    # Their own membership row only: the organization and its members are hidden.
    assert (visible, peers) == (0, 1)


@pytest.mark.parametrize(
    ("actor", "target", "allowed"),
    [
        ("owner", "admin", True),
        ("owner", "viewer", True),
        ("admin", "member", True),
        ("admin", "viewer", True),
        ("admin", "owner", False),
        ("member", "viewer", False),
        ("viewer", "member", False),
        ("outsider", "member", False),
    ],
)
async def test_who_may_suspend_whom(client, team, actor: str, target: str, allowed: bool) -> None:
    response = await _suspend(client, team, actor, target)

    assert (response.status_code == 200) is allowed, response.text
    assert await _conversations(client, team, target, team.id) == (403 if allowed else 200)


async def test_an_administrator_does_not_suspend_another_administrator(
    client, team, database
) -> None:
    async with database.system() as db:
        await db.execute(
            text(
                "UPDATE organization_members SET role = 'admin' WHERE organization_id = :o AND user_id = :u"
            ),
            {"o": team.id, "u": team.users["viewer"].id},
        )
        await db.commit()

    assert (await _suspend(client, team, "admin", "viewer")).status_code == 403


async def _make_owner(database: SegregatedDatabase, team: Team, who: str) -> None:
    async with database.system() as db:
        await db.execute(
            text(
                "UPDATE organization_members SET role = 'owner' WHERE organization_id = :o AND user_id = :u"
            ),
            {"o": team.id, "u": team.users[who].id},
        )
        await db.commit()


async def test_nobody_suspends_themselves(client, team) -> None:
    assert (await _suspend(client, team, "admin", "admin")).status_code == 400
    assert (await _suspend(client, team, "owner", "owner")).status_code == 400


async def test_two_owners_suspending_each_other_at_once_leave_one_owner_in_force(
    client, team, database
) -> None:
    await _make_owner(database, team, "admin")

    first, second = await asyncio.gather(
        _suspend(client, team, "owner", "admin"), _suspend(client, team, "admin", "owner")
    )

    assert sorted([first.status_code, second.status_code])[0] == 200
    assert sorted([first.status_code, second.status_code])[1] in (400, 403)
    async with database.system() as db:
        in_force = await db.scalar(
            text(
                "SELECT count(*) FROM organization_members"
                " WHERE organization_id = :o AND role = 'owner' AND suspended_at IS NULL"
            ),
            {"o": team.id},
        )
    assert in_force == 1


async def test_a_suspended_owner_does_not_count_as_an_owner_in_force(
    client, team, database
) -> None:
    await _make_owner(database, team, "admin")
    await _suspend(client, team, "owner", "admin")

    removed = await client.delete(
        f"{API}/orgs/{team.id}/members/{team.users['owner'].id}",
        headers=team.headers("owner", team.id),
    )
    transferred = await client.post(
        f"{API}/orgs/{team.id}/transfer-ownership",
        json={"new_owner_user_id": str(team.users["admin"].id)},
        headers=team.headers("owner", team.id),
    )

    assert removed.status_code == 400
    assert transferred.status_code in (400, 404)


async def test_suspensions_and_resumptions_are_audited(client, team, database) -> None:
    await _suspend(client, team, "admin", "member")
    await _suspend(client, team, "owner", "member", "resume")

    async with database.system() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT action, actor_user_id, target_id, organization_id FROM app_admin_audit_logs"
                    " WHERE action IN (:s, :r) ORDER BY created_at"
                ),
                {"s": MEMBER_SUSPENDED, "r": MEMBER_RESUMED},
            )
        ).all()
    member = str(team.users["member"].id)
    assert [tuple(row) for row in rows] == [
        (MEMBER_SUSPENDED, team.users["admin"].id, member, team.id),
        (MEMBER_RESUMED, team.users["owner"].id, member, team.id),
    ]


async def test_an_open_chat_refuses_the_next_turn_in_that_organization(
    client, team, database
) -> None:
    member = team.users["member"]
    conversations = {}
    async with database.system() as db:
        for organization in (team.id, team.other):
            conversations[organization] = await insert_row(
                db, "conversations", user_id=member.id, organization_id=organization, title="t"
            )
        await db.commit()

    @asynccontextmanager
    async def app_session() -> AsyncIterator[Any]:
        async with _managed_session(database.app) as session:
            yield session

    async def turn(organization: uuid.UUID) -> Any:
        with (
            patch("app.services.agent.get_db_context", app_session),
            acting_as(Principal(user_id=member.id)),
        ):
            return await persist_user_turn(
                member,
                "hello",
                [],
                requested_conversation_id=str(conversations[organization]),
                current_conversation_id=None,
            )

    assert (await turn(team.id))[2] == str(team.id)
    await _suspend(client, team, "admin", "member")

    with pytest.raises(AuthorizationError) as refused:
        await turn(team.id)
    assert refused.value.code == MEMBERSHIP_SUSPENDED
    assert (await turn(team.other))[2] == str(team.other)
