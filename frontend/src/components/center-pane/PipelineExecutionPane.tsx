import type { ReactNode } from "react";
import {
  ArrowRight,
  Brain,
  Database,
  Loader2,
  MonitorPlay,
  ScanSearch,
} from "lucide-react";
import { useAgentStore } from "../../store/useAgentStore";
import { cn, hostOf, statusTone } from "../../lib/utils";
import { StaticTriageCard } from "./StaticTriageCard";
import { BrowserbaseViewport } from "./BrowserbaseViewport";
import { AgentReasoningTimeline } from "./AgentReasoningTimeline";

const STATUS_LABEL: Record<string, string> = {
  idle: "idle",
  starting: "starting",
  streaming: "streaming",
  paused: "paused",
  completed: "completed",
  error: "error",
};

export function PipelineExecutionPane() {
  const runStatus = useAgentStore((state) => state.runStatus);
  const currentTier = useAgentStore((state) => state.currentTier);
  const steps = useAgentStore((state) => state.steps);
  const browserSession = useAgentStore((state) => state.browserSession);
  const urls = useAgentStore((state) => state.urls);
  const target = urls.split(/\r?\n/).map((value) => value.trim()).filter(Boolean)[0];

  return (
    <main className="flex h-full min-h-0 flex-col bg-slate-950">
      <div className="flex h-10 shrink-0 items-center justify-between gap-2 border-b border-slate-800 px-3">
        <div className="flex min-w-0 items-center gap-2">
          <span className="font-mono text-[10px] text-slate-600">02</span>
          <h2 className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-200">
            Live Pipeline
          </h2>
          <span className="truncate font-mono text-[9px] text-slate-600" title={target}>
            {target ? hostOf(target) : "no target"}
          </span>
        </div>
        <span
          className={cn(
            "inline-flex shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider",
            statusTone(
              runStatus === "completed"
                ? "SUCCESS"
                : runStatus === "error"
                  ? "FAILED"
                  : runStatus,
            ),
          )}
        >
          {(runStatus === "streaming" || runStatus === "starting") && (
            <Loader2 className="h-2.5 w-2.5 animate-spin" />
          )}
          {STATUS_LABEL[runStatus] ?? runStatus}
        </span>
      </div>

      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3">
        <div className="flex items-center gap-1 rounded-md border border-slate-800 bg-slate-900/40 px-2 py-1.5">
          <PipelineNode
            icon={<ScanSearch className="h-3 w-3" />}
            label="Static"
            sub="Tier-1"
            active={runStatus !== "idle" || currentTier === "static"}
            tone="emerald"
          />
          <ArrowRight className="h-3 w-3 shrink-0 text-slate-700" />
          <PipelineNode
            icon={<MonitorPlay className="h-3 w-3" />}
            label="Browserbase"
            sub="Tier-2"
            active={
              currentTier === "browserbase" ||
              Boolean(browserSession && browserSession.status !== "closed")
            }
            tone="amber"
          />
          <ArrowRight className="h-3 w-3 shrink-0 text-slate-700" />
          <PipelineNode
            icon={<Brain className="h-3 w-3" />}
            label="Reasoning"
            sub="Nemotron"
            active={steps.length > 0}
            tone="cyan"
          />
          <ArrowRight className="h-3 w-3 shrink-0 text-slate-700" />
          <PipelineNode
            icon={<Database className="h-3 w-3" />}
            label="Output"
            sub="Validated"
            active={runStatus === "completed"}
            tone="emerald"
          />
        </div>

        <StaticTriageCard />
        <BrowserbaseViewport />
        <AgentReasoningTimeline />
      </div>
    </main>
  );
}

function PipelineNode({
  icon,
  label,
  sub,
  active,
  tone,
}: {
  icon: ReactNode;
  label: string;
  sub: string;
  active: boolean;
  tone: "emerald" | "amber" | "cyan";
}) {
  const tones = {
    emerald: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
    amber: "border-amber-500/40 bg-amber-500/10 text-amber-300",
    cyan: "border-cyan-500/40 bg-cyan-500/10 text-cyan-300",
  };
  return (
    <div
      className={cn(
        "flex min-w-0 flex-1 items-center gap-1.5 rounded border px-1.5 py-1",
        active ? tones[tone] : "border-slate-800 bg-slate-950 text-slate-600",
      )}
    >
      {icon}
      <div className="min-w-0">
        <div className="truncate font-mono text-[9px] uppercase tracking-wider">
          {label}
        </div>
        <div className="font-mono text-[8px] opacity-60">{sub}</div>
      </div>
    </div>
  );
}
