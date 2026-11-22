import { useState } from "react";
import type { ReactNode } from "react";
import {
  Check,
  CloudOff,
  Copy,
  ExternalLink,
  Loader2,
  MonitorPlay,
  Pause,
  Play,
  RefreshCw,
  ShieldAlert,
  Square,
} from "lucide-react";
import { useAgentStore } from "../../store/useAgentStore";
import type { BrowserSessionState } from "../../types/agent";
import { cn, truncateMiddle } from "../../lib/utils";

function sessionTone(status: BrowserSessionState["status"]): string {
  if (status === "connected") {
    return "border-emerald-500/40 bg-emerald-500/10 text-emerald-300";
  }
  if (status === "paused_for_human") {
    return "border-amber-500/40 bg-amber-500/10 text-amber-300";
  }
  return "border-slate-700 bg-slate-800/60 text-slate-400";
}

export function BrowserbaseViewport() {
  const session = useAgentStore((state) => state.browserSession);
  const routingMode = useAgentStore((state) => state.routingMode);
  const runStatus = useAgentStore((state) => state.runStatus);
  const controlRun = useAgentStore((state) => state.controlRun);
  const [copied, setCopied] = useState(false);
  const [frameKey, setFrameKey] = useState(0);

  const active =
    runStatus === "streaming" || runStatus === "starting" || runStatus === "paused";
  const isLive = Boolean(
    session &&
      session.debuggerUrl &&
      session.status !== "closed" &&
      active,
  );
  const paused = session?.status === "paused_for_human";

  const copySession = async () => {
    if (!session?.sessionId) return;
    try {
      await navigator.clipboard.writeText(session.sessionId);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      setCopied(false);
    }
  };

  return (
    <section className="panel">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-3 py-2">
        <div className="flex items-center gap-2">
          <MonitorPlay className="h-3.5 w-3.5 text-amber-400" />
          <h3 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-300">
            Tier-2 · Browserbase Viewport
          </h3>
          <span className="font-mono text-[9px] text-slate-600">
            src/browser_session.py
          </span>
        </div>
        {session ? (
          <span
            className={cn(
              "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider",
              sessionTone(session.status),
            )}
          >
            <span
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                session.status === "connected" && "animate-pulse-dot bg-emerald-400",
                session.status === "paused_for_human" && "bg-amber-400",
                session.status === "closed" && "bg-slate-500",
              )}
            />
            {session.status === "paused_for_human"
              ? "paused for human"
              : session.status}
          </span>
        ) : (
          <span className="rounded border border-slate-700 bg-slate-800/60 px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider text-slate-500">
            no session
          </span>
        )}
      </div>

      {session ? (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-slate-800/60 bg-slate-950/40 px-3 py-1.5">
          <button
            type="button"
            onClick={() => void copySession()}
            className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-1.5 py-1 font-mono text-[9px] text-slate-400 hover:border-slate-700 hover:text-slate-200"
            title={session.sessionId}
          >
            {copied ? (
              <Check className="h-3 w-3 text-emerald-400" />
            ) : (
              <Copy className="h-3 w-3" />
            )}
            {copied ? "copied" : truncateMiddle(session.sessionId, 30)}
          </button>

          {session.debuggerUrl ? (
            <>
              <a
                href={session.debuggerUrl}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-1.5 py-1 font-mono text-[9px] text-slate-400 hover:border-slate-700 hover:text-slate-200"
              >
                <ExternalLink className="h-3 w-3" />
                New tab
              </a>
              {isLive ? (
                <button
                  type="button"
                  onClick={() => setFrameKey((value) => value + 1)}
                  className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-1.5 py-1 font-mono text-[9px] text-slate-400 hover:border-slate-700 hover:text-slate-200"
                >
                  <RefreshCw className="h-3 w-3" />
                  Reload
                </button>
              ) : null}
            </>
          ) : null}

          <div className="ml-auto flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => void controlRun("pause")}
              disabled={!isLive || paused}
              className="inline-flex items-center gap-1 rounded border border-amber-500/30 bg-amber-500/5 px-1.5 py-1 font-mono text-[9px] text-amber-300 disabled:cursor-not-allowed disabled:opacity-35"
              title="Hold the autonomous loop so a human can resolve login/CAPTCHA in the live viewport"
            >
              <Pause className="h-3 w-3" />
              Pause for Login / CAPTCHA
            </button>
            <button
              type="button"
              onClick={() => void controlRun("resume")}
              disabled={!isLive || !paused}
              className="inline-flex items-center gap-1 rounded border border-emerald-500/30 bg-emerald-500/5 px-1.5 py-1 font-mono text-[9px] text-emerald-300 disabled:cursor-not-allowed disabled:opacity-35"
            >
              <Play className="h-3 w-3" />
              Resume Autonomous Loop
            </button>
            <button
              type="button"
              onClick={() => void controlRun("abort")}
              disabled={!isLive}
              className="inline-flex items-center gap-1 rounded border border-rose-500/30 bg-rose-500/5 px-1.5 py-1 font-mono text-[9px] text-rose-300 disabled:cursor-not-allowed disabled:opacity-35"
            >
              <Square className="h-3 w-3" />
              Abort
            </button>
          </div>
        </div>
      ) : null}

      <div className="relative h-[260px] bg-slate-950">
        {isLive && session?.debuggerUrl ? (
          <>
            <iframe
              key={frameKey}
              src={session.debuggerUrl}
              title={`Browserbase session ${session.sessionId}`}
              className="h-full w-full border-0 bg-slate-950"
              allow="clipboard-read; clipboard-write; fullscreen"
            />
            {paused ? (
              <div className="pointer-events-none absolute inset-x-0 bottom-0 flex items-start gap-2 border-t border-amber-500/40 bg-amber-950/90 px-3 py-2 text-[10px] leading-relaxed text-amber-200 backdrop-blur">
                <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>
                  Agent paused for human takeover. Resolve the login, CAPTCHA, or 2FA
                  challenge in this viewport, then press Resume Autonomous Loop.
                  {session.reason ? (
                    <span className="ml-1 font-mono text-[9px] opacity-70">
                      ({session.reason})
                    </span>
                  ) : null}
                </span>
              </div>
            ) : null}
          </>
        ) : routingMode === "static_only" ? (
          <Placeholder
            icon={<CloudOff className="h-6 w-6 text-cyan-400/60" />}
            title="Cloud browser disabled"
            body="Static-only routing does not create a Browserbase session. Switch to Auto-Hybrid or Force Browserbase to inspect a live viewport."
          />
        ) : active && !session ? (
          <Placeholder
            icon={<Loader2 className="h-6 w-6 animate-spin text-amber-400/70" />}
            title="Waiting for Browserbase session"
            body="The agent will publish the session id and debugger URL as soon as the Stagehand browser is connected."
          />
        ) : session?.status === "closed" ? (
          <Placeholder
            icon={<MonitorPlay className="h-6 w-6 text-slate-600" />}
            title="Session closed"
            body={
              session.reason ||
              "This Browserbase session has ended. Session recordings and logs remain available in the Browserbase dashboard."
            }
            action={
              session.debuggerUrl ? (
                <a
                  href={session.debuggerUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="btn btn-secondary mt-2"
                >
                  <ExternalLink className="h-3.5 w-3.5" />
                  Open archived session
                </a>
              ) : null
            }
          />
        ) : (
          <Placeholder
            icon={<MonitorPlay className="h-6 w-6 text-slate-600" />}
            title="Viewport idle"
            body="Launch a run with Auto-Hybrid or Force Browserbase to stream the cloud browser debugger here."
          />
        )}
      </div>
    </section>
  );
}

function Placeholder({
  icon,
  title,
  body,
  action,
}: {
  icon: ReactNode;
  title: string;
  body: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-1.5 px-6 text-center">
      {icon}
      <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-400">
        {title}
      </p>
      <p className="max-w-md text-[10px] leading-relaxed text-slate-500">{body}</p>
      {action}
    </div>
  );
}
