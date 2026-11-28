"""Vercel build step: apply migrations, then seed the menu, before a new deployment goes live.

Runs only for Vercel ``production`` and ``preview`` builds, against that environment's Neon database
(``DATABASE_URL_UNPOOLED`` is read as the direct URL). Both steps are safe to repeat: Alembic skips
applied revisions and the seed upserts by slug. Neon may be asleep, so each step is retried for a
short, bounded time. A failure exits non-zero, so Vercel keeps the previous deployment live.
Output never contains a URL or a secret.
"""

import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
RUN_ENVS = frozenset({"production", "preview"})
RETRY_BUDGET_SECONDS = 40.0
RETRY_INTERVAL_SECONDS = 4.0


def migrate() -> None:
    from alembic.config import Config

    from alembic import command

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.attributes["configure_logging"] = False
    command.upgrade(config, "head")


def seed_menu() -> None:
    from sqlmodel import Session

    from app.core.db import get_engine
    from app.services import seed

    with Session(get_engine()) as session:
        report = seed.seed_all(session, reset_menu=False)
        session.commit()
    print(
        f"vercel_build: seed done: {report.total('inserted')} inserted, "
        f"{report.total('updated')} updated, {report.total('unchanged')} unchanged"
    )


def with_retries(name: str, step: Callable[[], None]) -> bool:
    deadline = time.monotonic() + RETRY_BUDGET_SECONDS
    attempt = 0
    while True:
        attempt += 1
        try:
            step()
        except Exception as error:  # the message could contain a URL, so print the class only
            print(f"vercel_build: {name} attempt {attempt} failed: {type(error).__name__}")
            if time.monotonic() + RETRY_INTERVAL_SECONDS > deadline:
                return False
            time.sleep(RETRY_INTERVAL_SECONDS)
        else:
            print(f"vercel_build: {name} ok")
            return True


def main() -> int:
    if os.environ.get("VERCEL_ENV") not in RUN_ENVS:
        print("vercel_build: not a production or preview build; skipping migrations and seed")
        return 0
    if not with_retries("migrations", migrate):
        return 1
    return 0 if with_retries("seed", seed_menu) else 1


if __name__ == "__main__":
    sys.path.insert(0, str(BACKEND_DIR))
    os.chdir(BACKEND_DIR)
    sys.exit(main())
