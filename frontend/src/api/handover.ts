/** 管养权移交与在途发布授权接口封装。 */
import { request } from './client'

export type UnitRef = { code: string; name: string; [key: string]: unknown }

export type EligibilityCheck = {
  unit: UnitRef
  bridge: string
  capability: 'publish' | 'archive'
  capability_label: string
  eligible: boolean
  reason: string
  credential: Record<string, unknown> | null
  current_unit: UnitRef
}

export type HandoverRecord = {
  id: number
  handover_no: string
  bridge: string
  bridges: string[]
  from_unit: string
  to_unit: string
  publish_unit: string
  archive_unit: string
  title: string
  status: string
  remark: string
  conflict_count: number
  created_at: string
  completed_at: string
  from_unit_view?: UnitRef
  to_unit_view?: UnitRef
  verification?: {
    bridge: string
    publish_subject: UnitRef
    current_publish_unit: UnitRef
    current_archive_unit: UnitRef
    publish_qualification: EligibilityCheck
    archive_qualification: EligibilityCheck
    in_flight_applications: PublishApplication[]
    open_conflicts: ConflictRecord[]
  }
}

export type PublishApplication = {
  id: number
  application_no: string
  idempotency_key: string | null
  report_id: number
  report_no: string
  bridge: string
  unit_code: string
  unit_name: string
  status: string
  interrupted: number
  route_code: string
  route_name: string
  route_to: string
  receipt_no: string | null
  retry_count: number
  remark: string
  created_at: string
  updated_at: string
  returned_at: string
  receipt?: { receipt_no: string; [key: string]: unknown }
  route?: Record<string, unknown>
  events?: Array<{ id: number; event_type: string; actor_unit: string; detail: string; created_at: string }>
  replayed?: boolean
  eligibility_check?: EligibilityCheck
}

export type ConflictRecord = {
  id: number
  conflict_no: string
  report_id: number
  report_no: string
  bridge: string
  handover_no: string
  application_no: string
  kind: string
  status: string
  detail: string
  created_at: string
  resolved_at: string
  parties: Record<string, string>
}

export type ArchiveTodo = {
  report_id: number
  报告编号: string
  对应桥梁: string
  报告类型: string
  评估等级: string
  编制人: string
  status: string
  current_archive_unit: UnitRef
  current_publish_unit: UnitRef
  closable_by: UnitRef[]
  publisher_subject: (UnitRef & { source?: string; application_no?: string }) | null
  confirmed_publishers: Array<Record<string, string>>
  pending_confirmations: Array<{
    application_no: string
    unit_code: string
    unit_name: string
    route_to: string
    waiting_for: string
    status: string
    interrupted: boolean
  }>
  open_conflict_count: number
  conflicts: ConflictRecord[]
  requested_unit_can_archive?: boolean
}

export type ReportAuthority = {
  report: Record<string, unknown>
  bridge: string
  in_archive_todo: boolean
  authority: {
    bridge: string
    publish_unit: UnitRef
    archive_unit: UnitRef
    chain: Array<Record<string, unknown>>
  }
  qualification_checks: { publish: EligibilityCheck | null; archive: EligibilityCheck | null }
  publisher_subject: (UnitRef & { source?: string; application_no?: string }) | null
  confirmed_publishers: Array<Record<string, string>>
  publish_applications: PublishApplication[]
  pending_confirmations: ArchiveTodo['pending_confirmations']
  conflicts: ConflictRecord[]
  open_conflicts: ConflictRecord[]
  closable_archive_units: UnitRef[]
}

type ApiEnvelope<T> = { ok?: boolean; message?: string } & T

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}`)
  return (await response.json()) as T
}

async function postJson<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  const data = (await response.json()) as ApiEnvelope<T>
  if (!response.ok || data.ok === false) {
    throw new Error(data.message ?? '操作失败')
  }
  return data
}

const qs = (params: Record<string, string | number | undefined>) => {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const handoverApi = {
  listUnits: () => getJson<{ items: UnitRef[]; total: number }>('/api/handover/units'),
  registerUnit: (code: string, name: string) =>
    postJson<{ unit: UnitRef }>('/api/handover/units', { code, name }),

  listHandovers: (params: { bridge?: string; unit?: string } = {}) =>
    getJson<{ items: HandoverRecord[]; total: number }>(`/api/handover/handovers${qs(params)}`),
  getHandover: (id: number) =>
    getJson<{ handover: HandoverRecord }>(`/api/handover/handovers/${id}`),
  registerHandover: (body: Record<string, unknown>) =>
    postJson<{ handover: HandoverRecord }>('/api/handover/handovers', body),

  verify: (unit: string, bridge: string) =>
    getJson<{ verification: { publish: EligibilityCheck; archive: EligibilityCheck } }>(
      `/api/handover/verify${qs({ unit, bridge })}`,
    ),

  listArchiveTodos: (params: { unit?: string; bridge?: string } = {}) =>
    getJson<{ items: ArchiveTodo[]; total: number }>(`/api/handover/archive-todos${qs(params)}`),
  reportAuthority: (reportId: number) =>
    getJson<{ authority_view: ReportAuthority }>(`/api/handover/reports/${reportId}/authority`),
  archiveReport: (reportId: number, unit: string) =>
    postJson<Record<string, unknown>>(`/api/handover/reports/${reportId}/archive`, { unit }),

  listPublishRequests: (params: { report_id?: number; unit?: string; bridge?: string } = {}) =>
    getJson<{ items: PublishApplication[]; total: number }>(
      `/api/handover/publish-requests${qs(params)}`,
    ),
  submitPublish: (body: Record<string, unknown>) =>
    postJson<{ application: PublishApplication; receipt: Record<string, unknown>; replayed: boolean }>(
      '/api/handover/publish-requests', body,
    ),
  retryPublish: (applicationId: number) =>
    postJson<{ application: PublishApplication }>(
      `/api/handover/publish-requests/${applicationId}/retry`, {},
    ),
  returnPublish: (applicationId: number, remark = '') =>
    postJson<{ application: PublishApplication }>(
      `/api/handover/publish-requests/${applicationId}/return`, { remark },
    ),

  listConflicts: (params: { report_id?: number; bridge?: string; status?: string } = {}) =>
    getJson<{ items: ConflictRecord[]; total: number }>(`/api/handover/conflicts${qs(params)}`),
  resolveConflict: (conflictId: number, remark = '') =>
    postJson<{ conflict: ConflictRecord }>(
      `/api/handover/conflicts/${conflictId}/resolve`, { remark },
    ),
}
