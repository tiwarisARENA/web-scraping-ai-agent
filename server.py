"""FastAPI bridge for the hybrid web-scraping agent.

This module is deliberately additive: it imports the existing ``src`` package
and never mutates the CLI workflow.  It exposes a small REST/SSE surface that
the Mission Control frontend consumes, including a demo replay mode that never
spends LLM or Browserbase credits.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, SecretStr, ValidationError
from pydantic.fields import FieldInfo

import src.schemas as schemas_module
from src.agent import DEFAULT_INSTRUCTION, HybridScrapingAgent
from src.browser_session import BrowserSessionManager
from src.config import (
    DEFAULT_MODEL_NAME,
    Settings,
    get_settings,
    redacted_summary,
)
from src.prompts import (
    INJECTION_GUARDRAIL,
    NEMOTRON_ORCHESTRATOR_SYSTEM_PROMPT,
    STAGEHAND_BRIDGE_SYSTEM_PROMPT,
    STATIC_EXTRACTION_SYSTEM_PROMPT,
    STATIC_SUFFICIENCY_SYSTEM_PROMPT,
    build_overlay_prompt,
    build_pagination_prompt,
)
from src.schemas import (
    AgentAction,
    AgentStatus,
    AgentStepRecord,
    ArticleList,
    ProductList,
    ScrapeResult,
    items_from_payload,
    merge_pages,
    schema_name_of,
)

logger = logging.getLogger("mission_control")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)

ROOT = Path(__file__).resolve().parent
RESULTS_PATH = ROOT / "output" / "results.json"

ARTICLE_INSTRUCTION = (
    "Extract every article or story link visible on the page, including its "
    "title, absolute URL, author, publication date, summary, tags, and body "
    "text when available. Follow pagination until the requested number of "
    "pages has been collected."
)

ROUTING_MODES = ("auto", "static_only", "browserbase_only")
RoutingMode = Literal["auto", "static_only", "browserbase_only"]

TERMINAL_EVENTS = {"run_completed", "run_error"}

# ---------------------------------------------------------------------------
# Schema registry / introspection
# ---------------------------------------------------------------------------
SCHEMA_REGISTRY: dict[str, type[BaseModel]] = {
    name: value
    for name, value in vars(schemas_module).items()
    if isinstance(value, type)
    and issubclass(value, BaseModel)
    and value is not BaseModel
}

SCHEMA_ORDER = [
    "ProductList",
    "ArticleList",
    "ProductPage",
    "Product",
    "Article",
    "AgentDecision",
    "SufficiencyVerdict",
    "AgentStepRecord",
    "ScrapeResult",
]
EXTRACTABLE_SCHEMAS = {"ProductList", "ArticleList", "ProductPage", "Product", "Article"}

PROMPT_LIBRARY = [
    {
        "id": "orchestrator",
        "title": "Nemotron Orchestrator System",
        "kind": "system",
        "description": "Canonical browser-loop system contract used by src/agent.py.",
        "content": NEMOTRON_ORCHESTRATOR_SYSTEM_PROMPT,
    },
    {
        "id": "static_extraction",
        "title": "Static Extraction System",
        "kind": "system",
        "description": "System prompt for Tier-1 Markdown extraction.",
        "content": STATIC_EXTRACTION_SYSTEM_PROMPT,
    },
    {
        "id": "static_sufficiency",
        "title": "Static Sufficiency Judge",
        "kind": "system",
        "description": "Routing judge used to decide whether Browserbase is required.",
        "content": STATIC_SUFFICIENCY_SYSTEM_PROMPT,
    },
    {
        "id": "stagehand_bridge",
        "title": "Stagehand Bridge System",
        "kind": "system",
        "description": "Provider-neutral bridge prompt used inside Stagehand.",
        "content": STAGEHAND_BRIDGE_SYSTEM_PROMPT,
    },
    {
        "id": "injection_guardrail",
        "title": "Prompt Injection Guardrail",
        "kind": "system",
        "description": "Security boundary inserted before every scraped page payload.",
        "content": INJECTION_GUARDRAIL,
    },
    {
        "id": "overlay_dismissal",
        "title": "Consent Overlay Instruction",
        "kind": "instruction",
        "description": "Deterministic instruction for clearing cookie/newsletter overlays.",
        "content": build_overlay_prompt(),
    },
    {
        "id": "pagination",
        "title": "Pagination Instruction",
        "kind": "instruction",
        "description": "Deterministic instruction for advancing results pages.",
        "content": build_pagination_prompt(),
    },
]

PROMPT_PRESETS = [
    {
        "id": "products_default",
        "label": "Products — e-commerce catalogue",
        "description": "ProductList extraction with price, stock, rating and link recovery.",
        "instruction": DEFAULT_INSTRUCTION,
        "schema_name": "ProductList",
    },
    {
        "id": "articles_default",
        "label": "Articles — generic newsroom",
        "description": "ArticleList extraction with author, date, summary and tags.",
        "instruction": ARTICLE_INSTRUCTION,
        "schema_name": "ArticleList",
    },
    {
        "id": "product_deep",
        "label": "Products — deep detail pass",
        "description": "Aggressive product extraction including SKU, category and imagery.",
        "instruction": (
            "Extract every product card on the page. For each product capture the "
            "exact title, displayed price text, numeric price, currency, availability, "
            "in-stock boolean, rating, review count, absolute product URL, absolute "
            "image URL, description, SKU and category. Follow pagination until the "
            "requested pages are exhausted."
        ),
        "schema_name": "ProductList",
    },
    {
        "id": "newsroom",
        "label": "Newsroom — story index",
        "description": "Extract story links and summaries from a news index.",
        "instruction": (
            "Extract every story on the page with its headline, absolute URL, "
            "author, publication timestamp, summary, tags and body text where "
            "available. Continue through pagination until the requested page "
            "count is reached."
        ),
        "schema_name": "ArticleList",
    },
]

CONFIG_GROUPS = (
    ("llm_", "LLM & Model"),
    ("browserbase_", "Browserbase & Stagehand"),
    ("browser_", "Browserbase & Stagehand"),
    ("stagehand_", "Browserbase & Stagehand"),
    ("static_", "Static Fetch"),
    ("cache_", "Storage & Logging"),
    ("output_", "Storage & Logging"),
)

AGENT_LOOP_KEYS = {
    "max_agent_steps",
    "max_pages",
    "target_item_count",
    "allow_external_navigation",
    "human_intervention_pause_seconds",
    "human_wall_recheck_seconds",
    "page_settle_ms",
    "planner_snapshot_max_chars",
    "planner_text_max_chars",
    "save_debug_artifacts",
    "use_proxies",
    "use_stealth",
    "solve_captchas",
    "record_session",
    "log_session",
    "proxy_country",
    "log_level",
}

CONFIG_OVERRIDE_KEYS = {
    "llm_temperature",
    "llm_max_tokens",
    "llm_request_timeout_seconds",
    "llm_max_retries",
    "llm_enable_reasoning",
    "browserbase_session_timeout_seconds",
    "browserbase_keep_alive",
    "browser_os",
    "browser_viewport_width",
    "browser_viewport_height",
    "use_proxies",
    "use_stealth",
    "solve_captchas",
    "record_session",
    "log_session",
    "proxy_country",
    "stagehand_dom_settle_timeout_ms",
    "stagehand_self_heal",
    "stagehand_log_level",
    "static_fetch_enabled",
    "static_fetch_timeout_seconds",
    "static_fetch_max_bytes",
    "static_min_content_chars",
    "static_max_markdown_chars",
    "static_fetch_retries",
    "max_agent_steps",
    "max_pages",
    "target_item_count",
    "allow_external_navigation",
    "human_intervention_pause_seconds",
    "human_wall_recheck_seconds",
    "page_settle_ms",
    "planner_snapshot_max_chars",
    "planner_text_max_chars",
    "save_debug_artifacts",
    "cache_enabled",
    "cache_ttl_seconds",
    "cache_max_entries",
}

SENSITIVE_FRAGMENTS = ("api_key", "secret", "password", "token")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _jsonify(value: Any) -> Any:
    if isinstance(value, SecretStr):
        return None
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "value") and not isinstance(value, (str, int, float, bool)):
        return getattr(value, "value")
    if isinstance(value, dict):
        return {str(key): _jsonify(val) for key, val in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonify(item) for item in value]
    return value


def _literal_options(annotation: Any) -> list[Any] | None:
    origin = get_origin(annotation)
    if origin is Literal:
        return list(get_args(annotation))
    if origin in (Union, types.UnionType):
        for arg in get_args(annotation):
            options = _literal_options(arg)
            if options:
                return options
    return None


def _unwrap_optional(annotation: Any) -> Any:
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        args = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def _config_type(field: FieldInfo) -> tuple[str, list[Any] | None]:
    options = _literal_options(field.annotation)
    if options:
        return "enum", options
    annotation = _unwrap_optional(field.annotation)
    if annotation is bool:
        return "boolean", None
    if annotation is int:
        return "integer", None
    if annotation is float:
        return "number", None
    return "string", None


def _config_group(key: str) -> str:
    if key in AGENT_LOOP_KEYS:
        return "Agent Loop"
    for prefix, group in CONFIG_GROUPS:
        if key.startswith(prefix):
            return group
    return "Runtime"


def _field_bounds(field: FieldInfo) -> tuple[float | None, float | None]:
    minimum: float | None = None
    maximum: float | None = None
    for meta in field.metadata:
        if hasattr(meta, "ge") and meta.ge is not None:
            minimum = float(meta.ge)
        if hasattr(meta, "le") and meta.le is not None:
            maximum = float(meta.le)
    return minimum, maximum


def build_config_snapshot(settings: Settings) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    config: dict[str, Any] = {}
    fields: list[dict[str, Any]] = []
    for key, field in Settings.model_fields.items():
        if any(fragment in key for fragment in SENSITIVE_FRAGMENTS):
            continue
        if field.annotation is SecretStr:
            continue
        try:
            default = (
                field.get_default(call_default_factory=True)
                if not field.is_required()
                else None
            )
        except Exception:
            default = None
        try:
            current = getattr(settings, key)
        except Exception:
            current = default
        kind, options = _config_type(field)
        minimum, maximum = _field_bounds(field)
        config[key] = _jsonify(current)
        fields.append(
            {
                "key": key,
                "alias": field.alias or key,
                "group": _config_group(key),
                "type": kind,
                "value": _jsonify(current),
                "default": _jsonify(default),
                "minimum": minimum,
                "maximum": maximum,
                "options": options,
                "description": field.description or "",
                "override_allowed": key in CONFIG_OVERRIDE_KEYS,
            }
        )
    fields.sort(key=lambda item: (item["group"], item["key"]))
    return config, fields


def _safe_settings() -> Settings | None:
    try:
        return get_settings()
    except Exception as exc:  # missing .env / validation issue
        logger.warning("Settings could not be loaded for /api/meta: %s", exc)
        return None


def _schema_for_model(name: str) -> type[BaseModel]:
    schema = SCHEMA_REGISTRY.get(name)
    if schema is None:
        raise HTTPException(status_code=400, detail=f"Unknown schema '{name}'")
    return schema


def _deref(node: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    seen = 0
    while isinstance(node, dict) and "$ref" in node and seen < 20:
        ref = str(node["$ref"])
        if not ref.startswith("#/$defs/"):
            break
        node = root.get("$defs", {}).get(ref.split("/")[-1], {})
        seen += 1
    return node if isinstance(node, dict) else {}


def _resolved_type(node: dict[str, Any], root: dict[str, Any]) -> str:
    node = _deref(node, root)
    any_of = node.get("anyOf")
    if isinstance(any_of, list):
        parts: list[str] = []
        for option in any_of:
            resolved = _deref(option, root)
            if resolved.get("type") == "null":
                continue
            parts.append(_resolved_type(resolved, root))
        unique = list(dict.fromkeys(parts))
        return " | ".join(unique) if unique else "null"
    node_type = node.get("type")
    if isinstance(node_type, list):
        return " | ".join(str(part) for part in node_type)
    if node_type == "array":
        item_type = _resolved_type(node.get("items", {}), root)
        return f"array<{item_type}>"
    if node_type:
        return str(node_type)
    if "enum" in node:
        return "enum"
    title = node.get("title")
    return str(title).lower() if title else "any"


def _validate_payload(schema: type[BaseModel], data: dict[str, Any] | None) -> dict[str, Any]:
    schema_name = schema.__name__
    json_schema = schema.model_json_schema()
    summary: dict[str, Any] = {
        "valid": False,
        "schema_name": schema_name,
        "pass_rate": 0.0,
        "item_count": 0,
        "required_fields": list(json_schema.get("required", [])),
        "missing_required": [],
        "coerced_fields": [],
        "errors": [],
        "field_checks": [],
    }
    if data is None:
        summary["errors"] = ["No payload was produced."]
        return summary

    try:
        schema.model_validate(data)
        summary["valid"] = True
    except ValidationError as exc:
        summary["errors"] = [
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()[:12]
        ]

    properties = json_schema.get("properties", {})
    for field in summary["required_fields"]:
        if field not in data or data.get(field) is None:
            summary["missing_required"].append(field)

    item_node = properties.get("items", {})
    if item_node.get("type") == "array" or "items" in item_node:
        item_node = item_node.get("items", {})
    item_schema = _deref(item_node, json_schema) if item_node else json_schema
    item_properties = item_schema.get("properties", {})
    rows = items_from_payload(data)
    if not rows and isinstance(data, dict):
        rows = [data]
    summary["item_count"] = len(rows)

    if not item_properties:
        summary["pass_rate"] = 100.0 if summary["valid"] else 0.0
        return summary

    item_required = set(item_schema.get("required", []))
    checks: list[dict[str, Any]] = []
    coerced: set[str] = set()
    rows_valid = 0
    json_type_map = {
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
        "array": list,
        "object": dict,
    }
    for field, node in item_properties.items():
        resolved = _deref(node, json_schema)
        expected_any = resolved.get("anyOf", [resolved])
        expected_types: set[str] = set()
        for option in expected_any:
            option = _deref(option, json_schema)
            if option.get("type") and option.get("type") != "null":
                expected_types.add(str(option["type"]))
        present = 0
        missing = 0
        mismatch = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            value = row.get(field)
            if value is None:
                if field in item_required:
                    missing += 1
                else:
                    present += 1
                continue
            present += 1
            okay = not expected_types or any(
                isinstance(value, json_type_map.get(kind, object)) for kind in expected_types
            )
            if not okay:
                mismatch += 1
                coerced.add(field)
        total = max(1, len(rows))
        checks.append(
            {
                "name": field,
                "type": _resolved_type(node, json_schema),
                "required": field in item_required,
                "present": present,
                "missing": missing,
                "mismatch": mismatch,
                "total": len(rows),
                "pass_rate": round((present - mismatch) / total * 100, 1),
            }
        )
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_ok = True
        for field in item_required:
            if row.get(field) is None:
                row_ok = False
                break
        if row_ok:
            rows_valid += 1
    summary["field_checks"] = checks
    summary["coerced_fields"] = sorted(coerced)
    summary["pass_rate"] = round(rows_valid / max(1, len(rows)) * 100, 1)
    if rows and rows_valid == len(rows) and not summary["missing_required"]:
        summary["valid"] = True
    return summary


def _load_latest_result() -> dict[str, Any] | None:
    if not RESULTS_PATH.is_file():
        return None
    try:
        return json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Could not read %s: %s", RESULTS_PATH, exc)
        return None


def _persist_result(result: ScrapeResult) -> None:
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = result.model_dump(mode="json")
    tmp = RESULTS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, RESULTS_PATH)


def _build_settings(overrides: dict[str, Any]) -> Settings:
    clean = {
        key: value
        for key, value in overrides.items()
        if key in CONFIG_OVERRIDE_KEYS and key in Settings.model_fields
    }
    settings = Settings(**clean)
    settings.ensure_directories()
    return settings


def _aggregate_tokens(results: list[ScrapeResult]) -> int:
    total = 0
    for result in results:
        usage = result.stats.get("llm_usage") or {}
        try:
            total += int(usage.get("total_tokens") or 0)
        except (TypeError, ValueError):
            continue
    return total


def _combine_results(
    results: list[ScrapeResult],
    urls: list[str],
    schema: type[BaseModel],
) -> ScrapeResult:
    first = results[0]
    last = results[-1]
    page_payloads = [result.data for result in results if result.data]
    visited: list[str] = []
    for result in results:
        for url in result.pages_visited:
            if url and url not in visited:
                visited.append(url)

    merged = merge_pages(schema=schema, page_payloads=page_payloads, pages_visited=visited)
    items = items_from_payload(merged)

    action_log: list[AgentStepRecord] = []
    offset = 0
    for result in results:
        for record in result.action_log:
            action_log.append(record.model_copy(update={"step": record.step + offset}))
        offset += max(result.steps_used, len(result.action_log))

    last_usage = last.stats.get("llm_usage") or {}
    last_settings = last.stats.get("settings") or {}
    llm_usage: dict[str, Any] = {
        "llm_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "reasoning_tokens": 0,
        "model": last_usage.get("model", last_settings.get("llm_model_name", DEFAULT_MODEL_NAME)),
        "base_url": last_usage.get("base_url", last_settings.get("llm_base_url", "")),
    }
    for result in results:
        usage = result.stats.get("llm_usage") or {}
        for key in ("llm_calls", "input_tokens", "output_tokens", "total_tokens", "reasoning_tokens"):
            try:
                llm_usage[key] += int(usage.get(key) or 0)
            except (TypeError, ValueError):
                continue

    statuses = [result.status for result in results]
    if all(status == AgentStatus.SUCCESS for status in statuses):
        status = AgentStatus.SUCCESS
    elif any(status in {AgentStatus.SUCCESS, AgentStatus.PARTIAL} for status in statuses):
        status = AgentStatus.PARTIAL
    elif any(status == AgentStatus.HUMAN_INTERVENTION_REQUIRED for status in statuses):
        status = AgentStatus.HUMAN_INTERVENTION_REQUIRED
    else:
        status = AgentStatus.FAILED

    modes = {result.mode for result in results}
    mode = modes.pop() if len(modes) == 1 else "hybrid"
    static_summary = first.stats.get("static")
    stats: dict[str, Any] = {
        "settings": first.stats.get("settings"),
        "static": static_summary,
        "static_runs": [result.stats.get("static") for result in results],
        "session_id": next((result.session_id for result in reversed(results) if result.session_id), None),
        "live_view_url": next((result.live_view_url for result in reversed(results) if result.live_view_url), None),
        "termination_reason": last.stats.get("termination_reason", "completed"),
        "has_more": any(bool(result.stats.get("has_more")) for result in results),
        "items_count": len(items),
        "pages_extracted": sum(int(result.stats.get("pages_extracted") or 0) for result in results),
        "static_seed_items": sum(int(result.stats.get("static_seed_items") or 0) for result in results),
        "llm_usage": llm_usage,
        "cache": last.stats.get("cache"),
        "urls": urls,
        "runs": len(results),
    }

    duration = round(sum(result.duration_seconds for result in results), 3)
    return ScrapeResult(
        status=status,
        mode=mode,
        target_url=urls[0],
        instruction=first.instruction,
        schema_name=schema_name_of(schema),
        data=merged if merged else None,
        session_id=stats["session_id"],
        live_view_url=stats["live_view_url"],
        pages_visited=visited,
        steps_used=sum(result.steps_used for result in results),
        failed_actions=[action for result in results for action in result.failed_actions],
        message=(
            f"Extracted {len(items)} item(s) from {len(results)} URL(s)."
            if items
            else last.message
        ),
        error=next((result.error for result in results if result.error), None),
        started_at=first.started_at,
        finished_at=_utc_now(),
        duration_seconds=duration,
        action_log=action_log,
        stats=stats,
    )


# ---------------------------------------------------------------------------
# Run context / SSE plumbing
# ---------------------------------------------------------------------------
class RunAborted(RuntimeError):
    """Raised when a run is aborted from the control endpoint."""


class RunRequest(BaseModel):
    urls: list[str] = Field(min_length=1)
    prompt: str = ""
    schema_name: str = "ProductList"
    routing_mode: RoutingMode = "auto"
    config_overrides: dict[str, Any] = Field(default_factory=dict)


class ControlRequest(BaseModel):
    action: Literal["pause", "resume", "abort"]


class RunContext:
    def __init__(self, run_id: str, request: RunRequest, *, demo: bool) -> None:
        self.run_id = run_id
        self.request = request
        self.demo = demo
        self.events: list[dict[str, Any]] = []
        self.terminal = False
        self.aborted = False
        self.paused = False
        self.started_monotonic = time.monotonic()
        self.current_step = 0
        self.session_id: str | None = None
        self.session_url: str | None = None
        self.session_status: str = "idle"
        self.static_emitted: set[str] = set()
        self.task: asyncio.Task[None] | None = None
        self._resume = asyncio.Event()
        self._resume.set()
        self._condition = asyncio.Condition()

    async def emit(self, event_type: str, **payload: Any) -> None:
        event = {"type": event_type, "timestamp": _utc_now(), **payload}
        async with self._condition:
            self.events.append(event)
            if event_type in TERMINAL_EVENTS:
                self.terminal = True
            self._condition.notify_all()

    async def checkpoint(self) -> None:
        if self.aborted:
            raise RunAborted("Run aborted by operator")
        if not self._resume.is_set():
            self.paused = True
            await self._resume.wait()
            self.paused = False
        if self.aborted:
            raise RunAborted("Run aborted by operator")

    async def pause(self) -> None:
        if self.terminal:
            return
        self.paused = True
        self._resume.clear()

    async def resume(self) -> None:
        self.paused = False
        self._resume.set()

    async def abort(self) -> None:
        self.aborted = True
        self.paused = False
        self._resume.set()


RUNS: dict[str, RunContext] = {}


# ---------------------------------------------------------------------------
# Instrumented agent (subclass only; never mutates src/)
# ---------------------------------------------------------------------------
class InstrumentedAgent(HybridScrapingAgent):
    """HybridScrapingAgent that publishes SSE telemetry for each step."""

    def __init__(
        self,
        ctx: RunContext,
        *,
        settings: Settings,
        schema: type[BaseModel],
        routing_mode: RoutingMode,
        max_pages: int,
    ) -> None:
        super().__init__(settings=settings, schema=schema)
        self.ctx = ctx
        self.routing_mode = routing_mode
        self._max_pages = max_pages
        self._last_reasoning = ""
        self._last_usage: dict[str, Any] | None = None
        self._static_declared = False
        self._session_declared = False
        self._install_llm_capture()
        self._install_static_capture()

    def _install_llm_capture(self) -> None:
        original_plan = self.llm.plan
        original_extract = self.llm.extract_static
        original_generate = self.llm.generate_json

        async def plan_capture(*args: Any, **kwargs: Any) -> Any:
            result = await original_plan(*args, **kwargs)
            self._capture_llm_result(result)
            return result

        async def extract_capture(*args: Any, **kwargs: Any) -> Any:
            result = await original_extract(*args, **kwargs)
            self._capture_llm_result(result)
            return result

        async def generate_capture(*args: Any, **kwargs: Any) -> Any:
            result = await original_generate(*args, **kwargs)
            self._capture_llm_result(result)
            return result

        self.llm.plan = plan_capture  # type: ignore[method-assign]
        self.llm.extract_static = extract_capture  # type: ignore[method-assign]
        self.llm.generate_json = generate_capture  # type: ignore[method-assign]

    def _capture_llm_result(self, result: Any) -> None:
        reasoning = getattr(result, "reasoning", "") or ""
        usage = getattr(result, "usage", None)
        if reasoning:
            self._last_reasoning = str(reasoning)
        if isinstance(usage, dict):
            self._last_usage = usage

    def _install_static_capture(self) -> None:
        original_fetch = self.static.fetch

        async def fetch_capture(url: str, *, schema: Any = None) -> Any:
            result = await original_fetch(url, schema=schema)
            await self._declare_static(result)
            return result

        self.static.fetch = fetch_capture  # type: ignore[method-assign]

    def _escalation(self, result: Any) -> tuple[bool, str]:
        if self.routing_mode == "static_only":
            if not result.ok:
                return False, f"static-only mode: fetch failed ({result.reason})"
            if not result.sufficient:
                return False, f"static-only mode: {result.reason}"
            return False, result.reason
        if not result.ok:
            return True, result.error or result.reason or "static fetch failed"
        if result.blocked:
            return True, f"anti-bot wall detected: {result.reason}"
        if result.js_rendered:
            return True, f"JavaScript rendering required: {result.reason}"
        if not result.sufficient:
            return True, result.reason
        if result.pagination_detected and self._max_pages > 1:
            return True, "static extraction sufficient, but pagination requires the cloud browser"
        return False, result.reason

    async def _declare_static(self, result: Any) -> None:
        key = result.final_url or result.url
        if key in self.ctx.static_emitted:
            return
        self.ctx.static_emitted.add(key)
        self._static_declared = True
        escalated, reason = self._escalation(result)
        await self.ctx.emit(
            "static_fetch_result",
            url=result.url,
            final_url=result.final_url,
            status_code=result.status_code,
            latency_ms=round(result.elapsed_ms, 1),
            content_size=result.content_length,
            content_chars=len(result.markdown),
            escalated=escalated,
            escalation_reason=reason,
            sufficient=result.sufficient,
            blocked=result.blocked,
            js_rendered=result.js_rendered,
            pagination_detected=result.pagination_detected,
            title=result.title,
            truncated=result.truncated,
            skipped=False,
        )

    async def _ensure_session_event(self, session: BrowserSessionManager) -> None:
        session_id = session.session_id
        live_url = session.live_view_url
        if not session_id:
            return
        self.ctx.session_id = session_id
        self.ctx.session_url = live_url
        if self._session_declared:
            return
        self._session_declared = True
        self.ctx.session_status = "connected"
        await self.ctx.emit(
            "browserbase_session",
            session_id=session_id,
            debugger_fullscreen_url=live_url,
            live_view_url=live_url,
            status="connected",
            reason="",
        )

    async def _run_browser(self, **kwargs: Any) -> None:
        result: ScrapeResult = kwargs["result"]
        if not self._static_declared:
            summary = result.stats.get("static")
            if summary:
                self._static_declared = True
                escalated, reason = True, summary.get("reason") or "browser path selected"
                await self.ctx.emit(
                    "static_fetch_result",
                    url=kwargs.get("url", result.target_url),
                    final_url=summary.get("final_url"),
                    status_code=summary.get("status_code"),
                    latency_ms=summary.get("elapsed_ms", 0.0),
                    content_size=summary.get("content_length", 0),
                    content_chars=summary.get("markdown_chars", 0),
                    escalated=escalated,
                    escalation_reason=reason,
                    sufficient=summary.get("sufficient", False),
                    blocked=summary.get("blocked", False),
                    js_rendered=summary.get("js_rendered", False),
                    pagination_detected=summary.get("pagination_detected", False),
                    title=summary.get("title"),
                    truncated=summary.get("truncated", False),
                    skipped=False,
                )
            else:
                self._static_declared = True
                await self.ctx.emit(
                    "static_fetch_result",
                    url=kwargs.get("url", result.target_url),
                    final_url=None,
                    status_code=None,
                    latency_ms=0.0,
                    content_size=0,
                    content_chars=0,
                    escalated=True,
                    escalation_reason=(
                        "routing mode forces Browserbase; Tier-1 static fetch skipped"
                        if self.routing_mode == "browserbase_only"
                        else "Tier-1 static fetch is disabled by runtime configuration"
                    ),
                    sufficient=False,
                    blocked=False,
                    js_rendered=False,
                    pagination_detected=False,
                    title=None,
                    truncated=False,
                    skipped=True,
                )
        await super()._run_browser(**kwargs)

    async def _plan(self, **kwargs: Any) -> Any:
        await self.ctx.checkpoint()
        self._last_reasoning = ""
        self._last_usage = None
        started = time.perf_counter()
        decision = await super()._plan(**kwargs)
        duration_ms = (time.perf_counter() - started) * 1000
        state = kwargs["state"]
        step = state.steps_used + 1
        self.ctx.current_step = step
        usage = self._last_usage or {}
        tokens_used = int(usage.get("total_tokens") or 0) if isinstance(usage, dict) else 0
        cumulative = int(self.llm.usage_stats().get("total_tokens") or 0)
        await self.ctx.emit(
            "llm_reasoning",
            step_number=step,
            thought_trace=self._last_reasoning or decision.reason or "No reasoning trace returned.",
            model_name=self.settings.llm_model_name,
            tokens_used=tokens_used,
            total_tokens=cumulative,
            duration_ms=round(duration_ms, 1),
        )
        if decision.action in {AgentAction.FINISH, AgentAction.HUMAN_INTERVENTION}:
            await self.ctx.emit(
                "agent_action",
                step_number=step,
                action_type=decision.action.value,
                target_selector_or_url=kwargs.get("current_url"),
                duration_ms=round(duration_ms, 1),
                status="success",
                detail=decision.reason,
            )
        return decision

    async def _execute_observe(self, session: Any, state: Any, decision: Any, record: Any) -> None:
        await self.ctx.checkpoint()
        started = time.perf_counter()
        try:
            await super()._execute_observe(session, state, decision, record)
        finally:
            await self.ctx.emit(
                "agent_action",
                step_number=record.step,
                action_type="observe",
                target_selector_or_url=decision.instruction or record.url,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
                status="success" if record.success else "failed",
                detail=record.detail,
            )

    async def _execute_act(self, session: Any, state: Any, schema: Any, instruction: str, decision: Any, record: Any) -> None:
        await self.ctx.checkpoint()
        started = time.perf_counter()
        try:
            await super()._execute_act(session, state, schema, instruction, decision, record)
        finally:
            await self.ctx.emit(
                "agent_action",
                step_number=record.step,
                action_type="act",
                target_selector_or_url=decision.instruction or record.url,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
                status="success" if record.success else "failed",
                detail=record.detail,
            )

    async def _execute_paginate(self, session: Any, state: Any, schema: Any, instruction: str, decision: Any, record: Any) -> None:
        await self.ctx.checkpoint()
        started = time.perf_counter()
        try:
            await super()._execute_paginate(session, state, schema, instruction, decision, record)
        finally:
            await self.ctx.emit(
                "agent_action",
                step_number=record.step,
                action_type="paginate",
                target_selector_or_url=record.instruction or decision.instruction or record.url,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
                status="success" if record.success else "failed",
                detail=record.detail,
            )

    async def _execute_goto(self, session: Any, state: Any, schema: Any, instruction: str, decision: Any, record: Any) -> None:
        await self.ctx.checkpoint()
        started = time.perf_counter()
        try:
            await super()._execute_goto(session, state, schema, instruction, decision, record)
        finally:
            await self.ctx.emit(
                "agent_action",
                step_number=record.step,
                action_type="goto",
                target_selector_or_url=decision.url or record.url,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
                status="success" if record.success else "failed",
                detail=record.detail,
            )

    async def _extract_page(self, session: Any, state: Any, schema: Any, instruction: str, *, prefer_static: bool = False) -> Any:
        await self.ctx.checkpoint()
        started = time.perf_counter()
        target = await session.current_url()
        payload = await super()._extract_page(
            session, state, schema, instruction, prefer_static=prefer_static
        )
        await self.ctx.emit(
            "agent_action",
            step_number=state.steps_used,
            action_type="extract",
            target_selector_or_url=target,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
            status="success" if payload else "failed",
            detail=(
                f"extracted {len(items_from_payload(payload))} item(s)"
                if payload
                else "no extractable payload"
            ),
        )
        return payload

    async def _extract_static(self, static_result: Any, instruction: str, schema: Any) -> Any:
        self._last_reasoning = ""
        self._last_usage = None
        started = time.perf_counter()
        payload, count = await super()._extract_static(static_result, instruction, schema)
        duration_ms = (time.perf_counter() - started) * 1000
        usage = self._last_usage or {}
        tokens_used = int(usage.get("total_tokens") or 0) if isinstance(usage, dict) else 0
        await self.ctx.emit(
            "llm_reasoning",
            step_number=0,
            thought_trace=self._last_reasoning or "Tier-1 static Markdown extraction completed.",
            model_name=self.settings.llm_model_name,
            tokens_used=tokens_used,
            total_tokens=int(self.llm.usage_stats().get("total_tokens") or 0),
            duration_ms=round(duration_ms, 1),
        )
        await self.ctx.emit(
            "agent_action",
            step_number=0,
            action_type="extract",
            target_selector_or_url=static_result.final_url or static_result.url,
            duration_ms=round(duration_ms, 1),
            status="success" if payload else "failed",
            detail=f"static extraction produced {count} item(s)",
        )
        return payload, count

    async def _handle_human_wall(self, session: BrowserSessionManager) -> tuple[bool, str]:
        await self._ensure_session_event(session)
        wall, reason = await session.detect_human_wall()
        if not wall:
            return False, ""
        self.ctx.session_status = "paused_for_human"
        await self.ctx.emit(
            "browserbase_session",
            session_id=session.session_id,
            debugger_fullscreen_url=session.live_view_url,
            live_view_url=session.live_view_url,
            status="paused_for_human",
            reason=reason,
        )
        deadline = time.monotonic() + max(
            1.0, float(self.settings.human_intervention_pause_seconds)
        )
        while time.monotonic() < deadline:
            await self.ctx.checkpoint()
            await asyncio.sleep(
                min(max(0.5, self.settings.human_wall_recheck_seconds), 2.0)
            )
            wall, reason = await session.detect_human_wall(allow_wait=False)
            if not wall:
                self.ctx.session_status = "connected"
                await self.ctx.emit(
                    "browserbase_session",
                    session_id=session.session_id,
                    debugger_fullscreen_url=session.live_view_url,
                    live_view_url=session.live_view_url,
                    status="connected",
                    reason="Human intervention resolved",
                )
                return False, ""
        return True, reason


async def _run_static_only(
    agent: InstrumentedAgent,
    *,
    url: str,
    instruction: str,
    schema: type[BaseModel],
    started: float,
) -> ScrapeResult:
    result = ScrapeResult(
        status=AgentStatus.FAILED,
        mode="static",
        target_url=url,
        instruction=instruction,
        schema_name=schema_name_of(schema),
        stats={"settings": redacted_summary(agent.settings)},
    )
    static_result = await agent.static.fetch(url, schema=schema)
    result.stats["static"] = static_result.summary()
    page_payloads: list[dict[str, Any]] = []
    if static_result.ok and static_result.sufficient:
        payload, _count = await agent._extract_static(static_result, instruction, schema)
        if payload:
            page_payloads.append(payload)
            result.mode = "static"
    result.data = (
        merge_pages(
            schema=schema,
            page_payloads=page_payloads,
            pages_visited=[static_result.final_url or url],
        )
        if page_payloads
        else None
    )
    items = items_from_payload(result.data)
    result.pages_visited = [static_result.final_url or url]
    result.steps_used = 0
    result.duration_seconds = round(time.monotonic() - started, 3)
    result.finished_at = _utc_now()
    result.stats.update(
        {
            "items_count": len(items),
            "pages_extracted": 1 if page_payloads else 0,
            "static_seed_items": len(items),
            "has_more": False,
            "termination_reason": (
                "static_sufficient" if page_payloads else "static_insufficient"
            ),
            "llm_usage": agent.llm.usage_stats(),
        }
    )
    if agent.llm.cache is not None:
        try:
            result.stats["cache"] = agent.llm.cache.stats()
        except Exception:
            pass
    if page_payloads and (items or not agent._is_list_schema(schema)):
        result.status = AgentStatus.SUCCESS
        result.message = f"Static-only extraction returned {len(items)} item(s)"
    else:
        result.status = AgentStatus.FAILED
        result.message = (
            "Static-only routing could not satisfy the extraction goal: "
            f"{static_result.reason}"
        )
        result.error = static_result.error
    return result


# ---------------------------------------------------------------------------
# Run execution
# ---------------------------------------------------------------------------
async def _execute_demo(ctx: RunContext) -> None:
    await ctx.emit(
        "run_started",
        run_id=ctx.run_id,
        target_url=ctx.request.urls[0],
        urls=ctx.request.urls,
        routing_mode=ctx.request.routing_mode,
        demo=True,
        model=DEFAULT_MODEL_NAME,
    )
    await asyncio.sleep(0.4)
    saved = _load_latest_result()
    if not saved:
        await ctx.emit(
            "run_error",
            error_type="NoSavedResult",
            message="output/results.json is missing or unreadable; run a real scrape first.",
            step_number=None,
        )
        return

    schema = SCHEMA_REGISTRY.get(
        str(saved.get("schema_name") or ctx.request.schema_name), ProductList
    )
    stats = saved.get("stats") or {}
    static = stats.get("static") or {}
    target_url = str(saved.get("target_url") or ctx.request.urls[0])
    await ctx.emit(
        "static_fetch_result",
        url=target_url,
        final_url=static.get("final_url", target_url),
        status_code=static.get("status_code"),
        latency_ms=static.get("elapsed_ms", 0.0),
        content_size=static.get("content_length", 0),
        content_chars=static.get("markdown_chars", 0),
        escalated=saved.get("mode") != "static",
        escalation_reason=static.get("reason")
        or ("browser path required" if saved.get("mode") != "static" else "static satisfied"),
        sufficient=static.get("sufficient", False),
        blocked=static.get("blocked", False),
        js_rendered=static.get("js_rendered", False),
        pagination_detected=static.get("pagination_detected", False),
        title=static.get("title"),
        truncated=static.get("truncated", False),
        skipped=False,
    )
    await asyncio.sleep(0.7)

    session_id = saved.get("session_id") or stats.get("session_id")
    live_url = saved.get("live_view_url") or stats.get("live_view_url")
    if session_id:
        ctx.session_id = str(session_id)
        ctx.session_url = str(live_url) if live_url else None
        ctx.session_status = "connected"
        await ctx.emit(
            "browserbase_session",
            session_id=ctx.session_id,
            debugger_fullscreen_url=ctx.session_url,
            live_view_url=ctx.session_url,
            status="connected",
            reason="Replaying saved session",
        )
        await asyncio.sleep(0.6)

    usage = stats.get("llm_usage") or {}
    total_tokens = int(usage.get("total_tokens") or 0)
    action_log = saved.get("action_log") or []
    per_step_tokens = int(total_tokens / max(1, len(action_log))) if action_log else 0
    for record in action_log:
        await ctx.checkpoint()
        step = int(record.get("step") or 0)
        ctx.current_step = step
        await ctx.emit(
            "llm_reasoning",
            step_number=step,
            thought_trace=record.get("detail")
            or record.get("instruction")
            or "Saved run did not persist a reasoning trace for this step.",
            model_name=usage.get("model", DEFAULT_MODEL_NAME),
            tokens_used=per_step_tokens,
            total_tokens=min(total_tokens, per_step_tokens * (len(action_log))),
            duration_ms=420.0,
        )
        await asyncio.sleep(0.45)
        await ctx.emit(
            "agent_action",
            step_number=step,
            action_type=str(record.get("action") or "act"),
            target_selector_or_url=record.get("url") or record.get("instruction"),
            duration_ms=680.0,
            status="success" if record.get("success", True) else "failed",
            detail=record.get("detail", ""),
        )
        await asyncio.sleep(0.55)

    if session_id:
        ctx.session_status = "closed"
        await ctx.emit(
            "browserbase_session",
            session_id=ctx.session_id,
            debugger_fullscreen_url=ctx.session_url,
            live_view_url=ctx.session_url,
            status="closed",
            reason="Replay complete",
        )
        await asyncio.sleep(0.3)

    data = saved.get("data")
    await ctx.emit(
        "run_completed",
        status=saved.get("status", "SUCCESS"),
        message=saved.get("message", "Replayed saved run."),
        result=saved,
        data=data,
        validation_summary=_validate_payload(schema, data if isinstance(data, dict) else None),
        total_duration_ms=round(float(saved.get("duration_seconds") or 0) * 1000, 1),
        total_tokens=total_tokens,
        items_count=len(items_from_payload(data)),
        demo=True,
    )


async def _execute_run(ctx: RunContext) -> None:
    req = ctx.request
    try:
        if ctx.demo:
            await _execute_demo(ctx)
            return

        settings = _build_settings(req.config_overrides)
        schema = _schema_for_model(req.schema_name)
        instruction = req.prompt.strip() or (
            ARTICLE_INSTRUCTION if schema is ArticleList else DEFAULT_INSTRUCTION
        )
        max_pages = int(
            req.config_overrides.get("max_pages", settings.max_pages) or settings.max_pages
        )
        max_steps = int(
            req.config_overrides.get("max_agent_steps", settings.max_agent_steps)
            or settings.max_agent_steps
        )

        await ctx.emit(
            "run_started",
            run_id=ctx.run_id,
            target_url=req.urls[0],
            urls=req.urls,
            routing_mode=req.routing_mode,
            demo=False,
            model=settings.llm_model_name,
        )

        results: list[ScrapeResult] = []
        for url in req.urls:
            await ctx.checkpoint()
            started = time.monotonic()
            agent = InstrumentedAgent(
                ctx,
                settings=settings,
                schema=schema,
                routing_mode=req.routing_mode,
                max_pages=max_pages,
            )
            try:
                if req.routing_mode == "static_only":
                    result = await _run_static_only(
                        agent,
                        url=url,
                        instruction=instruction,
                        schema=schema,
                        started=started,
                    )
                else:
                    result = await agent.scrape(
                        url,
                        instruction,
                        schema=schema,
                        max_pages=max_pages,
                        max_steps=max_steps,
                        target_items=settings.target_item_count,
                        force_browser=req.routing_mode == "browserbase_only",
                        use_static=req.routing_mode != "browserbase_only",
                    )
            finally:
                if ctx.session_id and ctx.session_status != "closed":
                    ctx.session_status = "closed"
                    await ctx.emit(
                        "browserbase_session",
                        session_id=ctx.session_id,
                        debugger_fullscreen_url=ctx.session_url,
                        live_view_url=ctx.session_url,
                        status="closed",
                        reason="Session closed",
                    )
                await agent.aclose()
            results.append(result)

        combined = _combine_results(results, req.urls, schema)
        _persist_result(combined)
        validation = _validate_payload(schema, combined.data)
        total_tokens = _aggregate_tokens(results)
        await ctx.emit(
            "run_completed",
            status=combined.status.value,
            message=combined.message,
            result=combined.model_dump(mode="json"),
            data=combined.data,
            validation_summary=validation,
            total_duration_ms=round(combined.duration_seconds * 1000, 1),
            total_tokens=total_tokens,
            items_count=len(items_from_payload(combined.data)),
            demo=False,
        )
    except RunAborted as exc:
        if not ctx.terminal:
            await ctx.emit(
                "run_error",
                error_type="RunAborted",
                message=str(exc),
                step_number=ctx.current_step or None,
            )
    except asyncio.CancelledError:
        if not ctx.terminal:
            await ctx.emit(
                "run_error",
                error_type="RunCancelled",
                message="Run cancelled by operator.",
                step_number=ctx.current_step or None,
            )
    except Exception as exc:  # pragma: no cover - defensive boundary
        logger.exception("Run %s failed", ctx.run_id)
        if not ctx.terminal:
            await ctx.emit(
                "run_error",
                error_type=type(exc).__name__,
                message=str(exc),
                step_number=ctx.current_step or None,
            )


def _start_run(request_body: RunRequest, *, demo: bool, run_id: str | None = None) -> RunContext:
    run_id = run_id or uuid.uuid4().hex[:12]
    ctx = RunContext(run_id, request_body, demo=demo)
    RUNS[run_id] = ctx
    ctx.task = asyncio.create_task(_execute_run(ctx))
    return ctx


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(
    title="Nemotron Mission Control Bridge",
    version="1.0.0",
    description="Additive REST + SSE bridge for the existing hybrid web-scraping agent.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ],
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1):\d+",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _startup() -> None:
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Mission Control bridge ready; results at %s", RESULTS_PATH)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "time": _utc_now(), "runs": len(RUNS)}


@app.get("/api/meta")
async def meta() -> dict[str, Any]:
    settings = _safe_settings()
    if settings is not None:
        config, config_fields = build_config_snapshot(settings)
        model = settings.llm_model_name
        base_url = settings.llm_base_url
        redacted = redacted_summary(settings)
        provider = "OpenRouter" if settings.is_openrouter else ("NVIDIA NIM" if settings.is_nvidia_nim else "OpenAI-compatible")
    else:
        fallback = Settings.model_construct()
        config, config_fields = build_config_snapshot(fallback)
        model = DEFAULT_MODEL_NAME
        base_url = ""
        redacted = {"error": "settings unavailable"}
        provider = "Unknown"

    schemas_payload: list[dict[str, Any]] = []
    ordered = [name for name in SCHEMA_ORDER if name in SCHEMA_REGISTRY]
    ordered += [name for name in SCHEMA_REGISTRY if name not in ordered]
    for name in ordered:
        model_cls = SCHEMA_REGISTRY[name]
        json_schema = model_cls.model_json_schema()
        schemas_payload.append(
            {
                "name": name,
                "title": json_schema.get("title", name),
                "description": json_schema.get("description", model_cls.__doc__ or ""),
                "extractable": name in EXTRACTABLE_SCHEMAS,
                "json_schema": json_schema,
            }
        )

    return {
        "version": "1.0.0",
        "model": model,
        "base_url": base_url,
        "provider": provider,
        "redacted_settings": redacted,
        "config": config,
        "config_fields": config_fields,
        "schemas": schemas_payload,
        "prompts": PROMPT_LIBRARY,
        "presets": PROMPT_PRESETS,
        "routing_modes": list(ROUTING_MODES),
        "results_path": str(RESULTS_PATH),
    }


@app.get("/api/results/latest")
async def results_latest() -> Any:
    return _load_latest_result()


@app.get("/api/runs/{run_id}")
async def run_detail(run_id: str) -> dict[str, Any]:
    ctx = RUNS.get(run_id)
    if ctx is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return {
        "run_id": ctx.run_id,
        "terminal": ctx.terminal,
        "paused": ctx.paused,
        "aborted": ctx.aborted,
        "events": len(ctx.events),
        "session_id": ctx.session_id,
        "demo": ctx.demo,
    }


@app.post("/api/runs")
async def create_run(payload: RunRequest, demo: bool = Query(default=False)) -> dict[str, Any]:
    urls = [url.strip() for url in payload.urls if url and url.strip()]
    if not urls:
        raise HTTPException(status_code=400, detail="At least one URL is required")
    payload = payload.model_copy(update={"urls": urls})
    if not demo:
        try:
            settings = _build_settings(payload.config_overrides)
            _schema_for_model(payload.schema_name)
            if not payload.prompt.strip():
                payload = payload.model_copy(
                    update={
                        "prompt": (
                            ARTICLE_INSTRUCTION
                            if payload.schema_name == "ArticleList"
                            else DEFAULT_INSTRUCTION
                        )
                    }
                )
            logger.info(
                "Run config: %s",
                redacted_summary(settings),
            )
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=exc.errors()) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    ctx = _start_run(payload, demo=demo)
    return {
        "run_id": ctx.run_id,
        "status": "started",
        "demo": demo,
        "stream_url": f"/api/runs/{ctx.run_id}/stream" + ("?demo=true" if demo else ""),
    }


@app.get("/api/runs/{run_id}/stream")
async def stream_run(
    run_id: str,
    request: Request,
    demo: bool = Query(default=False),
) -> StreamingResponse:
    ctx = RUNS.get(run_id)
    if ctx is None:
        if not demo:
            raise HTTPException(status_code=404, detail="Run not found")
        saved = _load_latest_result() or {}
        fallback = RunRequest(
            urls=[str(saved.get("target_url") or "https://books.toscrape.com/catalogue/page-1.html")],
            prompt=str(saved.get("instruction") or ""),
            schema_name=str(saved.get("schema_name") or "ProductList"),
            routing_mode="auto",
        )
        ctx = _start_run(fallback, demo=True, run_id=run_id)

    async def event_stream() -> Any:
        index = 0
        while True:
            if await request.is_disconnected():
                break
            async with ctx._condition:
                while index >= len(ctx.events) and not ctx.terminal:
                    try:
                        await asyncio.wait_for(ctx._condition.wait(), timeout=10.0)
                    except asyncio.TimeoutError:
                        pass
                batch = ctx.events[index:]
                index = len(ctx.events)
                terminal = ctx.terminal
            if not batch and not terminal:
                yield ": keepalive\n\n"
                continue
            for event in batch:
                yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
            if terminal and index >= len(ctx.events):
                break

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/runs/{run_id}/control")
async def control_run(run_id: str, payload: ControlRequest) -> dict[str, Any]:
    ctx = RUNS.get(run_id)
    if ctx is None:
        raise HTTPException(status_code=404, detail="Run not found")
    if ctx.terminal:
        raise HTTPException(status_code=409, detail="Run already finished")

    if payload.action == "pause":
        await ctx.pause()
        if ctx.session_id:
            ctx.session_status = "paused_for_human"
            await ctx.emit(
                "browserbase_session",
                session_id=ctx.session_id,
                debugger_fullscreen_url=ctx.session_url,
                live_view_url=ctx.session_url,
                status="paused_for_human",
                reason="Paused by operator for manual login/CAPTCHA",
            )
        return {"ok": True, "status": "paused"}

    if payload.action == "resume":
        await ctx.resume()
        if ctx.session_id:
            ctx.session_status = "connected"
            await ctx.emit(
                "browserbase_session",
                session_id=ctx.session_id,
                debugger_fullscreen_url=ctx.session_url,
                live_view_url=ctx.session_url,
                status="connected",
                reason="Resumed by operator",
            )
        return {"ok": True, "status": "running"}

    await ctx.abort()
    if ctx.session_id:
        ctx.session_status = "closed"
        await ctx.emit(
            "browserbase_session",
            session_id=ctx.session_id,
            debugger_fullscreen_url=ctx.session_url,
            live_view_url=ctx.session_url,
            status="closed",
            reason="Aborted by operator",
        )
    if ctx.task is not None:
        ctx.task.cancel()
    return {"ok": True, "status": "aborted"}

from fastapi.staticfiles import StaticFiles

FRONTEND_DIST = ROOT / "frontend" / "dist"
if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="127.0.0.1", port=8000, reload=False)
