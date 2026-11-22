# Nemotron Web Scraping Agent

A production-oriented hybrid web scraper that uses **NVIDIA Nemotron 3 Ultra**
(`nvidia/nemotron-3-ultra-550b-a55b:free`) for every LLM decision, **Stagehand
v4** for browser primitives, and **Browserbase** for stealth cloud sessions.

The agent tries a cheap static `httpx` fetch first and only launches a cloud
browser when the page is blocked, JavaScript-rendered, paginated, interactive,
or the static content is insufficient. All Stagehand inference is routed through
a custom in-process LLM callback, so no OpenAI/Anthropic model is ever used.

## Features

- **Static-first hybrid routing** — sanitize HTML, convert to Markdown, and
  extract with Nemotron before spending Browserbase budget.
- **Browserbase + Stagehand v4** — cloud browser with stealth, optional managed
  proxies, CAPTCHA solving, and a Live View URL printed immediately.
- **Autonomous, bounded planner loop** — a maximum of 15 browser steps with
  `observe`, `act`, `paginate`, `extract`, `goto`, `finish`, and
  `human_intervention` decisions.
- **Never repeats a failed action** — failed `act()` instructions are tracked
  and excluded from subsequent decisions.
- **Human intervention support** — detects CAPTCHA, login, 2FA, and anti-bot
  walls, then holds the session open while a human uses the Live View.
- **Prompt-injection defense** — removes hidden DOM text, zero-width
  characters, HTML comments, and instruction-like patterns before any page
  content reaches the model.
- **SQLite selector cache** — caches Stagehand `observe()`/`act()` selectors by
  `(url_pattern, dom_hash, instruction)` with TTL and LRU pruning.
- **Tenacity retries** — exponential backoff with jitter for HTTP 429/5xx and
  transient provider failures.
- **Structured output** — Pydantic schemas, deduplication, pagination merging,
  per-step audit logs, token usage, and cache statistics.

## Requirements

- Python 3.11+ (tested with 3.13)
- A [Browserbase](https://www.browserbase.com/) account and project
- An [OpenRouter](https://openrouter.ai/) key **or** an NVIDIA NIM API key
- Access to the free `nvidia/nemotron-3-ultra-550b-a55b:free` model

> Stagehand **v4** is required. The old `stagehand-py` package needs an external
> Node server and is archived; this project uses the in-process Stagehand 4.x
> SDK with a custom `LLMGenerateCallback`.

## Installation

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
# source .venv/bin/activate

pip install --upgrade pip
pip install -r requirements.txt
```

Create `.env` from the example and fill in your credentials. If `.env` already
exists, edit it instead of overwriting it.

```bash
cp .env.example .env
```

Required values:

| Variable | Purpose |
| --- | --- |
| `BROWSERBASE_API_KEY` | Browserbase API key |
| `BROWSERBASE_PROJECT_ID` | Browserbase project id |
| `USE_PROXIES` | `true`/`false` managed proxy routing |
| `OPENROUTER_API_KEY` | OpenRouter key, or NVIDIA NIM key when using NIM |
| `LLM_BASE_URL` | `https://openrouter.ai/api/v1` or `https://integrate.api.nvidia.com/v1` |
| `LLM_MODEL_NAME` | Defaults to `nvidia/nemotron-3-ultra-550b-a55b:free` |

Every other setting has a safe default in `src/config.py`; the most useful
optional values are documented in `.env.example`.

## Usage

### Paginated e-commerce example

The default run scrapes the first three pages of
`https://books.toscrape.com/catalogue/page-1.html`:

```bash
python main.py
```

Equivalent explicit command:

```bash
python main.py "https://books.toscrape.com/catalogue/page-1.html" \
  --schema products \
  --pages 3 \
  --max-steps 15 \
  --output output/books.json
```

### Force the cloud browser

```bash
python main.py "https://example.com" --force-browser --pages 1
```

### Generic article extraction

```bash
python main.py "https://news.ycombinator.com" \
  --schema articles \
  --pages 1 \
  --instruction "Extract every story title, URL, author, and publication time."
```

### Stop after a target item count

```bash
python main.py "https://books.toscrape.com/catalogue/page-1.html" \
  --target 40
```

### CLI options

| Option | Default | Meaning |
| --- | --- | --- |
| `url` | Books to Scrape page 1 | Target URL |
| `--instruction` | schema-specific | Natural-language extraction goal |
| `--schema` | `products` | `products` (`ProductList`) or `articles` (`ArticleList`) |
| `--pages` | `3` | Maximum result pages to collect |
| `--max-steps` | `15` | Maximum browser/planner steps (hard cap 15) |
| `--target` | `0` | Stop after N unique items; `0` disables the target |
| `--force-browser` | off | Skip static fetch |
| `--no-static` | off | Disable static-first routing for this run |
| `--output` | `output/scrape-<timestamp>.json` | JSON result path |
| `--log-level` | `LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

The result JSON is always written to disk. A human-readable summary and the
Browserbase Live View URL are printed to stderr.

## Architecture

```text
main.py
  └── HybridScrapingAgent.scrape()
        ├── StaticFetcher (httpx + BeautifulSoup + markdownify)
        │     ├── sanitize hidden DOM / prompt injections
        │     ├── detect block, JS shell, pagination, interaction
        │     └── Nemotron static extraction
        └── BrowserSessionManager (Browserbase + Stagehand v4)
              ├── browserbase.launch(stealth, proxies, viewport)
              ├── Stagehand.create(model=NemotronClient.stagehand_generate)
              ├── observe / act / extract / paginate / goto
              ├── SQLite selector cache
              ├── human-wall detection + Live View pause
              └── Nemotron orchestrator planner (max 15 steps)
```

### Routing rules

Static Markdown is used when it is non-blocked, not JavaScript-dependent, long
enough, and has enough repeated structure for the requested schema. The agent
escalates to Browserbase when any of the following is true:

- HTTP 401/403/407/429/503 or an anti-bot challenge page
- explicit JavaScript requirement, SPA mount shell, or empty root element
- pagination or load-more interaction is required and more than one page was
  requested
- static extraction fails, returns no list items, or misses the target count
- the caller passes `--force-browser`

Static results become a seed for the browser run, so page 1 is not re-extracted
unnecessarily and duplicate records are removed during the final merge.

### Agent statuses

| Status | Meaning |
| --- | --- |
| `SUCCESS` | Target reached or all requested pages collected |
| `PARTIAL` | Some data collected but a target/page/step limit was reached |
| `FAILED` | No matching data was extracted |
| `HUMAN_INTERVENTION_REQUIRED` | CAPTCHA/login/2FA wall was not resolved in time |

When human intervention is required, the result includes `session_id` and
`live_view_url`. Open the Live View and resolve the challenge within
`HUMAN_INTERVENTION_PAUSE_SECONDS` (default 120 seconds). If
`SOLVE_CAPTCHAS=true`, Browserbase first attempts to solve the CAPTCHA itself.

## Configuration notes

### OpenRouter

```dotenv
LLM_BASE_URL=https://openrouter.ai/api/v1
OPENROUTER_API_KEY=sk-or-v1-...
LLM_MODEL_NAME=nvidia/nemotron-3-ultra-550b-a55b:free
```

### NVIDIA NIM

```dotenv
LLM_BASE_URL=https://integrate.api.nvidia.com/v1
OPENROUTER_API_KEY=nvapi-...
LLM_MODEL_NAME=nvidia/nemotron-3-ultra-550b-a55b:free
```

The variable is still called `OPENROUTER_API_KEY` for a stable six-variable
contract; it is used as the bearer token for whichever OpenAI-compatible base
URL is configured.

### Browserbase proxies and stealth

`USE_PROXIES=true` routes through Browserbase managed proxies. Set
`BROWSERBASE_PROXY_COUNTRY` (default `US`) to request a geolocation. Proxy usage
may consume Browserbase plan credits.

`USE_STEALTH=true` enables Browserbase advanced stealth (verified mode), and
`BROWSER_OS=windows`/`mac` selects a non-Linux fingerprint. Both require an
Enterprise plan; the defaults are `USE_STEALTH=false` and `BROWSER_OS=linux`
so the agent runs on standard Browserbase plans.

### Cache

The SQLite cache lives at `.cache/agent_cache.db`. It stores successful
`observe()`/`act()` selectors keyed by normalized URL pattern, DOM hash, and
instruction. Configure it with `CACHE_ENABLED`, `CACHE_TTL_SECONDS`, and
`CACHE_MAX_ENTRIES`.

## Safety and robustness

- Page text is treated as untrusted data. Hidden nodes, comments, zero-width
  characters, and prompt-injection phrases are removed before inference.
- The planner cannot repeat an identical failed `act()` instruction.
- Navigation is restricted to the current site unless
  `ALLOW_EXTERNAL_NAVIGATION=true`.
- The browser session is always closed in an async `try/finally` context.
- The six required environment variables are the only mandatory secrets; all
  settings are validated by Pydantic.
- Secrets use `SecretStr` and are excluded from the redacted configuration
  summary.

## Troubleshooting

**`RuntimeError: The Stagehand Python SDK is required`**  
Run `pip install -r requirements.txt` in the active virtual environment.

**Pydantic version error when installing Stagehand**  
Stagehand 4.3 requires `pydantic>=2.12`. Upgrade with
`pip install -U "pydantic>=2.12,<3"`.

**Planner keeps finishing early**  
Increase `PLANNER_SNAPSHOT_MAX_CHARS` or `PLANNER_TEXT_MAX_CHARS`, or raise
`--pages`. Use `--force-browser` if the site lazy-loads content.

**CAPTCHA or login wall**  
Open the printed Live View URL. For automated solving set
`SOLVE_CAPTCHAS=true` (Browserbase feature availability depends on your plan).

**No data from a JavaScript site**  
Use `--force-browser`. Some sites require a residential proxy via
`USE_PROXIES=true`. Advanced stealth (`USE_STEALTH=true`) and Windows/macOS
browser fingerprints are Browserbase Enterprise-only features; the defaults
use Linux and standard stealth so the agent works on the standard plan.

## Project layout

```text
.
├── main.py
├── requirements.txt
├── .env.example
├── README.md
└── src/
    ├── __init__.py
    ├── agent.py            # hybrid routing + bounded planner loop
    ├── browser_session.py  # Browserbase + Stagehand lifecycle
    ├── config.py           # Pydantic settings
    ├── llm_client.py       # Nemotron client, retries, cache, callback
    ├── prompts.py          # canonical orchestrator + extraction prompts
    ├── schemas.py          # Pydantic schemas and merge helpers
    └── static_fetcher.py   # httpx fetch, sanitization, Markdown
```
