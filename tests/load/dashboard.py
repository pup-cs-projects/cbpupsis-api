"""Load test GET /api/v1/student/dashboard with concurrent signed-in students.

Two phases, so sign-in cost never lands in the dashboard numbers:

1. Sign in every synthetic student (``POST /api/v1/auth/student/login``) at a
   bounded concurrency and keep each access token.
2. Hold every dashboard request behind one gate, open it, and time each
   ``GET /api/v1/student/dashboard`` from send to full body.

Then print p50/p90/p95/p99 and PASS or FAIL against SRS 4.1 (p90 <= 500ms,
p95 <= 1000ms). Exit code 0 is a pass, 1 a missed target or failed request,
2 a setup problem (sign-in failed, bad arguments).

Run from the repository root; see tests/load/README.md for the stack it needs::

    uv run python -m tests.load.dashboard --students 5000

Not a pytest test (the file name does not match ``test_*.py`` and
tests/load/conftest.py ignores the folder) and not a pre-commit hook.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import sys
import time
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from tests.load.stats import render, summarize
from tests.load.students import (
    BIRTHDATE,
    DEFAULT_PASSWORD,
    MAX_STUDENTS,
    student_number,
)

LOGIN_PATH = "/api/v1/auth/student/login"
DASHBOARD_PATH = "/api/v1/student/dashboard"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class SetupError(Exception):
    """The run cannot start; the message says why."""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m tests.load.dashboard",
        description="Load test the student dashboard with concurrent students.",
    )
    parser.add_argument(
        "--base-url",
        default="http://localhost:8001",
        help="API root (default: %(default)s, the local student app).",
    )
    parser.add_argument(
        "--students",
        type=int,
        default=5000,
        help="Synthetic students to sign in, one request each (default: 5000).",
    )
    parser.add_argument(
        "--first",
        type=int,
        default=1,
        help="Index of the first synthetic student to use (default: 1).",
    )
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    parser.add_argument(
        "--login-concurrency",
        type=int,
        default=50,
        help="Sign-ins in flight at once in phase 1 (default: 50).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=None,
        help="Dashboard requests in flight at once (default: all of them).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="Per-request timeout in seconds (default: 60).",
    )
    parser.add_argument("--p90-target-ms", type=float, default=500.0)
    parser.add_argument("--p95-target-ms", type=float, default=1000.0)
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Also write the summary as JSON to this file.",
    )
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Permit a non-local --base-url. Staging only, with the owner's OK.",
    )
    args = parser.parse_args(argv)

    if args.students < 1:
        parser.error("--students must be at least 1")
    if args.first < 1 or args.first + args.students - 1 > MAX_STUDENTS:
        parser.error(f"student indexes must stay within 1..{MAX_STUDENTS}")
    if args.login_concurrency < 1:
        parser.error("--login-concurrency must be at least 1")
    if args.concurrency is None:
        args.concurrency = args.students
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")
    host = urlsplit(args.base_url).hostname or ""
    if host not in LOCAL_HOSTS and not args.allow_remote:
        parser.error(
            f"refusing non-local host {host!r}; pass --allow-remote for a "
            "staging run the owner approved. Never production."
        )
    return args


async def sign_in_all(
    client: httpx.AsyncClient, indexes: range, password: str, concurrency: int
) -> list[str]:
    """Sign in every student; return their access tokens in index order."""
    gate = asyncio.Semaphore(concurrency)

    async def sign_in(index: int) -> str:
        number = student_number(index)
        async with gate:
            response = await client.post(
                LOGIN_PATH,
                json={
                    "student_number": number,
                    "birthdate": BIRTHDATE.isoformat(),
                    "password": password,
                },
            )
        if response.status_code == 429:
            raise SetupError(
                "sign-in was rate limited (429). Start the API with "
                "RATE_LIMIT_ENABLED=false for the load run."
            )
        if response.status_code != 200:
            raise SetupError(
                f"sign-in for {number} answered {response.status_code}: "
                f"{response.text[:200]}. Was the student seeded "
                "(python -m tests.load.seed_students) with this password?"
            )
        return response.json()["access_token"]

    return list(await asyncio.gather(*(sign_in(i) for i in indexes)))


async def hit_dashboard(
    client: httpx.AsyncClient, tokens: list[str], concurrency: int
) -> tuple[list[float], list[str], float]:
    """Send one dashboard request per token at once; return timings and statuses."""
    start = asyncio.Event()
    gate = asyncio.Semaphore(concurrency)

    async def one(token: str) -> tuple[float, str]:
        await start.wait()
        async with gate:
            began = time.perf_counter()
            try:
                response = await client.get(
                    DASHBOARD_PATH, headers={"Authorization": f"Bearer {token}"}
                )
                status = str(response.status_code)
            except httpx.HTTPError as exc:
                status = type(exc).__name__
            return (time.perf_counter() - began) * 1000, status

    tasks = [asyncio.create_task(one(token)) for token in tokens]
    # Let every task reach the gate before it opens, so the requests leave
    # together instead of trickling out as the tasks are created.
    await asyncio.sleep(0)
    wall_began = time.perf_counter()
    start.set()
    results = await asyncio.gather(*tasks)
    wall = time.perf_counter() - wall_began
    return [ms for ms, _ in results], [status for _, status in results], wall


async def run(args: argparse.Namespace) -> int:
    indexes = range(args.first, args.first + args.students)
    limits = httpx.Limits(
        max_connections=max(args.concurrency, args.login_concurrency),
        max_keepalive_connections=max(args.concurrency, args.login_concurrency),
    )
    timeout = httpx.Timeout(args.timeout)

    print(f"target     {args.base_url}")
    print(f"machine    {platform.platform()}, {platform.processor() or 'cpu ?'}")
    print(f"students   {args.students} (indexes {indexes.start}..{indexes.stop - 1})")

    async with httpx.AsyncClient(
        base_url=args.base_url, limits=limits, timeout=timeout
    ) as client:
        began = time.perf_counter()
        try:
            tokens = await sign_in_all(
                client, indexes, args.password, args.login_concurrency
            )
        except SetupError as exc:
            print(f"\nsetup failed: {exc}", file=sys.stderr)
            return 2
        except httpx.HTTPError as exc:
            print(
                f"\nsetup failed: cannot reach {args.base_url}: {exc}",
                file=sys.stderr,
            )
            return 2
        print(f"signed in  {len(tokens)} in {time.perf_counter() - began:.1f}s")

    # A fresh client for phase 2, so the dashboard requests open their own
    # connections the way 5,000 separate browsers would.
    async with httpx.AsyncClient(
        base_url=args.base_url, limits=limits, timeout=timeout
    ) as client:
        latencies, statuses, wall = await hit_dashboard(
            client, tokens, args.concurrency
        )

    summary = summarize(
        latencies,
        statuses,
        wall_seconds=wall,
        p90_target_ms=args.p90_target_ms,
        p95_target_ms=args.p95_target_ms,
    )
    print(f"concurrent {args.concurrency}\n")
    print(render(summary))
    if args.json_out is not None:
        payload = {
            "base_url": args.base_url,
            "machine": platform.platform(),
            "students": args.students,
            "concurrency": args.concurrency,
            **asdict(summary),
            "passed": summary.passed,
        }
        args.json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0 if summary.passed else 1


def main(argv: list[str] | None = None) -> None:
    raise SystemExit(asyncio.run(run(parse_args(argv))))


if __name__ == "__main__":
    main()
