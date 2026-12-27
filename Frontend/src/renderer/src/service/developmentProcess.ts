import type { VerificationEvidence, VerificationRow } from './pageArtifacts'
import type { IntegrationTestCheckRecord, ProcessStepRecord } from './agUiAgent'

export type DevelopmentProcessTarget = {
  workspaceRoot: string
  type: 'page' | 'endpoint'
  targetId: string
  apiContractId?: string
}
export type DevelopmentProcessRow = {
  id: string; title: string; status: string; detail: string; path: string
  owner?: string; unit_id?: string
}
export type DevelopmentProcessSnapshot = {
  runId: string; nodeName: string; attempt: number; stage: 'planning' | 'build' | 'feature_verification' | 'unit_test'
  planningPhase?: 'frontend_design' | 'dag'
  verification?: { rows: VerificationRow[]; startedAt: number; repairRound: number }
  message: string; summary: string; rows: DevelopmentProcessRow[]
  checks?: IntegrationTestCheckRecord[]
  recent: Array<{ id: number; time: number; message: string }>
}
type Run = { workspaceRoot: string; closed: Set<string>; order: number; key?: string }
const runs = new Map<string, Run>()
const snapshots = new Map<string, DevelopmentProcessSnapshot>()
const listeners = new Set<() => void>()
const MAX_RECENT = 60
let runOrder = 0

/** 任务行与最近过程共用操作说明，工具消息已包含路径时不再追加。 */
export function developmentProcessDetail({ detail, path }: DevelopmentProcessRow): string {
  if (!detail) return path
  return path && !detail.includes(path) ? `${detail} · ${path}` : detail
}

/** 使用完整工程、页面或接口身份隔离现场，不以接口 ID 单独匹配。 */
function targetKey(target: DevelopmentProcessTarget): string {
  return JSON.stringify([target.workspaceRoot, target.type, target.apiContractId || '', target.targetId])
}

/** 将新的不可变现场通知订阅者；容器没有持久化或历史恢复入口。 */
function notify(): void {
  listeners.forEach((listener) => listener())
}

/** 仅登记当前客户端实际启动的请求，历史快照不能创建现场。 */
export function beginDevelopmentProcess(runId: string, workspaceRoot: string): void {
  runs.set(runId, { workspaceRoot, closed: new Set(), order: ++runOrder })
}

/** 仅清理仍属于该运行的现场，旧请求收尾不能删掉新请求的数据。 */
export function endDevelopmentProcess(runId: string): void {
  const run = runs.get(runId)
  runs.delete(runId)
  if (run?.key && snapshots.get(run.key)?.runId === runId) {
    snapshots.delete(run.key)
    notify()
  }
}

/** 官方 SDK 已解码 CustomEvent；这里只校验业务字段，不解析 SSE 或手写事件帧。 */
function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown> : {}
}

/** 限制展示文本长度，不把任意工具参数、代码或工具结果放进内存现场。 */
function text(value: unknown, limit = 500): string {
  return typeof value === 'string' ? value.slice(0, limit) : ''
}

/** 只接收完整的页面清单，字段缺失时不能靠过滤行制造虚假的 100% 进度。 */
function verificationRows(value: unknown): VerificationRow[] | undefined {
  if (!Array.isArray(value) || !value.length) return
  const rows: VerificationRow[] = []
  const ids = new Set<string>()
  for (const raw of value) {
    const item = record(raw)
    const status = item.status
    if (typeof item.id !== 'string' || !item.id || ids.has(item.id) ||
        typeof item.title !== 'string' || !item.title || !Array.isArray(item.evidence) ||
        (status !== 'pending' && status !== 'running' && status !== 'repairing' &&
          status !== 'rechecking' && status !== 'passed' &&
          status !== 'failed' && status !== 'conflict' && status !== 'review')) return
    ids.add(item.id)
    const evidence = item.evidence.filter((ref): ref is VerificationEvidence =>
      typeof ref?.path === 'string' && typeof ref.sha256 === 'string' &&
      Number.isInteger(ref.start) && Number.isInteger(ref.end) && ref.start > 0 && ref.end >= ref.start)
    const guidance = record(item.guidance)
    const title = text(guidance.title, 90)
    const items = Array.isArray(guidance.items) ? guidance.items.slice(0, 4).map((value) => ({
      label: text(record(value).label, 16), text: text(record(value).text, 160)
    })) : []
    rows.push({ id: item.id, title: item.title, status, detail: text(item.detail, 1100), evidence,
      ...(title && items.length && items.every((part) => part.label && part.text) ? { guidance: { title, items } } : {}),
      ...(item.unitAssertion ? { unitAssertion: text(item.unitAssertion) } : {}) })
  }
  return rows
}

/** 接收独立临时事件，按真实节点返回清空，并拒绝已结束节点的迟到帧。 */
export function receiveDevelopmentProcess(runId: string, value: unknown): void {
  receiveProcessFrame(runId, value)
}

/** 复用官方客户端已校验的单测步骤，只在当前请求中展示原检查项和日志引用。 */
export function receiveDevelopmentTestProcess(runId: string, step: ProcessStepRecord, scope: unknown): void {
  if (step.kind !== 'workflow' || !['unit_test', 'unit_test_repair'].includes(step.nodeName || '')) return
  receiveProcessFrame(runId, {
    runId, nodeName: step.nodeName, attempt: step.attempt, scope,
    status: step.status === 'running' ? 'running' : 'cleared',
    message: step.detail || step.title, rows: []
  }, step.checks)
}

/** 共用完整产物隔离、节点收口及迟到事件保护，不向 Graph 或聊天写回展示数据。 */
function receiveProcessFrame(runId: string, value: unknown, checks?: IntegrationTestCheckRecord[]): void {
  const run = runs.get(runId)
  const frame = record(value)
  if (!run || frame.runId !== runId) return
  const nodeName = text(frame.nodeName)
  if (!['prepare_build_tasks', 'build', 'feature_verification', 'unit_test', 'unit_test_repair'].includes(nodeName)) return
  const attempt = frame.attempt
  if (typeof attempt !== 'number' || !Number.isInteger(attempt) || attempt < 1) return
  const nodeKey = JSON.stringify([nodeName, attempt])
  if (frame.status === 'cleared') {
    run.closed.add(nodeKey)
    const current = run.key ? snapshots.get(run.key) : undefined
    if (current?.runId === runId && current.nodeName === nodeName && current.attempt === attempt) {
      snapshots.delete(run.key!)
      notify()
    }
    return
  }
  if (frame.status !== 'running' || run.closed.has(nodeKey)) return
  const scope = record(frame.scope)
  if (scope.type !== 'page' && scope.type !== 'endpoint') return
  const targetId = text(scope.targetId)
  const apiContractId = text(scope.apiContractId)
  if (!targetId || (scope.type === 'endpoint' && !apiContractId)) return
  const verifying = nodeName === 'feature_verification'
  const checklist = verifying ? verificationRows(frame.rows) : undefined
  if (verifying && (!checklist || scope.type !== 'page')) return
  const key = targetKey({ workspaceRoot: run.workspaceRoot, type: scope.type, targetId, apiContractId })
  if (run.closed.has(`target:${key}`)) return
  // 新请求取得该产物现场后，旧 transport 即使仍在收尾也不能重新占回它。
  for (const other of runs.values()) {
    if (other.workspaceRoot === run.workspaceRoot && other.order < run.order) other.closed.add(`target:${key}`)
  }
  const current = snapshots.get(key)
  if (current?.runId === runId && current.attempt > attempt && current.nodeName === nodeName) return
  const planningPhase = frame.planningPhase === 'frontend_design' ? 'frontend_design' : 'dag'
  if (current?.runId === runId && current.nodeName === nodeName && current.attempt === attempt &&
      current.planningPhase === 'dag' && planningPhase === 'frontend_design') return
  // 节点切换时直接丢弃前一个节点的记录，所有权从不附加到聊天消息上。
  const previous = current?.runId === runId && current.nodeName === nodeName && current.attempt === attempt
    ? current : undefined
  if (run.key && run.key !== key && snapshots.get(run.key)?.runId === runId) snapshots.delete(run.key)
  run.key = key
  const rows = !verifying && Array.isArray(frame.rows) ? frame.rows.slice(0, 200).flatMap((value) => {
    const item = record(value)
    const id = text(item.id)
    return id ? [{ id, title: text(item.title, 300), status: text(item.status, 80),
      detail: text(item.detail), path: text(item.path), owner: text(item.owner, 80),
      unit_id: text(item.unit_id, 300) }] : []
  }) : []
  const message = text(frame.message)
  const recent = [...(previous?.recent || [])]
  const messages: string[] = []
  if (message && message !== previous?.message) messages.push(message)
  for (const row of rows) {
    const old = previous?.rows.find((item) => item.id === row.id)
    if (planningPhase !== 'frontend_design' && row.detail && (row.detail !== old?.detail || row.status !== old?.status || row.path !== old?.path))
      messages.push(`${row.title}：${developmentProcessDetail(row)}`)
  }
  for (const message of messages) {
    if (recent.at(-1)?.message === message) continue
    recent.push({ id: (recent.at(-1)?.id || 0) + 1, time: Date.now(), message })
  }
  snapshots.set(key, { runId, nodeName, attempt,
    planningPhase: nodeName === 'prepare_build_tasks' ? planningPhase : undefined,
    verification: checklist ? { rows: checklist,
      repairRound: typeof frame.repairRound === 'number' && Number.isSafeInteger(frame.repairRound)
        && frame.repairRound > 0 ? frame.repairRound : 0,
      startedAt: previous?.verification?.startedAt ??
      Date.now() - (typeof frame.elapsedMs === 'number' ? frame.elapsedMs : 0) } : undefined,
    stage: verifying ? 'feature_verification' : nodeName.startsWith('unit_test') ? 'unit_test' : nodeName === 'build' ? 'build' : 'planning',
    message, summary: text(frame.summary), rows, recent: recent.slice(-MAX_RECENT),
    checks: checks ? checks.slice(0, 100) : previous?.checks })
  notify()
}

/** 读取稳定引用的当前快照；没有现场时保持 undefined，不能从文件补回。 */
export function developmentProcessSnapshot(target?: DevelopmentProcessTarget): DevelopmentProcessSnapshot | undefined {
  return target ? snapshots.get(targetKey(target)) : undefined
}

/** 订阅内存现场变更，卸载概览只取消订阅，不中断仍在执行的节点。 */
export function subscribeDevelopmentProcess(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}
