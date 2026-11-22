"""Reusable Pydantic extraction schemas and payload helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

TModel = TypeVar("TModel", bound=BaseModel)


class AgentStatus(str, Enum):
    """Terminal status of one scraping run."""

    SUCCESS = "SUCCESS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    HUMAN_INTERVENTION_REQUIRED = "HUMAN_INTERVENTION_REQUIRED"


class Product(BaseModel):
    """A single product listing extracted from an e-commerce page."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(description="Product title exactly as shown on the page.")
    price: str | None = Field(
        default=None, description="Displayed price including symbol, e.g. '£51.77'."
    )
    price_value: float | None = Field(
        default=None, description="Numeric price value without currency symbol."
    )
    currency: str | None = Field(
        default=None, description="ISO 4217 currency code when inferable, e.g. GBP."
    )
    availability: str | None = Field(
        default=None, description="Stock/availability text shown by the retailer."
    )
    in_stock: bool | None = Field(
        default=None, description="True when the listing is currently purchasable."
    )
    rating: str | None = Field(
        default=None, description="Displayed rating text or numeric rating."
    )
    reviews_count: int | None = Field(
        default=None, description="Number of reviews when displayed."
    )
    url: str | None = Field(
        default=None, description="Absolute URL of the product detail page."
    )
    image_url: str | None = Field(
        default=None, description="Absolute URL of the primary product image."
    )
    description: str | None = Field(
        default=None, description="Short product description or subtitle."
    )
    sku: str | None = Field(default=None, description="Product SKU or catalogue number.")
    category: str | None = Field(
        default=None, description="Category or breadcrumb label when displayed."
    )


class ProductPage(BaseModel):
    """One results page of product listings."""

    model_config = ConfigDict(extra="ignore")

    items: list[Product] = Field(
        default_factory=list, description="Products visible on this results page."
    )
    page_url: str | None = Field(
        default=None, description="Absolute URL of the results page that was extracted."
    )
    page_number: int | None = Field(
        default=None, description="1-based pagination index when known."
    )
    total_items: int | None = Field(
        default=None, description="Total result count shown by the site, when available."
    )
    next_page_url: str | None = Field(
        default=None, description="Absolute URL of the next results page, when present."
    )


class ProductList(ProductPage):
    """Aggregate schema used by the paginated e-commerce example."""


class Article(BaseModel):
    """A generic article/news extraction schema."""

    model_config = ConfigDict(extra="ignore")

    title: str
    url: str | None = None
    author: str | None = None
    published_at: str | None = None
    summary: str | None = None
    body: str | None = None
    tags: list[str] = Field(default_factory=list)


class ArticleList(BaseModel):
    """A page of article links."""

    model_config = ConfigDict(extra="ignore")

    items: list[Article] = Field(default_factory=list)
    page_url: str | None = None
    page_number: int | None = None


class AgentAction(str, Enum):
    """Actions the orchestrator may select."""

    OBSERVE = "observe"
    ACT = "act"
    PAGINATE = "paginate"
    EXTRACT = "extract"
    GOTO = "goto"
    FINISH = "finish"
    HUMAN_INTERVENTION = "human_intervention"


class AgentDecision(BaseModel):
    """Strict JSON contract returned by the Nemotron orchestrator."""

    model_config = ConfigDict(extra="ignore")

    action: AgentAction = Field(
        description="Single next action to execute in the browser loop."
    )
    instruction: str = Field(
        default="",
        description="Atomic Stagehand instruction for observe/act/paginate/extract.",
    )
    url: str | None = Field(
        default=None, description="Absolute target URL when action is 'goto'."
    )
    reason: str = Field(default="", description="Short justification for the action.")
    confidence: float = Field(
        default=0.5, ge=0.0, le=1.0, description="Model confidence in the decision."
    )


class SufficiencyVerdict(BaseModel):
    """Routing verdict used by the optional static sufficiency judge."""

    model_config = ConfigDict(extra="ignore")

    sufficient: bool = False
    requires_interaction: bool = False
    requires_javascript: bool = False
    reason: str = ""


class AgentStepRecord(BaseModel):
    """Audit record for one orchestrator step."""

    step: int
    action: str
    instruction: str = ""
    url: str = ""
    success: bool | None = None
    detail: str = ""
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class ScrapeResult(BaseModel):
    """Serializable result returned by :class:`src.agent.HybridScrapingAgent`."""

    status: AgentStatus
    mode: Literal["static", "browser", "hybrid"]
    target_url: str
    instruction: str
    schema_name: str
    data: dict[str, Any] | None = None
    session_id: str | None = None
    live_view_url: str | None = None
    pages_visited: list[str] = Field(default_factory=list)
    steps_used: int = 0
    failed_actions: list[str] = Field(default_factory=list)
    message: str = ""
    error: str | None = None
    started_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    finished_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    duration_seconds: float = 0.0
    action_log: list[AgentStepRecord] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in {AgentStatus.SUCCESS, AgentStatus.PARTIAL}


def schema_to_dict(schema: type[BaseModel] | dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-schema dictionary for a Pydantic model or dict."""
    if isinstance(schema, dict):
        return schema
    return schema.model_json_schema()


def schema_name_of(schema: type[BaseModel] | dict[str, Any]) -> str:
    if isinstance(schema, dict):
        return str(schema.get("title") or "dict")
    return schema.__name__


def items_from_payload(payload: Any) -> list[dict[str, Any]]:
    """Best-effort extraction of a list of records from a schema payload."""
    if payload is None:
        return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []

    for key in (
        "items",
        "products",
        "results",
        "listings",
        "books",
        "articles",
        "records",
        "data",
    ):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            nested = items_from_payload(value)
            if nested:
                return nested
    return []


def item_identity(item: dict[str, Any]) -> tuple[str, ...]:
    """Stable identity for de-duplication across paginated pages."""
    for key in ("url", "sku", "id", "link"):
        value = item.get(key)
        if value:
            return (key, str(value).strip().lower())
    name = str(item.get("name") or item.get("title") or "").strip().lower()
    price = str(item.get("price") or item.get("price_value") or "").strip().lower()
    return ("name_price", name, price)


def dedupe_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """De-duplicate records while preserving first-seen order."""
    seen: set[tuple[str, ...]] = set()
    output: list[dict[str, Any]] = []
    for item in items:
        identity = item_identity(item)
        if identity in seen:
            continue
        seen.add(identity)
        output.append(item)
    return output


def merge_pages(
    *,
    schema: type[BaseModel] | dict[str, Any],
    page_payloads: list[dict[str, Any]],
    pages_visited: list[str],
) -> dict[str, Any]:
    """Merge per-page extraction payloads into one schema-shaped payload."""
    all_items: list[dict[str, Any]] = []
    for payload in page_payloads:
        all_items.extend(items_from_payload(payload))
    all_items = dedupe_items(all_items)

    schema_dict = schema_to_dict(schema)
    properties = schema_dict.get("properties", {}) if isinstance(schema_dict, dict) else {}

    if "items" in properties or "products" in properties or "results" in properties:
        key = "items"
        if "items" not in properties:
            key = "products" if "products" in properties else "results"
        merged: dict[str, Any] = {key: all_items}
        last = page_payloads[-1] if page_payloads else {}
        for field in (
            "page_url",
            "page_number",
            "total_items",
            "next_page_url",
            "currency",
        ):
            if field in properties and field in last:
                merged[field] = last[field]
        if "page_url" in properties:
            merged.setdefault("page_url", pages_visited[-1] if pages_visited else None)
        if "page_number" in properties:
            merged["page_number"] = len(page_payloads)
        return merged

    if len(page_payloads) == 1:
        return page_payloads[0]
    return {"pages": page_payloads, "items": all_items}
