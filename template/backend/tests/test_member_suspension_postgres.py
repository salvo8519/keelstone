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
from sqlalchemy.exc import DBAPIError

from app.api.deps import access_still_current, get_redis
from app.core.config import settings
from app.core.security import ACCESS, get_password_hash, read_session_token
from app.db.models.organization import OrganizationMember, OrgRole
from app.db.models.user import User
from app.db.session import _managed_session
from app.db.tenancy import Principal
from app.main import app
from app.repositories import conversation_share_repo, user_repo
from app.schemas.conversation_share import ORGANIZATION_LINKS_PAGE
from app.schemas.organization import OrganizationCreate
from app.services.agent import AgentError, TurnRefused, persist_user_turn
from app.services.conversation_share import SHARE_LINK_CREATED, SHARE_LINK_REVOKED, ConversationShareService
from app.services.member import LAST_MEMBER, MEMBER_RESUMED, MEMBER_SUSPENDED, MEMBERSHIP_SUSPENDED, MemberService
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
            acting_as(Principal(user_id=member.id, organization_id=organization)),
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

    # Keelstone: the turn acts in that organization (#88: every turn binds one) and is refused
    # there; the database no longer shows a suspended member its conversations either.
    with pytest.raises(TurnRefused) as refused:
        await turn(team.id)
    assert refused.value.code == AgentError.MEMBERSHIP_SUSPENDED
    assert (await turn(team.other))[2] == str(team.other)


# --- Organization segregation (decision record 0003) ---------------------------------------


async def _conversation(database: SegregatedDatabase, team: Team, who: str, organization: uuid.UUID) -> uuid.UUID:
    async with database.system() as db:
        conversation = await insert_row(
            db, "conversations", user_id=team.users[who].id, organization_id=organization, title="t"
        )
        await insert_row(db, "messages", conversation_id=conversation, role="user", content="secret")
        await db.commit()
    return conversation


async def _read(
    client: AsyncClient, team: Team, who: str, conversation: uuid.UUID, organization: uuid.UUID | None
) -> tuple[int, int]:
    headers = team.headers(who, organization)
    one = await client.get(f"{API}/conversations/{conversation}", headers=headers)
    messages = await client.get(f"{API}/conversations/{conversation}/messages", headers=headers)
    return one.status_code, messages.status_code


async def test_a_suspended_member_reads_and_publishes_no_conversation_of_the_organization(
    client, team, database
) -> None:
    conversation = await _conversation(database, team, "member", team.id)
    assert await _read(client, team, "member", conversation, team.id) == (200, 200)

    await _suspend(client, team, "admin", "member")

    refused = await client.get(f"{API}/conversations/{conversation}", headers=team.headers("member", team.id))
    assert refused.status_code == 403 and refused.json()["code"] == MEMBERSHIP_SUSPENDED
    for organization in (None, team.other):
        assert await _read(client, team, "member", conversation, organization) == (404, 404)
        link = await client.post(
            f"{API}/conversations/{conversation}/shares",
            json={"generate_link": True},
            headers=team.headers("member", organization),
        )
        assert link.status_code == 404, link.text
    assert (
        await client.post(
            f"{API}/conversations/{conversation}/shares",
            json={"generate_link": True},
            headers=team.headers("member", team.id),
        )
    ).json()["code"] == MEMBERSHIP_SUSPENDED
    async with database.system() as db:
        assert await db.scalar(text("SELECT count(*) FROM conversation_shares")) == 0


async def test_a_conversation_is_read_in_its_own_organization_only(client, team, database) -> None:
    """The member belongs to both organizations: acting in one, the other's conversations are hidden."""
    mine = await _conversation(database, team, "member", team.id)
    shared = await _conversation(database, team, "owner", team.id)
    created = await client.post(
        f"{API}/conversations/{shared}/shares",
        json={"shared_with": str(team.users["member"].id)},
        headers=team.headers("owner", team.id),
    )
    assert created.status_code == 201, created.text

    assert await _read(client, team, "member", mine, team.id) == (200, 200)
    assert await _read(client, team, "member", mine, team.other) == (404, 404)
    assert await _read(client, team, "member", shared, team.other) == (404, 404)
    lists = {
        organization: (
            await client.get(f"{API}/conversations/shared-with-me", headers=team.headers("member", organization))
        ).json()
        for organization in (team.id, team.other)
    }
    assert [item["id"] for item in lists[team.id]["items"]] == [str(shared)]
    assert lists[team.id]["total"] == 1
    assert lists[team.other] == {"items": [], "total": 0}


async def test_a_conversation_is_shared_only_with_active_members_of_its_organization(
    client, team, database
) -> None:
    conversation = await _conversation(database, team, "owner", team.id)

    def share(who: str) -> Any:
        return client.post(
            f"{API}/conversations/{conversation}/shares",
            json={"shared_with": str(team.users[who].id), "permission": "edit"},
            headers=team.headers("owner", team.id),
        )

    assert (await share("outsider")).status_code == 404
    assert (await share("viewer")).status_code == 201
    assert await _read(client, team, "viewer", conversation, team.id) == (200, 200)

    await _suspend(client, team, "owner", "viewer")
    assert (await share("member")).status_code == 201
    async with database.app() as db:
        with acting_as(Principal(user_id=team.users["viewer"].id)):
            assert await db.scalar(text("SELECT count(*) FROM conversations")) == 0

    await _suspend(client, team, "owner", "viewer", "resume")
    assert await _read(client, team, "viewer", conversation, team.id) == (200, 200)


async def test_shares_and_links_end_with_the_membership(client, team, database) -> None:
    """A removed member's shares and links grant nothing and are deleted with the membership."""
    owners = await _conversation(database, team, "owner", team.id)
    members = await _conversation(database, team, "member", team.id)
    await client.post(
        f"{API}/conversations/{owners}/shares",
        json={"shared_with": str(team.users["member"].id)},
        headers=team.headers("owner", team.id),
    )
    link = await client.post(
        f"{API}/conversations/{members}/shares", json={"generate_link": True}, headers=team.headers("member", team.id)
    )
    assert link.status_code == 201, link.text

    removed = await client.delete(
        f"{API}/orgs/{team.id}/members/{team.users['member'].id}", headers=team.headers("owner", team.id)
    )

    assert removed.status_code == 200, removed.text
    async with database.system() as db:
        assert await db.scalar(text("SELECT count(*) FROM conversation_shares")) == 0
    assert (await client.get(f"{API}/conversations/shared/{link.json()['share_token']}")).status_code == 404


async def test_a_public_link_works_only_while_its_creator_is_an_active_member(client, team, database) -> None:
    conversation = await _conversation(database, team, "member", team.id)
    created = await client.post(
        f"{API}/conversations/{conversation}/shares",
        json={"generate_link": True},
        headers=team.headers("member", team.id),
    )
    assert created.status_code == 201, created.text
    public = f"{API}/conversations/shared/{created.json()['share_token']}"
    opened = await client.get(public)
    # Keelstone: the answer matches its schema (it answered 500) and shows the messages only.
    assert opened.status_code == 200, opened.text
    assert [message["content"] for message in opened.json()["conversation"]["messages"]] == ["secret"]
    assert "user_id" not in opened.json()["conversation"]

    await _suspend(client, team, "admin", "member")
    assert (await client.get(public)).status_code == 404
    await _suspend(client, team, "admin", "member", "resume")
    assert (await client.get(public)).status_code == 200

    async with database.system() as db:
        audited = (
            await db.execute(
                text(
                    "SELECT actor_user_id, organization_id, target_id, ip_address FROM app_admin_audit_logs"
                    " WHERE action = :a"
                ),
                {"a": SHARE_LINK_CREATED},
            )
        ).all()
    assert [tuple(row)[:3] for row in audited] == [(team.users["member"].id, team.id, str(conversation))]
    assert audited[0].ip_address is not None


async def test_a_public_link_token_is_shown_once_and_stored_as_its_hash(
    client, team, database
) -> None:
    """Keelstone (#114): the token of a public link is in the answer that creates it and nowhere
    else; the database keeps its keyed hash, which opens nothing, and a wrong token opens nothing."""
    conversation = await _conversation(database, team, "member", team.id)
    headers = team.headers("member", team.id)
    created = await client.post(
        f"{API}/conversations/{conversation}/shares", json={"generate_link": True}, headers=headers
    )
    assert created.status_code == 201, created.text
    token = created.json()["share_token"]
    assert token

    async with database.system() as db:
        stored = (
            await db.execute(
                text("SELECT * FROM conversation_shares WHERE id = :i"), {"i": created.json()["id"]}
            )
        ).mappings().one()
    assert token not in {str(value) for value in stored.values()}
    assert stored["share_token_hash"] == conversation_share_repo.token_hash(token)

    opened = await client.get(f"{API}/conversations/shared/{token}")
    assert opened.status_code == 200, opened.text
    assert "share_token" not in opened.json()["share"]
    listed = await client.get(f"{API}/conversations/{conversation}/shares", headers=headers)
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [created.json()["id"]]
    assert "share_token" not in listed.json()["items"][0]

    altered = token[:-1] + ("B" if token[-1] == "A" else "A")
    for wrong in (altered, stored["share_token_hash"]):
        assert (await client.get(f"{API}/conversations/shared/{wrong}")).status_code == 404


async def test_a_message_is_added_over_http(client, team, database) -> None:
    """Keelstone: the new message was serialized with lazy relations (500, MissingGreenlet)."""
    conversation = await _conversation(database, team, "member", team.id)

    added = await client.post(
        f"{API}/conversations/{conversation}/messages",
        json={"role": "user", "content": "hello"},
        headers=team.headers("member", team.id),
    )

    assert added.status_code == 201, added.text
    assert added.json()["tool_calls"] == [] and added.json()["files"] == []


async def test_a_suspended_creator_does_not_see_the_organization(client, team, database) -> None:
    await _make_owner(database, team, "admin")
    assert (await _suspend(client, team, "admin", "owner")).status_code == 200
    async with database.app() as db:
        with acting_as(Principal(user_id=team.users["owner"].id)):
            visible = await db.scalar(text("SELECT count(*) FROM organizations WHERE id = :o"), {"o": team.id})
    assert visible == 0


# --- What a suspension leaves in place ------------------------------------------------------


async def test_the_suspension_lists_the_api_keys_the_member_created(client, team, database) -> None:
    """Keys belong to the organization: they stay active, and the suspension names them."""
    created = await client.post(
        f"{API}/api-keys", json={"name": "ci", "scopes": ["agent:run"]}, headers=team.headers("admin", team.id)
    )
    assert created.status_code == 201, created.text
    key = created.json()

    suspended = await _suspend(client, team, "owner", "admin")

    assert suspended.status_code == 200, suspended.text
    assert [listed["id"] for listed in suspended.json()["api_keys"]] == [key["id"]]
    assert suspended.json()["api_keys"][0]["created_by_user_id"] == str(team.users["admin"].id)
    introspected = await client.get(f"{API}/api-keys/introspect", headers={settings.API_KEY_HEADER: key["token"]})
    assert introspected.status_code == 200
    revoked = await client.delete(f"{API}/api-keys/{key['id']}", headers=team.headers("owner", team.id))
    assert revoked.status_code == 204
    assert (await _suspend(client, team, "owner", "admin", "resume")).json()["api_keys"] == []


async def test_suspensions_record_the_address_they_came_from(client, team, database) -> None:
    await _suspend(client, team, "admin", "member")
    await _suspend(client, team, "admin", "member", "resume")
    async with database.system() as db:
        addresses = (
            await db.scalars(
                text("SELECT ip_address FROM app_admin_audit_logs WHERE action IN (:s, :r)"),
                {"s": MEMBER_SUSPENDED, "r": MEMBER_RESUMED},
            )
        ).all()
    assert len(addresses) == 2 and all(addresses)


async def test_a_change_of_membership_holds_its_requester_until_it_ends(client, team, database) -> None:
    """An administrator suspending a member holds their own membership: the owner's suspension of
    that administrator waits, so it cannot slip in while the administrator still acts."""
    admin = team.users["admin"]
    async with database.app() as acting, database.app() as other:
        with acting_as(Principal(user_id=admin.id)):
            requester = await MemberService(acting)._requester(team.id, admin.id, lock=True)
        assert requester is not None
        with acting_as(Principal(user_id=team.users["owner"].id)):
            await other.execute(text("SET LOCAL lock_timeout = '200ms'"))
            with pytest.raises(DBAPIError, match="lock"):
                await other.execute(
                    text("UPDATE organization_members SET suspended_at = now() WHERE user_id = :u AND organization_id = :o"),
                    {"u": admin.id, "o": team.id},
                )
        await acting.rollback()


async def test_a_stream_ends_with_the_membership(client, team, database) -> None:
    """The server-sent events of ingestion check the session and the membership again."""
    member = team.users["member"]
    claims = read_session_token(team.tokens["member"], ACCESS)

    assert await access_still_current(member, member.token_epoch, claims, team.id)
    await _suspend(client, team, "admin", "member")

    assert not await access_still_current(member, member.token_epoch, claims, team.id)
    assert await access_still_current(member, member.token_epoch, claims, team.other)


# --- What a membership's end leaves behind (second review) ---------------------------------


async def _count_shares(database: SegregatedDatabase) -> int:
    async with database.system() as db:
        return await db.scalar(text("SELECT count(*) FROM conversation_shares"))


async def test_the_end_of_a_membership_drops_its_shares_whatever_the_path(client, team, database) -> None:
    """A trigger, not each service: a membership deleted by any path takes its shares and links."""
    owners = await _conversation(database, team, "owner", team.id)
    members = await _conversation(database, team, "member", team.id)
    await client.post(
        f"{API}/conversations/{owners}/shares",
        json={"shared_with": str(team.users["member"].id)},
        headers=team.headers("owner", team.id),
    )
    await client.post(
        f"{API}/conversations/{members}/shares", json={"generate_link": True}, headers=team.headers("member", team.id)
    )
    assert await _count_shares(database) == 2

    async with database.system() as db:
        await db.execute(
            text("DELETE FROM organization_members WHERE organization_id = :o AND user_id = :u"),
            {"o": team.id, "u": team.users["member"].id},
        )
        await db.commit()

    assert await _count_shares(database) == 0


@pytest.mark.parametrize("link", [False, True])
async def test_a_share_holds_the_membership_it_names_until_it_is_committed(
    client, team, database, link: bool
) -> None:
    """The removal of the grantee (or of the link's creator) waits for the share being created,
    and then deletes it, instead of missing it."""
    author = "member" if link else "owner"
    conversation = await _conversation(database, team, author, team.id)
    named = team.users["member"]
    async with database.app() as sharing, database.system() as removing:
        with acting_as(Principal(user_id=team.users[author].id, organization_id=team.id)):
            await ConversationShareService(sharing).share_conversation(
                conversation,
                team.users[author].id,
                shared_with=None if link else named.id,
                generate_link=link,
            )
        await removing.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(DBAPIError, match="lock"):
            await removing.execute(
                text("DELETE FROM organization_members WHERE organization_id = :o AND user_id = :u"),
                {"o": team.id, "u": named.id},
            )
        await sharing.rollback()


async def test_the_last_member_cannot_leave(client, team, database) -> None:
    """An organization is not deleted, nor left without members, as a side effect."""
    created = await client.post(f"{API}/orgs", json={"name": "Alone"}, headers=team.headers("outsider"))
    assert created.status_code == 201, created.text
    alone = created.json()["id"]

    left = await client.post(f"{API}/orgs/{alone}/leave", headers=team.headers("outsider", uuid.UUID(alone)))

    assert left.status_code == 400
    assert left.json()["code"] == LAST_MEMBER
    async with database.system() as db:
        assert await db.scalar(text("SELECT count(*) FROM organization_members WHERE organization_id = :o"), {"o": alone}) == 1


async def test_a_removed_creator_neither_reads_nor_rejoins_the_organization(client, team, database) -> None:
    creator = team.users["owner"]
    await _make_owner(database, team, "admin")
    removed = await client.delete(f"{API}/orgs/{team.id}/members/{creator.id}", headers=team.headers("admin", team.id))
    assert removed.status_code == 200, removed.text
    async with database.system() as db:
        await db.execute(text("DELETE FROM organization_members WHERE organization_id = :o"), {"o": team.id})
        await db.commit()

    async with database.app() as db:
        with acting_as(Principal(user_id=creator.id)):
            visible = await db.scalar(text("SELECT count(*) FROM organizations WHERE id = :o"), {"o": team.id})
            with pytest.raises(DBAPIError, match="row-level security"):
                await insert_row(db, "organization_members", organization_id=team.id, user_id=creator.id, role="owner")
    assert visible == 0


async def test_an_attachment_follows_its_organization(client, team, database) -> None:
    """A file attached to a message of the organization is read through the message only: its
    uploader, once suspended, no longer reads it."""
    member = team.users["member"]
    conversation = await _conversation(database, team, "member", team.id)
    async with database.system() as db:
        message = await db.scalar(text("SELECT id FROM messages WHERE conversation_id = :c"), {"c": conversation})
        stored = await insert_row(
            db,
            "stored_objects",
            user_id=member.id,
            size=1,
            content_type="text/plain",
            backend="local",
            storage_key=f"attachment/{uuid.uuid4()}",
            status="available",
        )
        attached = await insert_row(
            db,
            "chat_files",
            user_id=member.id,
            message_id=message,
            filename="notes.txt",
            mime_type="text/plain",
            size=1,
            stored_object_id=stored,
            file_type="text",
        )
        await db.commit()
    info = f"{API}/files/{attached}/info"
    assert (await client.get(info, headers=team.headers("member", team.id))).status_code == 200
    # Keelstone (#88): read in the conversation's organization only, not from the personal one.
    assert (await client.get(info, headers=team.headers("member"))).status_code == 404

    await _suspend(client, team, "admin", "member")

    assert (await client.get(info, headers=team.headers("member", team.id))).status_code == 403
    assert (await client.get(info, headers=team.headers("member"))).status_code == 404


async def test_the_removal_lists_the_api_keys_the_member_created(client, team, database) -> None:
    created = await client.post(
        f"{API}/api-keys", json={"name": "ci", "scopes": ["agent:run"]}, headers=team.headers("admin", team.id)
    )
    assert created.status_code == 201, created.text

    removed = await client.delete(
        f"{API}/orgs/{team.id}/members/{team.users['admin'].id}", headers=team.headers("owner", team.id)
    )

    assert removed.status_code == 200, removed.text
    assert [key["id"] for key in removed.json()["api_keys"]] == [created.json()["id"]]


async def test_owners_and_administrators_list_and_revoke_the_public_links(client, team, database) -> None:
    conversation = await _conversation(database, team, "member", team.id)
    created = await client.post(
        f"{API}/conversations/{conversation}/shares", json={"generate_link": True}, headers=team.headers("member", team.id)
    )
    assert created.status_code == 201, created.text
    links = f"{API}/orgs/{team.id}/links"

    listed = await client.get(links, headers=team.headers("admin", team.id))
    assert listed.status_code == 200, listed.text
    assert [(item["id"], item["conversation_title"], item["shared_by_email"]) for item in listed.json()["items"]] == [
        (created.json()["id"], "t", "member@example.com")
    ]
    for who in ("member", "viewer", "outsider"):
        assert (await client.get(links, headers=team.headers(who))).status_code in (403, 404)
        assert (await client.delete(f"{links}/{created.json()['id']}", headers=team.headers(who))).status_code in (403, 404)

    revoked = await client.delete(f"{links}/{created.json()['id']}", headers=team.headers("admin", team.id))

    assert revoked.status_code == 204, revoked.text
    assert (await client.get(f"{API}/conversations/shared/{created.json()['share_token']}")).status_code == 404
    async with database.system() as db:
        audited = (
            await db.execute(
                text("SELECT actor_user_id, organization_id, ip_address FROM app_admin_audit_logs WHERE action = :a"),
                {"a": SHARE_LINK_REVOKED},
            )
        ).all()
    assert [(row[0], row[1]) for row in audited] == [(team.users["admin"].id, team.id)]
    assert audited[0][2] is not None


async def test_the_author_revoking_a_link_is_audited(client, team, database) -> None:
    conversation = await _conversation(database, team, "member", team.id)
    created = await client.post(
        f"{API}/conversations/{conversation}/shares", json={"generate_link": True}, headers=team.headers("member", team.id)
    )
    revoked = await client.delete(
        f"{API}/conversations/{conversation}/shares/{created.json()['id']}", headers=team.headers("member", team.id)
    )
    assert revoked.status_code == 204, revoked.text
    async with database.system() as db:
        actions = (
            await db.scalars(text("SELECT actor_user_id FROM app_admin_audit_logs WHERE action = :a"), {"a": SHARE_LINK_REVOKED})
        ).all()
    assert actions == [team.users["member"].id]


# --- Third review ----------------------------------------------------------------------------


async def test_a_share_takes_the_organization_before_the_membership(client, team, database) -> None:
    """A share locks the organization first (FOR SHARE), as a removal does, so the deletion of the
    organization (FOR UPDATE on it, then the memberships) waits instead of deadlocking with it."""
    conversation = await _conversation(database, team, "member", team.id)
    async with database.app() as sharing, database.system() as deleting:
        with acting_as(Principal(user_id=team.users["member"].id, organization_id=team.id)):
            await ConversationShareService(sharing).share_conversation(
                conversation, team.users["member"].id, generate_link=True
            )
        await deleting.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(DBAPIError, match="lock"):
            await deleting.execute(text("SELECT id FROM organizations WHERE id = :o FOR UPDATE"), {"o": team.id})
        await sharing.rollback()


async def test_a_link_created_while_the_organization_is_deleted_neither_deadlocks_nor_survives(
    client, team, database
) -> None:
    conversation = await _conversation(database, team, "member", team.id)

    deleted, linked = await asyncio.gather(
        client.request(
            "DELETE",
            f"{API}/orgs/{team.id}",
            json={"current_password": PASSWORD},
            headers=team.headers("owner", team.id),
        ),
        client.post(
            f"{API}/conversations/{conversation}/shares",
            json={"generate_link": True},
            headers=team.headers("member", team.id),
        ),
    )

    assert deleted.status_code == 204, deleted.text
    assert linked.status_code in (201, 403, 404, 409), linked.text
    assert await _count_shares(database) == 0


async def test_a_request_cannot_create_an_organization_as_populated(client, team, database) -> None:
    async with database.app() as db:
        with acting_as(Principal(user_id=team.users["outsider"].id)), pytest.raises(DBAPIError, match="row-level security"):
            await insert_row(
                db, "organizations", name="Planted", slug="planted", created_by_user_id=team.users["outsider"].id,
                populated=True,
            )


async def test_an_administrator_cannot_revoke_a_link_of_another_organization(client, team, database) -> None:
    """The organization in the path is the boundary: the owner of another organization gets 404
    for a link of this one, and the link keeps working."""
    conversation = await _conversation(database, team, "member", team.id)
    created = await client.post(
        f"{API}/conversations/{conversation}/shares", json={"generate_link": True}, headers=team.headers("member", team.id)
    )

    refused = await client.delete(
        f"{API}/orgs/{team.other}/links/{created.json()['id']}", headers=team.headers("outsider", team.other)
    )

    assert refused.status_code == 404
    assert (await client.get(f"{API}/conversations/shared/{created.json()['share_token']}")).status_code == 200


async def test_the_links_are_listed_one_page_at_a_time(client, team, database) -> None:
    for _ in range(3):
        conversation = await _conversation(database, team, "member", team.id)
        await client.post(
            f"{API}/conversations/{conversation}/shares", json={"generate_link": True}, headers=team.headers("member", team.id)
        )
    links = f"{API}/orgs/{team.id}/links"

    page = await client.get(links, params={"skip": 1, "limit": 1}, headers=team.headers("owner", team.id))
    too_large = await client.get(links, params={"limit": ORGANIZATION_LINKS_PAGE + 1}, headers=team.headers("owner", team.id))

    assert page.status_code == 200 and len(page.json()["items"]) == 1 and page.json()["total"] == 3
    assert too_large.status_code == 422


async def test_one_statement_ending_several_memberships_drops_all_their_shares(client, team, database) -> None:
    conversation = await _conversation(database, team, "owner", team.id)
    for who in ("member", "viewer"):
        await client.post(
            f"{API}/conversations/{conversation}/shares",
            json={"shared_with": str(team.users[who].id)},
            headers=team.headers("owner", team.id),
        )
    assert await _count_shares(database) == 2

    async with database.system() as db:
        await db.execute(
            text("DELETE FROM organization_members WHERE organization_id = :o AND user_id IN (:a, :b)"),
            {"o": team.id, "a": team.users["member"].id, "b": team.users["viewer"].id},
        )
        await db.commit()

    assert await _count_shares(database) == 0
