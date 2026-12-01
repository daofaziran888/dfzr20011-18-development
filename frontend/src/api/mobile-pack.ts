/** 移动查验包 API：出具/下载冻结证据包、迟到补交、案件状态、换班复核与补验。 */
import { request } from './client'

export interface PackMaterial {
  kind: 'rectify_order' | 'handling_receipt' | 'evidence_photo' | string
  kind_label: string
  module: string
  id: number
  code: string
  title: string
  status: string
  verify_state: string
  verified: boolean
  signer: string
  issued_at: string
  sha256: string
  record: Record<string, string | number | boolean>
}

export interface PackExclusion {
  module: string
  id: number
  code: string
  title: string
  reason: string
  reason_label: string
  message: string
  linked_case_ids: number[]
}

export interface PackManifest {
  schema: string
  package_id: string
  package_no: string
  status: string
  issued_at: string
  issued_by: string
  case_signer: string
  case_signed_at: string
  shift: { from_person: string; to_person: string; handover_note: string }
  case: {
    case_id: number
    case_no: string
    title: string
    location: string
    pollution_type: string
    case_status: string
    signer: string
    signed_at: string
    number_ambiguous?: string
  }
  primary_rectify: { id: number; code: string; title: string; acceptance: string } | null
  material_count: number
  materials: PackMaterial[]
  excluded_materials: PackExclusion[]
  scope_rule: string
  remark?: string
  manifest_sha256: string
  shift_todo_id?: string
  ok?: boolean
  message?: string
  package?: PackManifest
  [key: string]: unknown
}

export interface LatePhotoResult {
  ok: boolean
  message: string
  photo: Record<string, string | number | boolean> & { id: number; 登记编号: string }
  todo: Record<string, string | number | boolean> & { 待办编号: string; id: number }
  package_id: string
  arrived_at: string
  pending_sync: boolean
}

export interface ReviewMaterialCheck {
  kind: string
  kind_label: string
  code: string
  title: string
  package_status: string
  current_status: string | null
  material_state: string
  sha256_match: boolean
}

export interface LateMaterial {
  kind: string
  kind_label: string
  module: string
  id: number
  code: string
  title: string
  status: string
  verify_state: string
  sync_state: string
  arrived_at: string
  late: boolean
  pending_verification: boolean
  linked_to_case: boolean
}

export interface ShiftReviewResult {
  ok: boolean
  message: string
  review_id: string
  decision: 'waiting_sync' | 'routed_supplement' | 'review_passed' | string
  decision_label: string
  should_wait: boolean
  routing: { action: 'wait' | 'supplement_todo' | 'none' | string; label: string; todo_codes: string[]; todo_ids: number[]; path: string }
  package_id: string
  manifest_sha256: string
  package_consistent: boolean
  adopted_case_id: number
  adopted_case_no: string
  adopted_case_title: string
  rectify_id: number | null
  rectify_no: string
  reviewer: string
  reviewed_at: string
  note?: string
  material_checks: ReviewMaterialCheck[]
  package_material_count: number
  late_materials: LateMaterial[]
  pending_materials: LateMaterial[]
  pending_count: number
  supplement_todos: Array<Record<string, unknown>>
  shift_todo: Record<string, unknown> | null
}

export interface PackageSummary {
  id: number
  package_id: string
  case_id: number
  case_no: string
  rectify_no: string
  status: string
  issued_by: string
  signer: string
  receiver: string
  issued_at: string
  material_count: number
  manifest_sha256: string
  last_review?: { decision: string; reviewer: string; reviewed_at: string; pending_count: number; adopted_case_no: string } | null
}

async function parseJson<T>(response: Response, errorText: string): Promise<T> {
  if (!response.ok) {
    let detail = ''
    try {
      const data = await response.json() as { detail?: string; message?: string }
      detail = data.detail || data.message || ''
    } catch {
      /* ignore */
    }
    throw new Error(`${errorText}（HTTP ${response.status}${detail ? `：${detail}` : ''}）`)
  }
  return (await response.json()) as T
}

export async function buildMobilePack(
  caseRef: string | number,
  options: { issuedBy?: string; receiver?: string; shiftFrom?: string; shiftTo?: string; remark?: string } = {},
): Promise<PackManifest> {
  const response = await request(`/api/mobile-pack/cases/${encodeURIComponent(String(caseRef))}/build`, {
    method: 'POST',
    body: JSON.stringify({
      issued_by: options.issuedBy,
      receiver: options.receiver,
      shift_from: options.shiftFrom,
      shift_to: options.shiftTo ?? options.receiver,
      remark: options.remark,
    }),
  })
  const data = await parseJson<PackManifest>(response, '生成移动查验包失败')
  return data.package ?? data
}

export async function fetchMobilePack(packageId: string): Promise<PackManifest> {
  const response = await request(`/api/mobile-pack/packages/${encodeURIComponent(packageId)}`)
  const data = await parseJson<PackManifest>(response, '读取查验包清单失败')
  return data.package ?? data
}

export async function listMobilePackages(): Promise<PackageSummary[]> {
  const response = await request('/api/mobile-pack/packages')
  const data = await parseJson<{ items: PackageSummary[] }>(response, '读取查验包台账失败')
  return data.items ?? []
}

export interface DownloadProgress {
  loaded: number
  total: number
  ratio: number
}

/** 下载查验包文件并触发浏览器保存；支持进度回调（下载窗口可与迟到补交并发）。 */
export async function downloadMobilePackFile(
  packageId: string,
  format: 'zip' | 'json' = 'zip',
  onProgress?: (progress: DownloadProgress) => void,
  signal?: AbortSignal,
): Promise<Blob> {
  const response = await request(
    `/api/mobile-pack/packages/${encodeURIComponent(packageId)}/download?format=${format}`,
    { signal },
  )
  if (!response.ok) {
    throw new Error(`查验包下载失败（HTTP ${response.status}）`)
  }
  const total = Number(response.headers.get('content-length') || 0)
  let blob: Blob
  if (response.body && onProgress) {
    const reader = response.body.getReader()
    const chunks: Uint8Array[] = []
    let loaded = 0
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      if (value) {
        chunks.push(value)
        loaded += value.length
        onProgress({ loaded, total, ratio: total ? Math.min(1, loaded / total) : 0 })
      }
    }
    blob = new Blob(chunks as BlobPart[], {
      type: format === 'json' ? 'application/json' : 'application/zip',
    })
    onProgress({ loaded, total: loaded, ratio: 1 })
  } else {
    blob = await response.blob()
    onProgress?.({ loaded: blob.size, total: blob.size, ratio: 1 })
  }
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${packageId}.${format === 'json' ? 'json' : 'zip'}`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  setTimeout(() => URL.revokeObjectURL(url), 4000)
  return blob
}

export async function submitLatePhoto(
  caseRef: string | number,
  payload: {
    description?: string
    location?: string
    photographer?: string
    packageId?: string
    syncState?: 'synced' | 'pending'
  },
): Promise<LatePhotoResult> {
  const response = await request(`/api/mobile-pack/cases/${encodeURIComponent(String(caseRef))}/late-photos`, {
    method: 'POST',
    body: JSON.stringify({
      package_id: payload.packageId,
      sync_state: payload.syncState ?? 'synced',
      submitted_by: payload.photographer ?? '赵巡护',
      values: {
        图片描述: payload.description || '现场人员迟到补交的整改后照片',
        拍摄位置: payload.location,
        负责人: payload.photographer,
      },
    }),
  })
  return parseJson<LatePhotoResult>(response, '迟到补交照片登记失败')
}

export async function fetchCaseStatus(caseRef: string | number): Promise<Record<string, unknown>> {
  const response = await request(`/api/mobile-pack/cases/${encodeURIComponent(String(caseRef))}/status`)
  return parseJson<Record<string, unknown>>(response, '读取案件材料状态失败')
}

export async function submitShiftReview(payload: {
  packageId: string
  reviewer?: string
  note?: string
  rectifyId?: number
}): Promise<ShiftReviewResult> {
  const path = payload.rectifyId
    ? `/api/rectify/${payload.rectifyId}/shift-review`
    : '/api/mobile-pack/shift-review'
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify({
      package_id: payload.packageId,
      reviewer: payload.reviewer || '王河长',
      note: payload.note,
      rectify_id: payload.rectifyId,
    }),
  })
  return parseJson<ShiftReviewResult>(response, '换班复核提交失败')
}

export async function verifySupplementTodo(todoRef: string | number, reviewer = '王河长', note?: string): Promise<{
  ok: boolean
  message: string
  todo: Record<string, unknown>
  photo: Record<string, unknown> | null
}> {
  const response = await request(`/api/mobile-pack/todos/${encodeURIComponent(String(todoRef))}/verify`, {
    method: 'POST',
    body: JSON.stringify({ reviewer, note }),
  })
  return parseJson<{ ok: boolean; message: string; todo: Record<string, unknown>; photo: Record<string, unknown> | null }>(
    response,
    '补验提交失败',
  )
}
