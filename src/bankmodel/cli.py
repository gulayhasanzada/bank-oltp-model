"""Command line entry point: uv run bankmodel generate | check | apply | seed | simulate | etl."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from bankmodel.model import DOMAINS, GLOSSARY
from bankmodel.render import render_all
from bankmodel.validate import validate

DDL_FILE = "ddl/banking_oltp_pg18.sql"


def build() -> dict[str, str]:
    errors = validate(DOMAINS)
    if errors:
        raise SystemExit("Model validation failed:\n  " + "\n  ".join(errors))
    return render_all(DOMAINS, GLOSSARY)


def _managed_dirs(files: dict[str, str]) -> set[str]:
    return {path.rsplit("/", 1)[0] for path in files}


def _stale(root: Path, files: dict[str, str]) -> list[Path]:
    """Generated-type files on disk inside managed directories that the model no longer produces."""
    stale = []
    for rel_dir in sorted(_managed_dirs(files)):
        directory = root / rel_dir
        if directory.is_dir():
            for p in sorted(directory.iterdir()):
                rel = p.relative_to(root).as_posix()
                if p.is_file() and p.suffix in (".md", ".sql") and rel not in files:
                    stale.append(p)
    return stale


def generate(root: Path) -> int:
    files = build()
    for p in _stale(root, files):
        p.unlink()
        print(f"removed  {p.relative_to(root).as_posix()}")
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() == content.encode("utf-8"):
            continue
        target.write_bytes(content.encode("utf-8"))
        print(f"written  {rel}")
    print(f"{len(files)} files up to date")
    return 0


def check(root: Path) -> int:
    files = build()
    problems = [f"stale    {p.relative_to(root).as_posix()}" for p in _stale(root, files)]
    for rel, content in files.items():
        target = root / rel
        if not target.exists():
            problems.append(f"missing  {rel}")
        elif target.read_bytes() != content.encode("utf-8"):
            problems.append(f"outdated {rel}")
    if problems:
        print("\n".join(problems))
        print("Run: uv run bankmodel generate")
        return 1
    print(f"Model valid; {len(files)} generated files match")
    return 0


def apply(root: Path) -> int:
    """Run the generated DDL against the OLTP database (drops and recreates the model's schemas)."""
    from bankmodel.db import connect, run_script

    if not (root / DDL_FILE).exists():
        print(f"{DDL_FILE} not found; run: uv run bankmodel generate")
        return 1
    with connect(root, autocommit=True) as conn:
        run_script(conn, (root / DDL_FILE).read_text(encoding="utf-8"))
    print(f"applied  {DDL_FILE}")
    return 0


def seed(root: Path, seed_value: int, output: Path | None) -> int:
    """Generate test data and load it into the database (or only write the SQL with --output)."""
    import time

    from bankmodel.seed import generate as generate_seed

    started = time.monotonic()
    db = generate_seed(seed_value)
    counts = db.counts()
    width = max(len(t) for t in counts)
    for table, n in counts.items():
        print(f"  {table:<{width}}  {n:>9,}")
    print(f"generated {sum(counts.values()):,} rows in {len(counts)} tables ({time.monotonic() - started:.0f}s, seed {seed_value})")
    if output:
        sql = db.sql().encode("utf-8")
        output.write_bytes(sql)
        print(f"written  {output} ({len(sql) / 1e6:.1f} MB)")
        return 0
    from bankmodel.db import connect

    with connect(root) as conn:
        db.copy_into(conn, truncate=True)
        conn.commit()
    with connect(root, autocommit=True) as conn:
        conn.execute("ANALYZE")
    print(f"loaded in {time.monotonic() - started:.0f}s")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bankmodel", description="Bank OLTP data model: generator, test data, simulator and ETL")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--root", type=Path, default=Path.cwd(), help="project root (default: current directory)")
        return p

    command("generate", "write the model docs and DDL")
    command("check", "validate the model and check that generated files are up to date")
    command("apply", "run the DDL against the OLTP database (drops existing data)")
    p = command("seed", "load deterministic test data (2026 history) into the OLTP database")
    p.add_argument("--seed", type=int, default=None, help="random seed for the test data")
    p.add_argument("--output", type=Path, default=None, help="write the SQL to this file instead of loading it")
    p = command("simulate", "continue the bank's activity day by day after the last simulated day")
    p.add_argument("--days", type=int, default=None, help="number of days to simulate (default: 1, or endless with --live)")
    p.add_argument("--until", default=None, help="simulate up to and including this date (YYYY-MM-DD)")
    p.add_argument("--seed", type=int, default=None, help="random seed of the simulation")
    p.add_argument("--live", action="store_true", help="play days on an accelerated clock, committing every event")
    p.add_argument("--speed", type=float, default=60.0, help="live mode: simulated seconds per real second (default 60)")
    p.add_argument("--quiet", action="store_true", help="live mode: do not print each posted transaction")
    p = command("etl", "load the warehouse (dwh database) from the OLTP database")
    p.add_argument("--full", action="store_true", help="rebuild the warehouse from scratch")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")  # Azerbaijani text on Windows consoles and pipes

    if args.command == "seed":
        from bankmodel.seed import DEFAULT_SEED

        return seed(root, args.seed if args.seed is not None else DEFAULT_SEED, args.output)
    if args.command == "simulate":
        from bankmodel import sim

        days = args.days if args.days is not None else (None if args.live or args.until else 1)
        return sim.run(root, days=days, until=sim.parse_until(args.until), seed=args.seed if args.seed is not None else sim.DEFAULT_SEED,
                       live=args.live, speed=args.speed, quiet=args.quiet)
    if args.command == "etl":
        from bankmodel import etl

        return etl.run(root, full=args.full)
    action = {"generate": generate, "check": check, "apply": apply}[args.command]
    return action(root)


if __name__ == "__main__":
    sys.exit(main())
