import { useMemo } from "react";
import { RotateCcw, Settings2, X } from "lucide-react";
import { useAgentStore } from "../../store/useAgentStore";
import type { ConfigField, ConfigValue } from "../../types/agent";
import { cn } from "../../lib/utils";

const GROUP_ORDER = [
  "Agent Loop",
  "LLM & Model",
  "Static Fetch",
  "Browserbase & Stagehand",
  "Storage & Logging",
  "Runtime",
];

function groupFields(fields: ConfigField[]): [string, ConfigField[]][] {
  const buckets = new Map<string, ConfigField[]>();
  for (const field of fields) {
    if (!field.override_allowed) continue;
    const list = buckets.get(field.group) ?? [];
    list.push(field);
    buckets.set(field.group, list);
  }
  return Array.from(buckets.entries()).sort((a, b) => {
    const ai = GROUP_ORDER.indexOf(a[0]);
    const bi = GROUP_ORDER.indexOf(b[0]);
    return (ai === -1 ? 99 : ai) - (bi === -1 ? 99 : bi);
  });
}

export function ConfigDrawer() {
  const open = useAgentStore((state) => state.configDrawerOpen);
  const meta = useAgentStore((state) => state.meta);
  const overrides = useAgentStore((state) => state.configOverrides);
  const setOverride = useAgentStore((state) => state.setConfigOverride);
  const resetOverrides = useAgentStore((state) => state.resetConfigOverrides);
  const toggle = useAgentStore((state) => state.toggleConfigDrawer);

  const groups = useMemo(
    () => groupFields(meta?.config_fields ?? []),
    [meta?.config_fields],
  );
  const overrideCount = Object.keys(overrides).length;

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <button
        type="button"
        aria-label="Close configuration drawer"
        className="absolute inset-0 bg-slate-950/70 backdrop-blur-sm animate-fade-in"
        onClick={() => toggle(false)}
      />
      <aside className="relative flex h-full w-full max-w-md animate-slide-in flex-col border-l border-slate-800 bg-slate-950 shadow-2xl">
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-slate-800 px-4 py-3">
          <div className="flex items-start gap-2">
            <div className="mt-0.5 flex h-7 w-7 items-center justify-center rounded border border-slate-700 bg-slate-900 text-cyan-400">
              <Settings2 className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold tracking-wide text-slate-100">
                Runtime Configuration
              </h2>
              <p className="text-[11px] text-slate-500">
                Mapped to <span className="font-mono">src/config.py</span> · applied
                to the next launched run
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => toggle(false)}
            className="rounded border border-slate-800 bg-slate-900 p-1.5 text-slate-400 hover:text-slate-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex shrink-0 items-center justify-between border-b border-slate-800/70 bg-slate-900/40 px-4 py-2">
          <span className="font-mono text-[10px] uppercase tracking-wider text-slate-500">
            {overrideCount} active override{overrideCount === 1 ? "" : "s"}
          </span>
          <button
            type="button"
            onClick={resetOverrides}
            disabled={overrideCount === 0}
            className="inline-flex items-center gap-1.5 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-300 disabled:cursor-not-allowed disabled:opacity-40 hover:border-slate-600"
          >
            <RotateCcw className="h-3 w-3" />
            Reset to defaults
          </button>
        </div>

        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-4">
          <div className="rounded-md border border-amber-500/25 bg-amber-500/5 px-3 py-2 text-[11px] leading-relaxed text-amber-200/80">
            Credentials are never exposed. API keys, secrets, and tokens are masked
            by the bridge and cannot be edited from this drawer.
          </div>
          {groups.map(([group, fields]) => (
            <section key={group} className="space-y-1">
              <div className="sticky top-0 z-10 -mx-1 flex items-center justify-between bg-slate-950/95 px-1 py-1">
                <h3 className="font-mono text-[10px] uppercase tracking-[0.18em] text-slate-500">
                  {group}
                </h3>
                <span className="font-mono text-[9px] text-slate-600">
                  {fields.length}
                </span>
              </div>
              <div className="divide-y divide-slate-800/60 overflow-hidden rounded-md border border-slate-800">
                {fields.map((field) => (
                  <ConfigRow
                    key={field.key}
                    field={field}
                    value={
                      field.key in overrides ? overrides[field.key] : field.value
                    }
                    overridden={field.key in overrides}
                    onChange={(value) => setOverride(field.key, value)}
                  />
                ))}
              </div>
            </section>
          ))}
          {groups.length === 0 ? (
            <p className="text-xs text-slate-500">
              Configuration metadata is unavailable. Ensure the bridge is online.
            </p>
          ) : null}
        </div>
      </aside>
    </div>
  );
}

function ConfigRow({
  field,
  value,
  overridden,
  onChange,
}: {
  field: ConfigField;
  value: ConfigValue;
  overridden: boolean;
  onChange: (value: ConfigValue) => void;
}) {
  const numeric = field.type === "integer" || field.type === "number";
  const minimum = field.minimum ?? 0;
  const maximum =
    field.maximum ?? Math.max(Number(value ?? 0) * 2, numeric ? 100 : 0);
  const step = field.type === "integer" ? 1 : 0.1;
  const showRange = numeric && maximum - minimum > 0 && maximum - minimum <= 20_000;

  return (
    <div className="bg-slate-900/40 px-3 py-2.5">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <label
              htmlFor={`config-${field.key}`}
              className="truncate font-mono text-[11px] text-slate-300"
            >
              {field.key}
            </label>
            {overridden ? (
              <span className="rounded border border-emerald-500/40 bg-emerald-500/10 px-1 py-0.5 font-mono text-[8px] uppercase tracking-wider text-emerald-300">
                override
              </span>
            ) : null}
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-1.5">
            <span className="font-mono text-[9px] uppercase tracking-wider text-slate-600">
              {field.type}
            </span>
            {numeric && field.minimum !== null ? (
              <span className="font-mono text-[9px] text-slate-600">
                {field.minimum}–{field.maximum ?? "∞"}
              </span>
            ) : null}
            <span className="font-mono text-[9px] text-slate-600">
              default: {String(field.default ?? "—")}
            </span>
          </div>
        </div>

        {field.type === "boolean" ? (
          <button
            id={`config-${field.key}`}
            type="button"
            role="switch"
            aria-checked={Boolean(value)}
            onClick={() => onChange(!value)}
            className={cn(
              "relative mt-0.5 h-5 w-9 shrink-0 rounded-full border transition-colors",
              value
                ? "border-emerald-400/50 bg-emerald-500/80"
                : "border-slate-700 bg-slate-800",
            )}
          >
            <span
              className={cn(
                "absolute top-0.5 h-3.5 w-3.5 rounded-full bg-white shadow transition-all",
                value ? "left-[18px]" : "left-0.5 bg-slate-400",
              )}
            />
          </button>
        ) : field.type === "enum" ? (
          <select
            id={`config-${field.key}`}
            value={String(value ?? "")}
            onChange={(event) => onChange(event.target.value)}
            className="input h-7 w-32 shrink-0 px-1.5 py-0 font-mono text-[11px]"
          >
            {(field.options ?? []).map((option) => (
              <option key={String(option)} value={String(option)}>
                {String(option)}
              </option>
            ))}
          </select>
        ) : numeric ? (
          <input
            id={`config-${field.key}`}
            type="number"
            min={field.minimum ?? undefined}
            max={field.maximum ?? undefined}
            step={step}
            value={Number(value ?? 0)}
            onChange={(event) => {
              const next = Number(event.target.value);
              onChange(field.type === "integer" ? Math.round(next) : next);
            }}
            className="input h-7 w-24 shrink-0 px-2 py-0 font-mono text-[11px]"
          />
        ) : (
          <input
            id={`config-${field.key}`}
            type="text"
            value={String(value ?? "")}
            onChange={(event) => onChange(event.target.value)}
            className="input h-7 w-36 shrink-0 px-2 py-0 font-mono text-[10px]"
          />
        )}
      </div>

      {showRange ? (
        <input
          type="range"
          min={minimum}
          max={maximum}
          step={step}
          value={Number(value ?? 0)}
          onChange={(event) => {
            const next = Number(event.target.value);
            onChange(field.type === "integer" ? Math.round(next) : next);
          }}
          className="mt-2 h-1 w-full cursor-pointer appearance-none rounded-full bg-slate-800 accent-emerald-400"
        />
      ) : null}
    </div>
  );
}
