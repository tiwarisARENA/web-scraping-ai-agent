import { create } from "zustand";
import type {
  BrowserSessionState,
  ConfigValue,
  ConnectionState,
  CreateRunResponse,
  MetaResponse,
  RoutingMode,
  RunEvent,
  RunRequestPayload,
  RunStatus,
  ScrapeResult,
  SchemaEntry,
  StaticSummary,
  StaticTriageState,
  TimelineStep,
  ValidationSummary,
} from "../types/agent";
import { computeValidation } from "../lib/utils";

const FALLBACK_INSTRUCTION =
  "Extract every product visible on the page, including its name, displayed price, numeric price, currency, availability, in-stock status, rating, absolute product URL, and image URL. Follow pagination until the requested number of pages has been collected.";

const FALLBACK_URL = "https://books.toscrape.com/catalogue/page-1.html";

function splitUrls(input: string): string[] {
  return input
    .split(/[\n,]+/)
    .map((value) => value.trim())
    .filter(Boolean);
}

function staticFromSummary(
  summary: StaticSummary,
  url: string,
): StaticTriageState {
  const escalated =
    !summary.sufficient ||
    summary.blocked ||
    summary.js_rendered ||
    summary.pagination_detected;
  return {
    url,
    finalUrl: summary.final_url,
    statusCode: summary.status_code,
    latencyMs: summary.elapsed_ms,
    contentSize: summary.content_length,
    contentChars: summary.markdown_chars,
    escalated,
    escalationReason: summary.reason,
    sufficient: summary.sufficient,
    blocked: summary.blocked,
    jsRendered: summary.js_rendered,
    paginationDetected: summary.pagination_detected,
    title: summary.title,
    skipped: false,
  };
}

function schemaByName(meta: MetaResponse | null, name: string): SchemaEntry | null {
  if (!meta) return null;
  return (
    meta.schemas.find((schema) => schema.name === name) ??
    meta.schemas.find((schema) => schema.name === "ProductList") ??
    meta.schemas[0] ??
    null
  );
}

function upsertStep(
  steps: TimelineStep[],
  incoming: TimelineStep,
): TimelineStep[] {
  const index = steps.findIndex((step) => step.step === incoming.step);
  if (index === -1) {
    return [...steps, incoming].sort((a, b) => a.step - b.step);
  }
  const existing = steps[index];
  const merged: TimelineStep = {
    ...existing,
    actionType:
      incoming.actionType === "reason" ? existing.actionType : incoming.actionType,
    target: incoming.target ?? existing.target,
    status: incoming.status === "thinking" ? existing.status : incoming.status,
    durationMs: incoming.durationMs || existing.durationMs,
    thought: incoming.thought || existing.thought,
    modelName: incoming.modelName || existing.modelName,
    tokensUsed: Math.max(existing.tokensUsed, incoming.tokensUsed),
    detail: incoming.detail || existing.detail,
    timestamp: incoming.timestamp || existing.timestamp,
  };
  const next = [...steps];
  next[index] = merged;
  return next.sort((a, b) => a.step - b.step);
}

function parseErrorPayload(payload: unknown): string {
  if (typeof payload === "string") return payload;
  if (payload && typeof payload === "object") {
    const record = payload as Record<string, unknown>;
    if (typeof record.detail === "string") return record.detail;
    if (Array.isArray(record.detail)) {
      return record.detail
        .map((entry) => {
          if (entry && typeof entry === "object") {
            const item = entry as Record<string, unknown>;
            return `${String(item.loc ?? "")} ${String(item.msg ?? "")}`.trim();
          }
          return String(entry);
        })
        .join("; ");
    }
  }
  return "Unexpected request failure";
}

interface AgentState {
  meta: MetaResponse | null;
  latestResult: ScrapeResult | null;
  loading: boolean;
  error: string | null;

  urls: string;
  prompt: string;
  schemaName: string;
  routingMode: RoutingMode;
  configOverrides: Record<string, ConfigValue>;
  selectedPreset: string;
  configDrawerOpen: boolean;

  connection: ConnectionState;
  runStatus: RunStatus;
  activeRunId: string | null;
  isDemo: boolean;
  runStartedAt: number | null;
  elapsedMs: number;
  totalTokens: number;
  currentTier: "static" | "browserbase" | "unknown";

  staticResult: StaticTriageState | null;
  browserSession: BrowserSessionState | null;
  steps: TimelineStep[];
  events: RunEvent[];

  completedResult: ScrapeResult | null;
  finalData: ScrapeResult["data"] | null;
  validationSummary: ValidationSummary | null;

  timerId: number | null;
  eventSource: EventSource | null;

  bootstrap: () => Promise<void>;
  setUrls: (urls: string) => void;
  setPrompt: (prompt: string) => void;
  setSchemaName: (name: string) => void;
  setRoutingMode: (mode: RoutingMode) => void;
  setConfigOverride: (key: string, value: ConfigValue) => void;
  resetConfigOverrides: () => void;
  toggleConfigDrawer: (open?: boolean) => void;
  applyPreset: (presetId: string) => void;

  startRun: (demo?: boolean) => Promise<void>;
  connectStream: (runId: string, demo: boolean) => void;
  stopStream: () => void;
  handleEvent: (event: RunEvent) => void;
  controlRun: (action: "pause" | "resume" | "abort") => Promise<void>;

  startTimer: () => void;
  stopTimer: () => void;
}

export const useAgentStore = create<AgentState>()((set, get) => ({
  meta: null,
  latestResult: null,
  loading: true,
  error: null,

  urls: "",
  prompt: "",
  schemaName: "ProductList",
  routingMode: "auto",
  configOverrides: {},
  selectedPreset: "",
  configDrawerOpen: false,

  connection: "booting",
  runStatus: "idle",
  activeRunId: null,
  isDemo: false,
  runStartedAt: null,
  elapsedMs: 0,
  totalTokens: 0,
  currentTier: "unknown",

  staticResult: null,
  browserSession: null,
  steps: [],
  events: [],

  completedResult: null,
  finalData: null,
  validationSummary: null,

  timerId: null,
  eventSource: null,

  bootstrap: async () => {
    set({ loading: true, error: null, connection: "booting" });
    try {
      const [metaResponse, resultResponse] = await Promise.all([
        fetch("/api/meta"),
        fetch("/api/results/latest"),
      ]);
      if (!metaResponse.ok) {
        throw new Error(`/api/meta failed with HTTP ${metaResponse.status}`);
      }
      const meta = (await metaResponse.json()) as MetaResponse;
      let latest: ScrapeResult | null = null;
      if (resultResponse.ok) {
        const payload = await resultResponse.json();
        if (payload && typeof payload === "object" && "status" in payload) {
          latest = payload as ScrapeResult;
        }
      }
      const preset = meta.presets[0] ?? null;
      const defaultSchema = schemaByName(
        meta,
        latest?.schema_name ?? preset?.schema_name ?? "ProductList",
      );
      const latestStatic = latest?.stats?.static;
      const staticResult = latestStatic
        ? staticFromSummary(
            latestStatic,
            latestStatic.final_url || latest?.target_url || FALLBACK_URL,
          )
        : null;
      const browserSession =
        latest?.session_id !== null && latest?.session_id !== undefined
          ? {
              sessionId: latest.session_id,
              debuggerUrl: latest.live_view_url,
              status: "closed" as const,
              reason: "Loaded from output/results.json",
            }
          : null;
      const finalData = latest?.data ?? null;
      set({
        meta,
        latestResult: latest,
        loading: false,
        connection: "connected",
        urls: latest?.target_url ?? FALLBACK_URL,
        prompt: latest?.instruction ?? preset?.instruction ?? FALLBACK_INSTRUCTION,
        schemaName: defaultSchema?.name ?? "ProductList",
        selectedPreset: preset?.id ?? "",
        staticResult,
        browserSession,
        completedResult: latest,
        finalData,
        validationSummary: computeValidation(defaultSchema, finalData),
        totalTokens: latest?.stats?.llm_usage?.total_tokens ?? 0,
        elapsedMs: Math.round((latest?.duration_seconds ?? 0) * 1000),
        currentTier: latest
          ? latest.mode === "static"
            ? "static"
            : "browserbase"
          : "unknown",
      });
    } catch (error) {
      set({
        loading: false,
        connection: "error",
        error:
          error instanceof Error
            ? `Could not reach the Mission Control bridge: ${error.message}`
            : "Could not reach the Mission Control bridge.",
      });
    }
  },

  setUrls: (urls) => set({ urls }),
  setPrompt: (prompt) => set({ prompt, selectedPreset: "" }),
  setSchemaName: (schemaName) => {
    set({ schemaName });
    const data = get().completedResult?.data ?? get().finalData;
    set({ validationSummary: computeValidation(schemaByName(get().meta, schemaName), data) });
  },
  setRoutingMode: (routingMode) => set({ routingMode }),
  setConfigOverride: (key, value) => {
    set((state) => ({
      configOverrides: { ...state.configOverrides, [key]: value },
    }));
  },
  resetConfigOverrides: () => set({ configOverrides: {} }),
  toggleConfigDrawer: (open) =>
    set((state) => ({
      configDrawerOpen: open === undefined ? !state.configDrawerOpen : open,
    })),

  applyPreset: (presetId) => {
    const meta = get().meta;
    if (!meta) return;
    if (presetId.startsWith("prompt:")) {
      const promptId = presetId.slice("prompt:".length);
      const template = meta.prompts.find((prompt) => prompt.id === promptId);
      if (template) {
        set({ prompt: template.content, selectedPreset: presetId });
      }
      return;
    }
    const preset = meta.presets.find((item) => item.id === presetId);
    if (!preset) return;
    set({
      prompt: preset.instruction,
      schemaName: preset.schema_name,
      selectedPreset: presetId,
      validationSummary: computeValidation(
        schemaByName(meta, preset.schema_name),
        get().completedResult?.data ?? get().finalData,
      ),
    });
  },

  startRun: async (demo = false) => {
    const state = get();
    const meta = state.meta;
    let urlList = splitUrls(state.urls);
    if (demo && urlList.length === 0) {
      urlList = [state.latestResult?.target_url ?? FALLBACK_URL];
    }
    if (urlList.length === 0) {
      set({ error: "Enter at least one target URL before launching." });
      return;
    }
    if (!meta) {
      set({ error: "Metadata is not loaded; the bridge may be offline." });
      return;
    }
    const schemaName =
      state.schemaName ||
      meta.presets[0]?.schema_name ||
      meta.schemas[0]?.name ||
      "ProductList";
    const prompt =
      state.prompt.trim() ||
      (schemaName === "ArticleList"
        ? "Extract every article with its title, URL, author, publication date, summary, tags and body text when available."
        : FALLBACK_INSTRUCTION);

    const payload: RunRequestPayload = {
      urls: urlList,
      prompt,
      schema_name: schemaName,
      routing_mode: state.routingMode,
      config_overrides: state.configOverrides,
    };

    get().stopStream();
    get().stopTimer();
    set({
      runStatus: "starting",
      connection: "streaming",
      activeRunId: null,
      isDemo: demo,
      runStartedAt: Date.now(),
      elapsedMs: 0,
      totalTokens: 0,
      currentTier:
        state.routingMode === "static_only"
          ? "static"
          : state.routingMode === "browserbase_only"
            ? "browserbase"
            : "unknown",
      staticResult: null,
      browserSession: null,
      steps: [],
      events: [],
      completedResult: null,
      finalData: null,
      validationSummary: null,
      error: null,
    });
    get().startTimer();

    try {
      const response = await fetch(
        `/api/runs${demo ? "?demo=true" : ""}`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        },
      );
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(parseErrorPayload(body));
      }
      const created = (await response.json()) as CreateRunResponse;
      set({ activeRunId: created.run_id, runStatus: "streaming" });
      get().connectStream(created.run_id, demo);
    } catch (error) {
      get().stopTimer();
      set({
        runStatus: "error",
        connection: "error",
        error:
          error instanceof Error ? error.message : "Failed to launch the run.",
      });
    }
  },

  connectStream: (runId, demo) => {
    get().stopStream();
    const source = new EventSource(
      `/api/runs/${runId}/stream${demo ? "?demo=true" : ""}`,
    );
    source.onopen = () => {
      set((state) => ({
        connection:
          state.runStatus === "paused" ? "paused" : "streaming",
        runStatus:
          state.runStatus === "starting" ? "streaming" : state.runStatus,
      }));
    };
    source.onmessage = (message) => {
      try {
        const event = JSON.parse(message.data) as RunEvent;
        get().handleEvent(event);
      } catch {
        set({ error: "Received a malformed SSE event from the bridge." });
      }
    };
    source.onerror = () => {
      const state = get();
      if (state.runStatus === "completed" || state.runStatus === "error") {
        source.close();
        return;
      }
      set({
        connection: "error",
        error:
          state.error ??
          "The SSE stream disconnected. Check that the FastAPI bridge is still running.",
      });
      source.close();
      set((current) => ({ eventSource: current.eventSource === source ? null : current.eventSource }));
    };
    set({ eventSource: source });
  },

  stopStream: () => {
    const source = get().eventSource;
    if (source) {
      source.close();
      set({ eventSource: null });
    }
  },

  handleEvent: (event) => {
    set((state) => {
      const events = [...state.events, event].slice(-800);
      switch (event.type) {
        case "run_started": {
          return {
            events,
            runStartedAt: state.runStartedAt ?? Date.now(),
            connection: state.runStatus === "paused" ? "paused" : "streaming",
            runStatus:
              state.runStatus === "paused" ? "paused" : "streaming",
            currentTier:
              event.routing_mode === "static_only"
                ? "static"
                : event.routing_mode === "browserbase_only"
                  ? "browserbase"
                  : state.currentTier === "unknown"
                    ? "static"
                    : state.currentTier,
          };
        }
        case "static_fetch_result": {
          const result: StaticTriageState = {
            url: event.url,
            finalUrl: event.final_url ?? null,
            statusCode: event.status_code,
            latencyMs: event.latency_ms,
            contentSize: event.content_size,
            contentChars: event.content_chars ?? 0,
            escalated: event.escalated,
            escalationReason: event.escalation_reason,
            sufficient: event.sufficient ?? false,
            blocked: event.blocked ?? false,
            jsRendered: event.js_rendered ?? false,
            paginationDetected: event.pagination_detected ?? false,
            title: event.title ?? null,
            skipped: event.skipped ?? false,
          };
          return {
            events,
            staticResult: result,
            currentTier: event.escalated ? "browserbase" : "static",
          };
        }
        case "browserbase_session": {
          const session: BrowserSessionState | null = event.session_id
            ? {
                sessionId: event.session_id,
                debuggerUrl:
                  event.debugger_fullscreen_url ?? event.live_view_url ?? null,
                status: event.status,
                reason: event.reason ?? "",
              }
            : state.browserSession;
          const paused = event.status === "paused_for_human";
          return {
            events,
            browserSession: session,
            runStatus: paused ? "paused" : "streaming",
            connection: paused ? "paused" : "streaming",
            currentTier: "browserbase",
          };
        }
        case "llm_reasoning": {
          const next = upsertStep(state.steps, {
            step: event.step_number,
            actionType: "reason",
            target: null,
            status: "thinking",
            durationMs: event.duration_ms ?? 0,
            thought: event.thought_trace,
            modelName: event.model_name,
            tokensUsed: event.tokens_used,
            timestamp: event.timestamp,
            detail: "",
          });
          return {
            events,
            steps: next,
            totalTokens: event.total_tokens ?? state.totalTokens,
            connection: state.runStatus === "paused" ? "paused" : "streaming",
          };
        }
        case "agent_action": {
          const next = upsertStep(state.steps, {
            step: event.step_number,
            actionType: event.action_type,
            target: event.target_selector_or_url,
            status: event.status,
            durationMs: event.duration_ms,
            thought: "",
            modelName: "",
            tokensUsed: 0,
            timestamp: event.timestamp,
            detail: event.detail ?? "",
          });
          return { events, steps: next };
        }
        case "run_completed": {
          const result = event.result;
          const staticResult =
            state.staticResult ??
            (result.stats.static
              ? staticFromSummary(
                  result.stats.static,
                  result.stats.static.final_url || result.target_url,
                )
              : null);
          const browserSession =
            state.browserSession ??
            (result.session_id
              ? {
                  sessionId: result.session_id,
                  debuggerUrl: result.live_view_url,
                  status: "closed" as const,
                  reason: "Run complete",
                }
              : null);
          return {
            events,
            runStatus: "completed",
            connection: "connected",
            completedResult: result,
            latestResult: result,
            finalData: event.data ?? result.data,
            validationSummary: event.validation_summary,
            totalTokens: event.total_tokens,
            elapsedMs: event.total_duration_ms,
            staticResult,
            browserSession: browserSession
              ? { ...browserSession, status: "closed", reason: "Run complete" }
              : null,
            steps: state.steps.length
              ? state.steps
              : result.action_log.map((record) => ({
                  step: record.step,
                  actionType: record.action,
                  target: record.url || record.instruction,
                  status: record.success === false ? "failed" : "success",
                  durationMs: 0,
                  thought: record.detail,
                  modelName: result.stats.llm_usage?.model ?? "",
                  tokensUsed: 0,
                  timestamp: record.timestamp,
                  detail: record.detail,
                })),
          };
        }
        case "run_error": {
          return {
            events,
            runStatus: "error",
            connection: "error",
            error: `${event.error_type}: ${event.message}`,
          };
        }
        default:
          return { events };
      }
    });

    if (event.type === "run_completed" || event.type === "run_error") {
      get().stopStream();
      get().stopTimer();
    }
  },

  controlRun: async (action) => {
    const runId = get().activeRunId;
    if (!runId) return;
    try {
      const response = await fetch(`/api/runs/${runId}/control`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(parseErrorPayload(body));
      }
      if (action === "pause") {
        set({ runStatus: "paused", connection: "paused" });
      } else if (action === "resume") {
        set({ runStatus: "streaming", connection: "streaming" });
      } else {
        get().stopStream();
        get().stopTimer();
        set({
          runStatus: "error",
          connection: "error",
          error: "Run aborted by operator.",
        });
      }
    } catch (error) {
      set({
        error:
          error instanceof Error
            ? `Control action failed: ${error.message}`
            : "Control action failed.",
      });
    }
  },

  startTimer: () => {
    const existing = get().timerId;
    if (existing !== null) {
      window.clearInterval(existing);
    }
    const id = window.setInterval(() => {
      const state = get();
      if (
        state.runStartedAt !== null &&
        (state.runStatus === "starting" ||
          state.runStatus === "streaming" ||
          state.runStatus === "paused")
      ) {
        set({ elapsedMs: Date.now() - state.runStartedAt });
      } else {
        window.clearInterval(id);
        set({ timerId: null });
      }
    }, 250);
    set({ timerId: id });
  },

  stopTimer: () => {
    const id = get().timerId;
    if (id !== null) {
      window.clearInterval(id);
      set({ timerId: null });
    }
  },
}));
