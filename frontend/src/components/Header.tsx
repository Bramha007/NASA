import { TrainFront } from "lucide-react"

interface HeaderProps {
  online: boolean | null
}

export function Header({ online }: HeaderProps) {
  const label = online === null ? "Checking API" : online ? "API online" : "API offline"
  const dot = online === null ? "bg-slate-400" : online ? "bg-emerald-500" : "bg-red-500"
  const pill =
    online === null
      ? "bg-slate-100 text-slate-600 ring-slate-200"
      : online
        ? "bg-emerald-50 text-emerald-800 ring-emerald-200"
        : "bg-red-50 text-red-800 ring-red-200"

  return (
    <header className="border-b border-slate-200 bg-white">
      <div className="mx-auto flex max-w-7xl items-center justify-between gap-4 px-4 py-4 lg:px-6">
        <div className="flex min-w-0 items-center gap-3">
          <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg bg-blue-800 text-white">
            <TrainFront className="h-6 w-6" aria-hidden="true" />
          </div>
          <div className="min-w-0">
            <h1 className="truncate text-lg font-semibold tracking-tight text-slate-900">
              NASA Disruption Extractor
            </h1>
            <p className="truncate text-sm text-slate-500">
              Automated Railway Incident Metadata Pipeline
            </p>
          </div>
        </div>
        <div
          className={`inline-flex shrink-0 items-center gap-2 rounded-full px-3 py-1 text-sm font-medium ring-1 ring-inset ${pill}`}
          role="status"
        >
          <span className={`h-2 w-2 rounded-full ${dot}`} aria-hidden="true" />
          {label}
        </div>
      </div>
    </header>
  )
}
