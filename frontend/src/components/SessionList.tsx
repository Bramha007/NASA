import type { SessionEntry } from "../types.ts"
import { emailTypePresentation } from "../format.ts"

interface SessionListProps {
  entries: SessionEntry[]
  selectedId: string | null
  onSelect: (id: string) => void
}

export function SessionList({ entries, selectedId, onSelect }: SessionListProps) {
  return (
    <aside className="rounded-xl border border-slate-200 bg-white shadow-sm">
      <div className="border-b border-slate-200 px-4 py-3">
        <h2 className="text-sm font-semibold text-slate-900">This session</h2>
        <p className="text-xs text-slate-500">Switch between uploaded emails</p>
      </div>
      {entries.length === 0 ? (
        <p className="px-4 py-6 text-sm text-slate-500">
          Processed emails appear here for the rest of this browser session.
        </p>
      ) : (
        <ul className="max-h-[32rem] divide-y divide-slate-100 overflow-auto">
          {entries.map((entry) => {
            const tone = emailTypePresentation(entry.envelope.llm.email_type)
            const count = entry.envelope.llm.disruptions.length
            const selected = entry.id === selectedId
            return (
              <li key={entry.id}>
                <button
                  type="button"
                  onClick={() => onSelect(entry.id)}
                  className={`w-full px-4 py-3 text-left hover:bg-slate-50 ${
                    selected ? "bg-blue-50" : ""
                  }`}
                  aria-current={selected ? "true" : undefined}
                >
                  <span className="block truncate text-sm font-medium text-slate-900">
                    {entry.filename}
                  </span>
                  <span className="mt-1 flex items-center justify-between gap-2">
                    <span
                      className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${tone.className}`}
                    >
                      {tone.german}
                    </span>
                    <span className="text-xs text-slate-500">
                      {count} {count === 1 ? "disruption" : "disruptions"}
                    </span>
                  </span>
                </button>
              </li>
            )
          })}
        </ul>
      )}
    </aside>
  )
}
