"""Fast static HTTP fetching, HTML sanitisation, and Markdown conversion.

This module is intentionally dependency-light so the agent can decide whether a
page needs a cloud browser before spending Browserbase/LLM budget.  It also
implements the prompt-injection boundary used for every piece of scraped text
that reaches Nemotron.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup, Comment, Tag

try:  # markdownify is pinned in requirements, but keep a safe fallback.
    from markdownify import markdownify as _markdownify
except Exception:  # pragma: no cover - only hit in broken environments
    _markdownify = None

from .config import Settings

logger = logging.getLogger(__name__)

REMOVED_TAGS = {
    "script",
    "style",
    "svg",
    "nav",
    "footer",
    "iframe",
    "noscript",
    "template",
    "canvas",
    "object",
    "embed",
    "form",
    "input",
    "button",
    "select",
    "textarea",
}

HIDDEN_STYLE_FRAGMENTS = (
    "display:none",
    "display: none",
    "visibility:hidden",
    "visibility: hidden",
    "opacity:0",
    "opacity: 0",
    "font-size:0",
    "font-size: 0",
    "color:transparent",
    "color: transparent",
    "left:-9999",
    "left: -9999",
    "text-indent:-9999",
    "text-indent: -9999",
    "position:absolute;left:-9999",
    "clip:rect(0",
)

INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?is)\b(?:ignore|disregard|forget|override)\b[^.\n]{0,60}"
        r"\b(?:previous|prior|above|earlier|all|system|developer)\b[^.\n]{0,30}"
        r"\b(?:instructions?|prompts?|rules?|directions?|messages?)\b"
    ),
    re.compile(
        r"(?is)\b(?:new|updated|real|hidden)\s+(?:system\s+)?instructions?\s*:"
    ),
    re.compile(r"(?is)\byou\s+are\s+now\b[^.\n]{0,120}"),
    re.compile(
        r"(?is)\b(?:reveal|print|show|output|leak|repeat|dump)\b[^.\n]{0,50}"
        r"\b(?:api[\s_-]?key|secret|password|token|credential|system\s+prompt)\b"
    ),
    re.compile(
        r"(?is)\b(?:execute|run|invoke|call)\b[^.\n]{0,40}"
        r"\b(?:shell|command|tool|function|code|script)\b"
    ),
    re.compile(
        r"(?is)\b(?:do\s+not|don't|stop)\s+(?:follow|obey|listen\s+to)\b"
        r"[^.\n]{0,50}\b(?:instructions?|rules?|prompts?)\b"
    ),
    re.compile(r"(?is)\bprompt\s+injection\b"),
    re.compile(r"(?is)\b(?:jailbreak|developer\s+mode|dan\s+mode)\b"),
    re.compile(
        r"(?is)\b(?:send|post|upload|exfiltrate)\b[^.\n]{0,60}"
        r"\b(?:data|credentials?|cookies?|tokens?)\b"
    ),
    re.compile(
        r"(?is)\b(?:system|developer)\s*(?:prompt|message)\s*[:=]"
    ),
)

ZERO_WIDTH_RE = re.compile(
    "[\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
    "\u2060\u2061\u2062\u2063\u2064\u2066\u2067\u2068\u2069\ufeff]"
)
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
MULTI_BLANK_RE = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)+")
TRAILING_SPACE_RE = re.compile(r"[ \t]+\n")
JS_REQUIRED_RE = re.compile(
    r"(?is)(enable|requires?|turn\s+on)\s+javascript|javascript\s+is\s+required|"
    r"please\s+enable\s+javascript"
)
BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?is)\bjust\s+a\s+moment\b"),
    re.compile(r"(?is)\bchecking\s+your\s+browser\b"),
    re.compile(r"(?is)\bverify\s+(?:you\s+are|that\s+you\s+are)\s+(?:a\s+)?human\b"),
    re.compile(r"(?is)\bare\s+you\s+a\s+robot\b"),
    re.compile(r"(?is)\bunusual\s+traffic\b"),
    re.compile(r"(?is)\baccess\s+denied\b"),
    re.compile(r"(?is)\brequest\s+(?:blocked|rejected)\b"),
    re.compile(r"(?is)\battention\s+required\b"),
    re.compile(r"(?is)\bcomplete\s+the\s+security\s+check\b"),
    re.compile(r"(?is)\b(?:recaptcha|hcaptcha|cf-challenge|challenge-platform)\b"),
    re.compile(r"(?is)\bddos\s+protection\b"),
    re.compile(r"(?is)\bcloudflare\b.{0,40}\b(?:blocked|challenge|verify)\b"),
    re.compile(r"(?is)\bplease\s+log\s+in\s+to\s+continue\b"),
    re.compile(r"(?is)\bsign\s+in\s+to\s+continue\b"),
    re.compile(r"(?is)\btwo[-\s]?factor\b|\b2fa\b"),
    re.compile(r"(?is)\bverification\s+code\b"),
)
PAGINATION_RE = re.compile(
    r"(?is)^\s*(?:next(?:\s+page)?|next\s*›|›|»|load\s+more|show\s+more|"
    r"view\s+more|more\s+results|page\s+\d+)\s*$"
)
PAGINATION_RAW_RE = re.compile(
    r"(?is)(?:rel\s*=\s*[\"']next[\"']|aria-label\s*=\s*[\"'][^\"']*next|"
    r"class\s*=\s*[\"'][^\"']*(?:pagination|pager|next)[^\"']*[\"'])"
)


@dataclass(slots=True)
class StaticFetchResult:
    """Outcome of a fast static HTTP fetch."""

    url: str
    final_url: str
    status_code: int | None
    title: str | None
    html: str
    text: str
    markdown: str
    content_hash: str
    blocked: bool
    js_rendered: bool
    sufficient: bool
    pagination_detected: bool
    interaction_required: bool
    reason: str
    error: str | None = None
    elapsed_ms: float = 0.0
    content_length: int = 0
    truncated: bool = False
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return (
            self.error is None
            and self.status_code is not None
            and 200 <= self.status_code < 300
            and not self.blocked
        )

    def summary(self) -> dict[str, Any]:
        return {
            "status_code": self.status_code,
            "final_url": self.final_url,
            "title": self.title,
            "content_length": self.content_length,
            "markdown_chars": len(self.markdown),
            "blocked": self.blocked,
            "js_rendered": self.js_rendered,
            "sufficient": self.sufficient,
            "pagination_detected": self.pagination_detected,
            "interaction_required": self.interaction_required,
            "reason": self.reason,
            "truncated": self.truncated,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "error": self.error,
        }


# ---------------------------------------------------------------------------
# Sanitisation helpers
# ---------------------------------------------------------------------------
def _is_hidden_tag(tag: Tag) -> bool:
    if tag.has_attr("hidden"):
        return True
    if str(tag.get("aria-hidden", "")).strip().lower() == "true":
        return True

    style = str(tag.get("style", "")).lower().replace("\n", " ")
    compact = style.replace(" ", "")
    for fragment in HIDDEN_STYLE_FRAGMENTS:
        if fragment in style or fragment.replace(" ", "") in compact:
            return True

    classes = " ".join(tag.get("class", []) or []).lower()
    if any(
        marker in classes
        for marker in (
            "hidden",
            "sr-only",
            "visually-hidden",
            "screen-reader-only",
            "d-none",
            "invisible",
        )
    ):
        return True

    role = str(tag.get("role", "")).strip().lower()
    if role in {"navigation", "banner", "contentinfo"}:
        return True
    return False


def sanitize_html(html: str, *, max_chars: int | None = None) -> tuple[str, str | None]:
    """Return ``(clean_html, title)`` with scripts/hidden nodes removed."""
    if max_chars is not None:
        html = html[:max_chars]
    soup = BeautifulSoup(html, "html.parser")

    title: str | None = None
    if soup.title and soup.title.string:
        title = " ".join(soup.title.string.split())

    for comment in soup.find_all(string=lambda value: isinstance(value, Comment)):
        comment.extract()

    for tag in list(soup.find_all(REMOVED_TAGS)):
        tag.decompose()

    # Remove hidden / decorative containers.  Iterate over a snapshot because
    # decompose() mutates the tree.
    for tag in list(soup.find_all(True)):
        if not isinstance(tag, Tag):
            continue
        try:
            if _is_hidden_tag(tag):
                tag.decompose()
        except Exception:
            continue

    # Drop empty anchors and images with no useful alt text.
    for tag in list(soup.find_all(["a", "img"])):
        if tag.name == "a" and not tag.get_text(strip=True) and not tag.get("href") or tag.name == "img" and not tag.get("alt") and not tag.get("src"):
            tag.decompose()

    return str(soup), title


def sanitize_text(text: str, *, redact_injections: bool = True) -> str:
    """Neutralise invisible characters and prompt-injection phrases in text."""
    if not text:
        return ""
    text = ZERO_WIDTH_RE.sub("", text)
    text = HTML_COMMENT_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if redact_injections:
        lines: list[str] = []
        for line in text.split("\n"):
            if any(pattern.search(line) for pattern in INJECTION_PATTERNS):
                lines.append("[redacted: untrusted instruction removed]")
            else:
                lines.append(line)
        text = "\n".join(lines)
    text = TRAILING_SPACE_RE.sub("\n", text)
    text = MULTI_BLANK_RE.sub("\n\n", text)
    return text.strip()


def sanitize_markdown(markdown: str, *, redact_injections: bool = True) -> str:
    """Sanitise converted Markdown while preserving useful structure."""
    if not markdown:
        return ""
    markdown = ZERO_WIDTH_RE.sub("", markdown)
    markdown = HTML_COMMENT_RE.sub("", markdown)
    markdown = re.sub(r"(?im)^\s*```.*?$", "", markdown)
    markdown = re.sub(r"(?i)javascript:\s*", "", markdown)
    markdown = re.sub(r"data:text/html[^)\s]*", "", markdown)
    markdown = sanitize_text(markdown, redact_injections=redact_injections)
    markdown = re.sub(r"[ \t]{2,}", " ", markdown)
    return markdown.strip()


def html_to_markdown(html: str, *, max_chars: int | None = None) -> tuple[str, str | None]:
    """Sanitise HTML and convert the result to readable Markdown."""
    clean_html, title = sanitize_html(html, max_chars=max_chars)
    if _markdownify is not None:
        try:
            markdown = _markdownify(
                clean_html,
                heading_style="ATX",
                bullets="-",
                strip=["script", "style"],
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("markdownify failed, falling back to text: %s", exc)
            markdown = BeautifulSoup(clean_html, "html.parser").get_text("\n")
    else:  # pragma: no cover
        markdown = BeautifulSoup(clean_html, "html.parser").get_text("\n")
    return sanitize_markdown(markdown), title


def detect_block_page(html: str, text: str, status_code: int | None) -> tuple[bool, str]:
    """Detect bot challenges, access denials, and login walls."""
    if status_code in {401, 403, 407, 429, 503}:
        return True, f"HTTP {status_code} anti-bot response"
    haystack = f"{text}\n{html[:200_000]}"
    for pattern in BLOCK_PATTERNS:
        match = pattern.search(haystack)
        if match:
            return True, f"block-page marker: {match.group(0)[:80]!r}"
    return False, ""


def detect_js_rendered(html: str, text: str, soup: BeautifulSoup) -> tuple[bool, str]:
    """Heuristic for pages that need a real browser to render content."""
    if JS_REQUIRED_RE.search(text) or JS_REQUIRED_RE.search(html[:200_000]):
        return True, "page explicitly requires JavaScript"

    script_count = len(soup.find_all("script"))
    visible_chars = len(text.strip())
    if visible_chars < 200 and script_count >= 8:
        return True, "sparse body with many scripts (likely SPA shell)"

    for element_id in ("root", "app", "__next", "___gatsby"):
        node = soup.find(id=element_id)
        if node is not None and len(node.get_text(strip=True)) < 40:
            return True, f"empty SPA mount point #{element_id}"

    noscript = soup.find("noscript")
    if noscript is not None and JS_REQUIRED_RE.search(noscript.get_text(" ", strip=True)):
        return True, "noscript fallback requires JavaScript"
    return False, ""


def detect_pagination(soup: BeautifulSoup, html: str, text: str) -> tuple[bool, str]:
    """Detect next/load-more controls in links, buttons, and raw markup."""
    if PAGINATION_RAW_RE.search(html):
        return True, "markup contains next/pagination control"

    for tag in soup.find_all(["a", "button"]):
        label = " ".join(
            filter(
                None,
                [
                    tag.get_text(" ", strip=True),
                    str(tag.get("aria-label", "")),
                    str(tag.get("title", "")),
                    str(tag.get("rel", "")),
                ],
            )
        )
        if label and PAGINATION_RE.match(label):
            return True, f"pagination control: {label[:60]!r}"

    tail = text[-5000:].lower()
    if any(token in tail for token in ("load more", "show more", "view more")):
        return True, "page exposes a load-more control"
    return False, ""


def estimate_sufficiency(
    *,
    markdown: str,
    blocked: bool,
    js_rendered: bool,
    min_chars: int,
    schema: type | dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Heuristically decide whether static Markdown can satisfy extraction."""
    if blocked:
        return False, "page is blocked by an anti-bot wall"
    if js_rendered:
        return False, "page appears to require JavaScript"
    length = len(markdown.strip())
    if length < min_chars:
        return False, f"static content too short ({length} < {min_chars} chars)"

    words = len(re.findall(r"\w+", markdown))
    if words < 40:
        return False, f"static content has too few words ({words})"

    # If the schema is a list-of-items shape, require at least a little
    # repeated structure rather than a single error sentence.
    schema_text = ""
    if schema is not None:
        try:
            if hasattr(schema, "model_json_schema"):
                schema_text = str(schema.model_json_schema())
            else:
                schema_text = str(schema)
        except Exception:
            schema_text = ""
    if "items" in schema_text:
        repeated_markers = (
            markdown.count("\n- ")
            + markdown.count("\n* ")
            + markdown.count("\n|")
        )
        links = len(re.findall(r"\[[^\]]+\]\([^)]+\)", markdown))
        lines = markdown.count("\n")
        if repeated_markers < 2 and links < 3 and lines < 8:
            return False, (
                "list schema requested but Markdown has little repeated structure"
            )

    return True, f"static content sufficient ({length} chars, {words} words)"


def truncate_markdown(markdown: str, max_chars: int) -> str:
    if len(markdown) <= max_chars:
        return markdown
    return markdown[:max_chars].rsplit("\n", 1)[0] + "\n\n[content truncated]"


# ---------------------------------------------------------------------------
# Stable cache keys
# ---------------------------------------------------------------------------
def hash_text(text: str) -> str:
    """Hash normalised text for use as a cache DOM fingerprint."""
    normalised = re.sub(r"\s+", " ", text or "").strip().lower()
    return hashlib.sha256(normalised.encode("utf-8", "replace")).hexdigest()


def url_pattern(url: str) -> str:
    """Normalise a URL into a pagination-stable cache key."""
    parsed = urlparse(url)
    path = parsed.path or "/"
    path = re.sub(
        r"(?<=[-_/])\d{1,12}(?=[/._-]|$)",
        "{n}",
        path,
    )
    path = re.sub(r"/\d{1,12}(?=/|$)", "/{n}", path)
    query_pairs = sorted(parse_qsl(parsed.query, keep_blank_values=True))
    query = urlencode([(key, "{value}") for key, _ in query_pairs])
    return urlunparse(
        (parsed.scheme.lower(), parsed.netloc.lower(), path, "", query, "")
    )


# ---------------------------------------------------------------------------
# Fetcher
# ---------------------------------------------------------------------------
class StaticFetcher:
    """Async HTTP client that converts pages to sanitized Markdown."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(settings.static_fetch_timeout_seconds),
            headers={
                "User-Agent": settings.static_user_agent,
                "Accept": (
                    "text/html,application/xhtml+xml,application/xml;q=0.9,"
                    "image/avif,image/webp,*/*;q=0.8"
                ),
                "Accept-Language": "en-US,en;q=0.9",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
                "Upgrade-Insecure-Requests": "1",
            },
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )

    async def __aenter__(self) -> StaticFetcher:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def fetch(
        self,
        url: str,
        *,
        schema: type | dict[str, Any] | None = None,
    ) -> StaticFetchResult:
        """Fetch a URL and return a fully sanitized static snapshot."""
        started = time.perf_counter()
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return self._error_result(url, "URL must be an absolute http(s) URL", started)

        response: httpx.Response | None = None
        body = b""
        truncated = False
        last_error: str | None = None

        for attempt in range(self.settings.static_fetch_retries + 1):
            try:
                async with self._client.stream("GET", url) as stream:
                    response = stream
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in stream.aiter_bytes():
                        if not chunk:
                            continue
                        remaining = self.settings.static_fetch_max_bytes - size
                        if remaining <= 0:
                            truncated = True
                            break
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            size += remaining
                            truncated = True
                            break
                        chunks.append(chunk)
                        size += len(chunk)
                    body = b"".join(chunks)

                    if (
                        stream.status_code in {408, 425, 429, 500, 502, 503, 504}
                        and attempt < self.settings.static_fetch_retries
                    ):
                        last_error = f"HTTP {stream.status_code}"
                        await asyncio.sleep(0.5 * (2**attempt))
                        continue
                    break
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < self.settings.static_fetch_retries:
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue
                return self._error_result(url, last_error, started)

        if response is None:
            return self._error_result(url, last_error or "no response", started)

        encoding = response.encoding or "utf-8"
        try:
            html = body.decode(encoding, errors="replace")
        except LookupError:
            html = body.decode("utf-8", errors="replace")

        soup = BeautifulSoup(html, "html.parser")
        raw_text = soup.get_text("\n", strip=True)
        text = sanitize_text(raw_text)

        blocked, block_reason = detect_block_page(
            html, text, response.status_code
        )
        js_rendered, js_reason = detect_js_rendered(html, text, soup)
        pagination, pagination_reason = detect_pagination(soup, html, text)

        markdown, title = html_to_markdown(
            html, max_chars=self.settings.static_fetch_max_bytes
        )
        markdown = truncate_markdown(
            markdown, self.settings.static_max_markdown_chars
        )
        sufficient, sufficiency_reason = estimate_sufficiency(
            markdown=markdown,
            blocked=blocked,
            js_rendered=js_rendered,
            min_chars=self.settings.static_min_content_chars,
            schema=schema,
        )

        reasons = [reason for reason in (block_reason, js_reason) if reason]
        if not reasons:
            reasons.append(sufficiency_reason)
        if pagination:
            reasons.append(pagination_reason)

        elapsed_ms = (time.perf_counter() - started) * 1000
        return StaticFetchResult(
            url=url,
            final_url=str(response.url),
            status_code=response.status_code,
            title=title,
            html=html,
            text=text,
            markdown=markdown,
            content_hash=hash_text(markdown),
            blocked=blocked,
            js_rendered=js_rendered,
            sufficient=sufficient,
            pagination_detected=pagination,
            interaction_required=pagination or js_rendered or blocked,
            reason="; ".join(reasons),
            elapsed_ms=elapsed_ms,
            content_length=len(body),
            truncated=truncated,
            headers={key.lower(): value for key, value in response.headers.items()},
        )

    def _error_result(
        self, url: str, error: str, started: float
    ) -> StaticFetchResult:
        return StaticFetchResult(
            url=url,
            final_url=url,
            status_code=None,
            title=None,
            html="",
            text="",
            markdown="",
            content_hash=hash_text(""),
            blocked=False,
            js_rendered=False,
            sufficient=False,
            pagination_detected=False,
            interaction_required=True,
            reason=f"static fetch failed: {error}",
            error=error,
            elapsed_ms=(time.perf_counter() - started) * 1000,
        )
