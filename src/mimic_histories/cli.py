"""Command-line interface: ``mimic-histories <command>``."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__

DEMO_DIR = Path("data/demo/mimic-iv-demo-2.2")
DEMO_DB = Path("data/demo/mimic_iv_demo_2.2.duckdb")
OMOP_DIR = Path("data/demo/mimic-iv-demo-omop-0.9")
DEMO_V1_DIR = Path("data/demo/mimic-iv-demo-1.0")


def _cmd_fetch_demo(args) -> int:
    from .fetch import fetch_demo

    fetch_demo(args.dest)
    return 0


def _cmd_fetch_omop_demo(args) -> int:
    from .fetch import fetch_omop_demo

    fetch_omop_demo(args.dest)
    return 0


def _cmd_fetch_demo_v1(args) -> int:
    from .fetch import fetch_demo_v1

    fetch_demo_v1(args.dest)
    return 0


def _cmd_omop_compare(args) -> int:
    from .omop_compare import OmopCompareError, compare, open_inputs, write_markdown, write_yaml

    try:
        con = open_inputs(args.db, args.omop_dir, args.v1_dir, threads=args.threads,
                          memory_limit=args.memory_limit)
    except OmopCompareError as e:
        print(e, file=sys.stderr)
        return 2
    result = compare(con)
    con.close()
    write_yaml(result, args.out / "omop_comparison.yaml")
    write_markdown(result, args.out / "omop_comparison.md")
    print(f"wrote {args.out / 'omop_comparison.yaml'} and {args.out / 'omop_comparison.md'}")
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


def _cmd_rules(args) -> int:
    from .load import connect, db_version
    from .rules import run_rules
    from .rules_report import write_markdown, write_yaml
    from .versions import get_profile

    con = connect(args.db, threads=args.threads, memory_limit=args.memory_limit)
    version = db_version(con)
    profile = get_profile(version)
    if not profile.is_demo:
        # Full-data counts leave the machine only through the suppressed aggregate outputs (step 6).
        con.close()
        print("the rules table is written for the demo only; full runs use `make full-run`",
              file=sys.stderr)
        return 2
    table = run_rules(con, profile)
    con.close()
    write_yaml(table, version, args.out / "rules.yaml")
    write_markdown(table, version, args.out / "rules.md")
    print(f"wrote {args.out / 'rules.yaml'} and {args.out / 'rules.md'}")
    return 0


def _cmd_histories(args) -> int:
    from .histories import build_histories
    from .load import connect, db_version
    from .versions import get_profile

    con = connect(args.db, threads=args.threads, memory_limit=args.memory_limit)
    profile = get_profile(db_version(con))
    build_histories(con, profile)
    if not profile.is_demo:
        # No counts on the terminal for full data: aggregates leave only through `make full-run`.
        con.close()
        print(f"built history.events and history.periods in {args.db}")
        return 0
    from .histories_report import summarise, write_markdown, write_yaml

    summary = summarise(con)
    con.close()
    write_yaml(summary, args.out / "histories.yaml")
    write_markdown(summary, args.out / "histories.md")
    print(f"built history.events and history.periods; wrote {args.out / 'histories.md'}")
    return 0


def _cmd_analyse(args) -> int:
    """The pre-specified analysis. On full data only stage names are printed, and an unexpected error is
    reported by its type alone, because messages from libraries can echo data values."""
    from .analysis import AnalysisStopped, GovernanceError, run
    from .cohort import FollowUpError
    from .load import connect, db_version
    from .plan import PlanChangedError
    from .versions import VersionError, get_profile

    con = connect(args.db, threads=args.threads, memory_limit=args.memory_limit, read_only=True)
    version = db_version(con)
    demo = get_profile(version).is_demo
    out = args.out or Path("outputs/demo" if demo else "outputs/aggregate")
    safe = (AnalysisStopped, FollowUpError, GovernanceError, PlanChangedError, VersionError)
    try:
        manifest = run(con, out, version, threads=args.threads)
    except safe as e:
        print(f"PROBLEM {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001
        if demo:
            raise
        print(f"PROBLEM unexpected {type(e).__name__}; its message is withheld because it may contain data "
              "values. Reproduce on the demo to debug.", file=sys.stderr)
        return 1
    finally:
        con.close()
    print(f"wrote suppressed aggregate outputs to {out}/ (reported model: {manifest['reported_model']}). "
          "Review every file before sharing it.")
    return 0


def _cmd_report(args) -> int:
    from .results_report import ReportError, render

    try:
        path = render(args.inp, args.out)
    except ReportError as e:
        print(f"PROBLEM {e}", file=sys.stderr)
        return 1
    print(f"wrote {path} and its figures")
    return 0


def _cmd_plan(args) -> int:
    from .plan import (FROZEN_SUMS, PlanChangedError, anticipated_sample_sizes, frozen_sums, load_plan,
                       parameter_count)

    try:
        spec = load_plan()
    except PlanChangedError as e:
        print(f"PROBLEM {e}", file=sys.stderr)
        return 1
    print(f"analysis plan version {spec['plan_version']}, frozen on {spec['frozen_on']} ({FROZEN_SUMS}):")
    for path, digest in frozen_sums().items():
        print(f"  {digest}  {path}")
    print(f"candidate parameters: tier 1 {parameter_count(spec, (1,))}, tiers 1 and 2 {parameter_count(spec)}")
    print("anticipated minimum development sample sizes (Riley et al. 2020):")
    print("  tiers  params  prevalence  C     R2_cs   n_required  events")
    for r in anticipated_sample_sizes(spec):
        print(f"  {r['tiers']:<5}  {r['parameters']:>6}  {r['prevalence']:>10.2f}  {r['c_statistic']:.2f}  "
              f"{r['r2_cs']:.4f}  {r['n_required']:>10,}  {r['events_required']:>6,}")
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

    p = sub.add_parser("fetch-omop-demo", help="download and verify the open OMOP conversion of the demo")
    p.add_argument("--dest", type=Path, default=OMOP_DIR)
    p.set_defaults(func=_cmd_fetch_omop_demo)

    p = sub.add_parser("fetch-demo-v1", help="download and verify the demo v1.0 tables the OMOP comparison "
                                             "reads")
    p.add_argument("--dest", type=Path, default=DEMO_V1_DIR)
    p.set_defaults(func=_cmd_fetch_demo_v1)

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

    p = sub.add_parser("rules", help="apply the reconciliation rules and write the rules table (demo)")
    p.add_argument("--db", type=Path, default=DEMO_DB)
    p.add_argument("--out", type=Path, default=Path("reports/demo"))
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--memory-limit", default="1GB")
    p.set_defaults(func=_cmd_rules)

    p = sub.add_parser("histories", help="build history.events and history.periods (report: demo only)")
    p.add_argument("--db", type=Path, default=DEMO_DB)
    p.add_argument("--out", type=Path, default=Path("reports/demo"))
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--memory-limit", default="1GB")
    p.set_defaults(func=_cmd_histories)

    p = sub.add_parser("analyse", help="run the pre-specified analysis; writes suppressed aggregates only")
    p.add_argument("--db", type=Path, default=DEMO_DB)
    p.add_argument("--out", type=Path, default=None,
                   help="default: outputs/demo for the demo, outputs/aggregate for full data")
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--memory-limit", default="1GB")
    p.set_defaults(func=_cmd_analyse)

    p = sub.add_parser("report", help="results tables and figures from the suppressed aggregate outputs")
    p.add_argument("--in", dest="inp", type=Path, default=Path("outputs/demo"),
                   help="aggregate outputs (default outputs/demo; outputs/aggregate after review)")
    p.add_argument("--out", type=Path, default=Path("outputs/demo/report"))
    p.set_defaults(func=_cmd_report)

    p = sub.add_parser("omop-compare", help="compare the histories with the open OMOP conversion (demo only)")
    p.add_argument("--db", type=Path, default=DEMO_DB)
    p.add_argument("--omop-dir", type=Path, default=OMOP_DIR)
    p.add_argument("--v1-dir", type=Path, default=DEMO_V1_DIR)
    p.add_argument("--out", type=Path, default=Path("reports/demo"))
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--memory-limit", default="2GB")
    p.set_defaults(func=_cmd_omop_compare)

    p = sub.add_parser("plan", help="check the frozen analysis plan and print its sample-size table")
    p.set_defaults(func=_cmd_plan)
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
