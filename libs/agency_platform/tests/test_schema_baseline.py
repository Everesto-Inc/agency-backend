"""migrations/baseline.sql: CREATE-only, consistent, and IDENTICAL to running every migration.

The file checks always run. The equivalence check needs two EMPTY disposable databases on one MySQL 8.4:

    AGENCY_SCHEMA_TEST_URLS=mysql://root:x@127.0.0.1:33070/schema_a,mysql://root:x@127.0.0.1:33070/schema_b \\
        uv run --extra test pytest tests/test_schema_baseline.py
"""
import hashlib
import os
import re
from pathlib import Path

import pytest

from agency_platform.db.database import connect
from agency_platform.db.migrate import migrate, read_baseline, split_statements

MIGRATIONS = Path(__file__).resolve().parents[3] / "migrations"
URLS = [u for u in os.environ.get("AGENCY_SCHEMA_TEST_URLS", "").split(",") if u]


def baseline() -> tuple[str, str]:
    found = read_baseline(MIGRATIONS)
    assert found, "migrations/baseline.sql is missing"
    return found


def test_header_names_an_existing_migration():
    last, _ = baseline()
    assert (MIGRATIONS / f"{last}.sql").is_file()


def test_only_create_table_and_seed_rows():
    _, sql = baseline()
    for stmt in split_statements(sql):
        head = stmt.split(None, 4)
        assert stmt.startswith("CREATE TABLE IF NOT EXISTS `") or stmt.startswith("INSERT IGNORE INTO "), stmt[:80]
        assert head[0] not in ("ALTER", "DROP", "UPDATE", "DELETE", "TRUNCATE")
    assert "AUTO_INCREMENT=" not in sql                       # counters are data, not structure


def test_every_foreign_key_points_at_a_table_created_above():
    _, sql = baseline()
    created: list[str] = []
    for stmt in split_statements(sql):
        if m := re.match(r"CREATE TABLE IF NOT EXISTS `(\w+)`", stmt):
            for ref in re.findall(r"REFERENCES `(\w+)`", stmt):
                assert ref in created or ref == m.group(1), f"{m.group(1)} → {ref} before it exists"
            created.append(m.group(1))
    assert "users" in created and "user_profiles" in created
    assert len(created) == len(set(created))


# ------------------------------------------------------------------ real MySQL: baseline == migrations
needs_mysql = pytest.mark.skipif(len(URLS) != 2, reason="AGENCY_SCHEMA_TEST_URLS not set (two empty databases)")


async def _snapshot(url: str) -> dict:
    db = await connect(url, min_size=1, max_size=1)
    try:
        tables = sorted(r["t"] for r in await db.fetch(
            "SELECT table_name AS t FROM information_schema.tables WHERE table_schema = DATABASE() "
            "AND table_name <> 'schema_migrations'"))
        ddl = {}
        for t in tables:
            text = (await db.fetchrow(f"SHOW CREATE TABLE `{t}`"))["Create Table"]
            ddl[t] = re.sub(r" AUTO_INCREMENT=\d+", "", text)
        return {
            "ddl": ddl,
            "users": await db.fetch("SELECT id, email, role, plan, is_active FROM users ORDER BY id"),
            "versions": await db.fetch("SELECT version, checksum FROM schema_migrations ORDER BY version"),
        }
    finally:
        await db.close()


@needs_mysql
async def test_baseline_builds_exactly_what_the_migrations_build():
    by_migrations, by_baseline = URLS
    applied_a = await migrate(MIGRATIONS, by_migrations, use_baseline=False)
    applied_b = await migrate(MIGRATIONS, by_baseline)                       # empty → baseline
    assert applied_a == applied_b                                            # same versions recorded
    a, b = await _snapshot(by_migrations), await _snapshot(by_baseline)
    assert a["ddl"].keys() == b["ddl"].keys()
    for table in a["ddl"]:
        assert a["ddl"][table] == b["ddl"][table], f"{table} differs"
    assert a["users"] == b["users"]                                          # seed rows (system account)
    assert a["versions"] == b["versions"]                                    # same checksums → future runs agree
    files = {p.stem: hashlib.sha256(p.read_text(encoding="utf-8").encode()).hexdigest()
             for p in MIGRATIONS.glob("[0-9][0-9][0-9][0-9]_*.sql")}
    assert {r["version"]: r["checksum"] for r in b["versions"]} == files


@needs_mysql
async def test_existing_databases_never_get_the_baseline_again():
    for url in URLS:                                                          # both populated by the test above
        assert await migrate(MIGRATIONS, url) == []
