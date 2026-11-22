"""Command-line entry point for the Nemotron web scraping agent.

Examples
--------
Scrape the first three pages of the Books to Scrape catalogue::

    python main.py

Scrape a single JavaScript-heavy page in the cloud browser::

    python main.py "https://example.com" --force-browser --pages 1

Extract article links with the generic article schema::

    python main.py "https://news.ycombinator.com" --schema articles --pages 1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from src.agent import DEFAULT_INSTRUCTION, HybridScrapingAgent
from src.config import get_settings
from src.schemas import AgentStatus, ArticleList, ProductList

BOOKS_URL = "https://books.toscrape.com/catalogue/page-1.html"
ARTICLE_INSTRUCTION = (
    "Extract every article or story link visible on the page, including its "
    "title, absolute URL, author, publication date, summary, tags, and body "
    "text when available. Follow pagination until the requested number of "
    "pages has been collected."
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Hybrid static + Browserbase/Stagehand web scraper powered by "
            "NVIDIA Nemotron 3 Ultra."
        )
    )
    parser.add_argument(
        "url",
        nargs="?",
        default=BOOKS_URL,
        help=f"Target URL (default: {BOOKS_URL})",
    )
    parser.add_argument(
        "--instruction",
        default=None,
        help="Natural-language extraction goal (default depends on --schema)",
    )
    parser.add_argument(
        "--schema",
        choices=("products", "articles"),
        default="products",
        help="Extraction schema to use (default: products)",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=3,
        help="Maximum result pages to collect (default: 3)",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=15,
        help="Maximum browser/planner steps, hard-capped at 15 (default: 15)",
    )
    parser.add_argument(
        "--target",
        type=int,
        default=0,
        help="Stop after this many unique items; 0 means no item target",
    )
    parser.add_argument(
        "--force-browser",
        action="store_true",
        help="Skip the static fetch and use Browserbase immediately",
    )
    parser.add_argument(
        "--no-static",
        action="store_true",
        help="Disable the static-first path for this run",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="JSON output path (default: output/scrape-<timestamp>.json)",
    )
    parser.add_argument(
        "--log-level",
        default=None,
        help="Override LOG_LEVEL (DEBUG, INFO, WARNING, ERROR)",
    )
    return parser


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    log_level = (args.log_level or settings.log_level).upper()
    logging.basicConfig(
        level=getattr(logging, log_level, logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )

    schema = ProductList if args.schema == "products" else ArticleList
    instruction = args.instruction or (
        DEFAULT_INSTRUCTION if args.schema == "products" else ARTICLE_INSTRUCTION
    )

    async with HybridScrapingAgent(settings=settings, schema=schema) as agent:
        result = await agent.scrape(
            args.url,
            instruction,
            schema=schema,
            max_pages=args.pages,
            max_steps=args.max_steps,
            target_items=args.target,
            force_browser=args.force_browser,
            use_static=not args.no_static,
        )

    output_path = args.output
    if output_path is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        output_path = settings.output_dir / f"scrape-{stamp}.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = result.model_dump(mode="json")
    output_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    items = int(result.stats.get("items_count", 0))
    print(
        "\n".join(
            [
                f"Status      : {result.status.value}",
                f"Mode        : {result.mode}",
                f"Items       : {items}",
                (
                    f"Pages       : {len(result.pages_visited)} visited, "
                    f"{result.stats.get('pages_extracted', 0)} extracted"
                ),
                f"Steps       : {result.steps_used}",
                f"Session     : {result.session_id or '-'}",
                f"Live View   : {result.live_view_url or '-'}",
                f"Output      : {output_path.resolve()}",
                f"Message     : {result.message}",
            ]
        ),
        file=sys.stderr,
    )

    if result.status == AgentStatus.HUMAN_INTERVENTION_REQUIRED:
        return 2
    if result.status == AgentStatus.FAILED:
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nInterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
