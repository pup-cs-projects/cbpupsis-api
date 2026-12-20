"""Operator tools for the personal data encryption keys.

Neither command prints a key, a secret, or a stored value. See
``docs/tech-book/PII-ENCRYPTION.md`` for when to run them::

    # Write the key that opens the first encrypted rows (enc:v1:) to a file.
    # Reads the JWT secret those rows were written under from standard input.
    jq -j .JWT_SECRET app.json | uv run python -m scripts.pii_keys derive-v1 v1.key

    # Open every stored value with the configured keys and count them by key id.
    # Exits 1 when one cannot be read. Read only.
    uv run python -m scripts.pii_keys check
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import sys
from pathlib import Path


def derive_v1(secret: str) -> str:
    """Return, in hex, the AES key the first release derived from ``secret``."""
    return hashlib.sha256(f"cbpupsis:pii-at-rest:v1:{secret}".encode()).hexdigest()


def write_v1_key(secret: str, path: Path) -> int:
    """Write the derived key to a new, owner-only file."""
    secret = secret.rstrip("\r\n")
    if len(secret) < 32:
        print("Standard input did not hold the old JWT secret.", file=sys.stderr)
        return 1
    # O_EXCL: never overwrite a key someone may still need.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as file:
        file.write(derive_v1(secret))
    print(f"Wrote the v1 key to {path}. Delete the file after storing the key.")
    return 0


async def check() -> int:
    """Count stored values by key id; 1 when any of them cannot be read."""
    # Imported here so derive-v1 runs on a machine with no app settings.
    from cbpupsis_database.session import (  # noqa: PLC0415
        AsyncSessionLocal,
        engine,
    )
    from cbpupsis_shared.domains.users import (  # noqa: PLC0415
        client as users_client,
    )

    try:
        async with AsyncSessionLocal() as db:
            counts, unreadable = await users_client.count_pii_by_key(db)
    finally:
        await engine.dispose()
    print("Stored personal data values by key id:")
    for key_id, count in sorted(counts.items()):
        print(f"  {key_id}: {count}")
    print(f"  unreadable: {unreadable}")
    if unreadable:
        print(
            "Some values do not open with the configured keys. Do not deploy or "
            "remove a key; see docs/tech-book/PII-ENCRYPTION.md.",
            file=sys.stderr,
        )
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.pii_keys")
    commands = parser.add_subparsers(dest="command", required=True)
    derive = commands.add_parser("derive-v1", help="write the first release's key")
    derive.add_argument("path", type=Path, help="new file to write the key to")
    commands.add_parser("check", help="count stored values by key id")
    args = parser.parse_args(argv)
    if args.command == "derive-v1":
        return write_v1_key(sys.stdin.read(), args.path)
    return asyncio.run(check())


if __name__ == "__main__":
    sys.exit(main())
