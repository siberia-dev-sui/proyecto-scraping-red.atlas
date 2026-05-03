#!/usr/bin/env python3
"""
Zillow Puerto Rico scraper — Scrapling edition.

Usage:
    python main.py                  # full crawl
    python main.py --db custom.db   # custom DB path
    python main.py --no-headless    # show the browser
    python main.py status           # print DB counts and exit

Pause/resume: press Ctrl+C at any time. Scrapling saves the crawl checkpoint
automatically. Re-run the same command to resume from where it stopped.
"""
import argparse
import asyncio
import logging
import sys

import config
import database as db
from utils import setup_logging


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Zillow PR scraper (Scrapling)")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("status", help="Print DB counts and exit")

    parser.add_argument("--db", default=config.DB_PATH, metavar="PATH")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    parser.add_argument("--log-file", default="scraper.log", metavar="PATH")
    parser.add_argument("--headless", dest="headless", action="store_true",
                        default=config.HEADLESS)
    parser.add_argument("--no-headless", dest="headless", action="store_false")
    parser.add_argument("--max-pages", type=int, default=config.MAX_PAGES)
    return parser.parse_args()


async def cmd_status(db_path: str) -> None:
    counts = await db.count_by_status(db_path)
    print(f"Database : {db_path}")
    print(f"  pending: {counts.get('pending', 0)}")
    print(f"  done   : {counts.get('done', 0)}")
    print(f"  failed : {counts.get('failed', 0)}")
    print(f"  total  : {sum(counts.values())}")


async def main() -> None:
    args = parse_args()
    setup_logging(args.log_level, args.log_file)
    logger = logging.getLogger(__name__)

    config.DB_PATH = args.db
    config.HEADLESS = args.headless
    config.MAX_PAGES = args.max_pages

    if args.command == "status":
        await cmd_status(config.DB_PATH)
        return

    from scraper import run
    logger.info("Starting Zillow PR scraper | db=%s | headless=%s", config.DB_PATH, config.HEADLESS)
    await run(db_path=config.DB_PATH)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nInterrupted — Scrapling saved the crawl checkpoint. Re-run to resume.")
        sys.exit(0)
