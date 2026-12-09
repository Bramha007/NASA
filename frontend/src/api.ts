import type { ExtractionEnvelope } from "./types.ts"

/** Direct backend URL. Vite also proxies `/api` to the same host for relative calls. */
export const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000").replace(
  /\/$/,
  "",
)

export async function fetchHealth(): Promise<boolean> {
  try {
    const response = await fetch(`${API_BASE}/api/health`, { signal: AbortSignal.timeout(4000) })
    if (!response.ok) return false
    const body = (await response.json()) as { status?: string }
    return body.status === "ok"
  } catch {
    return false
  }
}

export async function extractMsg(file: File, runName = "v2-main"): Promise<ExtractionEnvelope> {
  const form = new FormData()
  form.append("file", file, file.name)
  let response: Response
  try {
    response = await fetch(
      `${API_BASE}/api/extract/msg?run_name=${encodeURIComponent(runName)}`,
      { method: "POST", body: form },
    )
  } catch {
    throw new Error(
      "The extraction service is not reachable. Start the API on http://127.0.0.1:8000 and try again.",
    )
  }
  if (!response.ok) {
    throw new Error(await readError(response))
  }
  const body: unknown = await response.json()
  if (!isEnvelope(body)) {
    throw new Error("The API returned a response this dashboard does not recognise.")
  }
  return body
}

async function readError(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown }
    if (typeof body.detail === "string" && body.detail.trim()) return body.detail
    if (Array.isArray(body.detail)) {
      const messages = body.detail.map((item) => {
        if (item && typeof item === "object" && "msg" in item) return String(item.msg)
        return String(item)
      })
      if (messages.length) return messages.join(" ")
    }
  } catch {
    /* response was not JSON */
  }
  return `The extraction service returned an error (${response.status}).`
}

function isEnvelope(value: unknown): value is ExtractionEnvelope {
  if (!value || typeof value !== "object") return false
  const record = value as Partial<ExtractionEnvelope>
  return Boolean(
    record.email &&
      record.extraction &&
      record.llm &&
      Array.isArray(record.llm.disruptions) &&
      Array.isArray(record.email.attachments),
  )
}
