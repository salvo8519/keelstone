"""Grant or revoke platform administration (the admin role) on a user account.

Usage:
    project cmd create-app-admin user@example.com
    project cmd create-app-admin user@example.com --revoke
"""
import asyncio

import click

from app.commands import command, error, success, warning
from app.core.exceptions import ConflictError
from app.db.models.user import UserRole
from app.db.session import system_session
from app.repositories import user_repo


@command("create-app-admin", help="Grant (or revoke) app-admin privileges for a user")
@click.argument("email")
@click.option("--revoke", is_flag=True, default=False, help="Revoke app-admin instead of granting it")
def create_app_admin(email: str, revoke: bool) -> None:
    asyncio.run(_run(email, revoke))


async def _run(email: str, revoke: bool) -> None:
    async with system_session("command line: create-app-admin, find the account") as db:
        found = await user_repo.get_by_email(db, email)
    if not found:
        error(f"No user found with email: {email}")
        return
    # Keelstone: the writing session names the account by id (the logs redact addresses).
    action = "revoke" if revoke else "grant"
    async with system_session(f"command line: create-app-admin, {action} {found.id}") as db:
        user = await user_repo.get_by_id(db, found.id)
        if not user:
            error(f"No user found with email: {email}")
            return

        if revoke:
            if not user.has_role(UserRole.ADMIN):
                warning(f"{email} is not an app admin — nothing to revoke.")
                return
            await user_repo.set_platform_admin(db, user, admin=False)
            success(f"App-admin privileges revoked for {email}.")
        else:
            if user.has_role(UserRole.ADMIN):
                warning(f"{email} is already an app admin.")
                return
            try:
                await user_repo.set_platform_admin(db, user, admin=True)
            except ConflictError as refused:
                error(refused.message)
                return
            success(f"App-admin privileges granted to {email}.")
