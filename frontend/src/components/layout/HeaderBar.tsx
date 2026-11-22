import type { ReactNode } from "react";
import {
  Activity,
  Clock3,
  Coins,
  Cpu,
  Layers,
  PlayCircle,
  Settings2,
  Signal,
  SignalZero,
} from "lucide-react";
import { useAgentStore } from "../../store/useAgentStore";
import { cn, formatDuration, formatNumber, truncateMiddle } from "../../lib/utils";

const connectionTone: Record<string, string> = {
  booting: "border-slate-700 bg-slate-800/60 text-slate-300",
  connected: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  streaming: "border-cyan-500/40 bg-cyan-500/10 text-cyan-300",
  paused: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  error: "border-rose-500/40 bg-rose-500/10 text-rose-300",
  idle: "border-slate-700 bg-slate-800/60 text-slate-400",
};

const connectionLabel: Record<string, string> = {
  booting: "Connecting",
  connected: "Connected",
  streaming: "Streaming",
  paused: "Paused",
  error: "Offline",
  idle: "Idle",
};

const routingLabel: Record<string, string> = {
  auto: "Auto-Hybrid",
  static_only: "Static Only",
  browserbase_only: "Browserbase",
};

export function HeaderBar() {
  const connection = useAgentStore((state) => state.connection);
  const meta = useAgentStore((state) => state.meta);
  const elapsedMs = useAgentStore((state) => state.elapsedMs);
  const totalTokens = useAgentStore((state) => state.totalTokens);
  const currentTier = useAgentStore((state) => state.currentTier);
  const routingMode = useAgentStore((state) => state.routingMode);
  const runStatus = useAgentStore((state) => state.runStatus);
  const startRun = useAgentStore((state) => state.startRun);
  const toggleConfigDrawer = useAgentStore((state) => state.toggleConfigDrawer);
  const overrideCount = useAgentStore(
    (state) => Object.keys(state.configOverrides).length,
  );

  const streaming = runStatus === "streaming" || runStatus === "starting";

  return (
    <header className="flex h-16 shrink-0 items-center justify-between gap-4 border-b border-slate-800 bg-slate-950/95 px-4 backdrop-blur">
      <div className="flex min-w-0 items-center gap-3">
        <div className="flex h-9 w-9 items-center justify-center rounded-md border border-emerald-500/30 bg-emerald-500/10 text-emerald-300 shadow-glow">
          <Activity className="h-5 w-5" />
        </div>
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h1 className="truncate text-sm font-semibold tracking-[0.16em] text-slate-100">
              NEMOTRON MISSION CONTROL
            </h1>
            <span
              className={cn(
                "inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono text-[10px] uppercase tracking-wider",
                connectionTone[connection] ?? connectionTone.idle,
              )}
            >
              <span
                className={cn(
                  "h-1.5 w-1.5 rounded-full",
                  connection === "streaming" && "animate-pulse-dot bg-cyan-400",
                  connection === "connected" && "bg-emerald-400",
                  connection === "paused" && "bg-amber-400",
                  connection === "error" && "bg-rose-400",
                  connection === "booting" && "animate-pulse-dot bg-slate-400",
                  connection === "idle" && "bg-slate-500",
                )}
              />
              {connectionLabel[connection] ?? "Idle"}
            </span>
          </div>
          <p className="truncate text-[11px] text-slate-500">
            Hybrid static + Browserbase orchestration console
          </p>
        </div>
      </div>

      <div className="flex min-w-0 items-center gap-2">
        <div className="hidden min-w-0 items-center gap-2 rounded-md border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 xl:flex">
          <Cpu className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
          <span className="font-mono text-[11px] text-slate-300" title={meta?.model}>
            {truncateMiddle(meta?.model ?? "model unavailable", 34)}
          </span>
          {meta?.provider ? (
            <span className="rounded border border-slate-700 px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider text-slate-400">
              {meta.provider}
            </span>
          ) : null}
        </div>

        <div className="hidden items-center gap-2 md:flex">
          <Telemetry icon={<Clock3 className="h-3.5 w-3.5" />} label="Elapsed">
            {formatDuration(elapsedMs)}
          </Telemetry>
          <Telemetry icon={<Coins className="h-3.5 w-3.5" />} label="Tokens">
            {formatNumber(totalTokens)}
          </Telemetry>
          <Telemetry
            icon={currentTier === "browserbase" ? <Layers className="h-3.5 w-3.5" /> : <Signal className="h-3.5 w-3.5" />}
            label="Tier"
            tone={
              currentTier === "browserbase"
                ? "text-amber-300 border-amber-500/30"
                : currentTier === "static"
                  ? "text-emerald-300 border-emerald-500/30"
                  : "text-slate-400 border-slate-700"
            }
          >
            {currentTier === "browserbase"
              ? "Tier-2 Browserbase"
              : currentTier === "static"
                ? "Tier-1 Static"
                : "—"}
          </Telemetry>
          <Telemetry icon={<SignalZero className="h-3.5 w-3.5" />} label="Route">
            {routingLabel[routingMode]}
          </Telemetry>
        </div>

        <button
          type="button"
          onClick={() => void startRun(true)}
          disabled={streaming}
          className="btn btn-secondary hidden sm:inline-flex"
          title="Replay output/results.json through the simulated SSE pipeline"
        >
          <PlayCircle className="h-4 w-4" />
          Replay Saved Run
        </button>

        <button
          type="button"
          onClick={() => toggleConfigDrawer()}
          className="btn btn-secondary relative"
          title="Runtime configuration"
        >
          <Settings2 className="h-4 w-4" />
          <span className="hidden lg:inline">Settings</span>
          {overrideCount > 0 ? (
            <span className="absolute -right-1.5 -top-1.5 flex h-4 min-w-4 items-center justify-center rounded-full border border-emerald-400/40 bg-emerald-500 px-1 font-mono text-[9px] font-bold text-slate-950">
              {overrideCount}
            </span>
          ) : null}
        </button>
      </div>
    </header>
  );
}

function Telemetry({
  icon,
  label,
  tone,
  children,
}: {
  icon: ReactNode;
  label: string;
  tone?: string;
  children: ReactNode;
}) {
  return (
    <div
      className={cn(
        "flex items-center gap-1.5 rounded-md border border-slate-800 bg-slate-900/70 px-2 py-1.5",
        tone,
      )}
    >
      <span className="text-slate-500">{icon}</span>
      <span className="font-mono text-[9px] uppercase tracking-wider text-slate-500">
        {label}
      </span>
      <span className="font-mono text-[11px] text-slate-200">{children}</span>
    </div>
  );
}
