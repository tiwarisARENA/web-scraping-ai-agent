"""Browserbase session management and Stagehand wiring.

Stagehand v4 runs the browser agent in-process and supports a custom LLM
callback.  We use that callback to route every Stagehand primitive through
NVIDIA Nemotron 3 Ultra while Browserbase supplies the stealth cloud browser.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from typing import Any

from pydantic import BaseModel

from .config import Settings
from .llm_client import NemotronClient, SQLiteActionCache
from .static_fetcher import hash_text, sanitize_text

logger = logging.getLogger(__name__)

HUMAN_WALL_PATTERNS = (
    "verify you are human",
    "verify that you are human",
    "are you a robot",
    "checking your browser",
    "just a moment",
    "unusual traffic",
    "access denied",
    "request blocked",
    "attention required",
    "complete the security check",
    "captcha",
    "recaptcha",
    "hcaptcha",
    "cf-challenge",
    "challenge-platform",
    "enable javascript and cookies to continue",
    "please log in to continue",
    "sign in to continue",
    "two-factor",
    "2fa",
    "verification code",
    "session expired",
    "your session has expired",
)

WALL_URL_MARKERS = (
    "/login",
    "/signin",
    "/sign-in",
    "/auth",
    "/challenge",
    "/captcha",
    "/verify",
    "/2fa",
    "/mfa",
)


class BrowserSessionManager:
    """Async context manager around one Browserbase + Stagehand session."""

    def __init__(
        self,
        settings: Settings,
        llm_client: NemotronClient,
        *,
        cache: SQLiteActionCache | None = None,
    ) -> None:
        self.settings = settings
        self.llm_client = llm_client
        self.cache = cache or llm_client.cache
        self._browser: Any = None
        self._stagehand: Any = None
        self._page: Any = None
        self._session_id: str | None = None
        self._closed = False

    # ------------------------------------------------------------------
    # Context manager / lifecycle
    # ------------------------------------------------------------------
    async def __aenter__(self) -> BrowserSessionManager:
        try:
            from stagehand import Stagehand, browserbase
        except ImportError as exc:  # pragma: no cover - dependency issue
            raise RuntimeError(
                "The Stagehand Python SDK is required. "
                "Install dependencies with: pip install -r requirements.txt"
            ) from exc

        try:
            # browser_settings: dict[str, Any] = {
            #     "block_ads": True,
            #     "advanced_stealth": self.settings.use_stealth,
            #     "solve_captchas": self.settings.solve_captchas,
            #     "record_session": self.settings.record_session,
            #     "log_session": self.settings.log_session,
            #     "os": self.settings.browser_os,
            #     "viewport": {
            #         "width": self.settings.browser_viewport_width,
            #         "height": self.settings.browser_viewport_height,
            #     },
            # }
            # 2nd update
            # browser_settings: dict[str, Any] = {
            #     "blockAds": True,
            #     "block_ads": True,
            #     "advancedStealth": self.settings.use_stealth,
            #     "advanced_stealth": self.settings.use_stealth,
            #     "solveCaptchas": True,
            #     "solve_captchas": True,
            #     "recordSession": True,
            #     "record_session": True,
            #     "logSession": True,
            #     "log_session": True,
            #     "os": self.settings.browser_os,
            #     "viewport": {
            #         "width": self.settings.browser_viewport_width,
            #         "height": self.settings.browser_viewport_height,
            #     },
            # }
            # 3rd update
            browser_settings: dict[str, Any] = {
                "block_ads": True,
                "advanced_stealth": self.settings.use_stealth,
                "solve_captchas": True,
                "record_session": True,
                "log_session": True,
                "os": self.settings.browser_os,
                "viewport": {
                    "width": self.settings.browser_viewport_width,
                    "height": self.settings.browser_viewport_height,
                },
            }
            proxies: bool | list[dict[str, Any]] | None = None
            if self.settings.use_proxies:
                if self.settings.proxy_country:
                    proxies = [
                        {
                            "type": "browserbase",
                            "geolocation": {"country": self.settings.proxy_country},
                        }
                    ]
                else:
                    proxies = True

            launch_kwargs: dict[str, Any] = {
                "api_key": self.settings.browserbase_key,
                # below line project_id is optional, but we include it for logging and analytics
                #"project_id": self.settings.browserbase_project_id,
                "browser_settings": browser_settings,
                "proxies": proxies,
                "keep_alive": False,
                "timeout": self.settings.browserbase_session_timeout_seconds,
                "user_metadata": {
                    "agent": "nemotron-web-scraping-agent",
                    "project_id": self.settings.browserbase_project_id,
                },
            }
            if self.settings.browserbase_region:
                launch_kwargs["region"] = self.settings.browserbase_region

            self._browser = await browserbase.launch(**launch_kwargs)
            self._session_id = getattr(self._browser, "session_id", None)
            if not self._session_id:
                raise RuntimeError("Browserbase did not return a session id")
            self._announce_session()

            self._stagehand = await Stagehand.create(
                browser=self._browser,
                model=self.llm_client.stagehand_generate,
                dom_settle_timeout_ms=self.settings.stagehand_dom_settle_timeout_ms,
                self_heal=self.settings.stagehand_self_heal,
                cache=False,
                logging={
                    "level": self.settings.stagehand_log_level,
                    "format": "pretty",
                },
            )
            self._page = await self._stagehand.browser.context.active_page()
            if self._page is None:
                self._page = await self._stagehand.browser.context.new_page()
            return self
        except BaseException:
            await self.close()
            raise

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._stagehand is not None:
            try:
                await self._stagehand.close()
            except Exception as exc:  # pragma: no cover - teardown best effort
                logger.warning("Stagehand close failed: %s", exc)
            finally:
                self._stagehand = None
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception as exc:  # pragma: no cover - teardown best effort
                logger.warning("Browserbase session close failed: %s", exc)
            finally:
                self._browser = None
        self._page = None
        logger.info("Browserbase session %s closed", self._session_id)

    def _announce_session(self) -> None:
        live_view = self.live_view_url or ""
        banner = (
            "\n"
            + "=" * 78
            + "\n"
            + f"Browserbase session: {self._session_id}\n"
            + f"Live View Debugger : {live_view}\n"
            + "Open the Live View now if the site may present a CAPTCHA, 2FA, or "
            "login wall.\n"
            + "=" * 78
            + "\n"
        )
        print(banner, file=sys.stderr, flush=True)
        logger.info("Browserbase session %s live view: %s", self._session_id, live_view)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
    @property
    def page(self) -> Any:
        if self._page is None:
            raise RuntimeError("Browser session is not initialized")
        return self._page

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def live_view_url(self) -> str | None:
        if not self._session_id:
            return None
        return self.settings.live_view_url(self._session_id)

    # ------------------------------------------------------------------
    # Navigation and page inspection
    # ------------------------------------------------------------------
    async def goto(
        self,
        url: str,
        *,
        wait_until: str = "domcontentloaded",
        timeout_ms: int = 60_000,
    ) -> None:
        logger.info("Navigating to %s", url)
        await self.page.goto(url, wait_until=wait_until, timeout=timeout_ms)
        await self.wait_for_settle()

    async def wait_for_settle(self) -> None:
        try:
            await self.page.wait_for_load_state(
                "domcontentloaded", timeout=30_000
            )
        except Exception:
            pass
        if self.settings.page_settle_ms > 0:
            await asyncio.sleep(self.settings.page_settle_ms / 1000)

    async def current_url(self) -> str:
        try:
            return str(await self.page.url())
        except Exception:
            return ""

    async def title(self) -> str:
        try:
            return str(await self.page.title())
        except Exception:
            return ""

    async def page_text(self) -> str:
        """Return sanitized visible text from the page."""
        try:
            value = await self.page.evaluate(
                "document.body ? document.body.innerText : ''"
            )
        except Exception as exc:
            logger.debug("page_text evaluate failed: %s", exc)
            return ""
        if isinstance(value, dict):
            value = value.get("value", value.get("result", ""))
        text = str(value or "")
        return sanitize_text(text)

    async def snapshot_text(self, *, max_chars: int | None = None) -> str:
        """Return a sanitized accessibility snapshot suitable for an LLM."""
        try:
            snapshot = await self.page.snapshot()
            tree = getattr(snapshot, "formatted_tree", "") or ""
        except Exception as exc:
            logger.debug("snapshot failed, falling back to visible text: %s", exc)
            tree = await self.page_text()
        tree = sanitize_text(str(tree))
        limit = max_chars or self.settings.planner_snapshot_max_chars
        if len(tree) > limit:
            tree = tree[:limit] + "\n[snapshot truncated]"
        return tree

    async def dom_hash(self) -> str:
        """Fingerprint the current page for the SQLite selector cache."""
        text = await self.page_text()
        title = await self.title()
        return hash_text(f"{title}\n{text}")

    # ------------------------------------------------------------------
    # Stagehand primitives with selector/action caching
    # ------------------------------------------------------------------
    async def observe(
        self,
        instruction: str,
        *,
        use_cache: bool = True,
    ) -> list[dict[str, Any]]:
        url = await self.current_url()
        dom_hash = await self.dom_hash()

        if use_cache and self.cache is not None and self.settings.cache_enabled:
            cached = await self.llm_client.cache_get(
                url, dom_hash, instruction, kind="observe"
            )
            if isinstance(cached, list) and cached:
                logger.info("observe cache hit: %s", instruction[:90])
                return cached

        logger.info("observe: %s", instruction)
        result = await self._stagehand.observe(instruction, page=self.page)
        actions: list[dict[str, Any]] = []
        for action in getattr(result, "data", []) or []:
            if hasattr(action, "model_dump"):
                actions.append(action.model_dump(mode="json", exclude_none=True))
            elif isinstance(action, dict):
                actions.append(action)

        if actions and use_cache and self.cache is not None and self.settings.cache_enabled:
            await self.llm_client.cache_set(
                url, dom_hash, instruction, actions, kind="observe"
            )
        return actions

    async def act(
        self,
        instruction: str,
        *,
        use_cache: bool = True,
    ) -> Any:
        url = await self.current_url()
        dom_hash = await self.dom_hash()

        if use_cache and self.cache is not None and self.settings.cache_enabled:
            cached = await self.llm_client.cache_get(
                url, dom_hash, instruction, kind="act"
            )
            if (
                isinstance(cached, dict)
                and cached.get("selector")
                and cached.get("method")
            ):
                logger.info("act cache hit (no LLM inference): %s", instruction[:90])
                try:
                    return await self._stagehand.act(cached, page=self.page)
                except Exception as exc:
                    logger.warning("Cached act failed; falling back to LLM: %s", exc)

        logger.info("act: %s", instruction)
        result = await self._stagehand.act(instruction, page=self.page)

        data = getattr(result, "data", None)
        success = bool(getattr(data, "success", False))
        if success and use_cache and self.cache is not None and self.settings.cache_enabled:
            actions = getattr(data, "actions", None) or []
            if actions:
                first = actions[0]
                if hasattr(first, "model_dump"):
                    action_dict = first.model_dump(mode="json", exclude_none=True)
                elif isinstance(first, dict):
                    action_dict = first
                else:
                    action_dict = None
                if action_dict and action_dict.get("selector"):
                    await self.llm_client.cache_set(
                        url, dom_hash, instruction, action_dict, kind="act"
                    )
        return result

    async def extract(
        self,
        instruction: str,
        schema: type[BaseModel],
    ) -> dict[str, Any]:
        logger.info("extract with schema %s", schema.__name__)
        result = await self._stagehand.extract(instruction, schema, page=self.page)
        data = getattr(result, "data", None)
        if data is None:
            raise RuntimeError("Stagehand returned no extraction data")
        if isinstance(data, BaseModel):
            return data.model_dump(mode="json")
        if isinstance(data, dict):
            return data
        if hasattr(data, "model_dump"):
            return data.model_dump(mode="json")
        return {"value": data}

    async def screenshot(self) -> bytes | None:
        try:
            return await self.page.screenshot()
        except Exception as exc:
            logger.debug("screenshot failed: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Human intervention / anti-bot detection
    # ------------------------------------------------------------------
    async def detect_human_wall(self, *, allow_wait: bool = True) -> tuple[bool, str]:
        """Detect CAPTCHA, 2FA, login, and anti-bot walls."""
        url = (await self.current_url()).lower()
        title = (await self.title()).lower()
        text = (await self.page_text()).lower()
        haystack = f"{title}\n{text}"

        reason = ""
        for marker in HUMAN_WALL_PATTERNS:
            if marker in haystack:
                reason = f"page contains anti-bot/login marker: {marker!r}"
                break
        if not reason:
            path = url.split("?", 1)[0]
            for marker in WALL_URL_MARKERS:
                if marker in path and any(
                    token in haystack
                    for token in ("password", "sign in", "log in", "verify", "code")
                ):
                    reason = f"URL path suggests an authentication wall: {marker}"
                    break

        if not reason:
            return False, ""

        if allow_wait and self.settings.solve_captchas:
            logger.info(
                "Anti-bot wall detected; waiting %.1fs for Browserbase CAPTCHA solving",
                self.settings.human_wall_recheck_seconds,
            )
            await asyncio.sleep(self.settings.human_wall_recheck_seconds)
            return await self.detect_human_wall(allow_wait=False)

        return True, reason

    async def wait_for_human(self, reason: str) -> bool:
        """Keep the session alive so a human can use the Live View.

        Returns ``True`` when the wall disappears and scraping can continue.
        """
        pause = self.settings.human_intervention_pause_seconds
        if pause <= 0:
            return False
        logger.warning(
            "Human intervention required (%s). Live View: %s. "
            "Session will be held open for %ss.",
            reason,
            self.live_view_url,
            pause,
        )
        print(
            f"\n[HUMAN INTERVENTION REQUIRED] {reason}\n"
            f"Live View: {self.live_view_url}\n"
            f"Resolve the challenge within {pause} seconds to continue.\n",
            file=sys.stderr,
            flush=True,
        )
        deadline = time.monotonic() + pause
        last_notice = time.monotonic()
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            await asyncio.sleep(
                min(self.settings.human_wall_recheck_seconds, max(0.5, remaining))
            )
            wall, _ = await self.detect_human_wall(allow_wait=False)
            if not wall:
                logger.info("Human intervention resolved; continuing")
                return True
            if time.monotonic() - last_notice >= 15:
                last_notice = time.monotonic()
                logger.info(
                    "Still waiting for human intervention. Live View: %s",
                    self.live_view_url,
                )
        return False
