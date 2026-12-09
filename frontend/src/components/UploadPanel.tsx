import { FileUp, LoaderCircle } from "lucide-react"
import { useId, useState } from "react"

interface UploadPanelProps {
  busy: boolean
  progress: string | null
  onFiles: (files: File[]) => void
}

export function UploadPanel({ busy, progress, onFiles }: UploadPanelProps) {
  const inputId = useId()
  const [dragOver, setDragOver] = useState(false)
  const [localNote, setLocalNote] = useState<string | null>(null)

  function takeFiles(list: FileList | File[]) {
    const files = Array.from(list)
    const accepted = files.filter((file) => file.name.toLowerCase().endsWith(".msg"))
    const rejected = files.length - accepted.length
    if (rejected > 0) {
      setLocalNote(
        rejected === 1
          ? "One file was ignored because it is not an Outlook .msg file."
          : `${rejected} files were ignored because they are not Outlook .msg files.`,
      )
    } else {
      setLocalNote(null)
    }
    if (accepted.length) onFiles(accepted)
  }

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="mb-3 flex items-baseline justify-between gap-3">
        <h2 className="text-base font-semibold text-slate-900">Upload disruption emails</h2>
        <p className="text-sm text-slate-500">Outlook .msg</p>
      </div>
      <div
        className={`rounded-lg border border-dashed px-4 py-8 text-center transition ${
          dragOver ? "border-blue-600 bg-blue-50" : "border-slate-300 bg-slate-50"
        } ${busy ? "pointer-events-none opacity-70" : ""}`}
        onDragEnter={(event) => {
          event.preventDefault()
          setDragOver(true)
        }}
        onDragOver={(event) => {
          event.preventDefault()
          setDragOver(true)
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(event) => {
          event.preventDefault()
          setDragOver(false)
          if (!busy) takeFiles(event.dataTransfer.files)
        }}
      >
        {busy ? (
          <div className="flex flex-col items-center gap-3 text-slate-700" role="status">
            <LoaderCircle className="h-8 w-8 animate-spin text-blue-700" aria-hidden="true" />
            <p className="text-sm font-medium">{progress}</p>
          </div>
        ) : (
          <div className="flex flex-col items-center gap-3">
            <FileUp className="h-8 w-8 text-blue-800" aria-hidden="true" />
            <div>
              <p className="font-medium text-slate-800">Drop one or more .msg files here</p>
              <p className="mt-1 text-sm text-slate-500">
                Each file is extracted in order and kept in this session.
              </p>
            </div>
            <label
              htmlFor={inputId}
              className="cursor-pointer rounded-md bg-blue-800 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-900"
            >
              Choose files
            </label>
            <input
              id={inputId}
              type="file"
              accept=".msg,application/vnd.ms-outlook"
              multiple
              className="sr-only"
              onChange={(event) => {
                if (event.target.files) takeFiles(event.target.files)
                event.target.value = ""
              }}
            />
          </div>
        )}
      </div>
      {localNote ? <p className="mt-3 text-sm text-amber-800">{localNote}</p> : null}
    </section>
  )
}
