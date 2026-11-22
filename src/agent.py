"""Hybrid static-first web scraping agent orchestrated by Nemotron 3 Ultra.

The agent deliberately spends as little Browserbase/LLM budget as possible:

1. Fetch and sanitize the page with :mod:`httpx`.
2. If the static Markdown is sufficient, extract with Nemotron directly.
3. Otherwise launch a Browserbase session and let Stagehand + Nemotron drive a
   bounded observe/act/extract/paginate loop.

Every browser action is audited, failed actions are never repeated, and bot or
login walls pause for a human using the Browserbase Live View debugger.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

from pydantic import BaseModel, ValidationError

from .browser_session import BrowserSessionManager
from .config import Settings, get_settings, redacted_summary
from .llm_client import LLMError, NemotronClient, SQLiteActionCache
from .prompts import (
    STATIC_EXTRACTION_SYSTEM_PROMPT,
    build_extraction_from_snapshot_prompt,
    build_pagination_prompt,
    build_planner_prompt,
)
from .schemas import (
    AgentAction,
    AgentDecision,
    AgentStatus,
    AgentStepRecord,
    ProductList,
    ScrapeResult,
    dedupe_items,
    items_from_payload,
    merge_pages,
    schema_name_of,
)
from .static_fetcher import StaticFetcher, StaticFetchResult, sanitize_text

logger = logging.getLogger(__name__)

DEFAULT_INSTRUCTION = (
    "Extract every product visible on the page, including its name, displayed "
    "price, numeric price, currency, availability, in-stock status, rating, "
    "absolute product URL, and image URL. Follow pagination until the requested "
    "number of pages has been collected."
)


@dataclass(slots=True)
class _BrowserRunState:
    page_payloads: list[dict[str, Any]]
    visited_urls: list[str]
    failed_actions: list[str]
    action_log: list[AgentStepRecord]
    observed_actions: list[dict[str, Any]]
    extracted_urls: set[str]
    extracted_doms: set[str]
    steps_used: int = 0
    termination_reason: str = ""
    human_required: bool = False
    human_reason: str = ""
    has_more: bool = False
    empty_extractions: int = 0


class HybridScrapingAgent:
    """Static-first scraper with a bounded Browserbase/Stagehand fallback."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        llm_client: NemotronClient | None = None,
        static_fetcher: StaticFetcher | None = None,
        schema: type[BaseModel] = ProductList,
    ) -> None:
        self.settings = settings or get_settings()
        self.schema = schema
        self._owns_llm = llm_client is None
        self._owns_static = static_fetcher is None
        self._owns_cache = False

        if llm_client is None:
            cache = (
                SQLiteActionCache(
                    self.settings.cache_db_path,
                    ttl_seconds=self.settings.cache_ttl_seconds,
                    max_entries=self.settings.cache_max_entries,
                )
                if self.settings.cache_enabled
                else None
            )
            self._owns_cache = cache is not None
            self.llm = NemotronClient(self.settings, cache=cache)
        else:
            self.llm = llm_client
            if self.llm.cache is None and self.settings.cache_enabled:
                self.llm.cache = SQLiteActionCache(
                    self.settings.cache_db_path,
                    ttl_seconds=self.settings.cache_ttl_seconds,
                    max_entries=self.settings.cache_max_entries,
                )
                self._owns_cache = True

        self.static = static_fetcher or StaticFetcher(self.settings)
        self._closed = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def __aenter__(self) -> HybridScrapingAgent:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._owns_llm:
            try:
                await self.llm.close()
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("LLM client close failed: %s", exc)
        if self._owns_static:
            try:
                await self.static.aclose()
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Static fetcher close failed: %s", exc)
        if self._owns_cache and self.llm.cache is not None:
            try:
                self.llm.cache.close()
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Action cache close failed: %s", exc)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    async def scrape(
        self,
        url: str,
        instruction: str = DEFAULT_INSTRUCTION,
        *,
        schema: type[BaseModel] | None = None,
        max_pages: int | None = None,
        max_steps: int | None = None,
        target_items: int | None = None,
        force_browser: bool = False,
        use_static: bool = True,
    ) -> ScrapeResult:
        """Scrape ``url`` and return a fully serialisable result."""
        schema = schema or self.schema
        max_pages = max(1, min(max_pages or self.settings.max_pages, 100))
        max_steps = max(1, min(max_steps or self.settings.max_agent_steps, 15))
        target = max(0, target_items if target_items is not None else self.settings.target_item_count)

        started = time.monotonic()
        result = ScrapeResult(
            status=AgentStatus.FAILED,
            mode="browser",
            target_url=url,
            instruction=instruction,
            schema_name=schema_name_of(schema),
            stats={"settings": redacted_summary(self.settings)},
        )
        visited: list[str] = []
        failed: list[str] = []
        action_log: list[AgentStepRecord] = []
        observed: list[dict[str, Any]] = []
        extracted_urls: set[str] = set()
        extracted_doms: set[str] = set()
        page_payloads: list[dict[str, Any]] = []
        static_seed_items = 0
        static_result: StaticFetchResult | None = None
        finalised = False
        self._add_visited(visited, url)

        try:
            if use_static and self.settings.static_fetch_enabled and not force_browser:
                static_result = await self.static.fetch(url, schema=schema)
                result.stats["static"] = static_result.summary()
                if static_result.ok and static_result.sufficient:
                    payload, count = await self._extract_static(
                        static_result, instruction, schema
                    )
                    if payload is not None:
                        page_payloads.append(payload)
                        static_seed_items = count
                        self._add_visited(visited, static_result.final_url)
                        extracted_urls.add(static_result.final_url)
                        if static_result.content_hash:
                            extracted_doms.add(static_result.content_hash)
                        if static_result.final_url != url:
                            extracted_urls.add(url)

                        enough = target <= 0 or count >= target
                        if enough and (
                            not static_result.pagination_detected
                            or max_pages <= 1
                            or target > 0
                        ):
                            result.mode = "static"
                            self._finalise(
                                result,
                                schema=schema,
                                page_payloads=page_payloads,
                                visited=visited,
                                failed=failed,
                                action_log=action_log,
                                steps=0,
                                static_seed_items=static_seed_items,
                                target=target,
                                max_pages=max_pages,
                                max_steps=max_steps,
                                termination_reason="static_sufficient",
                                has_more=static_result.pagination_detected
                                and max_pages > 1,
                                started=started,
                            )
                            finalised = True
                            return result

                        result.mode = "hybrid"
                    else:
                        result.mode = "hybrid" if static_result.ok else "browser"
                else:
                    result.mode = "browser"

            state = _BrowserRunState(
                page_payloads=page_payloads,
                visited_urls=visited,
                failed_actions=failed,
                action_log=action_log,
                observed_actions=observed,
                extracted_urls=extracted_urls,
                extracted_doms=extracted_doms,
            )
            await self._run_browser(
                result=result,
                state=state,
                schema=schema,
                instruction=instruction,
                url=url,
                max_pages=max_pages,
                max_steps=max_steps,
                target=target,
                static_seed_items=static_seed_items,
                started=started,
            )
            finalised = True
            result.mode = "hybrid" if static_seed_items else "browser"
        except Exception as exc:  # pragma: no cover - top-level safety net
            logger.exception("Scraping run failed")
            result.error = f"{type(exc).__name__}: {exc}"
            result.stats["exception"] = result.error
            result.stats["termination_reason"] = "browser_error"
        finally:
            if not finalised:
                self._finalise(
                    result,
                    schema=schema,
                    page_payloads=page_payloads,
                    visited=visited,
                    failed=failed,
                    action_log=action_log,
                    steps=len(action_log),
                    static_seed_items=static_seed_items,
                    target=target,
                    max_pages=max_pages,
                    max_steps=max_steps,
                    termination_reason=result.stats.get(
                        "termination_reason", "completed"
                    ),
                    has_more=bool(result.stats.get("has_more", False)),
                    started=started,
                )
        return result

    # ------------------------------------------------------------------
    # Static extraction
    # ------------------------------------------------------------------
    async def _extract_static(
        self,
        static_result: StaticFetchResult,
        instruction: str,
        schema: type[BaseModel],
    ) -> tuple[dict[str, Any] | None, int]:
        try:
            json_result = await self.llm.extract_static(
                url=static_result.final_url or static_result.url,
                instruction=instruction,
                schema=schema,
                markdown=static_result.markdown,
                page_title=static_result.title,
            )
        except LLMError as exc:
            logger.warning("Static extraction failed: %s", exc)
            return None, 0
        except Exception as exc:  # pragma: no cover - provider safety net
            logger.warning("Static extraction crashed: %s", exc)
            return None, 0

        payload = self._payload_to_dict(json_result.data)
        if not payload:
            return None, 0
        payload = self._resolve_payload_links(
            payload, static_result.final_url or static_result.url
        )
        validated = self._validate_or_none(payload, schema)
        if validated is not None:
            payload = self._payload_to_dict(validated)
        items = items_from_payload(payload)
        if self._is_list_schema(schema) and not items:
            logger.info("Static extraction returned no list items")
            return None, 0
        return payload, len(items) if self._is_list_schema(schema) else 1

    # ------------------------------------------------------------------
    # Browser loop
    # ------------------------------------------------------------------
    async def _run_browser(
        self,
        *,
        result: ScrapeResult,
        state: _BrowserRunState,
        schema: type[BaseModel],
        instruction: str,
        url: str,
        max_pages: int,
        max_steps: int,
        target: int,
        static_seed_items: int,
        started: float,
    ) -> None:
        async with BrowserSessionManager(
            self.settings, self.llm, cache=self.llm.cache
        ) as session:
            result.session_id = session.session_id
            result.live_view_url = session.live_view_url
            result.stats["session_id"] = session.session_id
            result.stats["live_view_url"] = session.live_view_url

            await session.goto(url)
            self._add_visited(state.visited_urls, await session.current_url())

            human, reason = await self._handle_human_wall(session)
            if human:
                state.human_required = True
                state.human_reason = reason
                state.termination_reason = "human_intervention"
                result.stats["termination_reason"] = state.termination_reason
                result.stats["has_more"] = state.has_more
                self._finalise(
                    result,
                    schema=schema,
                    page_payloads=state.page_payloads,
                    visited=state.visited_urls,
                    failed=state.failed_actions,
                    action_log=state.action_log,
                    steps=state.steps_used,
                    static_seed_items=static_seed_items,
                    target=target,
                    max_pages=max_pages,
                    max_steps=max_steps,
                    termination_reason=state.termination_reason,
                    has_more=state.has_more,
                    started=started,
                    human_required=True,
                    human_reason=state.human_reason,
                )
                return

            # Initial extraction happens before planning so the planner starts
            # with data and can focus on pagination/interaction.
            if state.steps_used < max_steps and not self._should_finish(
                state, target, max_pages, max_steps
            ):
                current_url = await session.current_url()
                if current_url in state.extracted_urls:
                    state.action_log.append(
                        AgentStepRecord(
                            step=state.steps_used,
                            action="extract",
                            instruction=instruction,
                            url=current_url,
                            success=True,
                            detail=(
                                "current page already covered by the static "
                                "pre-extraction seed; skipping duplicate work"
                            ),
                        )
                    )
                else:
                    state.steps_used += 1
                    payload = await self._extract_page(
                        session, state, schema, instruction
                    )
                    if payload is not None:
                        state.has_more = bool(payload.get("next_page_url"))
                    state.action_log.append(
                        AgentStepRecord(
                            step=state.steps_used,
                            action="extract",
                            instruction=instruction,
                            url=current_url,
                            success=payload is not None,
                            detail="initial browser extraction",
                        )
                    )

            while state.steps_used < max_steps and not self._should_finish(
                state, target, max_pages, max_steps
            ):
                human, reason = await self._handle_human_wall(session)
                if human:
                    state.human_required = True
                    state.human_reason = reason
                    state.termination_reason = "human_intervention"
                    break

                current_url = await session.current_url()
                snapshot = await session.snapshot_text()
                page_text = (await session.page_text())[
                    : self.settings.planner_text_max_chars
                ]
                title = sanitize_text(await session.title())
                decision = await self._plan(
                    state=state,
                    schema=schema,
                    instruction=instruction,
                    current_url=current_url,
                    title=title,
                    snapshot=snapshot,
                    page_text=page_text,
                    target=target,
                    max_pages=max_pages,
                    max_steps=max_steps,
                    static_seed_items=static_seed_items,
                )

                state.steps_used += 1
                record = AgentStepRecord(
                    step=state.steps_used,
                    action=decision.action.value,
                    instruction=decision.instruction,
                    url=current_url,
                    detail=decision.reason,
                )
                state.action_log.append(record)

                if decision.action == AgentAction.FINISH:
                    record.success = True
                    state.termination_reason = decision.reason or "planner_finish"
                    break

                if decision.action == AgentAction.HUMAN_INTERVENTION:
                    human, reason = await self._handle_human_wall(session)
                    if not human:
                        record.success = True
                        record.detail = "planner requested human check; page is clear"
                        continue
                    record.success = False
                    state.human_required = True
                    state.human_reason = reason
                    state.termination_reason = "human_intervention"
                    break

                if decision.action == AgentAction.OBSERVE:
                    await self._execute_observe(session, state, decision, record)
                elif decision.action == AgentAction.ACT:
                    await self._execute_act(
                        session, state, schema, instruction, decision, record
                    )
                elif decision.action == AgentAction.PAGINATE:
                    await self._execute_paginate(
                        session, state, schema, instruction, decision, record
                    )
                elif decision.action == AgentAction.GOTO:
                    await self._execute_goto(
                        session, state, schema, instruction, decision, record
                    )
                elif decision.action == AgentAction.EXTRACT:
                    payload = await self._extract_page(
                        session,
                        state,
                        schema,
                        decision.instruction or instruction,
                    )
                    record.success = payload is not None
                    if payload is not None:
                        state.has_more = bool(payload.get("next_page_url"))
                    elif state.empty_extractions >= 2:
                        state.termination_reason = "repeated_empty_extractions"
                        break

                human, reason = await self._handle_human_wall(session)
                if human:
                    state.human_required = True
                    state.human_reason = reason
                    state.termination_reason = "human_intervention"
                    break

                if state.page_payloads:
                    state.has_more = bool(
                        state.page_payloads[-1].get("next_page_url")
                    )
                if self._should_finish(state, target, max_pages, max_steps):
                    if target > 0 and self._collected_count(
                        state.page_payloads
                    ) >= target:
                        state.termination_reason = "target_reached"
                    elif len(state.page_payloads) >= max_pages:
                        state.termination_reason = "max_pages"
                    elif state.steps_used >= max_steps:
                        state.termination_reason = "max_steps"
                    elif state.empty_extractions >= 2:
                        state.termination_reason = "repeated_empty_extractions"
                    else:
                        state.termination_reason = "page_limit"
                    break

            if not state.termination_reason:
                if state.steps_used >= max_steps:
                    state.termination_reason = "max_steps"
                elif len(state.page_payloads) >= max_pages:
                    state.termination_reason = "max_pages"
                else:
                    state.termination_reason = "loop_finished"

            result.stats["termination_reason"] = state.termination_reason
            result.stats["has_more"] = state.has_more
            self._finalise(
                result,
                schema=schema,
                page_payloads=state.page_payloads,
                visited=state.visited_urls,
                failed=state.failed_actions,
                action_log=state.action_log,
                steps=state.steps_used,
                static_seed_items=static_seed_items,
                target=target,
                max_pages=max_pages,
                max_steps=max_steps,
                termination_reason=state.termination_reason,
                has_more=state.has_more,
                started=started,
                human_required=state.human_required,
                human_reason=state.human_reason,
            )

    # ------------------------------------------------------------------
    # Action executors
    # ------------------------------------------------------------------
    async def _execute_observe(
        self,
        session: BrowserSessionManager,
        state: _BrowserRunState,
        decision: AgentDecision,
        record: AgentStepRecord,
    ) -> None:
        instruction = decision.instruction or (
            "Find the interactive controls relevant to the extraction goal, "
            "including pagination and load-more controls."
        )
        try:
            actions = await session.observe(instruction)
            state.observed_actions.extend(actions)
            record.success = bool(actions)
            record.detail = f"{len(actions)} action(s) observed"
        except Exception as exc:
            record.success = False
            record.detail = f"observe failed: {exc}"
            logger.warning("observe failed: %s", exc)

    async def _execute_act(
        self,
        session: BrowserSessionManager,
        state: _BrowserRunState,
        schema: type[BaseModel],
        instruction: str,
        decision: AgentDecision,
        record: AgentStepRecord,
    ) -> None:
        act_instruction = decision.instruction.strip()
        if not act_instruction:
            record.success = False
            record.detail = "empty act instruction"
            return
        if act_instruction in state.failed_actions:
            record.success = False
            record.detail = "skipped: identical act instruction already failed"
            return

        before_url = await session.current_url()
        try:
            act_result = await session.act(act_instruction)
            success = bool(getattr(act_result.data, "success", False))
        except Exception as exc:
            success = False
            record.detail = f"act failed: {exc}"
            logger.warning("act failed: %s", exc)

        record.success = success
        if not success:
            state.failed_actions.append(act_instruction)
            if not record.detail:
                record.detail = "Stagehand reported action failure"
            return

        await session.wait_for_settle()
        after_url = await session.current_url()
        self._add_visited(state.visited_urls, after_url)
        if after_url == before_url and self._looks_like_pagination(act_instruction):
            state.extracted_urls.discard(after_url)
        if after_url != before_url or self._looks_like_pagination(act_instruction):
            payload = await self._extract_page(
                session,
                state,
                schema,
                instruction,
                prefer_static=after_url != before_url,
            )
            if payload is not None:
                state.has_more = bool(payload.get("next_page_url"))
            elif after_url == before_url:
                state.failed_actions.append(act_instruction)
                record.success = False
                record.detail = "action succeeded but produced no new page data"

    async def _execute_paginate(
        self,
        session: BrowserSessionManager,
        state: _BrowserRunState,
        schema: type[BaseModel],
        instruction: str,
        decision: AgentDecision,
        record: AgentStepRecord,
    ) -> None:
        pagination_instruction = decision.instruction.strip() or build_pagination_prompt()
        if pagination_instruction in state.failed_actions:
            fallback = build_pagination_prompt()
            if fallback in state.failed_actions:
                record.success = False
                record.detail = "pagination already failed; no alternate instruction"
                return
            pagination_instruction = fallback
            record.instruction = pagination_instruction

        before_url = await session.current_url()
        try:
            act_result = await session.act(pagination_instruction)
            success = bool(getattr(act_result.data, "success", False))
        except Exception as exc:
            success = False
            record.detail = f"paginate failed: {exc}"
            logger.warning("paginate failed: %s", exc)

        record.success = success
        if not success:
            state.failed_actions.append(pagination_instruction)
            if not record.detail:
                record.detail = "Stagehand reported pagination failure"
            return

        await session.wait_for_settle()
        after_url = await session.current_url()
        self._add_visited(state.visited_urls, after_url)
        if after_url == before_url:
            state.extracted_urls.discard(after_url)
        payload = await self._extract_page(
            session,
            state,
            schema,
            instruction,
            prefer_static=after_url != before_url,
        )
        if payload is not None:
            state.has_more = bool(payload.get("next_page_url"))
            record.detail = "paginated and extracted next page"
        else:
            if after_url == before_url:
                state.failed_actions.append(pagination_instruction)
                record.success = False
                record.detail = "pagination did not change URL or DOM"
            else:
                record.detail = "paginated but no records extracted"

    async def _execute_goto(
        self,
        session: BrowserSessionManager,
        state: _BrowserRunState,
        schema: type[BaseModel],
        instruction: str,
        decision: AgentDecision,
        record: AgentStepRecord,
    ) -> None:
        raw_target_url = (decision.url or "").strip()
        if not raw_target_url:
            record.success = False
            record.detail = "goto requires a URL"
            return
        current_url = await session.current_url()
        target_url = urljoin(current_url, raw_target_url)
        if not self._is_allowed_navigation(current_url, target_url):
            record.success = False
            record.detail = f"blocked external navigation to {target_url}"
            state.failed_actions.append(f"goto:{target_url}")
            return
        try:
            await session.goto(target_url)
            self._add_visited(state.visited_urls, await session.current_url())
            payload = await self._extract_page(
                session, state, schema, instruction, prefer_static=True
            )
            record.success = payload is not None
            if payload is not None:
                state.has_more = bool(payload.get("next_page_url"))
                record.detail = "navigated and extracted page"
        except Exception as exc:
            record.success = False
            record.detail = f"goto failed: {exc}"
            state.failed_actions.append(f"goto:{target_url}")
            logger.warning("goto failed: %s", exc)

    # ------------------------------------------------------------------
    # Extraction
    # ------------------------------------------------------------------
    async def _extract_page(
        self,
        session: BrowserSessionManager,
        state: _BrowserRunState,
        schema: type[BaseModel],
        instruction: str,
        *,
        prefer_static: bool = False,
    ) -> dict[str, Any] | None:
        url = await session.current_url()
        dom_hash = await session.dom_hash()
        if url in state.extracted_urls or dom_hash in state.extracted_doms:
            logger.debug("Skipping already-extracted page %s", url)
            return None

        extraction_instruction = (
            f"{instruction}\n\nExtract every matching record currently visible. "
            f"Resolve relative links against {url or 'the current page URL'}. "
            "Return an empty list if no matching records are present."
        )

        payload: dict[str, Any] | None = None
        if prefer_static and url.startswith(("http://", "https://")):
            payload = await self._extract_url_static(url, schema, instruction)

        if payload is None:
            try:
                raw = await session.extract(extraction_instruction, schema)
                candidate = self._payload_to_dict(raw)
                if candidate and (
                    not self._is_list_schema(schema)
                    or items_from_payload(candidate)
                ):
                    payload = candidate
            except Exception as exc:
                logger.warning("Stagehand extract failed for %s: %s", url, exc)

        if payload is None:
            payload = await self._extract_from_snapshot(
                session, schema, instruction, url
            )

        if payload is not None:
            payload = self._resolve_payload_links(payload, url)

        state.extracted_urls.add(url)
        state.extracted_doms.add(dom_hash)
        if payload is None:
            state.empty_extractions += 1
            return None

        validated = self._validate_or_none(payload, schema)
        if validated is not None:
            payload = self._payload_to_dict(validated)

        if self._is_list_schema(schema) and not items_from_payload(payload):
            state.empty_extractions += 1
            return None

        state.page_payloads.append(payload)
        state.empty_extractions = 0
        return payload

    async def _extract_url_static(
        self,
        url: str,
        schema: type[BaseModel],
        instruction: str,
    ) -> dict[str, Any] | None:
        """Extract a newly discovered URL with the cheap static path."""
        if not self.settings.static_fetch_enabled:
            return None
        try:
            static_result = await self.static.fetch(url, schema=schema)
        except Exception as exc:
            logger.debug("Static fetch for %s failed: %s", url, exc)
            return None
        if not static_result.ok or not static_result.sufficient:
            return None
        payload, _ = await self._extract_static(
            static_result, instruction, schema
        )
        if payload is not None:
            logger.info("Static extraction succeeded for paginated URL %s", url)
        return payload

    async def _extract_from_snapshot(
        self,
        session: BrowserSessionManager,
        schema: type[BaseModel],
        instruction: str,
        url: str,
    ) -> dict[str, Any] | None:
        try:
            snapshot = await session.snapshot_text()
            page_text = (await session.page_text())[
                : self.settings.planner_text_max_chars
            ]
            prompt = build_extraction_from_snapshot_prompt(
                url=url,
                instruction=instruction,
                schema=schema,
                snapshot=snapshot,
                page_text=page_text,
            )
            json_result = await self.llm.generate_json(
                STATIC_EXTRACTION_SYSTEM_PROMPT,
                prompt,
                schema=schema,
            )
            payload = self._payload_to_dict(json_result.data)
            if payload and (
                not self._is_list_schema(schema)
                or items_from_payload(payload)
            ):
                return payload
        except Exception as exc:
            logger.warning("Snapshot extraction failed for %s: %s", url, exc)
        return None

    # ------------------------------------------------------------------
    # Planner
    # ------------------------------------------------------------------
    async def _plan(
        self,
        *,
        state: _BrowserRunState,
        schema: type[BaseModel],
        instruction: str,
        current_url: str,
        title: str,
        snapshot: str,
        page_text: str,
        target: int,
        max_pages: int,
        max_steps: int,
        static_seed_items: int,
    ) -> AgentDecision:
        safe_observed: list[dict[str, Any]] = []
        for action in state.observed_actions[-12:]:
            safe_observed.append(
                {
                    key: sanitize_text(value) if isinstance(value, str) else value
                    for key, value in action.items()
                }
            )

        prompt = build_planner_prompt(
            instruction=instruction,
            schema=schema,
            current_url=current_url,
            page_title=title,
            page_text=page_text,
            snapshot=snapshot,
            observed_actions=safe_observed,
            visited_urls=state.visited_urls,
            failed_actions=state.failed_actions,
            collected_items=self._collected_count(state.page_payloads),
            target_items=target,
            pages_extracted=len(state.page_payloads),
            max_pages=max_pages,
            remaining_steps=max(0, max_steps - state.steps_used),
            static_seed_items=static_seed_items,
        )

        try:
            json_result = await self.llm.plan(prompt=prompt, schema=AgentDecision)
            decision = json_result.data
            if isinstance(decision, dict):
                decision = AgentDecision.model_validate(decision)
            if isinstance(decision, AgentDecision):
                if (
                    decision.action in {AgentAction.ACT, AgentAction.PAGINATE}
                    and decision.instruction.strip() in state.failed_actions
                ):
                    return self._fallback_decision(
                        state,
                        target,
                        max_pages,
                        instruction,
                        reason="planner repeated a failed action",
                    )
                return decision
        except Exception as exc:
            logger.warning("Planner call failed; using deterministic fallback: %s", exc)

        return self._fallback_decision(
            state,
            target,
            max_pages,
            instruction,
            reason="planner unavailable",
        )

    def _fallback_decision(
        self,
        state: _BrowserRunState,
        target: int,
        max_pages: int,
        instruction: str,
        *,
        reason: str,
    ) -> AgentDecision:
        collected = self._collected_count(state.page_payloads)
        if target > 0 and collected >= target:
            return AgentDecision(
                action=AgentAction.FINISH,
                reason=f"{reason}; target item count reached",
                confidence=1.0,
            )
        if len(state.page_payloads) >= max_pages:
            return AgentDecision(
                action=AgentAction.FINISH,
                reason=f"{reason}; max pages reached",
                confidence=1.0,
            )
        if not state.page_payloads:
            return AgentDecision(
                action=AgentAction.EXTRACT,
                instruction=instruction,
                reason=f"{reason}; extract current page first",
                confidence=0.5,
            )

        pagination_prompt = build_pagination_prompt()
        if pagination_prompt not in state.failed_actions:
            return AgentDecision(
                action=AgentAction.PAGINATE,
                instruction=pagination_prompt,
                reason=f"{reason}; try deterministic pagination",
                confidence=0.5,
            )

        observe_prompt = (
            "Find the enabled control that advances to the next results page or "
            "loads more results. Ignore Previous and disabled controls."
        )
        if observe_prompt not in state.failed_actions:
            return AgentDecision(
                action=AgentAction.OBSERVE,
                instruction=observe_prompt,
                reason=f"{reason}; inspect pagination controls after failure",
                confidence=0.4,
            )

        return AgentDecision(
            action=AgentAction.FINISH,
            reason=f"{reason}; no safe pagination action remains",
            confidence=0.5,
        )

    # ------------------------------------------------------------------
    # Human intervention
    # ------------------------------------------------------------------
    async def _handle_human_wall(
        self, session: BrowserSessionManager
    ) -> tuple[bool, str]:
        wall, reason = await session.detect_human_wall()
        if not wall:
            return False, ""
        resolved = await session.wait_for_human(reason)
        if not resolved:
            return True, reason
        wall, reason = await session.detect_human_wall(allow_wait=False)
        return wall, reason

    # ------------------------------------------------------------------
    # Result assembly
    # ------------------------------------------------------------------
    def _finalise(
        self,
        result: ScrapeResult,
        *,
        schema: type[BaseModel],
        page_payloads: list[dict[str, Any]],
        visited: list[str],
        failed: list[str],
        action_log: list[AgentStepRecord],
        steps: int,
        static_seed_items: int,
        target: int,
        max_pages: int,
        max_steps: int,
        termination_reason: str,
        has_more: bool,
        started: float,
        human_required: bool = False,
        human_reason: str = "",
    ) -> None:
        data: dict[str, Any] | None = None
        if page_payloads:
            merged = merge_pages(
                schema=schema,
                page_payloads=page_payloads,
                pages_visited=visited,
            )
            validated = self._validate_or_none(merged, schema)
            if validated is not None:
                data = self._payload_to_dict(validated)
            else:
                data = merged

        items_count = self._collected_count(page_payloads)
        result.data = data
        result.pages_visited = list(visited)
        result.failed_actions = list(failed)
        result.steps_used = steps
        result.action_log = list(action_log)
        result.duration_seconds = round(time.monotonic() - started, 3)
        result.finished_at = _utc_now()
        result.stats.update(
            {
                "items_count": items_count,
                "pages_extracted": len(page_payloads),
                "static_seed_items": static_seed_items,
                "has_more": has_more,
                "termination_reason": termination_reason,
                "llm_usage": self.llm.usage_stats(),
            }
        )
        if self.llm.cache is not None:
            try:
                result.stats["cache"] = self.llm.cache.stats()
            except Exception:
                pass

        if human_required:
            result.status = AgentStatus.HUMAN_INTERVENTION_REQUIRED
            result.message = (
                f"Human intervention required: {human_reason}. "
                f"Live View: {result.live_view_url}"
            )
            return

        if data is None or items_count == 0:
            result.status = AgentStatus.FAILED
            result.message = result.error or "No matching data was extracted"
            return

        if target > 0 and items_count < target:
            result.status = AgentStatus.PARTIAL
            result.message = (
                f"Extracted {items_count} of {target} requested items "
                f"({termination_reason})"
            )
            return

        if termination_reason == "browser_error":
            result.status = AgentStatus.PARTIAL
            result.message = (
                f"Browser fallback failed after extracting {items_count} "
                f"item(s): {result.error}"
            )
            return

        if termination_reason == "max_steps":
            result.status = AgentStatus.PARTIAL
            result.message = (
                f"Extracted {items_count} item(s) before the {max_steps}-step "
                "limit; more data may remain"
            )
            return

        if termination_reason == "max_pages":
            if target > 0 and items_count < target:
                result.status = AgentStatus.PARTIAL
                result.message = (
                    f"Extracted {items_count} of {target} requested items after "
                    f"{max_pages} page(s)"
                )
                return
            result.status = AgentStatus.SUCCESS
            result.message = (
                f"Extracted {items_count} item(s) from {max_pages} requested "
                "page(s)"
            )
            return

        if has_more and termination_reason in {"planner_finish", "loop_finished"}:
            result.status = AgentStatus.PARTIAL
            result.message = (
                f"Extracted {items_count} item(s) but the planner finished with "
                "more pages available"
            )
            return

        result.status = AgentStatus.SUCCESS
        result.message = f"Extracted {items_count} item(s) successfully"

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _add_visited(visited: list[str], url: str | None) -> None:
        if not url:
            return
        if url not in visited:
            visited.append(url)

    @staticmethod
    def _payload_to_dict(payload: Any) -> dict[str, Any]:
        if payload is None:
            return {}
        if isinstance(payload, BaseModel):
            return payload.model_dump(mode="json")
        if isinstance(payload, dict):
            return payload
        if isinstance(payload, list):
            return {"items": payload}
        return {"value": payload}

    @staticmethod
    def _resolve_payload_links(
        payload: dict[str, Any], base_url: str
    ) -> dict[str, Any]:
        """Resolve relative product/image links in a schema payload."""
        if not base_url:
            return payload
        items = payload.get("items")
        if not isinstance(items, list):
            return payload
        for item in items:
            if not isinstance(item, dict):
                continue
            for key in ("url", "image_url", "link"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    item[key] = urljoin(base_url, value.strip())
        return payload

    @staticmethod
    def _validate_or_none(
        payload: dict[str, Any], schema: type[BaseModel]
    ) -> BaseModel | None:
        if not hasattr(schema, "model_validate"):
            return None
        try:
            return schema.model_validate(payload)
        except ValidationError:
            return None

    @staticmethod
    def _is_list_schema(schema: type[BaseModel]) -> bool:
        try:
            if hasattr(schema, "model_json_schema"):
                properties = schema.model_json_schema().get("properties", {})
            elif isinstance(schema, dict):
                properties = schema.get("properties", {})
            else:
                return False
        except Exception:
            return False
        return any(
            key in properties
            for key in ("items", "products", "results", "articles", "listings", "books")
        )

    @staticmethod
    def _collected_count(page_payloads: Sequence[dict[str, Any]]) -> int:
        items: list[dict[str, Any]] = []
        for payload in page_payloads:
            items.extend(items_from_payload(payload))
        if items:
            return len(dedupe_items(items))
        return 1 if page_payloads else 0

    def _should_finish(
        self,
        state: _BrowserRunState,
        target: int,
        max_pages: int,
        max_steps: int,
    ) -> bool:
        if state.steps_used >= max_steps:
            return True
        if len(state.page_payloads) >= max_pages:
            return True
        if target > 0 and self._collected_count(state.page_payloads) >= target:
            return True
        if state.empty_extractions >= 2:
            return True
        return False

    @staticmethod
    def _looks_like_pagination(instruction: str) -> bool:
        lowered = instruction.lower()
        return any(
            token in lowered
            for token in (
                "next page",
                "next results",
                "pagination",
                "load more",
                "show more",
                "view more",
                "page 2",
                "following page",
            )
        )

    def _is_allowed_navigation(self, current_url: str, target_url: str) -> bool:
        parsed = urlparse(target_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return False
        if self.settings.allow_external_navigation:
            return True
        current_host = urlparse(current_url).hostname or ""
        target_host = parsed.hostname or ""
        if not current_host or not target_host:
            return False
        return (
            target_host == current_host
            or target_host.endswith(f".{current_host}")
            or current_host.endswith(f".{target_host}")
        )


def _utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()
