"""Admin commands (there is no public sign-up).

    python -m app.cli create-staff --name "Areeba Khan" --username areeba

The restaurant menu is seeded by migration 0002 (python -m app.migrate).
"""

import argparse
import asyncio
import getpass
import sys

import asyncpg

from .config import get_settings
from .ids import new_id
from .security import MIN_PASSWORD, hash_password
from .text import USERNAME_RE, clean, initials_of

async def create_staff(name: str, username: str, password: str | None) -> None:
    name = clean(name)
    username = username.strip().lower()
    if not name:
        sys.exit("Name is required")
    if not USERNAME_RE.match(username):
        sys.exit("Username needs 3 to 64 lowercase letters, numbers, dots, dashes, or an email address")
    if password is None:
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Repeat password: "):
            sys.exit("Passwords do not match")
    if len(password) < MIN_PASSWORD:
        sys.exit(f"Password must be at least {MIN_PASSWORD} characters")
    conn = await asyncpg.connect(get_settings().database_url, statement_cache_size=0)
    try:
        sid = new_id("stf")
        await conn.execute(
            "INSERT INTO staff (id, name, initials, username, password_hash) VALUES ($1, $2, $3, $4, $5)",
            sid,
            name,
            initials_of(name),
            username,
            await hash_password(password),
        )
        print(f"Created {name} ({username}), id {sid}")
    except asyncpg.UniqueViolationError:
        sys.exit(f'Username "{username}" is already taken')
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    cs = sub.add_parser("create-staff", help="Create a staff account")
    cs.add_argument("--name", required=True)
    cs.add_argument("--username", required=True)
    cs.add_argument("--password", help="Omit to be prompted (keeps it out of shell history)")
    args = parser.parse_args()
    if args.cmd == "create-staff":
        asyncio.run(create_staff(args.name, args.username, args.password))


if __name__ == "__main__":
    main()
