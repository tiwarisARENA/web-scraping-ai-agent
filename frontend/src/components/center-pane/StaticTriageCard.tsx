import type { ReactNode } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  CloudOff,
  FileSearch,
  Gauge,
  Loader2,
  ShieldCheck,
} from "lucide-react";
import { useAgentStore } from "../../store/useAgentStore";
import type { StaticTriageState } from "../../types/agent";
import { cn, formatBytes, formatNumber } from "../../lib/utils";

function fromLatest(
  latest: ReturnType<typeof useAgentStore.getState>["latestResult"],
  staticOnly: boolean,
): StaticTriageState | null {
  const summary = latest?.stats?.static;
  if (!summary) return null;
  return {
    url: latest?.target_url ?? summary.final_url,
    finalUrl: summary.final_url,
    statusCode: summary.status_code,
    latencyMs: summary.elapsed_ms,
    contentSize: summary.content_length,
    contentChars: summary.markdown_chars,
    escalated:
      !staticOnly &&
      (!summary.sufficient ||
        summary.blocked ||
        summary.js_rendered ||
        summary.pagination_detected),
    escalationReason: summary.reason,
    sufficient: summary.sufficient,
    blocked: summary.blocked,
    jsRendered: summary.js_rendered,
    paginationDetected: summary.pagination_detected,
    title: summary.title,
    skipped: false,
  };
}

export function StaticTriageCard() {
  const liveStatic = useAgentStore((state) => state.staticResult);
  const latest = useAgentStore((state) => state.latestResult);
  const routingMode = useAgentStore((state) => state.routingMode);
  const runStatus = useAgentStore((state) => state.runStatus);
  const active =
    runStatus === "starting" ||
    runStatus === "streaming" ||
    runStatus === "paused";
  const view =
    liveStatic ??
    (active ? null : fromLatest(latest, routingMode === "static_only"));

  const waiting = !view && active;

  if (!view) {
    return (
      <section className="panel">
        <CardHeader />
        <div className="flex flex-col items-center justify-center gap-2 px-3 py-6 text-center">
          {waiting ? (
            <Loader2 className="h-5 w-5 animate-spin text-cyan-400" />
          ) : routingMode === "browserbase_only" ? (
            <CloudOff className="h-5 w-5 text-amber-400/70" />
          ) : (
            <FileSearch className="h-5 w-5 text-slate-600" />
          )}
          <p className="text-[11px] text-slate-400">
            {waiting
              ? "Waiting for the Tier-1 static fetch…"
              : routingMode === "browserbase_only"
                ? "Static path skipped — Browserbase routing forced."
                : "No static fetch telemetry yet. Launch a run to populate this card."}
          </p>
        </div>
      </section>
    );
  }

  const statusOk =
    view.statusCode !== null && view.statusCode >= 200 && view.statusCode < 300;
  const decision = view.skipped
    ? "SKIPPED"
    : view.escalated
      ? "ESCALATED"
      : view.sufficient
        ? "STATIC SATISFIED"
        : "STATIC INSUFFICIENT";
  const tone = view.skipped
    ? "slate"
    : view.escalated
      ? "amber"
      : view.sufficient
        ? "emerald"
        : "rose";

  return (
    <section className="panel">
      <CardHeader>
        <span
          className={cn(
            "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider",
            tone === "slate"
              ? "border-slate-700 bg-slate-800/60 text-slate-400"
              : tone === "amber"
                ? "border-amber-500/40 bg-amber-500/10 text-amber-300"
                : tone === "rose"
                  ? "border-rose-500/40 bg-rose-500/10 text-rose-300"
                  : "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
          )}
        >
          {view.skipped ? (
            <CloudOff className="h-3 w-3" />
          ) : view.escalated ? (
            <ArrowUpRight className="h-3 w-3" />
          ) : view.sufficient ? (
            <ShieldCheck className="h-3 w-3" />
          ) : (
            <AlertTriangle className="h-3 w-3" />
          )}
          {decision}
        </span>
      </CardHeader>

      <div className="grid grid-cols-2 gap-2 px-3 pb-2 sm:grid-cols-4">
        <Metric label="HTTP status">
          <span
            className={cn(
              "rounded border px-1.5 py-0.5 font-mono text-[11px]",
              view.statusCode === null
                ? "border-slate-700 text-slate-400"
                : statusOk
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                  : "border-rose-500/40 bg-rose-500/10 text-rose-300",
            )}
          >
            {view.statusCode ?? "—"}
          </span>
        </Metric>
        <Metric label="Fetch latency" icon={<Gauge className="h-3 w-3" />}>
          {view.latencyMs < 1 ? "<1" : formatNumber(Math.round(view.latencyMs))}
          <span className="ml-0.5 text-[9px] text-slate-500">ms</span>
        </Metric>
        <Metric label="DOM bytes">{formatBytes(view.contentSize)}</Metric>
        <Metric label="Markdown">
          {formatNumber(view.contentChars)}
          <span className="ml-0.5 text-[9px] text-slate-500">chars</span>
        </Metric>
      </div>

      <div className="px-3 pb-3">
        <div
          className={cn(
            "flex items-start gap-2 rounded-md border px-2.5 py-2 text-[11px] leading-relaxed",
            tone === "slate"
              ? "border-slate-700 bg-slate-800/40 text-slate-400"
              : tone === "amber"
                ? "border-amber-500/30 bg-amber-500/5 text-amber-200/90"
                : tone === "rose"
                  ? "border-rose-500/30 bg-rose-500/5 text-rose-200/90"
                  : "border-emerald-500/30 bg-emerald-500/5 text-emerald-200/90",
          )}
        >
          {view.skipped ? (
            <CloudOff className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          ) : view.escalated || !view.sufficient ? (
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          ) : (
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          )}
          <div className="min-w-0">
            <div className="font-mono text-[9px] uppercase tracking-wider opacity-70">
              {view.skipped
                ? "Escalation decision · skipped"
                : view.escalated
                  ? "Escalation decision · handoff to Browserbase"
                  : view.sufficient
                    ? "Escalation decision · statically sufficient"
                    : "Escalation decision · static path insufficient"}
            </div>
            <p className="break-words">{view.escalationReason || "—"}</p>
            {view.title ? (
              <p className="mt-0.5 truncate font-mono text-[9px] opacity-60">
                title: {view.title}
              </p>
            ) : null}
            <div className="mt-1 flex flex-wrap gap-1">
              <Flag active={view.sufficient} label="sufficient" good />
              <Flag active={view.blocked} label="blocked" />
              <Flag active={view.jsRendered} label="js-required" />
              <Flag active={view.paginationDetected} label="pagination" />
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}

function CardHeader({ children }: { children?: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-2 px-3 py-2">
      <div className="flex items-center gap-2">
        <FileSearch className="h-3.5 w-3.5 text-cyan-400" />
        <h3 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-300">
          Tier-1 · Static Triage
        </h3>
        <span className="font-mono text-[9px] text-slate-600">
          src/static_fetcher.py
        </span>
      </div>
      {children}
    </div>
  );
}

function Metric({
  label,
  icon,
  children,
}: {
  label: string;
  icon?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="rounded border border-slate-800 bg-slate-950/50 px-2 py-1.5">
      <div className="flex items-center gap-1 font-mono text-[8px] uppercase tracking-wider text-slate-600">
        {icon}
        {label}
      </div>
      <div className="mt-0.5 font-mono text-[11px] text-slate-200">{children}</div>
    </div>
  );
}

function Flag({
  active,
  label,
  good,
}: {
  active: boolean;
  label: string;
  good?: boolean;
}) {
  if (!active) return null;
  return (
    <span
      className={cn(
        "rounded border px-1 py-0.5 font-mono text-[8px] uppercase tracking-wider",
        good
          ? "border-emerald-500/30 text-emerald-300/80"
          : "border-amber-500/30 text-amber-300/80",
      )}
    >
      {label}
    </span>
  );
}
