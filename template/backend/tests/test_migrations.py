"""Migration tests — verify Alembic upgrade/downgrade cycle.

These tests ensure that:
1. All migrations can be applied (upgrade head)
2. All migrations can be rolled back (downgrade base)
3. The upgrade/downgrade cycle is idempotent
"""

import re
import subprocess
import sys
import uuid

import pytest


def _db_available() -> bool:
    """Return True if the database answers a connection.

    Checked directly rather than through `alembic current`: that also fails on
    a broken migration chain, which would then skip these tests as "no
    database" instead of failing them.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.exc import OperationalError

    from app.core.config import settings

    engine = create_engine(settings.DATABASE_URL_SYNC, connect_args={"connect_timeout": 5})
    try:
        with engine.connect():
            return True
    except OperationalError:
        return False
    finally:
        engine.dispose()


pytestmark = pytest.mark.skipif(
    not _db_available(),
    reason="No live database available — skipping migration tests",
)


class TestMigrations:
    """Test Alembic migration integrity."""

    def test_upgrade_head(self):
        """Test that all migrations can be applied successfully."""
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            capture_output=True,
            text=True,
            cwd=".",
        )
        assert result.returncode == 0, f"Migration upgrade failed:\n{result.stderr}"

    def test_downgrade_base(self):
        """Test that all migrations can be rolled back."""
        # First upgrade to head
        up = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            capture_output=True,
            text=True,
            cwd=".",
        )
        assert up.returncode == 0, f"Migration upgrade failed:\n{up.stderr}"

        # Then downgrade to base
        down = subprocess.run(
            [sys.executable, "-m", "alembic", "downgrade", "base"],
            capture_output=True,
            text=True,
            cwd=".",
        )
        assert down.returncode == 0, f"Migration downgrade failed:\n{down.stderr}"

    def test_upgrade_downgrade_cycle(self):
        """Test that upgrade → downgrade → upgrade produces consistent state."""
        for cmd in ["upgrade head", "downgrade base", "upgrade head"]:
            action, target = cmd.split()
            result = subprocess.run(
                [sys.executable, "-m", "alembic", action, target],
                capture_output=True,
                text=True,
                cwd=".",
            )
            assert result.returncode == 0, f"alembic {cmd} failed:\n{result.stderr}"

    def test_current_matches_head(self):
        """Test that current migration revision matches head after upgrade."""
        # Upgrade to head first
        up = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            capture_output=True,
            text=True,
            cwd=".",
        )
        assert up.returncode == 0, f"Migration upgrade failed:\n{up.stderr}"

        # Check if there are any migration revisions
        heads = subprocess.run(
            [sys.executable, "-m", "alembic", "heads"],
            capture_output=True,
            text=True,
            cwd=".",
        )
        assert heads.returncode == 0

        if not heads.stdout.strip():
            pytest.skip("No migration revisions found — nothing to verify")

        # Check current
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "current"],
            capture_output=True,
            text=True,
            cwd=".",
        )
        assert result.returncode == 0
        assert "(head)" in result.stdout, (
            f"Current revision is not at head:\nstdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_the_migrated_users_table_guards_its_sessions(self):
        """Keelstone: the migrations, not only the models, give users the confirmed-address
        column and the trigger that keeps the session version from decreasing (k0009, k0010)."""
        from sqlalchemy import create_engine, text

        from app.core.config import settings
        from app.db.tenancy import POLICY_PREFIX

        up = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            capture_output=True,
            text=True,
            cwd=".",
        )
        assert up.returncode == 0, f"Migration upgrade failed:\n{up.stderr}"
        engine = create_engine(settings.DATABASE_URL_SYNC, connect_args={"connect_timeout": 5})
        try:
            with engine.connect() as connection:
                column = connection.scalar(
                    text(
                        "SELECT column_default FROM information_schema.columns "
                        "WHERE table_name = 'users' AND column_name = 'email_verified'"
                    )
                )
                trigger = connection.scalar(
                    text("SELECT tgname FROM pg_trigger WHERE tgname = :name AND NOT tgisinternal"),
                    {"name": f"{POLICY_PREFIX}token_epoch_never_decreases"},
                )
                has_magic_links = connection.scalar(
                    text(
                        "SELECT count(*) FROM information_schema.columns "
                        "WHERE table_name = 'users' AND column_name = 'magic_link_epoch'"
                    )
                )
                magic_link_trigger = connection.scalar(
                    text("SELECT tgname FROM pg_trigger WHERE tgname = :name AND NOT tgisinternal"),
                    {"name": f"{POLICY_PREFIX}magic_link_epoch_never_decreases"},
                )
        finally:
            engine.dispose()
        assert column == "false"
        assert trigger == f"{POLICY_PREFIX}token_epoch_never_decreases"
        assert (magic_link_trigger is not None) == bool(has_magic_links)

    @staticmethod
    def _alembic(*args: str) -> str:
        """Run alembic; its log (stderr)."""
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *args], capture_output=True, text=True, cwd="."
        )
        assert result.returncode == 0, f"alembic {' '.join(args)} failed:\n{result.stderr}"
        return result.stderr

    @staticmethod
    def _closed_tables_state() -> dict[str, tuple[bool, bool]]:
        """Each existing table of CLOSED_TABLES: (row level security on, any privilege of the
        application role)."""
        from sqlalchemy import create_engine, text

        from app.core.config import settings
        from app.db.tenancy import CLOSED_TABLES, TENANT_ROLE

        engine = create_engine(settings.DATABASE_URL_SYNC, connect_args={"connect_timeout": 5})
        try:
            with engine.connect() as connection:
                rows = connection.execute(
                    text(
                        "SELECT c.relname, c.relrowsecurity, EXISTS (SELECT 1 FROM information_schema."
                        "role_table_grants g WHERE g.table_name = c.relname AND g.grantee = :role)"
                        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                        " WHERE n.nspname = 'public' AND c.relname = ANY(:tables)"
                    ),
                    {"role": TENANT_ROLE, "tables": list(CLOSED_TABLES)},
                ).all()
        finally:
            engine.dispose()
        return {name: (rls, granted) for name, rls, granted in rows}

    @staticmethod
    def _set_rls(table: str, enabled: bool) -> None:
        from sqlalchemy import create_engine, text

        from app.core.config import settings

        engine = create_engine(settings.DATABASE_URL_SYNC, connect_args={"connect_timeout": 5})
        try:
            with engine.begin() as connection:
                action = "ENABLE" if enabled else "DISABLE"
                connection.execute(text(f'ALTER TABLE "{table}" {action} ROW LEVEL SECURITY'))
        finally:
            engine.dispose()

    def test_every_closed_table_is_closed_after_an_upgrade(self):
        """Keelstone (issue #14): no privilege and row level security on every closed table."""
        from app.db.tenancy import CLOSED_TABLES

        self._alembic("upgrade", "head")

        state = self._closed_tables_state()
        assert set(state) == set(CLOSED_TABLES)
        assert all(rls and not granted for rls, granted in state.values()), state

    def test_a_database_migrated_before_the_outbox_is_closed_the_same_way(self):
        """A database that ran k0004 before closed tables got row level security has it off on
        alembic_version: k0011 closes it too, and its downgrade leaves it as k0004 leaves a new
        database."""
        self._alembic("upgrade", "head")
        try:
            self._alembic("downgrade", "k0010_email_verified")
            self._set_rls("alembic_version", enabled=False)  # the state k0004 used to leave

            self._alembic("upgrade", "head")
            assert self._closed_tables_state()["alembic_version"] == (True, False)
            self._alembic("downgrade", "k0010_email_verified")
            assert self._closed_tables_state()["alembic_version"] == (True, False)
        finally:
            # A failed assertion must not leave the shared database half migrated for the
            # tests that follow.
            self._alembic("upgrade", "head")

    @staticmethod
    def _sql(statement: str, **params: object) -> list:
        from sqlalchemy import create_engine, text

        from app.core.config import settings

        engine = create_engine(settings.DATABASE_URL_SYNC, connect_args={"connect_timeout": 5})
        try:
            with engine.begin() as connection:
                result = connection.execute(text(statement), params)
                return list(result) if result.returns_rows else []
        finally:
            engine.dispose()

    _REFERENCES = (
        ("organizations", "created_by_user_id"),
        ("organization_members", "invited_by_user_id"),
        ("invitations", "invited_by_user_id"),
        ("invitations", "accepted_by_user_id"),
        ("conversation_shares", "shared_by"),
    )

    def _on_delete(self) -> dict[tuple[str, str], tuple[str, bool]]:
        """ON DELETE action and nullability of the references k0012 changes."""
        rows = self._sql(
            "SELECT c.conrelid::regclass::text, a.attname, c.confdeltype, NOT a.attnotnull FROM pg_constraint c"
            " JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]"
            " WHERE c.contype = 'f' AND c.confrelid = 'users'::regclass"
        )
        return {
            (table, column): (action, nullable)
            for table, column, action, nullable in rows
            if (table, column) in self._REFERENCES
        }

    def test_account_deletion_migration_and_its_downgrade(self):
        """Keelstone (issue #13, k0012): the references to a deleted account become NULL; the
        downgrade removes what the previous schema cannot hold and restores the constraints."""
        import uuid

        # k0012 runs now, whatever state the shared database was left in.
        self._alembic("upgrade", "head")
        self._alembic("downgrade", "k0011_outbox_events")
        self._alembic("upgrade", "head")
        assert self._on_delete() == dict.fromkeys(self._REFERENCES, ("n", True))
        rules = self._sql(
            "SELECT with_check FROM pg_policies WHERE tablename = 'conversations' AND cmd = 'INSERT'"
        )
        assert len(rules) == 1 and "author_deleted" in rules[0][0]
        users = [uuid.uuid4() for _ in range(2)]
        kept_org, empty_org, conversation, kept, share, invitation = (
            uuid.uuid4() for _ in range(6)
        )
        try:
            for user in users:
                self._sql(
                    "INSERT INTO users (id, email, is_active, role, deletion_requested_at)"
                    " VALUES (:id, :email, false, 'user', now())",
                    id=user,
                    email=f"{user}@example.com",
                )
            for org in (kept_org, empty_org):
                self._sql(
                    "INSERT INTO organizations (id, name, slug, is_personal) VALUES (:id, 'o', :slug, false)",
                    id=org,
                    slug=str(org),
                )
            self._sql(
                "INSERT INTO organization_members (id, organization_id, user_id, role) VALUES (:i, :o, :u, 'owner')",
                i=uuid.uuid4(),
                o=kept_org,
                u=users[1],
            )
            self._sql(
                "INSERT INTO invitations (id, organization_id, email, role, token_hash, status, expires_at)"
                " VALUES (:i, :o, 'x@example.com', 'member', :t, 'accepted', now())",
                i=invitation,
                o=kept_org,
                t=uuid.uuid4().hex,
            )
            self._sql(
                "INSERT INTO conversations (id, user_id, organization_id, is_archived, is_demo)"
                " VALUES (:c, :u, :o, false, false)",
                c=conversation,
                u=users[0],
                o=kept_org,
            )
            self._sql(
                "INSERT INTO conversations (id, organization_id, is_archived, is_demo, author_deleted)"
                " VALUES (:c, :o, false, false, true)",
                c=kept,
                o=kept_org,
            )
            self._sql(
                "INSERT INTO conversation_shares (id, conversation_id, shared_with, permission) VALUES (:s, :c, :u, 'view')",
                s=share,
                c=conversation,
                u=users[1],
            )

            self._alembic("downgrade", "k0011_outbox_events")

            assert self._sql(
                "SELECT id, created_by_user_id FROM organizations WHERE id IN (:a, :b)",
                a=kept_org,
                b=empty_org,
            ) == [(kept_org, users[1])]
            assert self._sql("SELECT id FROM invitations WHERE id = :i", i=invitation) == []
            assert self._sql(
                "SELECT id FROM conversations WHERE id IN (:a, :b)", a=conversation, b=kept
            ) == [(conversation,)]
            assert self._sql("SELECT id FROM conversation_shares WHERE id = :s", s=share) == []
            assert self._sql(
                "SELECT count(*) FROM information_schema.columns WHERE table_name = 'users'"
                " AND column_name = 'deletion_requested_at'"
            ) == [(0,)]
            assert self._on_delete() == {
                ("organizations", "created_by_user_id"): ("r", False),
                ("organization_members", "invited_by_user_id"): ("a", True),
                ("invitations", "invited_by_user_id"): ("a", False),
                ("invitations", "accepted_by_user_id"): ("a", True),
                ("conversation_shares", "shared_by"): ("c", False),
            }
            # The restored function does not read the column the downgrade removed.
            self._sql("SELECT app_security.conversation_access(:c)", c=conversation)
            # The insert rule of conversations is back without the removed column, and the
            # cleanup function that read it is gone.
            rules = self._sql(
                "SELECT with_check FROM pg_policies WHERE tablename = 'conversations' AND cmd = 'INSERT'"
            )
            assert len(rules) == 1 and "author_deleted" not in rules[0][0]
            assert self._sql(
                "SELECT count(*) FROM pg_proc WHERE proname = 'drop_unread_kept_conversations'"
            ) == [(0,)]
        finally:
            self._alembic("upgrade", "head")
            self._sql("DELETE FROM conversations WHERE id IN (:a, :b)", a=conversation, b=kept)
            self._sql("DELETE FROM organizations WHERE id IN (:a, :b)", a=kept_org, b=empty_org)
            self._sql("DELETE FROM users WHERE id IN (:a, :b)", a=users[0], b=users[1])

    def test_personal_resources_migration_moves_data_and_stops_on_an_orphan(self):
        """Keelstone (#88, k0023): a conversation without an organization goes, with its messages, to
        its author's personal organization; a kept one without a reader goes; a personal knowledge
        base goes to its owner's personal organization; a conversation whose author has no personal
        organization stops the upgrade, which leaves the version as it was; then it completes, and
        the downgrade and the upgrade run again."""
        import subprocess
        import sys
        import uuid

        before = "k0022_usage_events"
        self._alembic("upgrade", "head")
        self._alembic("downgrade", before)
        user, orphan_author, personal, team = (uuid.uuid4() for _ in range(4))
        legacy, kept, orphan, message, kb = (uuid.uuid4() for _ in range(5))
        rag = bool(self._sql("SELECT 1 FROM information_schema.tables WHERE table_name = 'knowledge_bases'"))
        try:
            for author in (user, orphan_author):
                self._sql(
                    "INSERT INTO users (id, email, is_active, role) VALUES (:id, :email, true, 'user')",
                    id=author,
                    email=f"{author}@example.com",
                )
            for org, personal_flag in ((personal, True), (team, False)):
                self._sql(
                    "INSERT INTO organizations (id, name, slug, is_personal, created_by_user_id)"
                    " VALUES (:id, 'o', :slug, :p, :u)",
                    id=org,
                    slug=str(org),
                    p=personal_flag,
                    u=user,
                )
            self._sql(
                "INSERT INTO conversations (id, user_id, is_archived, is_demo) VALUES (:c, :u, false, false)",
                c=legacy,
                u=user,
            )
            self._sql(
                "INSERT INTO messages (id, conversation_id, role, content) VALUES (:m, :c, 'user', 'hi')",
                m=message,
                c=legacy,
            )
            self._sql(
                "INSERT INTO conversations (id, is_archived, is_demo, author_deleted) VALUES (:c, false, false, true)",
                c=kept,
            )
            self._sql(
                "INSERT INTO conversations (id, user_id, is_archived, is_demo) VALUES (:c, :u, false, false)",
                c=orphan,
                u=orphan_author,
            )
            if rag:
                self._sql(
                    "INSERT INTO knowledge_bases (id, name, scope, collection_name, is_default, owner_user_id,"
                    " organization_id) VALUES (:k, 'kb', 'personal', :n, false, :u, :o)",
                    k=kb,
                    n=f"kb_{kb.hex[:12]}",
                    u=user,
                    o=team,
                )

            failed = subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"], capture_output=True, text=True, cwd="."
            )
            assert failed.returncode != 0 and "1 conversation(s) have no organization" in failed.stderr
            assert self._sql("SELECT version_num FROM alembic_version") == [(before,)]
            assert self._sql("SELECT organization_id FROM conversations WHERE id = :c", c=legacy) == [(None,)]

            self._sql("DELETE FROM conversations WHERE id = :c", c=orphan)
            self._alembic("upgrade", "head")

            assert self._sql("SELECT organization_id FROM conversations WHERE id = :c", c=legacy) == [(personal,)]
            assert self._sql("SELECT conversation_id FROM messages WHERE id = :m", m=message) == [(legacy,)]
            assert self._sql("SELECT id FROM conversations WHERE id = :c", c=kept) == []
            if rag:
                assert self._sql("SELECT organization_id FROM knowledge_bases WHERE id = :k", k=kb) == [(personal,)]
            self._alembic("downgrade", before)
            self._alembic("upgrade", "head")
            assert self._sql("SELECT organization_id FROM conversations WHERE id = :c", c=legacy) == [(personal,)]
        finally:
            self._sql("DELETE FROM conversations WHERE id = :c", c=orphan)
            self._alembic("upgrade", "head")
            if rag:
                self._sql("DELETE FROM knowledge_bases WHERE id = :k", k=kb)
            self._sql("DELETE FROM conversations WHERE id IN (:a, :b, :c)", a=legacy, b=kept, c=orphan)
            self._sql("DELETE FROM organizations WHERE id IN (:a, :b)", a=personal, b=team)
            self._sql("DELETE FROM users WHERE id IN (:a, :b)", a=user, b=orphan_author)

    def test_organization_lock_migration_and_its_downgrade(self):
        """Keelstone (issue #21, k0013): the function that locks an organization before a change
        of membership comes with the migration and goes with its downgrade."""
        from app.db.tenancy import SYSTEM_FUNCTIONS, TENANT_ROLE, security_schema

        def functions() -> int:
            return self._sql("SELECT count(*) FROM pg_proc WHERE proname = 'lock_organization'")[0][
                0
            ]

        self._alembic("upgrade", "head")
        assert functions() == 1
        # The functions of the security schema run with the owner's rights: not executable by
        # every role (PUBLIC), only by the application login.
        executable = self._sql(
            "SELECT p.proname, has_function_privilege('public', p.oid, 'EXECUTE'),"
            " has_function_privilege(:tenant, p.oid, 'EXECUTE')"
            " FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = :security",
            tenant=TENANT_ROLE,
            security=security_schema("public"),
        )
        # Keelstone (#88): only the system runs SYSTEM_FUNCTIONS (the membership-end trigger).
        system_only = {function.split("(")[0] for function in SYSTEM_FUNCTIONS}
        assert executable and all(
            not public and tenant == (name not in system_only) for name, public, tenant in executable
        ), executable
        try:
            self._alembic("downgrade", "k0012_account_deletion")
            assert functions() == 0
        finally:
            self._alembic("upgrade", "head")
        assert functions() == 1

    def test_invitation_tokens_are_hashed_and_the_downgrade_voids_the_pending_ones(self):
        """Keelstone (issue #27, k0014): the migration replaces every stored token with its HMAC,
        so the links already sent keep working; the downgrade cannot restore a token from its
        hash, so it revokes the pending invitations and gives every row an unusable token."""
        import uuid

        from app.repositories.invitation import token_hash

        org, pending, accepted = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        sent = f"sent-{uuid.uuid4().hex}"
        self._alembic("upgrade", "head")
        self._alembic("downgrade", "k0013_organization_lock")
        try:
            self._sql(
                "INSERT INTO organizations (id, name, slug, is_personal) VALUES (:id, 'o', :slug, false)",
                id=org,
                slug=str(org),
            )
            for invitation, token, status in (
                (pending, sent, "pending"),
                (accepted, uuid.uuid4().hex, "accepted"),
            ):
                self._sql(
                    "INSERT INTO invitations (id, organization_id, email, role, token, status, expires_at)"
                    " VALUES (:i, :o, 'x@example.com', 'member', :t, :s, now() + interval '1 day')",
                    i=invitation,
                    o=org,
                    t=token,
                    s=status,
                )

            self._alembic("upgrade", "head")

            assert self._sql(
                "SELECT token_hash, status FROM invitations WHERE id = :i", i=pending
            ) == [(token_hash(sent), "pending")]
            assert self._sql(
                "SELECT count(*) FROM information_schema.columns WHERE table_name = 'invitations'"
                " AND column_name = 'token' AND table_schema = 'public'"
            ) == [(0,)]

            self._alembic("downgrade", "k0013_organization_lock")

            rows = dict(
                self._sql("SELECT id, status FROM invitations WHERE organization_id = :o", o=org)
            )
            assert rows == {pending: "revoked", accepted: "accepted"}
            tokens = [
                token
                for (token,) in self._sql(
                    "SELECT token FROM invitations WHERE organization_id = :o", o=org
                )
            ]
            assert len(tokens) == 2 and sent not in tokens and all(tokens)
            # Not derivable from the row.
            assert all(
                token.removeprefix("void-")
                not in (str(pending).replace("-", ""), str(accepted).replace("-", ""))
                for token in tokens
            )
        finally:
            self._alembic("upgrade", "head")
            self._sql("DELETE FROM organizations WHERE id = :o", o=org)

    def test_public_link_tokens_are_hashed_and_the_downgrade_drops_the_links(self):
        """Keelstone (#114, k0027): the migration replaces the token of every public link with its
        keyed hash, so the links already shared keep working; the downgrade cannot restore a token
        from its hash, so it deletes the public links and keeps the shares with a member."""
        from app.db.tenancy import TENANT_ROLE
        from app.repositories.conversation_share import token_hash

        author, reader, org, conversation, link, share = (uuid.uuid4() for _ in range(6))
        sent = f"sent-{uuid.uuid4().hex}"
        self._alembic("upgrade", "head")
        self._alembic("downgrade", "k0026_api_key_period_bounds")
        try:
            for who in (author, reader):
                self._sql(
                    "INSERT INTO users (id, email, is_active, role) VALUES (:u, :e, true, 'user')",
                    u=who,
                    e=f"{who}@example.com",
                )
            self._sql(
                "INSERT INTO organizations (id, name, slug, is_personal, populated) VALUES (:o, 'o', :s, false, false)",
                o=org,
                s=str(org),
            )
            for who in (author, reader):
                self._sql(
                    "INSERT INTO organization_members (id, organization_id, user_id, role)"
                    " VALUES (gen_random_uuid(), :o, :u, 'member')",
                    o=org,
                    u=who,
                )
            self._sql(
                "INSERT INTO conversations (id, user_id, organization_id, is_archived, is_demo)"
                " VALUES (:c, :u, :o, false, false)",
                c=conversation,
                u=author,
                o=org,
            )
            for row, to, token in ((link, None, sent), (share, reader, None)):
                self._sql(
                    "INSERT INTO conversation_shares (id, conversation_id, shared_by, shared_with, share_token, permission)"
                    " VALUES (:s, :c, :by, :to, :t, 'view')",
                    s=row,
                    c=conversation,
                    by=author,
                    to=to,
                    t=token,
                )

            log = self._alembic("upgrade", "head")

            # The upgrade says how many tokens it hashed, with the key of the run.
            assert re.search(r"k0027 hashed the tokens of [1-9]\d* public links", log), log
            assert self._sql(
                "SELECT id, share_token_hash FROM conversation_shares WHERE conversation_id = :c ORDER BY share_token_hash",
                c=conversation,
            ) == [(link, token_hash(sent)), (share, None)]
            assert self._sql(
                "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public'"
                " AND table_name = 'conversation_shares' AND column_name = 'share_token'"
            ) == [(0,)]
            # The column grants are applied again: the application login reads the hash and
            # writes it only with a new row (FROZEN_COLUMNS).
            assert self._sql(
                "SELECT has_column_privilege(:r, 'conversation_shares', 'share_token_hash', 'SELECT'),"
                " has_column_privilege(:r, 'conversation_shares', 'share_token_hash', 'INSERT'),"
                " has_column_privilege(:r, 'conversation_shares', 'share_token_hash', 'UPDATE')",
                r=TENANT_ROLE,
            ) == [(True, True, False)]

            self._alembic("downgrade", "k0026_api_key_period_bounds")

            assert self._sql(
                "SELECT id, share_token FROM conversation_shares WHERE conversation_id = :c", c=conversation
            ) == [(share, None)]
        finally:
            self._alembic("upgrade", "head")
            self._sql("DELETE FROM organizations WHERE id = :o", o=org)
            self._sql("DELETE FROM users WHERE id IN (:a, :b)", a=author, b=reader)

    def test_session_registry_migration_and_its_downgrade(self):
        """Keelstone (block B, k0020): the registry, its row level security and the trigger that
        ends its rows with the session version come with the migration and go with its downgrade."""
        from app.db.tenancy import SESSION_VERSION_TRIGGER

        def state() -> tuple[object, object]:
            return self._sql(
                "SELECT (SELECT relrowsecurity FROM pg_class WHERE oid = to_regclass('user_sessions')),"
                " (SELECT count(*) FROM pg_trigger WHERE tgname = :t AND NOT tgisinternal)",
                t=SESSION_VERSION_TRIGGER,
            )[0]

        self._alembic("upgrade", "head")
        assert state() == (True, 1)
        try:
            self._alembic("downgrade", "k0015_audit_subject_search")
            assert state() == (None, 0)
        finally:
            self._alembic("upgrade", "head")
        assert state() == (True, 1)

    def test_audit_search_indexes_migration_and_its_downgrade(self):
        """Keelstone (issue #28, k0015): the indexes of the search of the entries about an
        account, and the function the details index uses, come and go with the migration."""
        from app.db.models.audit_log import (
            DETAIL_STRINGS_FUNCTION,
            DETAIL_STRINGS_INDEX,
            TARGET_INDEX,
        )

        def state() -> tuple[set[str], int]:
            indexes = {
                name
                for (name,) in self._sql(
                    "SELECT indexname FROM pg_indexes WHERE tablename = 'app_admin_audit_logs'"
                    " AND indexname IN (:a, :b)",
                    a=DETAIL_STRINGS_INDEX,
                    b=TARGET_INDEX,
                )
            }
            functions = self._sql(
                "SELECT count(*) FROM pg_proc WHERE proname = :f", f=DETAIL_STRINGS_FUNCTION
            )[0][0]
            return indexes, functions

        self._alembic("upgrade", "head")
        assert state() == ({DETAIL_STRINGS_INDEX, TARGET_INDEX}, 1)
        try:
            self._alembic("downgrade", "k0014_invitation_token_hash")
            assert state() == (set(), 0)
            # An index an interrupted CONCURRENTLY build left INVALID is built again.
            self._sql(f'CREATE INDEX "{TARGET_INDEX}" ON app_admin_audit_logs (target_id)')
            self._sql(
                "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(:i)",
                i=TARGET_INDEX,
            )
        finally:
            self._alembic("upgrade", "head")
        assert state() == ({DETAIL_STRINGS_INDEX, TARGET_INDEX}, 1)
        assert self._sql(
            "SELECT bool_and(i.indisvalid) FROM pg_index i WHERE i.indexrelid IN (to_regclass(:a), to_regclass(:b))",
            a=DETAIL_STRINGS_INDEX,
            b=TARGET_INDEX,
        ) == [(True,)]

    def test_member_suspension_migration_and_its_downgrade(self):
        """Keelstone (block B, k0021): the suspension columns come with the migration, and the
        functions of row level security count only memberships in force; the downgrade writes
        the functions back without the condition before the columns go. The shares made before
        organization segregation that cross an organization are deleted."""
        import uuid

        functions = (
            "'in_organization', 'has_org_role', 'shares_organization', 'conversation_member'"
        )

        def state() -> tuple[int, bool, bool]:
            columns = self._sql(
                "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public'"
                " AND table_name = 'organization_members' AND column_name IN ('suspended_at', 'suspended_by')"
            )[0][0]
            # Every function reads the condition after the upgrade (bool_and), none after the
            # downgrade (bool_or): bool_and alone is false as soon as one of them does not.
            every, some = self._sql(
                "SELECT bool_and(prosrc LIKE '%suspended_at%'), bool_or(prosrc LIKE '%suspended_at%')"
                f" FROM pg_proc WHERE proname IN ({functions})"
            )[0]
            return columns, every, some

        self._alembic("upgrade", "head")
        assert state() == (2, True, True)
        user, member, org, conversation = (uuid.uuid4() for _ in range(4))
        shares = {name: uuid.uuid4() for name in ("member", "outsider", "member_link", "outsider_link")}
        try:
            self._alembic("downgrade", "k0020_user_sessions")
            assert state() == (0, False, False)
            for who in (user, member):
                self._sql(
                    "INSERT INTO users (id, email, is_active, role) VALUES (:u, :e, true, 'user')",
                    u=who,
                    e=f"{who}@example.com",
                )
            self._sql(
                "INSERT INTO organizations (id, name, slug, is_personal) VALUES (:o, 'o', :s, false)",
                o=org,
                s=str(org),
            )
            self._sql(
                "INSERT INTO organization_members (id, organization_id, user_id, role) VALUES (:i, :o, :u, 'member')",
                i=uuid.uuid4(),
                o=org,
                u=member,
            )
            self._sql(
                "INSERT INTO conversations (id, user_id, organization_id, is_archived, is_demo)"
                " VALUES (:c, :u, :o, false, false)",
                c=conversation,
                u=member,
                o=org,
            )
            for name, (by, to, token) in {
                "member": (user, member, None),
                "outsider": (member, user, None),
                "member_link": (member, None, "member-link"),
                "outsider_link": (user, None, "outsider-link"),
            }.items():
                self._sql(
                    "INSERT INTO conversation_shares (id, conversation_id, shared_by, shared_with, share_token, permission)"
                    " VALUES (:s, :c, :by, :to, :t, 'view')",
                    s=shares[name],
                    c=conversation,
                    by=by,
                    to=to,
                    t=token,
                )
            assert self._sql(
                "SELECT count(*) FROM information_schema.columns WHERE table_name = 'organizations'"
                " AND column_name = 'populated'"
            ) == [(0,)]
            assert self._sql(
                "SELECT count(*) FROM pg_trigger WHERE tgrelid = 'organization_members'::regclass AND NOT tgisinternal"
            ) == [(0,)]
            # The functions only this migration uses are gone, and chat_files reads its files as
            # k0020 did (the uploader, or the message).
            assert self._sql(
                "SELECT count(*) FROM pg_proc WHERE proname IN ('lock_conversation_member', 'lock_own_membership',"
                " 'membership_end_drops_shares', 'mark_populated')"
            ) == [(0,)]
            (chat_files,) = self._sql("SELECT qual FROM pg_policies WHERE tablename = 'chat_files' AND cmd = 'SELECT'")
            assert "CASE" not in chat_files[0] and "user_id" in chat_files[0]
            self._alembic("upgrade", "head")
            assert state() == (2, True, True)
            kept = {row[0] for row in self._sql("SELECT id FROM conversation_shares WHERE conversation_id = :c", c=conversation)}
            assert kept == {shares["member"], shares["member_link"]}
            # Organizations that existed are populated; the triggers of memberships are back.
            assert self._sql("SELECT populated FROM organizations WHERE id = :o", o=org) == [(True,)]
            from app.db import tenancy

            triggers = {
                row[0]
                for row in self._sql(
                    "SELECT tgname FROM pg_trigger WHERE tgrelid = 'organization_members'::regclass AND NOT tgisinternal"
                )
            }
            # Keelstone (block C): with e-mail, the trigger of a demotion (k0024) too.
            assert triggers - {tenancy.DEMOTION_TRIGGER} == {tenancy.MEMBERSHIP_END_TRIGGER, tenancy.POPULATED_TRIGGER}
            (chat_files,) = self._sql("SELECT qual FROM pg_policies WHERE tablename = 'chat_files' AND cmd = 'SELECT'")
            assert "CASE" in chat_files[0]
        finally:
            self._alembic("upgrade", "head")
            self._sql("DELETE FROM conversations WHERE id = :c", c=conversation)
            self._sql("DELETE FROM organizations WHERE id = :o", o=org)
            self._sql("DELETE FROM users WHERE id IN (:a, :b)", a=user, b=member)
        assert state() == (2, True, True)

    def test_key_policy_migration_and_its_downgrade(self):
        """Keelstone (block C, #70, k0025): the maximum key age is writable by the application
        login on a migrated database (the column grants are applied again), the threshold a key's
        managers were reminded of is not; the update rule of organizations binds the row to the
        active organization, and only an owner loosens the maximum. The downgrade writes the
        rule of k0024 back and drops the columns, the trigger and its function."""
        from app.db import tenancy
        from app.db.tenancy import TENANT_ROLE

        def state() -> tuple:
            grants = self._sql(
                "SELECT has_column_privilege(:r, 'organizations', 'name', 'UPDATE'),"
                " (SELECT count(*) FROM information_schema.columns WHERE table_name = 'organizations'"
                "  AND column_name = 'api_key_max_age_days'),"
                " (SELECT count(*) FROM information_schema.columns WHERE table_name = 'api_keys'"
                "  AND column_name = 'expiry_reminder_days')",
                r=TENANT_ROLE,
            )[0]
            (rule,) = self._sql("SELECT qual FROM pg_policies WHERE tablename = 'organizations' AND cmd = 'UPDATE'")[0]
            triggers = self._sql("SELECT count(*) FROM pg_trigger WHERE tgname = :t", t=tenancy.KEY_MAX_AGE_TRIGGER)[0][0]
            return (*grants, "current_organization_id" in rule, triggers)

        self._alembic("upgrade", "head")
        assert state() == (True, 1, 1, True, 1)
        writable = self._sql(
            "SELECT has_column_privilege(:r, 'organizations', 'api_key_max_age_days', 'UPDATE'),"
            " has_column_privilege(:r, 'api_keys', 'expiry_reminder_days', 'UPDATE')",
            r=TENANT_ROLE,
        )
        assert writable == [(True, False)]
        try:
            self._alembic("downgrade", "k0024_api_key_scopes")
            assert state() == (True, 0, 0, False, 0)
            assert self._sql("SELECT count(*) FROM pg_proc WHERE proname = 'key_max_age_loosened_by_owner'") == [(0,)]
        finally:
            self._alembic("upgrade", "head")
        assert state() == (True, 1, 1, True, 1)

    def test_key_period_bounds_migration_and_its_downgrade(self):
        """Keelstone (#70, k0026): the database bounds the maximum key age with the constants of
        app/core/api_keys.py, refuses an infinite key expiry, freezes the expiry and creation time
        of a key for the application login, which deletes no key, and checks the keys a person
        issues and their revocation; out-of-bounds values already stored are brought within the
        bounds. The downgrade writes the rules of k0025 back and drops the triggers' functions."""
        from app.core.api_keys import MAX_KEY_LIFETIME_DAYS
        from app.db import tenancy
        from app.db.tenancy import TENANT_ROLE

        def state() -> tuple:
            (frozen,) = self._sql(
                "SELECT NOT has_column_privilege(:r, 'api_keys', 'expires_at', 'UPDATE')"
                " AND NOT has_column_privilege(:r, 'api_keys', 'created_at', 'UPDATE')"
                " AND NOT has_table_privilege(:r, 'api_keys', 'DELETE')"
                " AND (SELECT count(*) FROM pg_trigger WHERE tgname IN (:i, :v)) = 2"
                " AND NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'api_keys' AND cmd IN ('DELETE', 'ALL'))",
                r=TENANT_ROLE, i=tenancy.KEY_ISSUE_TRIGGER, v=tenancy.KEY_REVOCATION_TRIGGER,
            )[0]
            checks = sorted(
                row[0]
                for row in self._sql(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE contype = 'c'"
                    " AND conrelid IN ('organizations'::regclass, 'api_keys'::regclass)"
                    " AND (pg_get_constraintdef(oid) LIKE '%api_key_max_age_days%'"
                    "  OR pg_get_constraintdef(oid) LIKE '%isfinite%')"
                )
            )
            return frozen, " ".join(checks)

        self._alembic("upgrade", "head")
        frozen, checks = state()
        assert frozen and str(MAX_KEY_LIFETIME_DAYS) in checks and "isfinite" in checks, checks
        try:
            self._alembic("downgrade", "k0025_api_key_max_age")
            frozen, checks = state()
            assert not frozen and str(MAX_KEY_LIFETIME_DAYS) not in checks and "isfinite" not in checks, checks
            assert "> 0" in checks
            assert self._sql(
                "SELECT has_table_privilege(:r, 'api_keys', 'DELETE'),"
                " has_column_privilege(:r, 'api_keys', 'expires_at', 'UPDATE'),"
                " (SELECT count(*) FROM pg_trigger WHERE tgname IN (:i, :v)),"
                " (SELECT count(*) FROM pg_proc WHERE proname IN ('key_issued_within_policy', 'key_revocation_kept'))",
                r=TENANT_ROLE, i=tenancy.KEY_ISSUE_TRIGGER, v=tenancy.KEY_REVOCATION_TRIGGER,
            ) == [(True, True, 0, 0)]
            # Values the bounds refuse, stored before k0026, are brought within them by its upgrade.
            org = self._sql(
                "INSERT INTO organizations (id, name, slug, is_personal, populated, api_key_max_age_days)"
                " VALUES (gen_random_uuid(), 'Far', :s, false, false, 2147483647) RETURNING id",
                s=f"far-{uuid.uuid4().hex[:8]}",
            )[0][0]
            self._sql(
                "INSERT INTO api_keys (id, organization_id, name, prefix, secret_hash, scopes, expires_at)"
                " VALUES (gen_random_uuid(), :o, 'far', :p, 'x', '{}', 'infinity')",
                o=org, p=f"key_{uuid.uuid4().hex[:12]}",
            )
            self._alembic("upgrade", "head")
            assert self._sql(
                "SELECT o.api_key_max_age_days, k.expires_at FROM organizations o JOIN api_keys k"
                " ON k.organization_id = o.id WHERE o.id = :o",
                o=org,
            ) == [(MAX_KEY_LIFETIME_DAYS, None)]
            self._sql("DELETE FROM organizations WHERE id = :o", o=org)
        finally:
            self._alembic("upgrade", "head")
        assert state()[0]

    def test_usage_limits_migration_and_its_downgrade(self):
        """Keelstone (block B, #69, k0028): the monthly token budget and the turns per person per
        day of an organization are writable by the application login on a migrated database (the
        column grants are applied again) and bounded by the constants of app/core/usage_limits.py.
        The table of turn starts is read-only for the application login. The downgrade drops both
        columns, their checks and the table."""
        from app.core.usage_limits import MAX_DAILY_TURNS_PER_USER, MAX_MONTHLY_BUDGET
        from app.db.tenancy import TENANT_ROLE

        def state() -> tuple:
            columns = self._sql(
                "SELECT count(*) FROM information_schema.columns WHERE table_name = 'organizations'"
                " AND column_name IN ('monthly_budget', 'daily_turns_per_user')"
            )[0][0]
            checks = " ".join(
                row[0]
                for row in self._sql(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE contype = 'c'"
                    " AND conrelid = 'organizations'::regclass"
                    " AND (pg_get_constraintdef(oid) LIKE '%monthly_budget%'"
                    "  OR pg_get_constraintdef(oid) LIKE '%daily_turns_per_user%')"
                )
            )
            turn_starts = self._sql("SELECT to_regclass('turn_starts') IS NOT NULL")[0][0]
            return columns, checks, turn_starts

        self._alembic("upgrade", "head")
        columns, checks, turn_starts = state()
        assert columns == 2 and turn_starts
        # Turn starts are written by the platform only: the application login reads them.
        assert self._sql(
            "SELECT has_table_privilege(:r, 'turn_starts', 'SELECT'), has_table_privilege(:r, 'turn_starts', 'INSERT'),"
            " has_table_privilege(:r, 'turn_starts', 'UPDATE'), has_table_privilege(:r, 'turn_starts', 'DELETE')",
            r=TENANT_ROLE,
        ) == [(True, False, False, False)]
        assert str(MAX_MONTHLY_BUDGET) in checks and str(MAX_DAILY_TURNS_PER_USER) in checks, checks
        assert self._sql(
            "SELECT has_column_privilege(:r, 'organizations', 'monthly_budget', 'UPDATE'),"
            " has_column_privilege(:r, 'organizations', 'daily_turns_per_user', 'UPDATE')",
            r=TENANT_ROLE,
        ) == [(True, True)]
        try:
            self._alembic("downgrade", "k0027_share_token_hash")
            assert state() == (0, "", False)
        finally:
            self._alembic("upgrade", "head")
        assert state()[0] == 2

    def test_agent_turns_migration_and_its_downgrade(self):
        """Keelstone (block F, 0006, k0050): the downgrade removes everything the migration
        introduced, the trigger function included, and keeps the messages.

        The schema equivalence test compares a downgrade with a fresh upgrade of this branch to the
        revision before, so it cannot see a function that ``_functions`` creates in every revision.
        The function of the turn trigger is created with its table for that reason, and this test
        names what must be gone."""
        from app.db.tenancy import TENANT_ROLE

        def state() -> tuple:
            return self._sql(
                "SELECT to_regclass('agent_turns') IS NOT NULL, to_regclass('agent_turn_data') IS NOT NULL,"
                " to_regprocedure('app_security.refuse_turn_transition()') IS NOT NULL,"
                " to_regprocedure('app_security.request_turn_stop(uuid)') IS NOT NULL,"
                " to_regclass('conversations_id_organization_idx') IS NOT NULL,"
                " (SELECT count(*) FROM information_schema.columns WHERE table_name = 'messages'"
                "  AND column_name IN ('turn_id', 'status'))"
            )[0]

        self._alembic("upgrade", "head")
        assert state() == (True, True, True, True, True, 2)
        assert self._sql(
            "SELECT has_any_column_privilege(:r, 'agent_turns', 'SELECT'), has_table_privilege(:r, 'agent_turns', 'INSERT'),"
            " has_column_privilege(:r, 'agent_turns', 'actor_session_id', 'SELECT'),"
            " has_table_privilege(:r, 'agent_turn_data', 'SELECT'),"
            " has_column_privilege(:r, 'messages', 'content', 'UPDATE'), has_column_privilege(:r, 'messages', 'status', 'UPDATE'),"
            " has_column_privilege(:r, 'messages', 'turn_id', 'UPDATE'),"
            # The stop control (#132): the application login calls the function, PUBLIC does not.
            " has_function_privilege(:r, 'app_security.request_turn_stop(uuid)', 'EXECUTE'),"
            " has_function_privilege('public', 'app_security.request_turn_stop(uuid)', 'EXECUTE')",
            r=TENANT_ROLE,
        ) == [(True, False, False, False, False, False, False, True, False)]
        insert_rule = "SELECT with_check FROM pg_policies WHERE tablename = 'messages' AND cmd = 'INSERT'"
        assert "turn_id IS NULL" in self._sql(insert_rule)[0][0]
        user, org, conversation, message = (uuid.uuid4() for _ in range(4))
        try:
            self._sql(
                "INSERT INTO users (id, email, is_active, role) VALUES (:u, :e, true, 'user')", u=user, e=f"{user}@example.com"
            )
            self._sql("INSERT INTO organizations (id, name, slug, is_personal) VALUES (:o, 'o', :s, false)", o=org, s=str(org))
            self._sql(
                "INSERT INTO conversations (id, user_id, organization_id, is_archived, is_demo) VALUES (:c, :u, :o, false, false)",
                c=conversation, u=user, o=org,
            )
            self._sql(
                "INSERT INTO messages (id, conversation_id, role, content, status) VALUES (:m, :c, 'assistant', 'cut', 'incomplete')",
                m=message, c=conversation,
            )
            self._alembic("downgrade", "k0031_organization_creations")
            assert state() == (False, False, False, False, False, 0)
            assert self._sql("SELECT content FROM messages WHERE id = :m", m=message) == [("cut",)]
            # The application login still writes messages, under the rule of before.
            rules = self._sql(insert_rule)
            assert len(rules) == 1 and "turn_id" not in rules[0][0] and "conversation_access" in rules[0][0]
        finally:
            self._alembic("upgrade", "head")
            self._sql("DELETE FROM organizations WHERE id = :o", o=org)
            self._sql("DELETE FROM users WHERE id = :u", u=user)
        assert self._sql("SELECT status FROM messages WHERE id = :m", m=message) == []

    def test_turn_admission_migration_and_its_downgrade(self):
        """Keelstone (block F, 0006, k0051): the application login executes the function that admits
        a turn, PUBLIC does not; it still writes no turn and no turn start, and does not read the
        idempotency key of a turn. The function goes with the columns it reads (the downgrade is
        also compared by tests/test_schema_equivalence_postgres.py)."""
        from app.db.tenancy import TENANT_ROLE

        def function() -> list:
            return self._sql("SELECT p.oid::regprocedure::text FROM pg_proc p WHERE p.proname = 'admit_turn'")

        self._alembic("upgrade", "head")
        assert self._sql(
            "SELECT has_function_privilege(:r, :f, 'EXECUTE'), has_function_privilege('public', :f, 'EXECUTE'),"
            " has_table_privilege(:r, 'agent_turns', 'INSERT'), has_table_privilege(:r, 'turn_starts', 'INSERT'),"
            " has_column_privilege(:r, 'agent_turns', 'status', 'SELECT'),"
            " has_column_privilege(:r, 'agent_turns', 'idempotency_key', 'SELECT'),"
            " has_column_privilege(:r, 'agent_turns', 'request_hash', 'SELECT'),"
            " has_column_privilege(:r, 'turn_starts', 'api_key_lineage_id', 'SELECT')",
            r=TENANT_ROLE, f=function()[0][0],
        ) == [(True, False, False, False, True, False, False, True)]
        try:
            self._alembic("downgrade", "k0050_agent_turns")
            assert function() == []
        finally:
            self._alembic("upgrade", "head")
        assert len(function()) == 1

    def test_budget_warnings_migration_and_its_downgrade(self):
        """Keelstone (block B, #69, k0029): the budget warnings are read-only for the application
        login, one row per organization and month, with a threshold of
        app/core/usage_limits.py. The downgrade drops the table."""
        from app.core.usage_limits import WARNING_THRESHOLDS
        from app.db.tenancy import TENANT_ROLE

        def exists() -> bool:
            return self._sql("SELECT to_regclass('budget_warnings') IS NOT NULL")[0][0]

        self._alembic("upgrade", "head")
        assert exists()
        assert self._sql(
            "SELECT has_table_privilege(:r, 'budget_warnings', 'SELECT'),"
            " has_table_privilege(:r, 'budget_warnings', 'INSERT'),"
            " has_table_privilege(:r, 'budget_warnings', 'UPDATE'),"
            " has_table_privilege(:r, 'budget_warnings', 'DELETE')",
            r=TENANT_ROLE,
        ) == [(True, False, False, False)]
        check = self._sql(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE contype = 'c'"
            " AND conrelid = 'budget_warnings'::regclass"
        )[0][0]
        assert all(str(threshold) in check for threshold in WARNING_THRESHOLDS), check
        try:
            self._alembic("downgrade", "k0028_usage_limits")
            assert not exists()
        finally:
            self._alembic("upgrade", "head")
        assert exists()

    def test_platform_admin_role_migration_and_its_downgrade(self):
        """Keelstone (#108, k0030): the admin role is the only source of platform administration.
        An account had it with the role and the is_app_admin flag together; the upgrade keeps
        the role of those, gives every other account the user role (and logs how many, without ids
        or addresses) and drops the flag, with the unused functions is_member and has_members. The
        downgrade derives the flag from the role, readable and not writable by the application
        login, and writes the two functions again, as before."""
        from app.db.tenancy import TENANT_ROLE

        accounts = {
            ("admin", True): "admin",
            ("admin", False): "user",
            ("user", True): "user",
            ("user", False): "user",
        }
        ids = {key: uuid.uuid4() for key in accounts}

        def flag_column() -> bool:
            return self._sql(
                "SELECT count(*) FROM information_schema.columns WHERE table_name = 'users'"
                " AND column_name = 'is_app_admin'"
            )[0][0] == 1

        def unused_functions() -> int:
            return self._sql("SELECT count(*) FROM pg_proc WHERE proname IN ('is_member', 'has_members')")[0][0]

        def roles() -> dict:
            rows = self._sql("SELECT id, role FROM users WHERE id = ANY(:ids)", ids=list(ids.values()))
            return {key: dict(rows)[ids[key]] for key in accounts}

        self._alembic("upgrade", "head")
        assert not flag_column() and unused_functions() == 0
        try:
            self._alembic("downgrade", "k0029_budget_warnings")
            assert flag_column() and unused_functions() == 2
            assert self._sql(
                "SELECT has_column_privilege(:r, 'users', 'is_app_admin', 'SELECT'),"
                " has_column_privilege(:r, 'users', 'is_app_admin', 'UPDATE')",
                r=TENANT_ROLE,
            ) == [(True, False)]
            for (role, flag), user in ids.items():
                self._sql(
                    "INSERT INTO users (id, email, is_active, role, is_app_admin) VALUES (:u, :e, true, :r, :f)",
                    u=user,
                    e=f"{user}@example.com",
                    r=role,
                    f=flag,
                )
            log = self._alembic("upgrade", "head")
            assert not flag_column() and unused_functions() == 0
            assert roles() == accounts
            assert "k0030: 1 account(s) had the admin role without is_app_admin" in log, log
            assert not any(str(user) in log for user in ids.values()), log
            self._alembic("downgrade", "k0029_budget_warnings")
            flags = dict(self._sql("SELECT id, is_app_admin FROM users WHERE id = ANY(:ids)", ids=list(ids.values())))
            assert {key: flags[ids[key]] for key in accounts} == {key: role == "admin" for key, role in accounts.items()}
            assert self._sql(
                "SELECT has_column_privilege(:r, 'users', 'is_app_admin', 'SELECT'),"
                " has_column_privilege(:r, 'users', 'is_app_admin', 'UPDATE')",
                r=TENANT_ROLE,
            ) == [(True, False)]
        finally:
            self._sql("DELETE FROM users WHERE id = ANY(:ids)", ids=list(ids.values()))
            self._alembic("upgrade", "head")
        assert not flag_column()

    def test_two_upgrades_at_once_run_one_after_the_other(self):
        """Keelstone (#108): two processes that migrate at once (two replicas, an init container
        and a job) take the migration lock of alembic/env.py in turn: both succeed and the
        database ends at the head, instead of one failing half way."""
        from app.db.migration_state import code_heads

        self._alembic("upgrade", "head")
        try:
            self._alembic("downgrade", "k0020_user_sessions")
            runs = [
                subprocess.Popen(
                    [sys.executable, "-m", "alembic", "upgrade", "head"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    cwd=".",
                )
                for _ in range(2)
            ]
            results = [(run.wait(timeout=300), run.stderr.read() if run.stderr else "") for run in runs]
            for code, log in results:
                assert code == 0, log
        finally:
            self._alembic("upgrade", "head")
        assert {row[0] for row in self._sql("SELECT version_num FROM alembic_version")} == code_heads()

