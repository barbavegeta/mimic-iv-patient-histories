"""Command-line interface: ``mimic-histories <command>``."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__

DEMO_DIR = Path("data/demo/mimic-iv-demo-2.2")
DEMO_DB = Path("data/demo/mimic_iv_demo_2.2.duckdb")


def _cmd_fetch_demo(args) -> int:
    from .fetch import fetch_demo

    fetch_demo(args.dest)
    return 0


def _cmd_build_db(args) -> int:
    from .load import build_database

    data_dir = args.data_dir or (Path(os.environ["MIMIC_IV_DIR"]) if "MIMIC_IV_DIR" in os.environ
                                 else None)
    if data_dir is None:
        print("give --data-dir or set MIMIC_IV_DIR", file=sys.stderr)
        return 2
    print(f"loading MIMIC-IV {args.mimic_version} into {args.db}")
    report = build_database(data_dir, args.mimic_version, args.db, threads=args.threads,
                            memory_limit=args.memory_limit)
    for note in report.notices:
        print(f"NOTICE {note}")
    for p in report.problems:
        print(f"PROBLEM {p}", file=sys.stderr)
    print("load checks passed" if report.ok else "load checks FAILED")
    return 0 if report.ok else 1


def _cmd_inventory(args) -> int:
    import json

    from .inventory import build_inventory, write_yaml
    from .load import connect
    from .render import write_markdown

    con = connect(args.db, threads=args.threads, memory_limit=args.memory_limit, read_only=True)
    manifest_path = args.db.with_suffix(".load.json")
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
    inv = build_inventory(con, manifest)
    con.close()
    write_yaml(inv, args.out / "inventory.yaml")
    write_markdown(inv, args.out / "inventory.md")
    print(f"wrote {args.out / 'inventory.yaml'} and {args.out / 'inventory.md'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mimic-histories",
        description="Patient-level histories and prognostic modelling on MIMIC-IV.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    p = sub.add_parser("fetch-demo", help="download and verify the open MIMIC-IV demo v2.2")
    p.add_argument("--dest", type=Path, default=DEMO_DIR)
    p.set_defaults(func=_cmd_fetch_demo)

    p = sub.add_parser("build-db", help="load a MIMIC-IV CSV release into DuckDB, with checks")
    p.add_argument("--data-dir", type=Path, default=None,
                   help="folder holding hosp/ and icu/ (default: $MIMIC_IV_DIR)")
    p.add_argument("--mimic-version", required=True, help="demo-2.2, 2.2 or 3.1")
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--memory-limit", default="1GB")
    p.set_defaults(func=_cmd_build_db)

    p = sub.add_parser("inventory", help="write the table inventory and reconciliation profile (demo)")
    p.add_argument("--db", type=Path, default=DEMO_DB)
    p.add_argument("--out", type=Path, default=Path("reports/demo"))
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--memory-limit", default="1GB")
    p.set_defaults(func=_cmd_inventory)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
