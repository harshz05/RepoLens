"""Run as a one-shot deployment process with the PostgreSQL schema owner."""

import asyncio

from sqlalchemy.engine import make_url

from packages.db.session import DATABASE_URL, engine, initialize_database, production


async def migrate() -> None:
    if not production() or make_url(DATABASE_URL).username != "repolens_migrator":
        raise SystemExit("Run production migrations with the RepoLens migration role")
    try:
        async with asyncio.timeout(300):
            await initialize_database(engine)
            async with engine.begin() as conn:
                await conn.exec_driver_sql("""
                    REVOKE INSERT, UPDATE, DELETE ON repolens_schema_revisions FROM repolens_app
                """)
    except Exception as exc:
        raise SystemExit(f"Database migration failed ({type(exc).__name__})") from None
    finally:
        await engine.dispose()
    print("RepoLens database migration complete", flush=True)


if __name__ == "__main__":
    asyncio.run(migrate())
