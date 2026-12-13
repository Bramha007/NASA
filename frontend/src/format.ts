import type { AffectedSection, EmailAttachmentRef } from "./types.ts"

const BERLIN: Intl.DateTimeFormatOptions = {
  timeZone: "Europe/Berlin",
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
}

export function formatReceivedAt(value: string | null): string {
  if (!value) return "Not available"
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat("de-DE", BERLIN).format(date) + " Berlin"
}

export function formatIsoDate(value: string | null): string {
  if (!value) return ""
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return value
  return `${match[3]}.${match[2]}.${match[1]}`
}

export function formatClock(value: string | null): string {
  return value ?? ""
}

export function formatCount(value: number): string {
  return new Intl.NumberFormat("de-DE").format(value)
}

export function formatLatency(ms: number): string {
  return `${(ms / 1000).toFixed(ms >= 10000 ? 1 : 2)} s`
}

/** Display form only. Stored line codes stay compact (RE15). */
export function formatLine(code: string): string {
  const match = /^([A-Za-z]+)(\d.*)$/.exec(code.trim())
  if (!match) return code
  return `${match[1].toUpperCase()} ${match[2]}`
}

export function lineTone(code: string): string {
  const prefix = /^[A-Za-z]+/.exec(code.trim())?.[0]?.toUpperCase() ?? ""
  if (prefix === "RE") return "bg-red-700 text-white"
  if (prefix === "RB") return "bg-blue-800 text-white"
  if (prefix === "S") return "bg-emerald-700 text-white"
  return "bg-slate-800 text-white"
}

export function emailTypePresentation(emailType: string): {
  label: string
  german: string
  className: string
} {
  switch (emailType) {
    case "Störungsmeldung":
      return {
        label: "Live disruption",
        german: emailType,
        className: "bg-red-50 text-red-800 ring-red-200",
      }
    case "Bauarbeiten":
      return {
        label: "Planned works",
        german: emailType,
        className: "bg-blue-50 text-blue-800 ring-blue-200",
      }
    case "Tagesmeldung":
      return {
        label: "Daily report",
        german: emailType,
        className: "bg-slate-100 text-slate-700 ring-slate-200",
      }
    case "Monatsbericht":
      return {
        label: "Monthly report",
        german: emailType,
        className: "bg-slate-100 text-slate-700 ring-slate-200",
      }
    case "IT_Meldung":
      return {
        label: "IT notice",
        german: emailType,
        className: "bg-slate-100 text-slate-700 ring-slate-200",
      }
    default:
      return {
        label: "Other",
        german: emailType || "Sonstiges",
        className: "bg-slate-100 text-slate-700 ring-slate-200",
      }
  }
}

export function reportStageClass(stage: string): string {
  switch (stage) {
    case "Erstmeldung":
      return "bg-red-50 text-red-800 ring-red-200"
    case "Zwischenmeldung":
      return "bg-amber-50 text-amber-900 ring-amber-200"
    case "Abschlussmeldung":
      return "bg-emerald-50 text-emerald-800 ring-emerald-200"
    case "Einzelmeldung":
      return "bg-blue-50 text-blue-800 ring-blue-200"
    default:
      return "bg-slate-100 text-slate-700 ring-slate-200"
  }
}

const MISSING_LABELS: Record<string, string> = {
  start_date: "Start date",
  start_time: "Start time",
  end_time: "End time",
  location: "Location",
  lines: "Lines",
  cause_raw: "Cause text",
}

export function missingFieldLabel(field: string): string {
  return MISSING_LABELS[field] ?? field
}

export interface RoutingPresentation {
  automatic: boolean
  title: string
  detail: string
}

export function describeRouting(
  method: string,
  tokensIn: number,
  tokensOut: number,
): RoutingPresentation {
  const automatic =
    method.includes("rule_pre_router") ||
    (tokensIn === 0 && tokensOut === 0 && !method.startsWith("llm:"))
  if (automatic) {
    const detail =
      method === "skipped:empty_body"
        ? "Empty email body (attachments ignored)"
        : method || "rule_pre_router"
    return {
      automatic: true,
      title: "0 LLM Tokens — Filtered Automatically",
      detail,
    }
  }
  const mode = method.startsWith("llm:") ? method.slice(4) : method
  const modeLabel: Record<string, string> = {
    body_only: "Email body only",
    body_with_docs: "Body and documents",
    body_with_tabular: "Body and tables",
    mixed: "Body, documents, and tables",
  }
  return {
    automatic: false,
    title: "LLM extraction",
    detail: modeLabel[mode] ?? (method || "Model extraction"),
  }
}

export function attachmentPresentation(attachment: EmailAttachmentRef): {
  label: string
  tone: "ok" | "skip" | "warn"
} {
  switch (attachment.parser_used) {
    case "pymupdf4llm":
      return { label: "Parsed PDF", tone: "ok" }
    case "docx_xml":
      return { label: "Parsed DOCX", tone: "ok" }
    case "plain_text":
      return { label: "Parsed text", tone: "ok" }
    case "pandas_csv":
      return { label: "Parsed CSV", tone: "ok" }
    case "pandas_excel":
      return { label: "Parsed Excel", tone: "ok" }
    case "cache_hit":
      return { label: "Parsed (cached)", tone: "ok" }
    case "skipped_attachments_disabled":
      return { label: "Ignored · body-only mode", tone: "skip" }
    case "skipped_date_filter":
      return { label: "Skipped · historical dates", tone: "skip" }
    case "skipped_too_large":
      return { label: "Skipped · too large", tone: "skip" }
    case "skipped_unsupported":
      return { label: "Skipped · unsupported", tone: "skip" }
    case "ignored_inline":
      return { label: "Skipped · inline image", tone: "skip" }
    case "parse_error":
      return { label: "Parse error", tone: "warn" }
    default:
      return { label: attachment.parser_used ?? "Not parsed", tone: "skip" }
  }
}

export function placeLabel(name: string | null, code: string | null): string {
  if (name && code) return `${name} (${code})`
  return name || code || ""
}

export function sectionLabel(section: AffectedSection): string {
  const from = placeLabel(section.from_name, section.from_code)
  const to = placeLabel(section.to_name, section.to_code)
  const route = from && to ? `${from} → ${to}` : from || to || "Section"
  return `${route} · ${section.effect}`
}

export function highlightJson(value: unknown): string {
  return tokenize(JSON.stringify(value, null, 2))
}

function tokenize(source: string): string {
  let html = ""
  let index = 0
  while (index < source.length) {
    const char = source[index] ?? ""
    if (char === '"') {
      const start = index
      index += 1
      while (index < source.length) {
        if (source[index] === "\\") {
          index += 2
          continue
        }
        if (source[index] === '"') {
          index += 1
          break
        }
        index += 1
      }
      let look = index
      while (source[look] === " ") look += 1
      const kind = source[look] === ":" ? "json-key" : "json-string"
      html += `<span class="${kind}">${escapeHtml(source.slice(start, index))}</span>`
      continue
    }
    if (char === "-" || (char >= "0" && char <= "9")) {
      const start = index
      index += 1
      while (index < source.length && /[0-9.eE+-]/.test(source[index] ?? "")) index += 1
      html += `<span class="json-number">${escapeHtml(source.slice(start, index))}</span>`
      continue
    }
    const word = literalAt(source, index)
    if (word) {
      html += `<span class="json-literal">${word}</span>`
      index += word.length
      continue
    }
    html += escapeHtml(char)
    index += 1
  }
  return html
}

function literalAt(source: string, index: number): "true" | "false" | "null" | null {
  if (source.startsWith("true", index)) return "true"
  if (source.startsWith("false", index)) return "false"
  if (source.startsWith("null", index)) return "null"
  return null
}

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
}
