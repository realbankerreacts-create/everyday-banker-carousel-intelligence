"""Command-line entry point for independent carousel research stages."""

import argparse
import logging
import sqlite3
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path

from instagram_organizer.research.collection import import_manifest, read_accounts
from instagram_organizer.research.scoring import MIN_SAMPLE, score_database
from instagram_organizer.research.storage import encode

LOGGER = logging.getLogger("carousel_intelligence")


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="carousel-intelligence")
    parser.add_argument("--root", type=Path, default=Path("results/carousel-intelligence"))
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("import", help="Import authorized snapshots and ordered images")
    collect.add_argument("manifest", type=Path)
    collect.add_argument("--accounts", type=Path, default=Path("config/research-accounts.json"))
    score = commands.add_parser("score", help="Rank creator cohorts and choose matched controls")
    score.add_argument("--min-sample", type=int, default=MIN_SAMPLE)
    for command in (collect, score):
        command.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(UTC).date())
        command.add_argument("--dry-run", action="store_true")
    return parser


def run_stage(args: argparse.Namespace) -> dict:
    if args.command == "import":
        return import_manifest(
            args.root,
            args.manifest,
            read_accounts(args.accounts),
            args.as_of,
            dry_run=args.dry_run,
        )
    return score_database(args.root, args.as_of, args.min_sample, dry_run=args.dry_run)


def main(argv: Sequence[str] | None = None) -> int:
    args = create_parser().parse_args(argv)
    try:
        summary = run_stage(args)
    except (AttributeError, KeyError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
        LOGGER.error(encode({"stage": args.command, "status": "error", "error": str(exc)}))
        return 1
    print(encode({"stage": args.command, **summary}), file=sys.stdout)
    return int(bool(summary.get("errors")))


if __name__ == "__main__":
    raise SystemExit(main())
