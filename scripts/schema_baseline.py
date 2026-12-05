"""Generate migrations/baseline.sql: the whole schema as CREATE TABLE statements only (no ALTER), from the migrations.

    docker run -d --name schema-scratch -e MYSQL_ROOT_PASSWORD=x -e MYSQL_DATABASE=scratch -p 127.0.0.1:33070:3306 \\
        mysql:8.4 --sql-require-primary-key=ON --default-time-zone=+00:00
    cd libs/agency_platform && uv run python ../../scripts/schema_baseline.py mysql://root:x@127.0.0.1:33070/scratch

How it works: applies every migrations/NNNN_*.sql to an EMPTY scratch database with the real runner (baseline off),
then asks MySQL for each table's final definition (SHOW CREATE TABLE), orders tables so a foreign key always points
at a table created before it, and appends the seed rows (INSERT IGNORE …) the migrations contain. The result is
what MySQL itself says the schema is — never hand-merged ALTERs.

A fresh database gets this file in one step (agency_platform.db.migrate); existing databases keep applying the
numbered migrations. Regenerate after adding migrations (optional: newer migrations simply run after the baseline);
tests/test_schema_baseline.py proves baseline == migrations on a real MySQL.
"""
import asyncio
import re
import sys
from pathlib import Path

from agency_platform.db.database import connect
from agency_platform.db.migrate import migrate, split_statements

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations"
DOCS = ROOT / "docs" / "data.md"


_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz_")


def _table_row(line: str) -> tuple[list[str], str] | None:
    """Pure: "| `a`, `b` | purpose |" → (["a", "b"], "purpose"); None for any other line (plain string checks,
    no regex: nothing to backtrack)."""
    cells = line.split("|")
    if not line.startswith("|") or len(cells) < 4 or not cells[2].strip():
        return None
    names = [n.strip() for n in cells[1].split(",")]
    if not all(len(n) > 2 and n[0] == n[-1] == "`" and set(n[1:-1]) <= _NAME_CHARS for n in names):
        return None
    return [n[1:-1] for n in names], cells[2].strip()


def purposes() -> dict[str, str]:
    """One line per table, from the table list in docs/data.md (| `a`, `b` | purpose | … |)."""
    out: dict[str, str] = {}
    for line in DOCS.read_text(encoding="utf-8").splitlines():
        row = _table_row(line)
        if row:
            names, text = row
            parts = [x.strip() for x in text.split(" · ")]
            for i, name in enumerate(names):   # "a, b | what a is · what b is" → each its own part
                out.setdefault(name, parts[i] if len(parts) == len(names) else text)
    return out


def fk_order(tables: list[str], refs: dict[str, set[str]]) -> list[str]:
    """Topological order (a referenced table first); alphabetical among equals, so the file is stable."""
    done: list[str] = []
    pending = sorted(tables)
    while pending:
        ready = [t for t in pending if refs.get(t, set()) - {t} <= set(done)]
        if not ready:
            raise RuntimeError(f"foreign-key cycle between {pending}")
        done += ready
        pending = [t for t in pending if t not in ready]
    return done


def normalise(ddl: str) -> str:
    ddl = re.sub(r" AUTO_INCREMENT=\d+", "", ddl)                           # a counter, not structure
    return ddl.replace("CREATE TABLE `", "CREATE TABLE IF NOT EXISTS `", 1)


def seed_statements() -> list[str]:
    """Rows a fresh database needs (INSERT … VALUES, e.g. the system enrichment account). Backfills
    (INSERT … SELECT from existing data) are left out: on an empty database they have nothing to copy."""
    return [s for f in sorted(MIGRATIONS.glob("[0-9][0-9][0-9][0-9]_*.sql"))
            for s in split_statements(f.read_text(encoding="utf-8"))
            if s.upper().startswith("INSERT") and "SELECT" not in s.upper()]


async def generate(url: str) -> str:
    applied = await migrate(MIGRATIONS, url, use_baseline=False)
    if not applied:
        raise SystemExit("the scratch database must be EMPTY (nothing was applied)")
    db = await connect(url, min_size=1, max_size=1)
    try:
        tables = [r["t"] for r in await db.fetch(
            "SELECT table_name AS t FROM information_schema.tables WHERE table_schema = DATABASE() "
            "AND table_type = 'BASE TABLE' AND table_name <> 'schema_migrations'")]
        refs: dict[str, set[str]] = {}
        for r in await db.fetch(
                "SELECT table_name AS t, referenced_table_name AS r FROM information_schema.key_column_usage "
                "WHERE table_schema = DATABASE() AND referenced_table_name IS NOT NULL"):
            refs.setdefault(r["t"], set()).add(r["r"])
        why = purposes()
        parts = []
        for t in fk_order(tables, refs):
            ddl = (await db.fetchrow(f"SHOW CREATE TABLE `{t}`"))["Create Table"]
            parts.append(f"-- {t}: {why.get(t, '(see docs/data.md)')}\n{normalise(ddl)};")
    finally:
        await db.close()
    last = applied[-1]
    seeds = "\n".join(f"{s};" for s in seed_statements())
    return (
        f"-- baseline: {last}\n"
        "-- The whole schema as CREATE TABLE only (no ALTER) = the result of migrations 0001 … "
        f"{last.split('_')[0]}.\n"
        "-- GENERATED by scripts/schema_baseline.py from what MySQL reports after running every migration —\n"
        "-- do not edit by hand. A fresh, EMPTY database gets this file in one step and these versions are\n"
        "-- recorded as applied; existing databases keep using the numbered migrations (agency_platform.db.migrate).\n"
        "-- Tables are ordered so a foreign key always points at a table created above it.\n\n"
        + "\n\n".join(parts)
        + "\n\n-- Seed rows (from the migrations)\n" + seeds + "\n"
    )


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    text = asyncio.run(generate(sys.argv[1]))
    (MIGRATIONS / "baseline.sql").write_text(text, encoding="utf-8")
    print(f"wrote migrations/baseline.sql ({text.count('CREATE TABLE')} tables)")


if __name__ == "__main__":
    main()
