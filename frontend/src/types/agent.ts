export type AgentStatus =
  | "SUCCESS"
  | "PARTIAL"
  | "FAILED"
  | "HUMAN_INTERVENTION_REQUIRED";

export type RunMode = "static" | "browser" | "hybrid";
export type RoutingMode = "auto" | "static_only" | "browserbase_only";

export type ConnectionState =
  | "booting"
  | "connected"
  | "streaming"
  | "paused"
  | "error"
  | "idle";

export type RunStatus =
  | "idle"
  | "starting"
  | "streaming"
  | "paused"
  | "completed"
  | "error";

export type ControlAction = "pause" | "resume" | "abort";

export interface Product {
  name: string;
  price?: string | null;
  price_value?: number | null;
  currency?: string | null;
  availability?: string | null;
  in_stock?: boolean | null;
  rating?: string | null;
  reviews_count?: number | null;
  url?: string | null;
  image_url?: string | null;
  description?: string | null;
  sku?: string | null;
  category?: string | null;
}

export interface Article {
  title: string;
  url?: string | null;
  author?: string | null;
  published_at?: string | null;
  summary?: string | null;
  body?: string | null;
  tags?: string[];
}

export interface AgentStepRecord {
  step: number;
  action: string;
  instruction: string;
  url: string;
  success: boolean | null;
  detail: string;
  timestamp: string;
}

export interface StaticSummary {
  status_code: number | null;
  final_url: string;
  title: string | null;
  content_length: number;
  markdown_chars: number;
  blocked: boolean;
  js_rendered: boolean;
  sufficient: boolean;
  pagination_detected: boolean;
  interaction_required: boolean;
  reason: string;
  truncated: boolean;
  elapsed_ms: number;
  error: string | null;
}

export interface LLMUsage {
  llm_calls: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  reasoning_tokens: number;
  model?: string;
  base_url?: string;
}

export interface ScrapeStats {
  settings?: Record<string, unknown>;
  static?: StaticSummary | null;
  static_runs?: (StaticSummary | null)[];
  session_id?: string | null;
  live_view_url?: string | null;
  termination_reason?: string;
  has_more?: boolean;
  items_count?: number;
  pages_extracted?: number;
  static_seed_items?: number;
  llm_usage?: LLMUsage;
  cache?: Record<string, unknown> | null;
  urls?: string[];
  runs?: number;
  [key: string]: unknown;
}

export interface ScrapeData {
  items?: Record<string, unknown>[];
  page_url?: string | null;
  page_number?: number | null;
  next_page_url?: string | null;
  total_items?: number | null;
  [key: string]: unknown;
}

export interface ScrapeResult {
  status: AgentStatus;
  mode: RunMode;
  target_url: string;
  instruction: string;
  schema_name: string;
  data: ScrapeData | null;
  session_id: string | null;
  live_view_url: string | null;
  pages_visited: string[];
  steps_used: number;
  failed_actions: string[];
  message: string;
  error: string | null;
  started_at: string;
  finished_at: string;
  duration_seconds: number;
  action_log: AgentStepRecord[];
  stats: ScrapeStats;
}

export interface JsonSchemaNode {
  title?: string;
  description?: string;
  type?: string | string[];
  properties?: Record<string, JsonSchemaNode>;
  required?: string[];
  items?: JsonSchemaNode;
  anyOf?: JsonSchemaNode[];
  $ref?: string;
  $defs?: Record<string, JsonSchemaNode>;
  enum?: unknown[];
  default?: unknown;
  [key: string]: unknown;
}

export interface SchemaEntry {
  name: string;
  title: string;
  description: string;
  extractable: boolean;
  json_schema: JsonSchemaNode;
}

export type ConfigValue = string | number | boolean | null;

export interface ConfigField {
  key: string;
  alias: string;
  group: string;
  type: "boolean" | "integer" | "number" | "string" | "enum";
  value: ConfigValue;
  default: ConfigValue;
  minimum: number | null;
  maximum: number | null;
  options: ConfigValue[] | null;
  description: string;
  override_allowed: boolean;
}

export interface PromptTemplate {
  id: string;
  title: string;
  kind: "system" | "instruction";
  description: string;
  content: string;
}

export interface PromptPreset {
  id: string;
  label: string;
  description: string;
  instruction: string;
  schema_name: string;
}

export interface MetaResponse {
  version: string;
  model: string;
  base_url: string;
  provider: string;
  redacted_settings: Record<string, unknown>;
  config: Record<string, ConfigValue>;
  config_fields: ConfigField[];
  schemas: SchemaEntry[];
  prompts: PromptTemplate[];
  presets: PromptPreset[];
  routing_modes: RoutingMode[];
  results_path: string;
}

export interface RunRequestPayload {
  urls: string[];
  prompt: string;
  schema_name: string;
  routing_mode: RoutingMode;
  config_overrides: Record<string, ConfigValue>;
}

export interface CreateRunResponse {
  run_id: string;
  status: string;
  demo: boolean;
  stream_url: string;
}

export interface FieldCheck {
  name: string;
  type: string;
  required: boolean;
  present: number;
  missing: number;
  mismatch: number;
  total: number;
  pass_rate: number;
}

export interface ValidationSummary {
  valid: boolean;
  schema_name: string;
  pass_rate: number;
  item_count: number;
  required_fields: string[];
  missing_required: string[];
  coerced_fields: string[];
  errors: string[];
  field_checks: FieldCheck[];
}

export interface RunStartedEvent {
  type: "run_started";
  timestamp: string;
  run_id: string;
  target_url: string;
  urls?: string[];
  routing_mode: RoutingMode;
  demo?: boolean;
  model?: string;
}

export interface StaticFetchResultEvent {
  type: "static_fetch_result";
  timestamp: string;
  url: string;
  final_url?: string | null;
  status_code: number | null;
  latency_ms: number;
  content_size: number;
  content_chars?: number;
  escalated: boolean;
  escalation_reason: string;
  sufficient?: boolean;
  blocked?: boolean;
  js_rendered?: boolean;
  pagination_detected?: boolean;
  title?: string | null;
  truncated?: boolean;
  skipped?: boolean;
}

export type BrowserSessionStatus = "connected" | "paused_for_human" | "closed";

export interface BrowserbaseSessionEvent {
  type: "browserbase_session";
  timestamp: string;
  session_id: string | null;
  debugger_fullscreen_url: string | null;
  live_view_url?: string | null;
  status: BrowserSessionStatus;
  reason?: string;
}

export interface LlmReasoningEvent {
  type: "llm_reasoning";
  timestamp: string;
  step_number: number;
  thought_trace: string;
  model_name: string;
  tokens_used: number;
  total_tokens?: number;
  duration_ms?: number;
}

export interface AgentActionEvent {
  type: "agent_action";
  timestamp: string;
  step_number: number;
  action_type: string;
  target_selector_or_url: string | null;
  duration_ms: number;
  status: string;
  detail?: string;
}

export interface RunCompletedEvent {
  type: "run_completed";
  timestamp: string;
  status: AgentStatus;
  message: string;
  result: ScrapeResult;
  data: ScrapeData | null;
  validation_summary: ValidationSummary;
  total_duration_ms: number;
  total_tokens: number;
  items_count?: number;
  demo?: boolean;
}

export interface RunErrorEvent {
  type: "run_error";
  timestamp: string;
  error_type: string;
  message: string;
  step_number: number | null;
}

export type RunEvent =
  | RunStartedEvent
  | StaticFetchResultEvent
  | BrowserbaseSessionEvent
  | LlmReasoningEvent
  | AgentActionEvent
  | RunCompletedEvent
  | RunErrorEvent;

export interface TimelineStep {
  step: number;
  actionType: string;
  target: string | null;
  status: string;
  durationMs: number;
  thought: string;
  modelName: string;
  tokensUsed: number;
  timestamp: string;
  detail: string;
}

export interface BrowserSessionState {
  sessionId: string;
  debuggerUrl: string | null;
  status: BrowserSessionStatus;
  reason: string;
}

export interface StaticTriageState {
  url: string;
  finalUrl: string | null;
  statusCode: number | null;
  latencyMs: number;
  contentSize: number;
  contentChars: number;
  escalated: boolean;
  escalationReason: string;
  sufficient: boolean;
  blocked: boolean;
  jsRendered: boolean;
  paginationDetected: boolean;
  title: string | null;
  skipped: boolean;
}
