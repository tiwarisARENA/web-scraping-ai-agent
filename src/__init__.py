"""Production-ready hybrid web scraping agent powered by Nemotron 3 Ultra."""

from __future__ import annotations

__version__ = "1.0.0"

from .agent import DEFAULT_INSTRUCTION, HybridScrapingAgent
from .config import Settings, get_settings, redacted_summary
from .llm_client import NemotronClient, SQLiteActionCache
from .schemas import (
    AgentStatus,
    Article,
    ArticleList,
    Product,
    ProductList,
    ScrapeResult,
)
from .static_fetcher import StaticFetcher

__all__ = [
    "DEFAULT_INSTRUCTION",
    "AgentStatus",
    "Article",
    "ArticleList",
    "HybridScrapingAgent",
    "NemotronClient",
    "Product",
    "ProductList",
    "SQLiteActionCache",
    "ScrapeResult",
    "Settings",
    "StaticFetcher",
    "get_settings",
    "redacted_summary",
]
