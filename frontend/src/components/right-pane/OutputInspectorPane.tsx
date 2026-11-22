import { useMemo, useState } from "react";
import type { ReactNode } from "react";
import {
  AlertTriangle,
  ArrowDownAZ,
  ArrowUpAZ,
  Braces,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Database,
  Download,
  FileJson,
  FileSpreadsheet,
  MinusCircle,
  Search,
  ShieldCheck,
  Table2,
  XCircle,
} from "lucide-react";
import { useAgentStore } from "../../store/useAgentStore";
import type { JsonSchemaNode, ScrapeData } from "../../types/agent";
import {
  buildCurl,
  cn,
  columnsForRows,
  computeValidation,
  copyText,
  downloadFile,
  extractRows,
  formatNumber,
  formatTimestamp,
  hostOf,
  statusTone,
  toCsv,
} from "../../lib/utils";

type TabId = "table" | "json" | "schema";

const TABS: { id: TabId; label: string; icon: ReactNode }[] = [
  { id: "table", label: "Data Table", icon: <Table2 className="h-3 w-3" /> },
  { id: "json", label: "JSON Tree", icon: <Braces className="h-3 w-3" /> },
  { id: "schema", label: "Schema Validation", icon: <ShieldCheck className="h-3 w-3" /> },
];

export function OutputInspectorPane() {
  const meta = useAgentStore((state) => state.meta);
  const latestResult = useAgentStore((state) => state.latestResult);
  const completedResult = useAgentStore((state) => state.completedResult);
  const finalData = useAgentStore((state) => state.finalData);
  const schemaName = useAgentStore((state) => state.schemaName);
  const urls = useAgentStore((state) => state.urls);
  const prompt = useAgentStore((state) => state.prompt);
  const routingMode = useAgentStore((state) => state.routingMode);
  const configOverrides = useAgentStore((state) => state.configOverrides);
  const runStatus = useAgentStore((state) => state.runStatus);

  const [tab, setTab] = useState<TabId>("table");
  const [copied, setCopied] = useState<"json" | "curl" | null>(null);

  const live =
    runStatus === "starting" || runStatus === "streaming" || runStatus === "paused";
  const result = completedResult ?? (live ? null : latestResult);
  const data = (finalData ?? (live ? null : result?.data) ?? null) as ScrapeData | null;
  const rows = useMemo(() => extractRows(data), [data]);
  const activeSchema = useMemo(
    () =>
      meta?.schemas.find((schema) => schema.name === (result?.schema_name ?? schemaName)) ??
      meta?.schemas.find((schema) => schema.name === schemaName) ??
      null,
    [meta, result?.schema_name, schemaName],
  );
  const validation = useMemo(
    () => computeValidation(activeSchema, data),
    [activeSchema, data],
  );

  const flashCopied = (kind: "json" | "curl") => {
    setCopied(kind);
    window.setTimeout(() => setCopied(null), 1500);
  };

  const handleCopyJson = async () => {
    if (!data) return;
    if (await copyText(JSON.stringify(data, null, 2))) flashCopied("json");
  };

  const handleCopyCurl = async () => {
    const curl = buildCurl({
      urls: urls
        .split(/[\n,]+/)
        .map((value) => value.trim())
        .filter(Boolean),
      prompt,
      schema_name: schemaName,
      routing_mode: routingMode,
      config_overrides: configOverrides,
    });
    if (await copyText(curl)) flashCopied("curl");
  };

  const handleDownloadJson = () => {
    const payload = result ?? data;
    if (!payload) return;
    downloadFile(
      "results.json",
      JSON.stringify(payload, null, 2),
      "application/json",
    );
  };

  const handleDownloadCsv = () => {
    if (!rows.length) return;
    downloadFile(`results-${Date.now()}.csv`, toCsv(rows), "text/csv;charset=utf-8");
  };

  return (
    <aside className="flex h-full min-h-0 flex-col bg-slate-900/40">
      <div className="flex h-10 shrink-0 items-center justify-between gap-2 border-b border-slate-800 px-3">
        <div className="flex min-w-0 items-center gap-2">
          <span className="font-mono text-[10px] text-slate-600">03</span>
          <h2 className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-200">
            Structured Output
          </h2>
          <span className="hidden truncate font-mono text-[9px] text-slate-600 lg:inline">
            output/results.json
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {result ? (
            <span
              className={cn(
                "rounded border px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider",
                statusTone(result.status),
              )}
            >
              {result.status}
            </span>
          ) : null}
          <span className="rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 font-mono text-[9px] text-slate-400">
            {formatNumber(rows.length)} row{rows.length === 1 ? "" : "s"}
          </span>
        </div>
      </div>

      <div className="flex shrink-0 flex-col gap-1.5 border-b border-slate-800 px-2 pt-2">
        <div className="flex rounded-md border border-slate-800 bg-slate-950 p-0.5">
          {TABS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setTab(item.id)}
              className={cn(
                "flex flex-1 items-center justify-center gap-1.5 rounded px-2 py-1.5 font-mono text-[10px] uppercase tracking-wider transition-colors",
                tab === item.id
                  ? "bg-slate-800 text-slate-100 shadow-sm"
                  : "text-slate-500 hover:text-slate-300",
              )}
            >
              {item.icon}
              <span className="hidden xl:inline">{item.label}</span>
              <span className="xl:hidden">{item.label.split(" ")[0]}</span>
            </button>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-1.5 pb-1.5 font-mono text-[9px] text-slate-600">
          <span className="inline-flex items-center gap-1">
            <Database className="h-2.5 w-2.5" />
            {activeSchema?.name ?? "no schema"}
          </span>
          {result ? (
            <>
              <span className="text-slate-700">·</span>
              <span>{hostOf(result.target_url)}</span>
              <span className="text-slate-700">·</span>
              <span>{formatTimestamp(result.finished_at)}</span>
              <span className="text-slate-700">·</span>
              <span className="uppercase">{result.mode}</span>
            </>
          ) : (
            <span>· no saved payload</span>
          )}
          {runStatus === "streaming" || runStatus === "starting" || runStatus === "paused" ? (
            <span className="ml-auto rounded border border-cyan-500/30 bg-cyan-500/10 px-1 py-0.5 text-cyan-300">
              live run in progress
            </span>
          ) : null}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-hidden">
        {tab === "table" ? (
          <DataTableView rows={rows} />
        ) : tab === "json" ? (
          <div className="flex h-full min-h-0 flex-col">
            <div className="flex shrink-0 items-center justify-between border-b border-slate-800/60 px-2 py-1.5">
              <span className="font-mono text-[9px] uppercase tracking-wider text-slate-600">
                syntax-highlighted tree
              </span>
              <button
                type="button"
                onClick={() => void handleCopyJson()}
                disabled={!data}
                className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-950 px-1.5 py-1 font-mono text-[9px] text-slate-400 disabled:opacity-40 hover:text-slate-200"
              >
                {copied === "json" ? (
                  <Check className="h-3 w-3 text-emerald-400" />
                ) : (
                  <Copy className="h-3 w-3" />
                )}
                {copied === "json" ? "copied" : "Copy JSON"}
              </button>
            </div>
            <div className="min-h-0 flex-1 overflow-auto p-2">
              {data ? (
                <JsonTree value={data} name="root" depth={0} />
              ) : (
                <EmptyPanel
                  icon={<FileJson className="h-6 w-6 text-slate-600" />}
                  title="No payload"
                  body="Run the agent or replay the saved run to populate the JSON viewer."
                />
              )}
            </div>
          </div>
        ) : (
          <SchemaValidationView validation={validation} schemaName={activeSchema?.name ?? "—"} hasData={Boolean(data)} />
        )}
      </div>

      <div className="shrink-0 border-t border-slate-800 bg-slate-950/70 p-2">
        <div className="grid grid-cols-3 gap-1.5">
          <button
            type="button"
            onClick={handleDownloadJson}
            disabled={!data && !result}
            className="btn btn-secondary px-1.5 py-1.5 font-mono text-[9px]"
            title="Download output/results.json"
          >
            <Download className="h-3 w-3" />
            results.json
          </button>
          <button
            type="button"
            onClick={handleDownloadCsv}
            disabled={!rows.length}
            className="btn btn-secondary px-1.5 py-1.5 font-mono text-[9px]"
            title="Export extracted rows to CSV"
          >
            <FileSpreadsheet className="h-3 w-3" />
            Export CSV
          </button>
          <button
            type="button"
            onClick={() => void handleCopyCurl()}
            className="btn btn-secondary px-1.5 py-1.5 font-mono text-[9px]"
            title="Copy a cURL request for POST /api/runs"
          >
            {copied === "curl" ? (
              <Check className="h-3 w-3 text-emerald-400" />
            ) : (
              <Copy className="h-3 w-3" />
            )}
            {copied === "curl" ? "copied" : "API cURL"}
          </button>
        </div>
      </div>
    </aside>
  );
}

function DataTableView({ rows }: { rows: Record<string, unknown>[] }) {
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<{ key: string; direction: "asc" | "desc" } | null>(
    null,
  );
  const [expanded, setExpanded] = useState<number | null>(null);
  const columns = useMemo(() => columnsForRows(rows), [rows]);

  const visible = useMemo(() => {
    const needle = search.trim().toLowerCase();
    let next = needle
      ? rows.filter((row) => JSON.stringify(row).toLowerCase().includes(needle))
      : rows.slice();
    if (sort) {
      next = next.sort((a, b) => compareValues(a[sort.key], b[sort.key]) * (sort.direction === "asc" ? 1 : -1));
    }
    return next;
  }, [rows, search, sort]);

  const toggleSort = (key: string) => {
    setSort((current) => {
      if (current?.key === key) {
        return { key, direction: current.direction === "asc" ? "desc" : "asc" };
      }
      return { key, direction: "asc" };
    });
  };

  if (!rows.length) {
    return (
      <EmptyPanel
        icon={<Database className="h-6 w-6 text-slate-600" />}
        title="No records"
        body="The current payload contains no list items. Inspect the JSON tab for scalar output or launch a run."
      />
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center gap-1.5 border-b border-slate-800/60 px-2 py-1.5">
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-600" />
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Filter rows…"
            className="input h-7 w-full py-0 pl-7 pr-2 font-mono text-[10px]"
          />
        </div>
        <span className="shrink-0 font-mono text-[9px] text-slate-500">
          {formatNumber(visible.length)}/{formatNumber(rows.length)}
        </span>
        {sort ? (
          <button
            type="button"
            onClick={() => setSort(null)}
            className="shrink-0 rounded border border-slate-800 bg-slate-950 px-1.5 py-1 font-mono text-[8px] uppercase tracking-wider text-slate-400 hover:text-slate-200"
          >
            clear sort
          </button>
        ) : null}
      </div>

      <div className="min-h-0 flex-1 overflow-auto">
        <table className="w-full border-collapse text-left">
          <thead className="sticky top-0 z-10 bg-slate-900">
            <tr className="border-b border-slate-800">
              {columns.map((column) => {
                const active = sort?.key === column;
                return (
                  <th
                    key={column}
                    className="whitespace-nowrap border-r border-slate-800/60 px-1.5 py-1.5 last:border-r-0"
                  >
                    <button
                      type="button"
                      onClick={() => toggleSort(column)}
                      className="inline-flex items-center gap-1 font-mono text-[9px] uppercase tracking-wider text-slate-500 hover:text-slate-200"
                    >
                      {column}
                      {active ? (
                        sort?.direction === "asc" ? (
                          <ArrowDownAZ className="h-2.5 w-2.5 text-cyan-400" />
                        ) : (
                          <ArrowUpAZ className="h-2.5 w-2.5 text-cyan-400" />
                        )
                      ) : null}
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {visible.map((row, index) => {
              const isOpen = expanded === index;
              return (
                <RowFragment
                  key={`${index}-${columns[0] ?? ""}`}
                  row={row}
                  columns={columns}
                  isOpen={isOpen}
                  onToggle={() => setExpanded(isOpen ? null : index)}
                />
              );
            })}
          </tbody>
        </table>
        {visible.length === 0 ? (
          <div className="p-4 text-center text-[11px] text-slate-500">
            No rows match the current filter.
          </div>
        ) : null}
      </div>
    </div>
  );
}

function RowFragment({
  row,
  columns,
  isOpen,
  onToggle,
}: {
  row: Record<string, unknown>;
  columns: string[];
  isOpen: boolean;
  onToggle: () => void;
}) {
  return (
    <>
      <tr
        onClick={onToggle}
        className={cn(
          "cursor-pointer border-b border-slate-800/50 align-top hover:bg-slate-900/70",
          isOpen && "bg-slate-900/70",
        )}
      >
        {columns.map((column) => (
          <td
            key={column}
            className="max-w-[16rem] truncate border-r border-slate-800/40 px-1.5 py-1 font-mono text-[10px] text-slate-300 last:border-r-0"
            title={displayValue(row[column])}
          >
            {displayValue(row[column])}
          </td>
        ))}
      </tr>
      {isOpen ? (
        <tr className="border-b border-slate-800 bg-slate-950/80">
          <td colSpan={Math.max(1, columns.length)} className="px-2 py-2">
            <div className="mb-1 flex items-center justify-between">
              <span className="font-mono text-[8px] uppercase tracking-wider text-slate-600">
                expanded record
              </span>
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation();
                  void copyText(JSON.stringify(row, null, 2));
                }}
                className="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-1 py-0.5 font-mono text-[8px] text-slate-500 hover:text-slate-200"
              >
                <Copy className="h-2.5 w-2.5" />
                copy row
              </button>
            </div>
            <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded border border-slate-800 bg-slate-900/60 p-2 font-mono text-[10px] leading-relaxed text-slate-300">
              {JSON.stringify(row, null, 2)}
            </pre>
          </td>
        </tr>
      ) : null}
    </>
  );
}

function SchemaValidationView({
  validation,
  schemaName,
  hasData,
}: {
  validation: ReturnType<typeof computeValidation>;
  schemaName: string;
  hasData: boolean;
}) {
  if (!hasData) {
    return (
      <EmptyPanel
        icon={<ShieldCheck className="h-6 w-6 text-slate-600" />}
        title="Nothing to validate"
        body="Run the agent or replay the saved run to compare the payload against the active Pydantic schema."
      />
    );
  }

  return (
    <div className="h-full space-y-2 overflow-y-auto p-2">
      <div className="rounded-md border border-slate-800 bg-slate-950/50 p-2.5">
        <div className="flex items-center justify-between gap-2">
          <div>
            <div className="font-mono text-[9px] uppercase tracking-wider text-slate-500">
              schema validation
            </div>
            <div className="font-mono text-[11px] text-slate-200">{schemaName}</div>
          </div>
          <span
            className={cn(
              "rounded border px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider",
              validation.valid
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                : "border-rose-500/40 bg-rose-500/10 text-rose-300",
            )}
          >
            {validation.valid ? "valid" : "attention"}
          </span>
        </div>
        <div className="mt-2 flex items-end justify-between">
          <span className="font-mono text-2xl font-semibold text-slate-100">
            {validation.pass_rate.toFixed(1)}
            <span className="ml-0.5 text-xs text-slate-500">%</span>
          </span>
          <span className="font-mono text-[9px] text-slate-500">
            {formatNumber(validation.item_count)} item
            {validation.item_count === 1 ? "" : "s"} · required-field pass rate
          </span>
        </div>
        <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-slate-800">
          <div
            className={cn(
              "h-full rounded-full transition-all",
              validation.pass_rate >= 100
                ? "bg-emerald-500"
                : validation.pass_rate >= 60
                  ? "bg-amber-500"
                  : "bg-rose-500",
            )}
            style={{ width: `${Math.min(100, Math.max(0, validation.pass_rate))}%` }}
          />
        </div>
        {validation.missing_required.length > 0 ? (
          <div className="mt-2 flex items-start gap-1.5 rounded border border-rose-500/30 bg-rose-500/5 px-2 py-1.5 text-[9px] text-rose-300">
            <XCircle className="mt-0.5 h-3 w-3 shrink-0" />
            <span>
              Missing top-level required fields:{" "}
              <span className="font-mono">
                {validation.missing_required.join(", ")}
              </span>
            </span>
          </div>
        ) : null}
        {validation.coerced_fields.length > 0 ? (
          <div className="mt-1.5 flex items-start gap-1.5 rounded border border-amber-500/30 bg-amber-500/5 px-2 py-1.5 text-[9px] text-amber-300">
            <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
            <span>
              Type mismatches / potential coercion:{" "}
              <span className="font-mono">
                {validation.coerced_fields.join(", ")}
              </span>
            </span>
          </div>
        ) : null}
        {validation.errors.length > 0 ? (
          <div className="mt-1.5 space-y-1 rounded border border-rose-500/30 bg-rose-500/5 px-2 py-1.5 text-[9px] text-rose-300">
            {validation.errors.map((error) => (
              <div key={error} className="flex items-start gap-1.5">
                <XCircle className="mt-0.5 h-3 w-3 shrink-0" />
                <span>{error}</span>
              </div>
            ))}
          </div>
        ) : null}
      </div>

      <div className="overflow-hidden rounded-md border border-slate-800">
        <div className="flex items-center justify-between border-b border-slate-800 bg-slate-900 px-2 py-1.5">
          <span className="font-mono text-[9px] uppercase tracking-wider text-slate-500">
            Field checks
          </span>
          <span className="font-mono text-[8px] text-slate-600">
            present / missing / type
          </span>
        </div>
        <div className="divide-y divide-slate-800/60">
          {validation.field_checks.map((field) => {
            const clean = field.missing === 0 && field.mismatch === 0;
            const warn = field.missing === 0 && field.mismatch > 0;
            return (
              <div
                key={field.name}
                className="flex items-center gap-2 bg-slate-950/40 px-2 py-1.5"
              >
                {clean ? (
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                ) : warn ? (
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                ) : (
                  <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                )}
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <span className="truncate font-mono text-[10px] text-slate-200">
                      {field.name}
                    </span>
                    {field.required ? (
                      <span className="rounded border border-amber-500/30 px-1 py-0.5 font-mono text-[7px] uppercase tracking-wider text-amber-300">
                        req
                      </span>
                    ) : (
                      <MinusCircle className="h-2.5 w-2.5 text-slate-700" />
                    )}
                  </div>
                  <span className="font-mono text-[8px] text-cyan-300/60">
                    {field.type}
                  </span>
                </div>
                <div className="shrink-0 text-right font-mono text-[8px] leading-relaxed text-slate-500">
                  <div>
                    <span className="text-emerald-400">{field.present}</span>
                    <span className="text-slate-700"> / </span>
                    <span className={field.missing ? "text-rose-400" : "text-slate-500"}>
                      {field.missing}
                    </span>
                    <span className="text-slate-700"> / </span>
                    <span className={field.mismatch ? "text-amber-400" : "text-slate-500"}>
                      {field.mismatch}
                    </span>
                  </div>
                  <div className="text-slate-600">{field.pass_rate.toFixed(1)}%</div>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

function JsonTree({
  value,
  name,
  depth,
}: {
  value: unknown;
  name: string;
  depth: number;
}) {
  if (value === null) {
    return <JsonLeaf name={name} value="null" tone="text-slate-500" />;
  }
  if (typeof value === "string") {
    return <JsonLeaf name={name} value={`"${value}"`} tone="text-emerald-300" />;
  }
  if (typeof value === "number") {
    return <JsonLeaf name={name} value={String(value)} tone="text-amber-300" />;
  }
  if (typeof value === "boolean") {
    return <JsonLeaf name={name} value={String(value)} tone="text-violet-300" />;
  }
  if (Array.isArray(value)) {
    return (
      <JsonBranch
        name={name}
        depth={depth}
        summary={`[${value.length}]`}
        preview={value.length === 0 ? "[]" : `[${value.length} items]`}
      >
        {value.map((item, index) => (
          <JsonTree key={index} value={item} name={String(index)} depth={depth + 1} />
        ))}
      </JsonBranch>
    );
  }
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    return (
      <JsonBranch
        name={name}
        depth={depth}
        summary={`{${entries.length}}`}
        preview={entries.length === 0 ? "{}" : `{${entries.length} keys}`}
      >
        {entries.map(([key, item]) => (
          <JsonTree key={key} value={item} name={key} depth={depth + 1} />
        ))}
      </JsonBranch>
    );
  }
  return <JsonLeaf name={name} value={String(value)} tone="text-slate-400" />;
}

function JsonBranch({
  name,
  depth,
  summary,
  preview,
  children,
}: {
  name: string;
  depth: number;
  summary: string;
  preview: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(depth < 2);
  return (
    <div className="font-mono text-[10px] leading-relaxed">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="group inline-flex items-center gap-1 text-left"
      >
        {open ? (
          <ChevronDown className="h-3 w-3 text-slate-600" />
        ) : (
          <ChevronRight className="h-3 w-3 text-slate-600" />
        )}
        <span className="text-cyan-300">{name}</span>
        <span className="text-slate-600">:</span>
        <span className="text-slate-500">{summary}</span>
        {!open ? (
          <span className="ml-1 truncate text-slate-700">{preview}</span>
        ) : null}
      </button>
      {open ? (
        <div className="ml-3 border-l border-slate-800/80 pl-2">{children}</div>
      ) : null}
    </div>
  );
}

function JsonLeaf({
  name,
  value,
  tone,
}: {
  name: string;
  value: string;
  tone: string;
}) {
  return (
    <div className="truncate font-mono text-[10px] leading-relaxed">
      <span className="text-cyan-300">{name}</span>
      <span className="text-slate-600">: </span>
      <span className={tone}>{value}</span>
    </div>
  );
}

function EmptyPanel({
  icon,
  title,
  body,
}: {
  icon: ReactNode;
  title: string;
  body: string;
}) {
  return (
    <div className="flex h-full min-h-[200px] flex-col items-center justify-center gap-1.5 px-6 text-center">
      {icon}
      <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-slate-400">
        {title}
      </p>
      <p className="max-w-sm text-[10px] leading-relaxed text-slate-500">{body}</p>
    </div>
  );
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "object") return JSON.stringify(value);
  if (typeof value === "boolean") return value ? "true" : "false";
  return String(value);
}

function compareValues(a: unknown, b: unknown): number {
  if (a === b) return 0;
  if (a === null || a === undefined) return 1;
  if (b === null || b === undefined) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b), undefined, { numeric: true });
}
