"""Prepares the database before the web server starts: creates tables, seeds synthetic data when empty, adds the demo activity.
Used by hosted deployments (Azure App Service) so the first request does not wait for a seed. Safe to run on every start."""
from __future__ import annotations

import asyncio


async def _main() -> None:
    from app.core.config import get_settings
    from app.core.db import create_all, dispose_engine
    from app.seed.generator import seed_if_empty
    get_settings().data_dir.mkdir(parents=True, exist_ok=True)
    await create_all()
    print("seeded" if await seed_if_empty() else "database already seeded", flush=True)
    from app.seed import demo
    await demo._main()
    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(_main())
