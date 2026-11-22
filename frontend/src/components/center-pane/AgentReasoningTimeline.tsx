import { useEffect, useMemo, useRef, useState } from "react";
import type { LucideIcon } from "lucide-react";
import {
  Brain,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ChevronsRight,
  Clock3,
  Coins,
  Cpu,
  Eye,
  FileJson,
  Hand,
  Loader2,
  MousePointerClick,
  Navigation,
  Terminal,
} from "lucide-react";
import { useAgentStore } from "../../store/useAgentStore";
import type { TimelineStep } from "../../types/agent";
import { cn, formatDuration, formatNumber, truncateMiddle } from "../../lib/utils";

const ACTION_ICONS: Record<string, LucideIcon> = {
  observe: Eye,
  act: MousePointerClick,
  paginate: ChevronsRight,
  extract: FileJson,
  goto: Navigation,
  finish: CheckCircle2,
  human_intervention: Hand,
  reason: Brain,
};

const ACTION_TONES: Record<string, string> = {
  observe: "border-cyan-500/40 bg-cyan-500/10 text-cyan-300",
  act: "border-violet-500/40 bg-violet-500/10 text-violet-300",
  paginate: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  extract: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  goto: "border-sky-500/40 bg-sky-500/10 text-sky-300",
  finish: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  human_intervention: "border-rose-500/40 bg-rose-500/10 text-rose-300",
  reason: "border-slate-600 bg-slate-800/60 text-slate-300",
};

function statusDot(status: string): string {
  if (status === "failed" || status === "error") return "bg-rose-400";
  if (status === "thinking") return "animate-pulse-dot bg-cyan-400";
  return "bg-emerald-400";
}

export function AgentReasoningTimeline() {
  const liveSteps = useAgentStore((state) => state.steps);
  const latest = useAgentStore((state) => state.latestResult);
  const runStatus = useAgentStore((state) => state.runStatus);
  const meta = useAgentStore((state) => state.meta);
  const [expanded, setExpanded] = useState<number | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const active =
    runStatus === "starting" || runStatus === "streaming" || runStatus === "paused";

  const steps = useMemo<TimelineStep[]>(() => {
    if (liveSteps.length > 0) return liveSteps;
    if (!latest || active) return [];
    return latest.action_log.map((record) => ({
      step: record.step,
      actionType: record.action,
      target: record.url || record.instruction,
      status: record.success === false ? "failed" : "success",
      durationMs: 0,
      thought: record.detail,
      modelName: latest.stats.llm_usage?.model ?? meta?.model ?? "",
      tokensUsed: 0,
      timestamp: record.timestamp,
      detail: record.detail,
    }));
  }, [liveSteps, latest, meta?.model, active]);

  const reasoningTokens =
    steps.reduce((sum, step) => sum + step.tokensUsed, 0) ||
    latest?.stats.llm_usage?.reasoning_tokens ||
    0;

  useEffect(() => {
    const element = scrollRef.current;
    if (element) {
      element.scrollTop = element.scrollHeight;
    }
  }, [steps.length]);

  return (
    <section className="panel flex min-h-0 flex-col">
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-800/80 px-3 py-2">
        <div className="flex items-center gap-2">
          <Brain className="h-3.5 w-3.5 text-emerald-400" />
          <h3 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-300">
            Agent Reasoning Timeline
          </h3>
          <span className="hidden font-mono text-[9px] text-slate-600 sm:inline">
            src/agent.py · src/llm_client.py
          </span>
        </div>
        <div className="flex items-center gap-2 font-mono text-[9px] text-slate-500">
          <span className="rounded border border-slate-800 bg-slate-950 px-1.5 py-0.5">
            {steps.length} step{steps.length === 1 ? "" : "s"}
          </span>
          <span className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-950 px-1.5 py-0.5">
            <Coins className="h-2.5 w-2.5" />
            {formatNumber(reasoningTokens)} reasoning
          </span>
        </div>
      </div>

      <div
        ref={scrollRef}
        className="min-h-[120px] flex-1 space-y-1.5 overflow-y-auto p-2"
      >
        {steps.length === 0 ? (
          <div className="flex h-full min-h-[120px] flex-col items-center justify-center gap-1.5 text-center">
            {active ? (
              <Loader2 className="h-5 w-5 animate-spin text-emerald-400/70" />
            ) : (
              <Terminal className="h-5 w-5 text-slate-600" />
            )}
            <p className="text-[11px] text-slate-400">
              {active
                ? "Awaiting planner reasoning and action telemetry…"
                : "No reasoning steps yet."}
            </p>
            <p className="max-w-sm text-[10px] text-slate-600">
              Every planner decision, action dispatch, and extraction is streamed
              here as an expandable step record.
            </p>
          </div>
        ) : (
          steps.map((step) => {
            const Icon = ACTION_ICONS[step.actionType] ?? Terminal;
            const tone =
              ACTION_TONES[step.actionType] ?? ACTION_TONES.reason;
            const isOpen = expanded === step.step;
            return (
              <article
                key={`${step.step}-${step.actionType}-${step.timestamp}`}
                className="overflow-hidden rounded-md border border-slate-800 bg-slate-950/40"
              >
                <button
                  type="button"
                  onClick={() => setExpanded(isOpen ? null : step.step)}
                  className="flex w-full items-center gap-2 px-2 py-1.5 text-left hover:bg-slate-900/60"
                >
                  <span
                    className={cn(
                      "flex h-6 w-6 shrink-0 items-center justify-center rounded border",
                      tone,
                    )}
                  >
                    <Icon className="h-3.5 w-3.5" />
                  </span>
                  <span className="shrink-0 font-mono text-[9px] text-slate-500">
                    #{String(step.step).padStart(2, "0")}
                  </span>
                  <span
                    className={cn(
                      "shrink-0 rounded border px-1 py-0.5 font-mono text-[8px] uppercase tracking-wider",
                      tone,
                    )}
                  >
                    {step.actionType}
                  </span>
                  <span
                    className="min-w-0 flex-1 truncate font-mono text-[10px] text-slate-400"
                    title={step.target ?? ""}
                  >
                    {step.target ? truncateMiddle(step.target, 70) : "—"}
                  </span>
                  {step.tokensUsed > 0 ? (
                    <span className="hidden shrink-0 items-center gap-0.5 font-mono text-[8px] text-slate-600 sm:inline-flex">
                      <Cpu className="h-2.5 w-2.5" />
                      {formatNumber(step.tokensUsed)}
                    </span>
                  ) : null}
                  <span className="inline-flex shrink-0 items-center gap-0.5 font-mono text-[8px] text-slate-500">
                    <Clock3 className="h-2.5 w-2.5" />
                    {step.durationMs > 0 ? formatDuration(step.durationMs) : "—"}
                  </span>
                  <span
                    className={cn("h-1.5 w-1.5 shrink-0 rounded-full", statusDot(step.status))}
                    title={step.status}
                  />
                  {isOpen ? (
                    <ChevronDown className="h-3 w-3 shrink-0 text-slate-500" />
                  ) : (
                    <ChevronRight className="h-3 w-3 shrink-0 text-slate-600" />
                  )}
                </button>

                {isOpen ? (
                  <div className="border-t border-slate-800/70 bg-slate-950/60 px-2 py-2">
                    <div className="mb-1 flex flex-wrap items-center gap-1.5">
                      <span className="font-mono text-[8px] uppercase tracking-wider text-slate-600">
                        thought trace
                      </span>
                      {step.modelName ? (
                        <span className="rounded border border-slate-800 bg-slate-900 px-1 py-0.5 font-mono text-[8px] text-cyan-300/80">
                          {truncateMiddle(step.modelName, 34)}
                        </span>
                      ) : null}
                      {step.detail ? (
                        <span className="rounded border border-slate-800 bg-slate-900 px-1 py-0.5 font-mono text-[8px] text-slate-500">
                          {step.detail}
                        </span>
                      ) : null}
                    </div>
                    <pre className="max-h-52 overflow-auto whitespace-pre-wrap break-words rounded border border-slate-800/70 bg-slate-900/60 p-2 font-mono text-[10px] leading-relaxed text-slate-300">
                      {step.thought ||
                        "No chain-of-thought was persisted for this step. The audit record only contains the action and its outcome."}
                    </pre>
                  </div>
                ) : null}
              </article>
            );
          })
        )}
      </div>
    </section>
  );
}
