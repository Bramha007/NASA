import { Check, Copy, Download, MapPin, TrainFront } from "lucide-react"
import { useMemo, useState, type ReactNode } from "react"
import {
  attachmentPresentation,
  describeRouting,
  emailTypePresentation,
  formatCount,
  formatClock,
  formatIsoDate,
  formatLatency,
  formatLine,
  formatReceivedAt,
  highlightJson,
  lineTone,
  missingFieldLabel,
  placeLabel,
  reportStageClass,
  sectionLabel,
} from "../format.ts"
import type { DisruptionItem, ExtractionEnvelope, ReplacementInfo } from "../types.ts"

interface ResultViewProps {
  filename: string
  envelope: ExtractionEnvelope
}

type ViewMode = "formatted" | "json"

export function ResultView({ filename, envelope }: ResultViewProps) {
  const [mode, setMode] = useState<ViewMode>("formatted")
  const emailType = emailTypePresentation(envelope.llm.email_type)
  const routing = describeRouting(
    envelope.extraction.routing_method,
    envelope.extraction.tokens_input,
    envelope.extraction.tokens_output,
  )
  const disruptions = envelope.llm.disruptions

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="inline-flex rounded-lg bg-slate-200/70 p-1" role="tablist" aria-label="Result view">
          <TabButton active={mode === "formatted"} onClick={() => setMode("formatted")}>
            Formatted View
          </TabButton>
          <TabButton active={mode === "json"} onClick={() => setMode("json")}>
            Raw JSON
          </TabButton>
        </div>
        <p className="text-xs text-slate-500">
          Schema {envelope.schema_version}
          {envelope.extraction.model_name ? ` · ${envelope.extraction.model_name}` : ""}
          {` · ${envelope.extraction.prompt_version}`}
        </p>
      </div>

      {mode === "json" ? (
        <JsonPanel filename={filename} envelope={envelope} />
      ) : (
        <>
          <SummaryStrip filename={filename} envelope={envelope} emailClass={emailType.className} emailLabel={emailType.label} routingTitle={routing.title} routingDetail={routing.detail} automatic={routing.automatic} />
          {disruptions.length === 0 ? (
            <EmptyDisruptions emailType={envelope.llm.email_type} automatic={routing.automatic} />
          ) : (
            <div className="space-y-4">
              {disruptions.map((item, index) => (
                <DisruptionCard
                  key={`${item.start_date ?? "date"}-${item.start_time ?? "time"}-${index}`}
                  index={index + 1}
                  item={item}
                  operator={envelope.llm.operator}
                  network={envelope.llm.network}
                  reportStage={envelope.llm.report_stage}
                />
              ))}
            </div>
          )}
        </>
      )}
    </section>
  )
}

function TabButton({
  active,
  onClick,
  children,
}: {
  active: boolean
  onClick: () => void
  children: string
}) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={`rounded-md px-3 py-1.5 text-sm font-semibold ${
        active ? "bg-white text-slate-900 shadow-sm" : "text-slate-600 hover:text-slate-900"
      }`}
    >
      {children}
    </button>
  )
}

function SummaryStrip({
  filename,
  envelope,
  emailClass,
  emailLabel,
  routingTitle,
  routingDetail,
  automatic,
}: {
  filename: string
  envelope: ExtractionEnvelope
  emailClass: string
  emailLabel: string
  routingTitle: string
  routingDetail: string
  automatic: boolean
}) {
  const extraction = envelope.extraction
  return (
    <article className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium uppercase tracking-wide text-slate-500">Subject</p>
          <h2 className="mt-1 text-xl font-semibold text-slate-900">
            {envelope.email.subject || "No subject"}
          </h2>
        </div>
        <span className={`inline-flex items-center gap-2 rounded-full px-3 py-1 text-sm font-semibold ring-1 ring-inset ${emailClass}`}>
          <span>{emailLabel}</span>
          <span className="font-medium opacity-80">{envelope.llm.email_type}</span>
        </span>
      </div>

      <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-2 xl:grid-cols-4">
        <Meta label="Sender" value={envelope.email.sender_domain || "Unknown sender"} />
        <Meta label="Received" value={formatReceivedAt(envelope.email.received_at)} />
        <Meta label="File" value={filename} />
        <Meta label="Case" value={envelope.llm.case_id || "No case id"} />
      </dl>

      <div className="mt-4 flex flex-wrap gap-2">
        <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ring-1 ring-inset ${reportStageClass(envelope.llm.report_stage)}`}>
          {envelope.llm.report_stage}
        </span>
        {envelope.llm.operator ? (
          <span className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-medium text-slate-700 ring-1 ring-inset ring-slate-200">
            {envelope.llm.operator}
          </span>
        ) : null}
        {envelope.llm.network ? (
          <span className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-medium text-slate-700 ring-1 ring-inset ring-slate-200">
            Netz {envelope.llm.network}
          </span>
        ) : null}
      </div>

      {envelope.llm.summary ? (
        <p className="mt-4 border-l-4 border-blue-800 bg-slate-50 px-4 py-3 text-sm leading-6 text-slate-800">
          {envelope.llm.summary}
        </p>
      ) : null}

      <div className={`mt-4 rounded-lg px-4 py-3 ring-1 ring-inset ${automatic ? "bg-emerald-50 ring-emerald-200" : "bg-slate-50 ring-slate-200"}`}>
        <p className={`text-sm font-semibold ${automatic ? "text-emerald-900" : "text-slate-900"}`}>
          {routingTitle}
        </p>
        <p className="mt-1 text-sm text-slate-600">
          {routingDetail}
          {extraction.structured_output_method ? ` · ${extraction.structured_output_method}` : ""}
          {extraction.chunks_processed > 1 ? ` · ${extraction.chunks_processed} chunks` : ""}
          {extraction.validation_retries > 0 ? ` · ${extraction.validation_retries} validation retries` : ""}
        </p>
        {automatic ? null : (
          <p className="mt-2 text-sm text-slate-700">
            {formatCount(extraction.tokens_input)} input tokens · {formatCount(extraction.tokens_output)} output tokens · {formatLatency(extraction.latency_ms)}
          </p>
        )}
      </div>

      {envelope.missing_fields.length > 0 ? (
        <p className="mt-3 text-sm text-amber-900">
          Incomplete on at least one disruption:{" "}
          {envelope.missing_fields.map(missingFieldLabel).join(", ")}
        </p>
      ) : null}

      <div className="mt-4">
        <p className="text-xs font-medium uppercase tracking-wide text-slate-500">Attachments</p>
        {envelope.email.attachments.length === 0 ? (
          <p className="mt-2 text-sm text-slate-500">No attachments were kept for extraction.</p>
        ) : (
          <ul className="mt-2 flex flex-wrap gap-2">
            {envelope.email.attachments.map((attachment) => {
              const status = attachmentPresentation(attachment)
              const tone =
                status.tone === "ok"
                  ? "bg-emerald-50 text-emerald-900 ring-emerald-200"
                  : status.tone === "warn"
                    ? "bg-red-50 text-red-800 ring-red-200"
                    : "bg-amber-50 text-amber-950 ring-amber-200"
              return (
                <li
                  key={`${attachment.filename}-${attachment.attachment_id ?? attachment.parser_used}`}
                  title={attachment.date_filter_reason || attachment.parser_used || undefined}
                  className={`max-w-full rounded-full px-3 py-1 text-xs ring-1 ring-inset ${tone}`}
                >
                  <span className="font-medium">{attachment.filename}</span>
                  <span className="text-current/80"> · {status.label}</span>
                </li>
              )
            })}
          </ul>
        )}
      </div>
    </article>
  )
}

function Meta({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs font-medium uppercase tracking-wide text-slate-500">{label}</dt>
      <dd className="mt-0.5 truncate text-slate-800" title={value}>
        {value}
      </dd>
    </div>
  )
}

function EmptyDisruptions({
  emailType,
  automatic,
}: {
  emailType: string
  automatic: boolean
}) {
  return (
    <article className="rounded-xl border border-slate-200 bg-white px-5 py-8 text-center shadow-sm">
      <p className="text-base font-semibold text-slate-900">
        Routine / Administrative Email — No active disruptions extracted
      </p>
      <p className="mx-auto mt-2 max-w-xl text-sm leading-6 text-slate-600">
        {automatic
          ? "The email was archived cleanly without an LLM call."
          : `Classified as ${emailType}. The model returned no disruption records.`}
      </p>
    </article>
  )
}

function DisruptionCard({
  index,
  item,
  operator,
  network,
  reportStage,
}: {
  index: number
  item: DisruptionItem
  operator: string | null
  network: string | null
  reportStage: string
}) {
  const location = placeLabel(item.location_name, item.location_code)
  const period = formatPeriod(item)
  return (
    <article className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-5 py-4">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="text-xs font-semibold uppercase tracking-wide text-slate-400">
            {index}
          </span>
          {item.lines.length === 0 ? (
            <span className="rounded-md bg-slate-100 px-2 py-1 text-xs font-medium text-slate-600">
              No line
            </span>
          ) : (
            item.lines.map((line) => (
              <span
                key={line}
                className={`rounded-md px-2 py-1 text-sm font-bold tracking-wide ${lineTone(line)}`}
              >
                {formatLine(line)}
              </span>
            ))
          )}
          <span className="text-sm font-medium text-slate-700">{operator || "Operator not stated"}</span>
          {network ? <span className="text-sm text-slate-500">Netz {network}</span> : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ring-1 ring-inset ${reportStageClass(reportStage)}`}>
            {reportStage}
          </span>
          <span
            className={`rounded-full px-2.5 py-1 text-xs font-semibold ring-1 ring-inset ${
              item.planned
                ? "bg-amber-50 text-amber-900 ring-amber-200"
                : "bg-red-50 text-red-800 ring-red-200"
            }`}
          >
            {item.planned ? "Planned" : "Unplanned"}
          </span>
        </div>
      </header>

      <div className="grid gap-4 px-5 py-4 md:grid-cols-2">
        <Field icon={<MapPin className="h-4 w-4" aria-hidden="true" />} label="Location">
          {location ? <p className="font-medium text-slate-900">{location}</p> : <Muted>Location not stated</Muted>}
          {item.location_code ? <p className="text-sm text-slate-600">DS100 {item.location_code}</p> : null}
          {item.track_ref ? <p className="text-sm text-slate-600">Track {item.track_ref}</p> : null}
          {item.affected_sections.length > 0 ? (
            <ul className="mt-1 space-y-1 text-sm text-slate-700">
              {item.affected_sections.map((section, sectionIndex) => (
                <li key={`${sectionLabel(section)}-${sectionIndex}`}>{sectionLabel(section)}</li>
              ))}
            </ul>
          ) : null}
        </Field>

        <Field icon={<TrainFront className="h-4 w-4" aria-hidden="true" />} label="Time period">
          <p className="font-medium text-slate-900">{period}</p>
          {item.end_kind === "Voraussichtlich" || item.end_kind === "Tatsächlich" ? (
            <p className="text-sm text-slate-600">{item.end_kind}</p>
          ) : null}
          {item.time_text_raw ? <p className="text-sm text-slate-600">{item.time_text_raw}</p> : null}
        </Field>

        <Field label="Cause">
          <span className="inline-flex rounded-md bg-amber-50 px-2 py-1 text-xs font-semibold text-amber-950 ring-1 ring-inset ring-amber-200">
            {item.cause_category}
          </span>
          {item.cause_short ? <p className="mt-2 font-medium text-slate-900">{item.cause_short}</p> : null}
          {item.cause_raw ? <p className="mt-1 text-sm leading-6 text-slate-700">{item.cause_raw}</p> : <Muted>Cause text not stated</Muted>}
        </Field>

        <Field label="Affected trains">
          {item.train_numbers.length === 0 ? (
            <Muted>No train numbers</Muted>
          ) : (
            <ul className="flex flex-wrap gap-1.5">
              {item.train_numbers.map((train) => (
                <li key={train} className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-800">
                  {train}
                </li>
              ))}
            </ul>
          )}
        </Field>
      </div>

      <div className="mx-5 mb-4 rounded-lg border border-blue-200 bg-blue-50 px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-xs font-semibold uppercase tracking-wide text-blue-900">Impact</p>
          <span className="rounded-md bg-white px-2 py-0.5 text-xs font-semibold text-blue-900 ring-1 ring-inset ring-blue-200">
            {item.effect_primary}
          </span>
        </div>
        <p className="mt-2 text-sm leading-6 text-slate-900">
          {item.impact_summary || "No impact summary was extracted."}
        </p>
        {item.replacement ? <ReplacementBlock replacement={item.replacement} /> : null}
      </div>

      <SecondaryDetails item={item} />
    </article>
  )
}

function ReplacementBlock({ replacement }: { replacement: ReplacementInfo }) {
  return (
    <p className="mt-2 text-sm text-slate-800">
      Replacement: {replacement.type.replaceAll("_", " ")} · {replacement.status.replaceAll("_", " ")}
      {replacement.details ? ` — ${replacement.details}` : ""}
    </p>
  )
}

function SecondaryDetails({ item }: { item: DisruptionItem }) {
  const bits: string[] = []
  if (item.vehicles.length) bits.push(`Vehicles: ${item.vehicles.join(", ")}`)
  if (item.sources.length) bits.push(`Sources: ${item.sources.join(", ")}`)
  const hasNotes = item.notes.length > 0
  if (!hasNotes && bits.length === 0) return null
  return (
    <footer className="space-y-2 border-t border-slate-100 px-5 py-3 text-sm text-slate-600">
      {bits.map((bit) => (
        <p key={bit}>{bit}</p>
      ))}
      {hasNotes ? (
        <ul className="list-disc space-y-1 pl-5">
          {item.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      ) : null}
    </footer>
  )
}

function Field({
  label,
  icon,
  children,
}: {
  label: string
  icon?: ReactNode
  children: ReactNode
}) {
  return (
    <div>
      <p className="mb-1 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500">
        {icon}
        {label}
      </p>
      {children}
    </div>
  )
}

function Muted({ children }: { children: string }) {
  return <p className="text-sm text-slate-500">{children}</p>
}

function formatPeriod(item: DisruptionItem): string {
  const start = [formatIsoDate(item.start_date), formatClock(item.start_time)].filter(Boolean).join(" ")
  const end = [formatIsoDate(item.end_date), formatClock(item.end_time)].filter(Boolean).join(" ")
  if (start && end) return `${start} – ${end}`
  if (start) return `${start} · end not stated`
  if (end) return `End ${end}`
  return "Time not stated"
}

function JsonPanel({ filename, envelope }: { filename: string; envelope: ExtractionEnvelope }) {
  const [copied, setCopied] = useState(false)
  const html = useMemo(() => highlightJson(envelope), [envelope])
  const text = useMemo(() => JSON.stringify(envelope, null, 2), [envelope])

  async function copy() {
    await navigator.clipboard.writeText(text)
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1600)
  }

  function download() {
    const blob = new Blob([text + "\n"], { type: "application/json" })
    const url = URL.createObjectURL(blob)
    const link = document.createElement("a")
    link.href = url
    link.download = `${filename.replace(/\.msg$/i, "") || "extraction"}.extraction.json`
    link.click()
    URL.revokeObjectURL(url)
  }

  return (
    <article className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
      <div className="flex items-center justify-between gap-3 border-b border-slate-200 px-4 py-3">
        <h3 className="text-sm font-semibold text-slate-900">Extraction JSON</h3>
        <div className="flex gap-2">
          <button
            type="button"
            onClick={() => void copy()}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 px-3 py-1.5 text-sm font-medium text-slate-800 hover:bg-slate-50"
          >
            {copied ? <Check className="h-4 w-4" aria-hidden="true" /> : <Copy className="h-4 w-4" aria-hidden="true" />}
            {copied ? "Copied" : "Copy JSON"}
          </button>
          <button
            type="button"
            onClick={download}
            className="inline-flex items-center gap-1.5 rounded-md bg-blue-800 px-3 py-1.5 text-sm font-semibold text-white hover:bg-blue-900"
          >
            <Download className="h-4 w-4" aria-hidden="true" />
            Download .json
          </button>
        </div>
      </div>
      <pre
        className="max-h-[40rem] overflow-auto bg-slate-950 px-4 py-4 text-left text-xs leading-5 text-slate-100"
        dangerouslySetInnerHTML={{ __html: html }}
      />
    </article>
  )
}
