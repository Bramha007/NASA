import { useCallback, useEffect, useState } from "react"
import { extractMsg, fetchHealth } from "./api.ts"
import { Header } from "./components/Header.tsx"
import { ResultView } from "./components/ResultView.tsx"
import { SessionList } from "./components/SessionList.tsx"
import { UploadPanel } from "./components/UploadPanel.tsx"
import type { SessionEntry } from "./types.ts"

export default function App() {
  const [online, setOnline] = useState<boolean | null>(null)
  const [entries, setEntries] = useState<SessionEntry[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const checkHealth = useCallback(() => {
    void fetchHealth().then(setOnline)
  }, [])

  useEffect(() => {
    checkHealth()
    const timer = window.setInterval(checkHealth, 12000)
    return () => window.clearInterval(timer)
  }, [checkHealth])

  async function handleFiles(files: File[]) {
    setError(null)
    setBusy(true)
    try {
      for (let index = 0; index < files.length; index += 1) {
        const file = files[index]
        if (!file) continue
        const position = files.length > 1 ? ` (${index + 1} of ${files.length})` : ""
        setProgress(`Parsing email & extracting disruption metadata...${position}`)
        const envelope = await extractMsg(file)
        const entry: SessionEntry = {
          id: `${envelope.email.email_id}-${Date.now()}-${index}`,
          filename: file.name,
          envelope,
        }
        setEntries((current) => [entry, ...current])
        setSelectedId(entry.id)
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The extraction could not be completed.")
      setOnline(false)
    } finally {
      setBusy(false)
      setProgress(null)
      checkHealth()
    }
  }

  const selected = entries.find((entry) => entry.id === selectedId) ?? null

  return (
    <div className="min-h-screen">
      <Header online={online} />
      <main className="mx-auto grid max-w-7xl gap-6 px-4 py-6 lg:grid-cols-[17.5rem_minmax(0,1fr)] lg:px-6">
        <SessionList entries={entries} selectedId={selectedId} onSelect={setSelectedId} />
        <div className="min-w-0 space-y-6">
          <UploadPanel busy={busy} progress={progress} onFiles={(files) => void handleFiles(files)} />
          {error ? (
            <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-900" role="alert">
              {error}
            </div>
          ) : null}
          {selected ? (
            <ResultView filename={selected.filename} envelope={selected.envelope} />
          ) : (
            <section className="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-12 text-center">
              <h2 className="text-lg font-semibold text-slate-900">No extraction yet</h2>
              <p className="mx-auto mt-2 max-w-lg text-sm leading-6 text-slate-600">
                Upload an Outlook disruption email. The dashboard shows the classified message,
                attachment handling, and one card per extracted disruption.
              </p>
            </section>
          )}
        </div>
      </main>
    </div>
  )
}
