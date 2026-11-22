import { useMemo, useState } from "react";
import type { ReactNode } from "react";
import {
  AlertTriangle,
  Braces,
  FlaskConical,
  Globe2,
  Layers3,
  Link2,
  ListChecks,
  Loader2,
  Rocket,
  ScanSearch,
  Sparkles,
  Wand2,
  Zap,
} from "lucide-react";
import { useAgentStore } from "../../store/useAgentStore";
import type { RoutingMode } from "../../types/agent";
import { cn, schemaFields } from "../../lib/utils";

const ROUTING_OPTIONS: {
  id: RoutingMode;
  label: string;
  hint: string;
  icon: ReactNode;
  tone: string;
}[] = [
  {
    id: "auto",
    label: "Auto-Hybrid",
    hint: "Static → Browserbase",
    icon: <Zap className="h-3.5 w-3.5" />,
    tone: "border-emerald-500/50 bg-emerald-500/10 text-emerald-300",
  },
  {
    id: "static_only",
    label: "Static Only",
    hint: "Fast / free",
    icon: <ScanSearch className="h-3.5 w-3.5" />,
    tone: "border-cyan-500/50 bg-cyan-500/10 text-cyan-300",
  },
  {
    id: "browserbase_only",
    label: "Force Browserbase",
    hint: "Cloud JS",
    icon: <Layers3 className="h-3.5 w-3.5" />,
    tone: "border-amber-500/50 bg-amber-500/10 text-amber-300",
  },
];

export function TaskStudioPane() {
  const meta = useAgentStore((state) => state.meta);
  const urls = useAgentStore((state) => state.urls);
  const prompt = useAgentStore((state) => state.prompt);
  const schemaName = useAgentStore((state) => state.schemaName);
  const routingMode = useAgentStore((state) => state.routingMode);
  const selectedPreset = useAgentStore((state) => state.selectedPreset);
  const runStatus = useAgentStore((state) => state.runStatus);
  const error = useAgentStore((state) => state.error);
  const setUrls = useAgentStore((state) => state.setUrls);
  const setPrompt = useAgentStore((state) => state.setPrompt);
  const setSchemaName = useAgentStore((state) => state.setSchemaName);
  const setRoutingMode = useAgentStore((state) => state.setRoutingMode);
  const applyPreset = useAgentStore((state) => state.applyPreset);
  const startRun = useAgentStore((state) => state.startRun);
  const configOverrides = useAgentStore((state) => state.configOverrides);

  const [batchMode, setBatchMode] = useState<boolean>(urls.includes("\n"));
  const activeSchema = useMemo(
    () => meta?.schemas.find((schema) => schema.name === schemaName) ?? null,
    [meta, schemaName],
  );
  const fields = useMemo(
    () => (activeSchema ? schemaFields(activeSchema) : []),
    [activeSchema],
  );
  const urlList = urls
    .split(/[\n,]+/)
    .map((value) => value.trim())
    .filter(Boolean);
  const busy =
    runStatus === "starting" || runStatus === "streaming" || runStatus === "paused";
  const overrideCount = Object.keys(configOverrides).length;

  const switchMode = (batch: boolean) => {
    setBatchMode(batch);
    if (!batch) {
      setUrls(urls.split(/\r?\n/).map((value) => value.trim()).filter(Boolean)[0] ?? "");
    }
  };

  return (
    <aside className="flex h-full min-h-0 flex-col border-r border-slate-800 bg-slate-900/40">
      <div className="flex shrink-0 items-center justify-between border-b border-slate-800 px-3 py-2.5">
        <div className="flex items-center gap-2">
          <span className="font-mono text-[10px] text-slate-600">01</span>
          <h2 className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-200">
            Task & Schema Studio
          </h2>
        </div>
        <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider text-slate-500">
          {urlList.length} URL{urlList.length === 1 ? "" : "s"}
        </span>
      </div>

      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-3">
        <section className="space-y-2">
          <div className="flex items-center justify-between">
            <label className="label" htmlFor="target-urls">
              <Link2 className="h-3 w-3" />
              Target URL{urlList.length > 1 ? "s" : ""}
            </label>
            <div className="flex rounded border border-slate-800 bg-slate-950 p-0.5">
              <button
                type="button"
                onClick={() => switchMode(false)}
                className={cn(
                  "rounded px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider",
                  !batchMode
                    ? "bg-slate-800 text-slate-100"
                    : "text-slate-500 hover:text-slate-300",
                )}
              >
                Single
              </button>
              <button
                type="button"
                onClick={() => switchMode(true)}
                className={cn(
                  "rounded px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider",
                  batchMode
                    ? "bg-slate-800 text-slate-100"
                    : "text-slate-500 hover:text-slate-300",
                )}
              >
                Batch
              </button>
            </div>
          </div>
          {batchMode ? (
            <textarea
              id="target-urls"
              value={urls}
              onChange={(event) => setUrls(event.target.value)}
              spellCheck={false}
              rows={3}
              placeholder={"https://books.toscrape.com/catalogue/page-1.html\nhttps://news.ycombinator.com"}
              className="input resize-y font-mono text-[11px] leading-relaxed"
            />
          ) : (
            <input
              id="target-urls"
              value={urls.split(/\r?\n/)[0] ?? ""}
              onChange={(event) => setUrls(event.target.value)}
              spellCheck={false}
              placeholder="https://books.toscrape.com/catalogue/page-1.html"
              className="input font-mono text-[11px]"
            />
          )}
          <p className="text-[10px] leading-relaxed text-slate-500">
            {batchMode
              ? "One absolute URL per line. Each target is scraped sequentially and merged into one payload."
              : "Provide an absolute http(s) URL. Switch to Batch for multi-target runs."}
          </p>
        </section>

        <section className="space-y-2">
          <label className="label">
            <Globe2 className="h-3 w-3" />
            Routing Strategy
          </label>
          <div className="grid grid-cols-3 gap-1.5">
            {ROUTING_OPTIONS.map((option) => {
              const active = routingMode === option.id;
              return (
                <button
                  key={option.id}
                  type="button"
                  onClick={() => setRoutingMode(option.id)}
                  className={cn(
                    "flex flex-col items-start gap-1 rounded-md border px-2 py-1.5 text-left transition-colors",
                    active
                      ? option.tone
                      : "border-slate-800 bg-slate-950/50 text-slate-400 hover:border-slate-700 hover:text-slate-200",
                  )}
                >
                  <span className="flex items-center gap-1 font-mono text-[10px] uppercase tracking-wide">
                    {option.icon}
                    {option.label}
                  </span>
                  <span className="font-mono text-[9px] text-slate-500">
                    {option.hint}
                  </span>
                </button>
              );
            })}
          </div>
          <p className="text-[10px] leading-relaxed text-slate-500">
            {routingMode === "auto"
              ? "Tier-1 static fetch runs first; the agent escalates to Tier-2 Browserbase only when the page requires JS, interaction, pagination, or anti-bot handling."
              : routingMode === "static_only"
                ? "No Browserbase session is created. Only sanitized HTTP + Markdown extraction runs."
                : "The static path is skipped and a Browserbase/Stagehand cloud session is launched immediately."}
          </p>
        </section>

        <section className="space-y-2">
          <div className="flex items-center justify-between">
            <label className="label" htmlFor="extraction-prompt">
              <Wand2 className="h-3 w-3" />
              Extraction Prompt
            </label>
            <span className="font-mono text-[9px] text-slate-600">
              {prompt.length} chars
            </span>
          </div>
          <select
            value={selectedPreset}
            onChange={(event) => {
              if (!event.target.value) {
                useAgentStore.setState({ selectedPreset: "" });
                return;
              }
              applyPreset(event.target.value);
            }}
            className="input h-8 py-0 font-mono text-[10px]"
          >
            <option value="">Custom / manual prompt</option>
            <optgroup label="Prompt presets (src/prompts.py instructions)">
              {(meta?.presets ?? []).map((preset) => (
                <option key={preset.id} value={preset.id}>
                  {preset.label}
                </option>
              ))}
            </optgroup>
            <optgroup label="System prompt templates (preview / override)">
              {(meta?.prompts ?? []).map((template) => (
                <option key={template.id} value={`prompt:${template.id}`}>
                  {template.title}
                </option>
              ))}
            </optgroup>
          </select>
          <textarea
            id="extraction-prompt"
            value={prompt}
            onChange={(event) => setPrompt(event.target.value)}
            rows={6}
            spellCheck={false}
            className="input resize-y font-mono text-[11px] leading-relaxed text-slate-300"
            placeholder="Extract every product with name, price, stock, rating and absolute URL..."
          />
          <div className="flex items-center gap-1.5 text-[10px] text-slate-500">
            <Sparkles className="h-3 w-3 text-amber-400/70" />
            Preset contents come from <span className="font-mono">src/prompts.py</span>.
            Editing the text switches to a custom prompt.
          </div>
        </section>

        <section className="space-y-2">
          <div className="flex items-center justify-between">
            <label className="label" htmlFor="schema-select">
              <Braces className="h-3 w-3" />
              Pydantic Schema Inspector
            </label>
            <span className="font-mono text-[9px] text-slate-600">
              {fields.length} fields
            </span>
          </div>
          <select
            id="schema-select"
            value={schemaName}
            onChange={(event) => setSchemaName(event.target.value)}
            className="input h-8 py-0 font-mono text-[11px]"
          >
            {(meta?.schemas ?? []).map((schema) => (
              <option key={schema.name} value={schema.name}>
                {schema.name}
                {schema.extractable ? "" : " (internal)"}
              </option>
            ))}
          </select>

          {activeSchema ? (
            <>
              <p className="line-clamp-2 text-[10px] leading-relaxed text-slate-500">
                {activeSchema.description || "No schema description available."}
              </p>
              <div className="max-h-72 overflow-auto rounded-md border border-slate-800">
                <table className="w-full border-collapse text-left">
                  <thead className="sticky top-0 z-10 bg-slate-900">
                    <tr className="border-b border-slate-800">
                      <th className="px-2 py-1.5 font-mono text-[9px] uppercase tracking-wider text-slate-500">
                        Field
                      </th>
                      <th className="px-2 py-1.5 font-mono text-[9px] uppercase tracking-wider text-slate-500">
                        Type
                      </th>
                      <th className="px-2 py-1.5 text-right font-mono text-[9px] uppercase tracking-wider text-slate-500">
                        Req
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {fields.map((field) => (
                      <tr
                        key={field.name}
                        className="border-b border-slate-800/60 last:border-0 hover:bg-slate-900/70"
                        title={field.description}
                      >
                        <td className="px-2 py-1 align-top">
                          <span
                            className={cn(
                              "font-mono text-[10px]",
                              field.nested
                                ? "pl-2 text-slate-400"
                                : "font-semibold text-slate-200",
                            )}
                          >
                            {field.nested ? "└ " : ""}
                            {field.name.replace("items[].", "")}
                          </span>
                          {field.description ? (
                            <div className="line-clamp-1 max-w-[12rem] text-[9px] text-slate-600">
                              {field.description}
                            </div>
                          ) : null}
                        </td>
                        <td className="whitespace-nowrap px-2 py-1 align-top font-mono text-[9px] text-cyan-300/80">
                          {field.type}
                        </td>
                        <td className="px-2 py-1 text-right align-top">
                          {field.required ? (
                            <span className="rounded border border-amber-500/40 bg-amber-500/10 px-1 py-0.5 font-mono text-[8px] uppercase tracking-wider text-amber-300">
                              req
                            </span>
                          ) : (
                            <span className="font-mono text-[9px] text-slate-700">
                              opt
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : (
            <div className="rounded-md border border-slate-800 bg-slate-950/60 px-3 py-4 text-center text-[11px] text-slate-500">
              <ListChecks className="mx-auto mb-1.5 h-4 w-4 text-slate-600" />
              No schema metadata loaded.
            </div>
          )}
        </section>
      </div>

      <div className="shrink-0 space-y-2 border-t border-slate-800 bg-slate-950/60 p-3">
        {error ? (
          <div className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/5 px-2.5 py-2 text-[10px] leading-relaxed text-rose-300">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span className="break-words">{error}</span>
          </div>
        ) : null}

        <div className="flex items-center justify-between font-mono text-[9px] text-slate-500">
          <span>{overrideCount} config override{overrideCount === 1 ? "" : "s"}</span>
          <span>schema: {schemaName}</span>
        </div>

        <button
          type="button"
          onClick={() => void startRun(false)}
          disabled={busy || urlList.length === 0}
          className="btn btn-primary w-full py-2.5 text-[12px]"
        >
          {busy ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Rocket className="h-4 w-4" />
          )}
          {busy ? "Agent running…" : "Launch Agent Scrape"}
        </button>
        <button
          type="button"
          onClick={() => void startRun(true)}
          disabled={busy}
          className="btn btn-secondary w-full"
        >
          <FlaskConical className="h-3.5 w-3.5" />
          Simulate Run from results.json
        </button>
      </div>
    </aside>
  );
}
