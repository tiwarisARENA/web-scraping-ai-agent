"""OpenAI-compatible NVIDIA Nemotron 3 Ultra client.

The client provides:

* strict JSON extraction from Nemotron's reasoning output,
* exponential backoff with jitter via ``tenacity`` for 429/5xx responses,
* a local SQLite selector/action cache, and
* a Stagehand ``LLMGenerateCallback`` so ``act``, ``observe`` and ``extract``
  all run through the same Nemotron endpoint.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import openai
from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from .config import Settings
from .prompts import (
    NEMOTRON_ORCHESTRATOR_SYSTEM_PROMPT,
    STATIC_EXTRACTION_SYSTEM_PROMPT,
    build_static_extraction_prompt,
)
from .static_fetcher import sanitize_text, url_pattern

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Exceptions and value objects
# ---------------------------------------------------------------------------
class LLMError(RuntimeError):
    """Base class for LLM failures."""


class LLMParseError(LLMError):
    """Raised when a response cannot be parsed as JSON."""


class LLMValidationError(LLMError):
    """Raised when parsed JSON does not match the requested schema."""


@dataclass(slots=True)
class LLMResponse:
    text: str
    reasoning: str
    model: str
    finish_reason: str | None
    usage: dict[str, int | None] | None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    raw: Any = None


@dataclass(slots=True)
class LLMJsonResult:
    data: BaseModel | dict[str, Any] | list[Any] | Any
    payload: Any
    raw: str
    cleaned: str
    reasoning: str
    model: str
    attempts: int
    usage: dict[str, int | None] | None


# ---------------------------------------------------------------------------
# Nemotron reasoning / JSON sanitizer
# ---------------------------------------------------------------------------
_THINK_BLOCK_RE = re.compile(r"(?is)<think\b[^>]*>.*?</think\s*>")
_UNCLOSED_THINK_RE = re.compile(r"(?is)<think\b[^>]*>.*\Z")
_ALT_REASONING_RE = re.compile(
    r"(?is)<(?:reasoning|analysis|scratchpad)\b[^>]*>.*?</(?:reasoning|analysis|scratchpad)\s*>"
)
_FENCE_MARKER_RE = re.compile(r"```[a-zA-Z0-9_+\-]*\s*")
_DETAILED_THINKING_LINE_RE = re.compile(r"(?im)^\s*detailed\s+thinking\s+on\s*$")
_SMART_QUOTES = str.maketrans(
    {
        "\u201c": '"',
        "\u201d": '"',
        "\u2018": "'",
        "\u2019": "'",
        "\u00a0": " ",
    }
)


def _strip_reasoning(raw_text: str) -> tuple[str, str]:
    """Remove ``think`` and alternate reasoning blocks, returning the trace."""
    reasoning_parts: list[str] = []

    def _capture(match: re.Match[str]) -> str:
        reasoning_parts.append(match.group(0))
        return ""

    text = _THINK_BLOCK_RE.sub(_capture, raw_text)
    text = _ALT_REASONING_RE.sub(_capture, text)
    text = _UNCLOSED_THINK_RE.sub(_capture, text)
    return text, "\n".join(reasoning_parts)


def extract_reasoning(raw_text: str) -> str:
    """Return the concatenated reasoning trace from a Nemotron response."""
    return _strip_reasoning(raw_text or "")[1]


def _extract_first_json(text: str) -> str:
    """Return the first complete JSON object/array embedded in *text*."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\[{]", text):
        start = match.start()
        try:
            _, end = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        return text[start : start + end]
    return ""


def _repair_json_text(text: str) -> str:
    """Apply conservative repairs for common LLM JSON mistakes."""
    repaired = text.translate(_SMART_QUOTES)
    repaired = re.sub(r",(\s*[}\]])", r"\1", repaired)
    repaired = re.sub(r"(?m)^\s*//.*$", "", repaired)
    repaired = re.sub(r"(?s)/\*.*?\*/", "", repaired)
    return repaired.strip()


def clean_nemotron_response(raw_text: str) -> str:
    """Strip Nemotron reasoning and markdown fences, returning raw JSON text.

    The function is deliberately tolerant: it removes `` thinking...</think>``
    blocks, unclosed think blocks, alternate reasoning tags, and ``` fences.
    If a complete JSON object or array is present it is returned; otherwise the
    cleaned text is returned so the caller can raise a useful parse error.
    """
    if not raw_text:
        return ""
    text = raw_text.replace("\x00", "").strip()
    text, _ = _strip_reasoning(text)
    text = _DETAILED_THINKING_LINE_RE.sub("", text)
    text = _FENCE_MARKER_RE.sub("", text)
    text = text.replace("```", "").strip()
    text = text.translate(_SMART_QUOTES)

    candidate = _extract_first_json(text)
    if candidate:
        return _repair_json_text(candidate)

    repaired = _repair_json_text(text)
    candidate = _extract_first_json(repaired)
    return candidate or repaired


def _loads_json(text: str) -> Any:
    """Parse JSON with a small set of safe repairs."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        repaired = _repair_json_text(text)
        if repaired != text:
            return json.loads(repaired)
        raise


def _ensure_thinking_directive(system_prompt: str) -> str:
    if "detailed thinking on" in system_prompt.lower():
        return system_prompt.strip()
    return f"detailed thinking on\n\n{system_prompt.strip()}"


def _schema_text(schema: Any) -> str:
    if schema is None:
        return "{}"
    if hasattr(schema, "model_json_schema"):
        schema = schema.model_json_schema()
    elif hasattr(schema, "model_dump"):
        schema = schema.model_dump(mode="json", by_alias=True)
    return json.dumps(schema, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# SQLite action cache
# ---------------------------------------------------------------------------
class SQLiteActionCache:
    """Thread-safe SQLite cache keyed by ``(url_pattern, dom_hash, instruction)``."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        ttl_seconds: int = 604_800,
        max_entries: int = 5000,
    ) -> None:
        self.db_path = Path(db_path)
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self.db_path), check_same_thread=False, timeout=30.0
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=30000")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS action_cache (
                    url_pattern TEXT NOT NULL,
                    dom_hash TEXT NOT NULL,
                    instruction TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    value TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    hits INTEGER NOT NULL DEFAULT 0,
                    last_accessed REAL NOT NULL,
                    PRIMARY KEY (url_pattern, dom_hash, instruction)
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_action_cache_expiry "
                "ON action_cache (expires_at)"
            )
            self._conn.commit()

    # -- synchronous primitives -----------------------------------------
    def get(
        self,
        url_pattern_value: str,
        dom_hash: str,
        instruction: str,
        *,
        kind: str | None = None,
    ) -> Any | None:
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                """
                SELECT kind, value, expires_at
                FROM action_cache
                WHERE url_pattern = ? AND dom_hash = ? AND instruction = ?
                """,
                (url_pattern_value, dom_hash, instruction),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= now:
                self._conn.execute(
                    "DELETE FROM action_cache WHERE url_pattern = ? AND dom_hash = ? "
                    "AND instruction = ?",
                    (url_pattern_value, dom_hash, instruction),
                )
                self._conn.commit()
                return None
            if kind is not None and row["kind"] != kind:
                return None
            try:
                value = json.loads(row["value"])
            except json.JSONDecodeError:
                return None
            self._conn.execute(
                "UPDATE action_cache SET hits = hits + 1, last_accessed = ? "
                "WHERE url_pattern = ? AND dom_hash = ? AND instruction = ?",
                (now, url_pattern_value, dom_hash, instruction),
            )
            self._conn.commit()
            return value

    def set(
        self,
        url_pattern_value: str,
        dom_hash: str,
        instruction: str,
        value: Any,
        *,
        kind: str,
    ) -> None:
        now = time.time()
        expires_at = now + self.ttl_seconds
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO action_cache
                    (url_pattern, dom_hash, instruction, kind, value,
                     created_at, expires_at, hits, last_accessed)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(url_pattern, dom_hash, instruction) DO UPDATE SET
                    kind = excluded.kind,
                    value = excluded.value,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at,
                    last_accessed = excluded.last_accessed
                """,
                (
                    url_pattern_value,
                    dom_hash,
                    instruction,
                    kind,
                    encoded,
                    now,
                    expires_at,
                    now,
                ),
            )
            count = self._conn.execute(
                "SELECT COUNT(*) AS count FROM action_cache"
            ).fetchone()["count"]
            if count > self.max_entries:
                excess = count - self.max_entries
                self._conn.execute(
                    """
                    DELETE FROM action_cache
                    WHERE rowid IN (
                        SELECT rowid FROM action_cache
                        ORDER BY last_accessed ASC
                        LIMIT ?
                    )
                    """,
                    (excess,),
                )
            self._conn.commit()

    def purge_expired(self) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM action_cache WHERE expires_at <= ?", (time.time(),)
            )
            self._conn.commit()
            return cursor.rowcount

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM action_cache")
            self._conn.commit()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS entries, COALESCE(SUM(hits), 0) AS hits "
                "FROM action_cache"
            ).fetchone()
            expired = self._conn.execute(
                "SELECT COUNT(*) AS count FROM action_cache WHERE expires_at <= ?",
                (time.time(),),
            ).fetchone()["count"]
            return {
                "db_path": str(self.db_path),
                "entries": int(row["entries"]),
                "hits": int(row["hits"]),
                "expired": int(expired),
                "ttl_seconds": self.ttl_seconds,
                "max_entries": self.max_entries,
            }

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.commit()
            finally:
                self._conn.close()

    # -- async wrappers --------------------------------------------------
    async def aget(
        self,
        url_pattern_value: str,
        dom_hash: str,
        instruction: str,
        *,
        kind: str | None = None,
    ) -> Any | None:
        return await asyncio.to_thread(
            self.get, url_pattern_value, dom_hash, instruction, kind=kind
        )

    async def aset(
        self,
        url_pattern_value: str,
        dom_hash: str,
        instruction: str,
        value: Any,
        *,
        kind: str,
    ) -> None:
        await asyncio.to_thread(
            self.set,
            url_pattern_value,
            dom_hash,
            instruction,
            value,
            kind=kind,
        )

    async def apurge_expired(self) -> int:
        return await asyncio.to_thread(self.purge_expired)

    async def astats(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.stats)


# ---------------------------------------------------------------------------
# Nemotron client
# ---------------------------------------------------------------------------
class NemotronClient:
    """Async OpenAI-compatible client dedicated to Nemotron 3 Ultra."""

    def __init__(
        self,
        settings: Settings,
        *,
        cache: SQLiteActionCache | None = None,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self.settings = settings
        self.cache = cache
        self._owns_client = client is None

        headers: dict[str, str] = {}
        if settings.is_openrouter:
            headers["HTTP-Referer"] = settings.openrouter_site_url
            headers["X-Title"] = settings.openrouter_app_name

        self._client = client or AsyncOpenAI(
            api_key=settings.openrouter_key,
            base_url=settings.llm_base_url,
            timeout=httpx.Timeout(settings.llm_request_timeout_seconds),
            max_retries=0,
            default_headers=headers or None,
        )
        self._extra_body = self._parse_extra_body(settings.llm_extra_body_json)
        self._call_count = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._total_tokens = 0
        self._reasoning_tokens = 0

    @staticmethod
    def _parse_extra_body(raw: str | None) -> dict[str, Any] | None:
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("LLM_EXTRA_BODY_JSON is not valid JSON; ignoring it")
            return None
        return value if isinstance(value, dict) else None

    # -- retry helpers ---------------------------------------------------
    @staticmethod
    def _is_retryable(exc: BaseException) -> bool:
        if isinstance(
            exc,
            (
                openai.RateLimitError,
                openai.APITimeoutError,
                openai.APIConnectionError,
                openai.InternalServerError,
                httpx.TransportError,
                httpx.TimeoutException,
            ),
        ):
            return True
        if isinstance(exc, openai.APIStatusError):
            return exc.status_code == 429 or exc.status_code >= 500
        return False

    def _before_sleep(self, state: RetryCallState) -> None:
        exc = state.outcome.exception() if state.outcome else None
        logger.warning(
            "Nemotron request failed (attempt %s/%s): %s. Retrying in %.2fs",
            state.attempt_number,
            self.settings.llm_max_retries + 1,
            exc,
            state.next_action.sleep if state.next_action else 0.0,
        )

    # -- low-level chat --------------------------------------------------
    async def _chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        stop_sequences: list[str] | None = None,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self.settings.llm_model_name,
            "messages": list(messages),
            "temperature": (
                self.settings.llm_temperature
                if temperature is None
                else max(0.0, min(2.0, temperature))
            ),
            "max_tokens": max_tokens or self.settings.llm_max_tokens,
        }
        if response_format is not None:
            kwargs["response_format"] = response_format
        if tools:
            kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        if stop_sequences:
            kwargs["stop"] = stop_sequences
        if self._extra_body:
            kwargs["extra_body"] = self._extra_body

        async for attempt in AsyncRetrying(
            retry=retry_if_exception(self._is_retryable),
            stop=stop_after_attempt(self.settings.llm_max_retries + 1),
            wait=wait_exponential_jitter(
                initial=self.settings.llm_retry_initial_seconds,
                max=self.settings.llm_retry_max_seconds,
                exp_base=2,
                jitter=self.settings.llm_retry_initial_seconds,
            ),
            before_sleep=self._before_sleep,
            reraise=True,
        ):
            with attempt:
                completion = await self._client.chat.completions.create(**kwargs)
                return self._parse_completion(completion)

        raise LLMError("Nemotron request failed after retries")  # pragma: no cover

    def _parse_completion(self, completion: Any) -> LLMResponse:
        if not completion.choices:
            raise LLMError("Nemotron returned no choices")
        choice = completion.choices[0]
        message = choice.message
        content = message.content or ""
        if isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if isinstance(part, dict):
                    parts.append(str(part.get("text", "")))
                else:
                    parts.append(str(getattr(part, "text", part)))
            content = "".join(parts)

        reasoning = (
            getattr(message, "reasoning", None)
            or getattr(message, "reasoning_content", None)
            or ""
        )
        if not reasoning:
            details = getattr(message, "reasoning_details", None)
            if isinstance(details, list):
                reasoning = "\n".join(
                    str(item.get("text", item)) if isinstance(item, dict) else str(item)
                    for item in details
                )

        tool_calls: list[dict[str, Any]] = []
        for call in getattr(message, "tool_calls", None) or []:
            function = getattr(call, "function", None)
            tool_calls.append(
                {
                    "id": getattr(call, "id", ""),
                    "name": getattr(function, "name", ""),
                    "arguments": getattr(function, "arguments", "") or "{}",
                }
            )

        usage = self._usage_dict(getattr(completion, "usage", None))
        if usage:
            self._call_count += 1
            self._input_tokens += int(usage.get("input_tokens") or 0)
            self._output_tokens += int(usage.get("output_tokens") or 0)
            self._total_tokens += int(usage.get("total_tokens") or 0)
            self._reasoning_tokens += int(usage.get("reasoning_tokens") or 0)

        return LLMResponse(
            text=str(content),
            reasoning=str(reasoning),
            model=str(getattr(completion, "model", self.settings.llm_model_name)),
            finish_reason=getattr(choice, "finish_reason", None),
            usage=usage,
            tool_calls=tool_calls,
            raw=completion,
        )

    @staticmethod
    def _usage_dict(usage: Any) -> dict[str, int | None] | None:
        if usage is None:
            return None
        prompt = getattr(usage, "prompt_tokens", None)
        completion = getattr(usage, "completion_tokens", None)
        total = getattr(usage, "total_tokens", None)
        prompt_details = getattr(usage, "prompt_tokens_details", None)
        completion_details = getattr(usage, "completion_tokens_details", None)
        cached = getattr(prompt_details, "cached_tokens", None) if prompt_details else None
        reasoning = (
            getattr(completion_details, "reasoning_tokens", None)
            if completion_details
            else None
        )
        if prompt is None or completion is None or total is None:
            return None
        return {
            "input_tokens": int(prompt),
            "output_tokens": int(completion),
            "total_tokens": int(total),
            "cached_input_tokens": int(cached) if cached is not None else None,
            "reasoning_tokens": int(reasoning) if reasoning is not None else None,
        }

    # -- public text / JSON APIs ----------------------------------------
    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        return await self._chat(
            [
                {
                    "role": "system",
                    "content": _ensure_thinking_directive(system_prompt),
                },
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
        )

    async def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        schema: type[BaseModel] | dict[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMJsonResult:
        """Generate, sanitize, parse, and validate a JSON response."""
        schema_dict = schema.model_json_schema() if hasattr(schema, "model_json_schema") else schema
        schema_name = (
            getattr(schema, "__name__", "response") if schema is not None else "response"
        )
        system = _ensure_thinking_directive(system_prompt)
        if schema_dict:
            system += (
                "\n\n### Required JSON Schema\n"
                "Return exactly one JSON value that validates against this schema. "
                "Do not wrap it in markdown fences.\n"
                f"{_schema_text(schema_dict)}"
            )

        def validator(payload: Any) -> Any:
            if schema is None:
                return payload
            if hasattr(schema, "model_validate"):
                return schema.model_validate(payload)  # type: ignore[union-attr]
            return payload

        messages = [{"role": "user", "content": user_prompt}]
        payload, cleaned, response, attempts, data = await self._generate_json_payload(
            messages=messages,
            system_prompt=system,
            schema_dict=schema_dict or {},
            schema_name=schema_name,
            validator=validator,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return LLMJsonResult(
            data=data,
            payload=payload,
            raw=response.text,
            cleaned=cleaned,
            reasoning=response.reasoning,
            model=response.model,
            attempts=attempts,
            usage=response.usage,
        )

    async def _generate_json_payload(
        self,
        *,
        messages: list[dict[str, Any]],
        system_prompt: str,
        schema_dict: Mapping[str, Any],
        schema_name: str,
        validator: Callable[[Any], Any] | None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> tuple[Any, str, LLMResponse, int, Any]:
        convo: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            *messages,
        ]
        repairs = self.settings.llm_json_repair_attempts
        last_error: Exception | None = None

        for attempt in range(repairs + 1):
            try:
                response = await self._chat(
                    convo,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format={"type": "json_object"},
                )
            except openai.BadRequestError as exc:
                message = str(exc).lower()
                if "response_format" in message or "json" in message:
                    logger.warning(
                        "Provider rejected response_format=json_object; retrying without it"
                    )
                    response = await self._chat(
                        convo,
                        temperature=temperature,
                        max_tokens=max_tokens,
                    )
                else:
                    raise

            cleaned = clean_nemotron_response(response.text)
            try:
                payload = _loads_json(cleaned)
            except Exception as exc:
                last_error = exc
                if attempt >= repairs:
                    raise LLMParseError(
                        f"Nemotron did not return valid JSON after {attempt + 1} attempt(s): {exc}"
                    ) from exc
                convo.extend(
                    [
                        {"role": "assistant", "content": response.text},
                        {
                            "role": "user",
                            "content": (
                                f"Your previous response was not valid JSON ({exc}). "
                                "Return ONLY one raw JSON value, with no markdown "
                                "fences and no prose, matching this schema:\n"
                                f"{_schema_text(schema_dict)}"
                            ),
                        },
                    ]
                )
                continue

            try:
                data = validator(payload) if validator is not None else payload
            except ValidationError as exc:
                last_error = exc
                if attempt >= repairs:
                    raise LLMValidationError(
                        f"JSON did not match {schema_name} after {attempt + 1} attempt(s): {exc}"
                    ) from exc
                convo.extend(
                    [
                        {"role": "assistant", "content": response.text},
                        {
                            "role": "user",
                            "content": (
                                "Your previous JSON failed schema validation:\n"
                                f"{exc}\n\nReturn a corrected raw JSON value only. "
                                f"Schema:\n{_schema_text(schema_dict)}"
                            ),
                        },
                    ]
                )
                continue

            return payload, cleaned, response, attempt + 1, data

        raise LLMValidationError(f"Unable to produce valid JSON: {last_error}")

    # -- convenience wrappers -------------------------------------------
    async def extract_static(
        self,
        *,
        url: str,
        instruction: str,
        schema: type[BaseModel],
        markdown: str,
        page_title: str | None = None,
    ) -> LLMJsonResult:
        prompt = build_static_extraction_prompt(
            url=url,
            instruction=instruction,
            schema=schema,
            markdown=markdown,
            page_title=page_title,
        )
        return await self.generate_json(
            STATIC_EXTRACTION_SYSTEM_PROMPT,
            prompt,
            schema=schema,
        )

    async def plan(
        self,
        *,
        prompt: str,
        schema: type[BaseModel],
    ) -> LLMJsonResult:
        return await self.generate_json(
            NEMOTRON_ORCHESTRATOR_SYSTEM_PROMPT,
            prompt,
            schema=schema,
        )

    # -- Stagehand custom LLM callback ---------------------------------
    async def stagehand_generate(self, params: Any) -> Any:
        """Stagehand ``LLMGenerateCallback`` implementation.

        All Stagehand primitives (``act``, ``observe``, ``extract``) call this
        callback in-process, so inference never leaves for OpenAI/Anthropic.
        """
        from stagehand import (  # lazy import keeps static modules testable
            LLMMessageGenerateResult,
            LLMStructuredGenerateResult,
        )

        response_format = getattr(params, "response_format", None)
        is_structured = (
            response_format is not None
            and getattr(response_format, "type", None) == "json_schema"
        )
        if is_structured:
            return await self._stagehand_structured(
                params, LLMStructuredGenerateResult
            )
        return await self._stagehand_message(params, LLMMessageGenerateResult)

    def _stagehand_system_prompt(
        self,
        system_prompt: str | None,
        schema_dict: Mapping[str, Any],
        schema_name: str,
    ) -> str:
        prefix = self.settings.stagehand_system_prompt_prefix()
        parts = [prefix]
        if system_prompt:
            parts.append(system_prompt.strip())
        if schema_dict:
            parts.append(
                f"### Response schema ({schema_name})\n"
                "Return only one raw JSON value matching this schema:\n"
                f"{_schema_text(schema_dict)}"
            )
        return "\n\n".join(parts)

    async def _stagehand_structured(
        self,
        params: Any,
        result_cls: type[BaseModel],
    ) -> Any:
        response_format = params.response_format
        schema_model = getattr(response_format, "schema_", None)
        if hasattr(schema_model, "model_dump"):
            schema_dict = schema_model.model_dump(mode="json", by_alias=True)
        elif isinstance(schema_model, Mapping):
            schema_dict = dict(schema_model)
        else:
            schema_dict = {}
        if not isinstance(schema_dict, Mapping):
            schema_dict = {}
        schema_name = str(getattr(response_format, "name", "stagehand_response"))
        system = self._stagehand_system_prompt(
            getattr(params, "system_prompt", None), schema_dict, schema_name
        )
        messages = self._convert_stagehand_messages(params.messages)
        payload, cleaned, response, attempts, _ = await self._generate_json_payload(
            messages=messages,
            system_prompt=system,
            schema_dict=schema_dict,
            schema_name=schema_name,
            validator=None,
            temperature=getattr(params, "temperature", None),
            max_tokens=self.settings.llm_max_tokens,
        )
        logger.debug(
            "Stagehand structured generation succeeded in %s attempt(s)", attempts
        )
        return result_cls.model_validate(
            {
                "role": "assistant",
                "content": {"type": "text", "text": cleaned},
                "stop_reason": response.finish_reason,
                "usage": response.usage,
                "output_format": "json_schema",
                "structured_content": payload,
            }
        )

    async def _stagehand_message(
        self,
        params: Any,
        result_cls: type[BaseModel],
    ) -> Any:
        messages = self._convert_stagehand_messages(params.messages)
        tools = self._convert_tools(getattr(params, "tools", None))
        tool_choice = self._convert_tool_choice(getattr(params, "tool_choice", None))
        response = await self._chat(
            [
                {
                    "role": "system",
                    "content": _ensure_thinking_directive(
                        getattr(params, "system_prompt", None)
                        or self.settings.stagehand_system_prompt_prefix()
                    ),
                },
                *messages,
            ],
            temperature=getattr(params, "temperature", None),
            max_tokens=self.settings.llm_max_tokens,
            tools=tools,
            tool_choice=tool_choice,
            stop_sequences=getattr(params, "stop_sequences", None),
        )

        content_blocks: list[dict[str, Any]] = []
        if response.text:
            content_blocks.append({"type": "text", "text": response.text})
        for call in response.tool_calls:
            try:
                arguments = json.loads(call.get("arguments") or "{}")
            except json.JSONDecodeError:
                arguments = {"raw": call.get("arguments")}
            content_blocks.append(
                {
                    "type": "tool_use",
                    "id": call.get("id") or f"tool_{len(content_blocks)}",
                    "name": call.get("name") or "tool",
                    "input": arguments,
                }
            )
        if not content_blocks:
            content_blocks.append({"type": "text", "text": ""})

        return result_cls.model_validate(
            {
                "role": "assistant",
                "content": content_blocks,
                "stop_reason": response.finish_reason,
                "usage": response.usage,
                "output_format": "text",
            }
        )

    def _convert_stagehand_messages(
        self, messages: Sequence[Any]
    ) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        for message in messages:
            role = getattr(message, "role", "user")
            role_value = getattr(role, "value", role)
            content = getattr(message, "content", "")
            blocks = content if isinstance(content, list) else [content]
            text_parts: list[str] = []
            image_parts: list[dict[str, Any]] = []
            tool_calls: list[dict[str, Any]] = []
            tool_results: list[dict[str, Any]] = []

            for block in blocks:
                root = getattr(block, "root", block)
                if isinstance(root, Mapping):
                    block_type = root.get("type")
                    getter = root.get
                else:
                    block_type = getattr(root, "type", None)
                    getter = lambda key, default=None, _root=root: getattr(
                        _root, key, default
                    )

                if block_type == "text":
                    text = str(getter("text", ""))
                    if role_value == "user":
                        text = sanitize_text(text)
                    if text:
                        text_parts.append(text)
                elif block_type == "image":
                    data = str(getter("data", ""))
                    mime_type = str(getter("mime_type", "image/png"))
                    if data:
                        image_parts.append(
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:{mime_type};base64,{data}"
                                },
                            }
                        )
                elif block_type == "tool_use":
                    arguments = getter("input", {})
                    tool_calls.append(
                        {
                            "id": str(getter("id", "")),
                            "type": "function",
                            "function": {
                                "name": str(getter("name", "")),
                                "arguments": json.dumps(
                                    arguments, ensure_ascii=False
                                ),
                            },
                        }
                    )
                elif block_type == "tool_result":
                    result_content = getter("content", [])
                    if isinstance(result_content, list):
                        pieces: list[str] = []
                        for item in result_content:
                            inner = getattr(item, "root", item)
                            if getattr(inner, "type", None) == "text":
                                pieces.append(str(getattr(inner, "text", "")))
                            elif isinstance(inner, dict) and inner.get("type") == "text":
                                pieces.append(str(inner.get("text", "")))
                        result_text = "\n".join(pieces)
                    else:
                        result_text = str(result_content)
                    tool_results.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(getter("tool_use_id", "")),
                            "content": result_text,
                        }
                    )

            if role_value == "assistant":
                assistant: dict[str, Any] = {"role": "assistant"}
                if text_parts:
                    assistant["content"] = "\n".join(text_parts)
                else:
                    assistant["content"] = None
                if tool_calls:
                    assistant["tool_calls"] = tool_calls
                converted.append(assistant)
                converted.extend(tool_results)
            else:
                converted.extend(tool_results)
                if image_parts or len(text_parts) > 1:
                    parts: list[dict[str, Any]] = []
                    if text_parts:
                        parts.append(
                            {"type": "text", "text": "\n".join(text_parts)}
                        )
                    parts.extend(image_parts)
                    converted.append({"role": "user", "content": parts})
                elif text_parts:
                    converted.append(
                        {"role": "user", "content": text_parts[0]}
                    )
                elif image_parts:
                    converted.append({"role": "user", "content": image_parts})
        return converted

    def _convert_tools(self, tools: Sequence[Any] | None) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        for tool in tools or []:
            input_schema = getattr(tool, "input_schema", None)
            if input_schema is None:
                continue
            try:
                parameters = input_schema.model_dump(
                    by_alias=True, exclude_none=True
                )
            except Exception:
                parameters = {"type": "object", "properties": {}}
            parameters.pop("$schema", None)
            converted.append(
                {
                    "type": "function",
                    "function": {
                        "name": str(getattr(tool, "name", "tool")),
                        "description": str(getattr(tool, "description", "") or ""),
                        "parameters": parameters,
                    },
                }
            )
        return converted

    @staticmethod
    def _convert_tool_choice(tool_choice: Any) -> str | dict[str, Any] | None:
        if tool_choice is None:
            return None
        mode = getattr(tool_choice, "mode", tool_choice)
        mode_value = getattr(mode, "value", mode)
        if mode_value in {"auto", "required", "none"}:
            return str(mode_value)
        return None

    # -- lifecycle / stats ----------------------------------------------
    async def close(self) -> None:
        if self._owns_client:
            await self._client.close()

    def usage_stats(self) -> dict[str, Any]:
        return {
            "llm_calls": self._call_count,
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
            "total_tokens": self._total_tokens,
            "reasoning_tokens": self._reasoning_tokens,
            "model": self.settings.llm_model_name,
            "base_url": self.settings.llm_base_url,
        }

    # -- cache helpers ---------------------------------------------------
    async def cache_get(
        self,
        url: str,
        dom_hash: str,
        instruction: str,
        *,
        kind: str | None = None,
    ) -> Any | None:
        if self.cache is None or not self.settings.cache_enabled:
            return None
        return await self.cache.aget(
            url_pattern(url), dom_hash, instruction, kind=kind
        )

    async def cache_set(
        self,
        url: str,
        dom_hash: str,
        instruction: str,
        value: Any,
        *,
        kind: str,
    ) -> None:
        if self.cache is None or not self.settings.cache_enabled:
            return
        await self.cache.aset(
            url_pattern(url), dom_hash, instruction, value, kind=kind
        )
