/** 批次撤件工作流接口：批量撤件回执、补件、排班、竣工受理、纸件复验、核证接续。 */
import { request } from './client'

export type FlowItem = {
  item_id: string
  report_id: number
  报告编号: string
  分区: string
  报告版本: string
  撤件事由?: string
  处置状态: string
  生效方式?: string | null
  复核结论?: string | null
  复核员?: string | null
  补件状态?: string
  补件材料?: string[]
  办理说明?: string
}

export type Arrangement = {
  arrangement_id: string
  分区: string
  报告编号: string
  报告版本?: string
  状态: string
  序号: number
  确认方?: string | null
  核证结果?: string | null
  核证人?: string | null
  接续自?: string | null
}

export type Hold = {
  hold_id: string
  分区: string
  报告编号: string
  报告版本?: string
  状态: string
  性质?: string
  转为安排编号?: string | null
  释放原因?: string | null
}

export type Slot = {
  slot_id: string
  名称: string
  开始: string
  结束: string
  状态: string
  arrangements: Arrangement[]
  holds: Hold[]
  可执行安排数: number
  不变量满足: boolean
  最近释放?: { 释放承接分区?: string; [key: string]: unknown }
}

export type HandlingEntry = {
  分区: string
  报告编号: string
  报告版本: string
  task_id: string
  审核轮次: number
  安排编号?: string | null
  状态: string
}

export type Batch = {
  batch_id: string
  批次编号: string
  回执编号: string
  状态: string
  提交人?: string
  提交时间: string
  items: FlowItem[]
  未勾选报告?: { 报告编号: string; 分区: string; 状态: string }[]
  办理列表: HandlingEntry[]
  未派证说明?: { 报告编号: string; 分区: string; 原因: string }[]
  schedule?: { schedule_id: string; 状态: string; 提交时是否指定时段归属: boolean } | null
  acceptance?: { 受理编号: string; 状态: string } | null
  重复回查次数?: number
}

export type SupplementTask = {
  task_id: string
  分区: string
  报告编号: string
  审核轮次: number
  状态: string
  安排编号?: string | null
  复审结果?: string | null
}

export type FlowState = {
  ok: boolean
  shift_date: string
  slot: Slot
  batches: Batch[]
  tasks: SupplementTask[]
  events: { seq: number; time: string; actor: string; action: string; detail: string }[]
  invariants: { slot_executable_arrangements: number; slot_max_executable: number; satisfied: boolean }
  reports_t: Record<string, unknown>[]
  completion_dossiers: Record<string, unknown>[]
}

export type WorkflowResult = {
  ok: boolean
  message?: string
  replayed?: boolean
  branch?: string
  [key: string]: unknown
}

async function post<T = WorkflowResult>(path: string, body: Record<string, unknown>): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  const data = (await response.json().catch(() => ({}))) as Record<string, unknown>
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : `接口返回 ${response.status}`
    throw new Error(detail)
  }
  return data as T
}

async function get<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}`)
  return (await response.json()) as T
}

export const withdrawalApi = {
  state: () => get<FlowState>('/api/withdrawal/state'),
  submitBatch: (payload: {
    report_ids?: number[]
    report_numbers?: string[]
    operator?: string
  }) => post<WorkflowResult & { batch: Batch; receipt: Record<string, unknown> }>(
    '/api/withdrawal/batches', payload,
  ),
  supplementT81: () =>
    post('/api/withdrawal/supplements/T81/submit', {
      materials: ['T81 替代原件（正确页码版全套）'],
      operator: '甲分区资料员',
    }),
  submitSchedule: (receiptNo?: string) =>
    post('/api/withdrawal/schedules', { receipt_no: receiptNo, operator: '档案员·档小案' }),
  completionApply: (receiptNo?: string) =>
    post('/api/withdrawal/completion/applications', {
      receipt_no: receiptNo,
      operator: '竣工移交岗·沈移交',
    }),
  paperReview: (number: string, conclusion: '应撤' | '不应撤') =>
    post(`/api/withdrawal/reports/${encodeURIComponent(number)}/paper-review`, {
      conclusion,
      reviewer: '复核员·高复核',
    }),
  verifyArrangement: (arrangementId: string, result: '通过' | '不通过' = '通过') =>
    post(`/api/withdrawal/arrangements/${encodeURIComponent(arrangementId)}/verify`, {
      result,
      reviewer: '现场核证岗·秦核证',
    }),
  advance: (slotId = 'HD-SLOT-01') =>
    post(`/api/withdrawal/slots/${encodeURIComponent(slotId)}/advance`, {
      operator: '档案员·排班岗',
    }),
  replayOriginalBatch: () =>
    post('/api/withdrawal/batches', { report_numbers: ['T81', 'T82'], operator: '质检员·林检' }),
}
