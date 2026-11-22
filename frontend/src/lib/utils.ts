import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import type {
  FieldCheck,
  JsonSchemaNode,
  RunRequestPayload,
  SchemaEntry,
  ScrapeData,
  ValidationSummary,
} from "../types/agent";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return `${minutes}m ${seconds}s`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "0";
  return new Intl.NumberFormat("en-US").format(value);
}

export function formatTimestamp(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function truncateMiddle(value: string, max = 48): string {
  if (value.length <= max) return value;
  const half = Math.floor((max - 1) / 2);
  return `${value.slice(0, half)}…${value.slice(value.length - half)}`;
}

export function resolveNode(
  node: JsonSchemaNode | undefined,
  root: JsonSchemaNode,
): JsonSchemaNode {
  let current = node ?? {};
  let guard = 0;
  while (current.$ref && guard < 20) {
    const ref = current.$ref;
    const name = ref.split("/").pop() ?? "";
    const resolved = root.$defs?.[name];
    if (!resolved) break;
    current = resolved;
    guard += 1;
  }
  return current;
}

export function describeType(
  node: JsonSchemaNode | undefined,
  root: JsonSchemaNode,
): string {
  const resolved = resolveNode(node, root);
  if (Array.isArray(resolved.anyOf)) {
    const parts = resolved.anyOf
      .map((option) => resolveNode(option, root))
      .filter((option) => option.type !== "null")
      .map((option) => describeType(option, root));
    const unique = Array.from(new Set(parts));
    return unique.length ? unique.join(" | ") : "null";
  }
  if (Array.isArray(resolved.type)) return resolved.type.join(" | ");
  if (resolved.type === "array") {
    return `array<${describeType(resolved.items, root)}>`;
  }
  if (resolved.type) return String(resolved.type);
  if (resolved.enum) return "enum";
  return resolved.title ? resolved.title.toLowerCase() : "any";
}

export interface SchemaFieldInfo {
  name: string;
  type: string;
  required: boolean;
  description: string;
  nested: boolean;
}

export function schemaFields(schema: SchemaEntry): SchemaFieldInfo[] {
  const root = schema.json_schema;
  const properties = root.properties ?? {};
  const required = new Set(root.required ?? []);
  const fields: SchemaFieldInfo[] = [];

  for (const [name, node] of Object.entries(properties)) {
    const resolved = resolveNode(node, root);
    fields.push({
      name,
      type: describeType(node, root),
      required: required.has(name),
      description: resolved.description ?? node.description ?? "",
      nested: false,
    });
    if (resolved.type === "array" && resolved.items) {
      const item = resolveNode(resolved.items, root);
      const itemRequired = new Set(item.required ?? []);
      for (const [childName, childNode] of Object.entries(item.properties ?? {})) {
        const child = resolveNode(childNode, root);
        fields.push({
          name: `items[].${childName}`,
          type: describeType(childNode, root),
          required: itemRequired.has(childName),
          description: child.description ?? childNode.description ?? "",
          nested: true,
        });
      }
    }
  }
  return fields;
}

export function itemSchema(schema: SchemaEntry): {
  node: JsonSchemaNode;
  properties: Record<string, JsonSchemaNode>;
  required: string[];
} {
  const root = schema.json_schema;
  if (root.type === "array" && root.items) {
    const node = resolveNode(root.items, root);
    return {
      node,
      properties: node.properties ?? {},
      required: node.required ?? [],
    };
  }
  const preferred = ["items", "products", "results", "records", "articles"];
  const entries = Object.entries(root.properties ?? {});
  const arrayEntry =
    entries.find(
      ([name, node]) =>
        preferred.includes(name) && resolveNode(node, root).type === "array",
    ) ??
    entries.find(([, node]) => resolveNode(node, root).type === "array");
  if (arrayEntry) {
    const resolved = resolveNode(arrayEntry[1], root);
    const node = resolveNode(resolved.items, root);
    return {
      node,
      properties: node.properties ?? {},
      required: node.required ?? [],
    };
  }
  return { node: root, properties: root.properties ?? {}, required: root.required ?? [] };
}

export function extractRows(data: ScrapeData | null | undefined): Record<string, unknown>[] {
  if (!data) return [];
  if (Array.isArray(data)) {
    return data.filter(
      (item): item is Record<string, unknown> =>
        typeof item === "object" && item !== null,
    );
  }
  const record = data as Record<string, unknown>;
  const preferred = ["items", "products", "results", "listings", "books", "articles", "records", "data"];
  for (const key of preferred) {
    const value = record[key];
    if (Array.isArray(value)) {
      return value.filter(
        (item): item is Record<string, unknown> =>
          typeof item === "object" && item !== null,
      );
    }
  }
  if (Object.keys(record).length > 0) return [record];
  return [];
}

const COLUMN_PRIORITY = [
  "name",
  "title",
  "price",
  "price_value",
  "currency",
  "availability",
  "in_stock",
  "rating",
  "reviews_count",
  "author",
  "published_at",
  "url",
  "image_url",
  "sku",
  "category",
  "summary",
  "description",
];

export function columnsForRows(rows: Record<string, unknown>[]): string[] {
  const seen = new Set<string>();
  for (const row of rows) {
    for (const key of Object.keys(row)) seen.add(key);
  }
  return Array.from(seen).sort((a, b) => {
    const aIndex = COLUMN_PRIORITY.indexOf(a);
    const bIndex = COLUMN_PRIORITY.indexOf(b);
    if (aIndex === -1 && bIndex === -1) return a.localeCompare(b);
    if (aIndex === -1) return 1;
    if (bIndex === -1) return -1;
    return aIndex - bIndex;
  });
}

function jsonTypeOf(value: unknown): string {
  if (value === null) return "null";
  if (Array.isArray(value)) return "array";
  if (typeof value === "number") return Number.isInteger(value) ? "integer" : "number";
  return typeof value;
}

function expectedTypes(node: JsonSchemaNode, root: JsonSchemaNode): string[] {
  const resolved = resolveNode(node, root);
  if (Array.isArray(resolved.anyOf)) {
    return resolved.anyOf
      .map((option) => resolveNode(option, root))
      .flatMap((option) => (option.type ? [String(option.type)] : []));
  }
  if (Array.isArray(resolved.type)) return resolved.type.map(String);
  return resolved.type ? [String(resolved.type)] : [];
}

function typeMatches(value: unknown, expected: string[]): boolean {
  if (!expected.length) return true;
  const actual = jsonTypeOf(value);
  return expected.some((type) => {
    if (type === "number" && actual === "integer") return true;
    return type === actual;
  });
}

export function computeValidation(
  schema: SchemaEntry | null,
  data: ScrapeData | null | undefined,
): ValidationSummary {
  const empty: ValidationSummary = {
    valid: false,
    schema_name: schema?.name ?? "—",
    pass_rate: 0,
    item_count: 0,
    required_fields: [],
    missing_required: [],
    coerced_fields: [],
    errors: [],
    field_checks: [],
  };
  if (!schema || !data) {
    return {
      ...empty,
      errors: [schema ? "No payload available." : "No schema selected."],
    };
  }

  const root = schema.json_schema;
  const rows = extractRows(data);
  const { properties, required } = itemSchema(schema);
  const requiredFields = root.required ?? [];
  const missingRequired = requiredFields.filter((field) => {
    const value = (data as Record<string, unknown>)[field];
    return value === undefined || value === null;
  });

  if (!rows.length) {
    return {
      ...empty,
      required_fields: requiredFields,
      missing_required: missingRequired,
      errors: ["Payload contains no records."],
    };
  }

  const checks: FieldCheck[] = [];
  const coerced = new Set<string>();
  let rowsValid = 0;

  for (const [name, node] of Object.entries(properties)) {
    let present = 0;
    let missing = 0;
    let mismatch = 0;
    const expected = expectedTypes(node, root);
    for (const row of rows) {
      const value = row[name];
      if (value === undefined || value === null) {
        if (required.includes(name)) missing += 1;
        else present += 1;
        continue;
      }
      present += 1;
      if (!typeMatches(value, expected)) {
        mismatch += 1;
        coerced.add(name);
      }
    }
    checks.push({
      name,
      type: describeType(node, root),
      required: required.includes(name),
      present,
      missing,
      mismatch,
      total: rows.length,
      pass_rate: Math.round(((present - mismatch) / rows.length) * 1000) / 10,
    });
  }

  for (const row of rows) {
    const rowOk = required.every((field) => {
      const value = row[field];
      return value !== undefined && value !== null;
    });
    if (rowOk) rowsValid += 1;
  }

  const passRate = Math.round((rowsValid / rows.length) * 1000) / 10;
  return {
    valid: passRate === 100 && missingRequired.length === 0,
    schema_name: schema.name,
    pass_rate: passRate,
    item_count: rows.length,
    required_fields: requiredFields,
    missing_required: missingRequired,
    coerced_fields: Array.from(coerced),
    errors: [],
    field_checks: checks,
  };
}

export function csvValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  let text =
    typeof value === "object" ? JSON.stringify(value) : String(value);
  if (/^[=+\-@]/.test(text)) text = `'${text}`;
  if (/[",\n\r]/.test(text)) {
    return `"${text.replace(/"/g, '""')}"`;
  }
  return text;
}

export function toCsv(rows: Record<string, unknown>[]): string {
  const columns = columnsForRows(rows);
  const lines = [columns.map(csvValue).join(",")];
  for (const row of rows) {
    lines.push(columns.map((column) => csvValue(row[column])).join(","));
  }
  return lines.join("\r\n");
}

export function downloadFile(
  filename: string,
  content: string,
  mime = "application/octet-stream",
): void {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  URL.revokeObjectURL(url);
}

export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    try {
      const area = document.createElement("textarea");
      area.value = text;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(area);
      return ok;
    } catch {
      return false;
    }
  }
}

export function buildCurl(payload: RunRequestPayload): string {
  const body = JSON.stringify(payload);
  const escaped = body.replace(/'/g, "'\\''");
  return [
    "curl -X POST http://127.0.0.1:8000/api/runs \\",
    '  -H "Content-Type: application/json" \\',
    `  -d '${escaped}'`,
  ].join("\n");
}

export function statusTone(status: string | null | undefined): string {
  switch (status) {
    case "SUCCESS":
    case "success":
      return "text-emerald-300 border-emerald-500/40 bg-emerald-500/10";
    case "PARTIAL":
      return "text-amber-300 border-amber-500/40 bg-amber-500/10";
    case "HUMAN_INTERVENTION_REQUIRED":
    case "paused_for_human":
      return "text-orange-300 border-orange-500/40 bg-orange-500/10";
    case "FAILED":
    case "failed":
    case "error":
      return "text-rose-300 border-rose-500/40 bg-rose-500/10";
    default:
      return "text-slate-300 border-slate-700 bg-slate-800/60";
  }
}

export function hostOf(url: string | null | undefined): string {
  if (!url) return "—";
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}
