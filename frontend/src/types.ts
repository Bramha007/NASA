/** JSON returned by POST /api/extract/msg (FullExtractionEnvelope, mode=json). */

export interface AffectedSection {
  from_code: string | null
  from_name: string | null
  to_code: string | null
  to_name: string | null
  effect: string
}

export interface ReplacementInfo {
  type: string
  status: string
  details: string | null
}

export interface DisruptionItem {
  sources: string[]
  planned: boolean
  start_date: string | null
  start_time: string | null
  end_date: string | null
  end_time: string | null
  end_kind: string
  time_text_raw: string | null
  location_code: string | null
  location_name: string | null
  track_ref: string | null
  affected_sections: AffectedSection[]
  lines: string[]
  train_numbers: string[]
  vehicles: string[]
  cause_category: string
  cause_short: string | null
  cause_raw: string | null
  effect_primary: string
  impact_summary: string
  replacement: ReplacementInfo | null
  notes: string[]
}

export interface EmailAttachmentRef {
  attachment_id: string | null
  filename: string
  parser_used: string | null
  date_filter_reason: string | null
}

export interface ExtractionEnvelope {
  schema_version: string
  email: {
    email_id: string
    subject: string | null
    sender_domain: string | null
    received_at: string | null
    attachments: EmailAttachmentRef[]
  }
  missing_fields: string[]
  extraction: {
    routing_method: string
    model_name: string | null
    prompt_version: string
    structured_output_method: string | null
    chunks_processed: number
    validation_retries: number
    tokens_input: number
    tokens_output: number
    latency_ms: number
  }
  llm: {
    email_type: string
    operator: string | null
    network: string | null
    case_id: string | null
    report_stage: string
    summary: string
    disruptions: DisruptionItem[]
  }
}

export interface SessionEntry {
  id: string
  filename: string
  envelope: ExtractionEnvelope
}
