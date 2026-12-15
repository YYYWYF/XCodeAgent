import { readDesignPages, type DesignPageSource } from '../hooks/uiDesignPageSource'
import type { ApplicationConfig, WorkflowRunPayload } from '../typings'
import { notifyTask } from './desktopNotification'
import { applicationWorkspaceKey } from './applicationWorkspace'

type DesignBatch = {
  pageIds: Set<string>
  runId: string
  attempts: number
}
const batches = new Map<string, DesignBatch>()

/** 只汇总这一批真正入队的页面。用户取消不算失败，旧页面的失败也不影响本轮。 */
export function designBatchResult(
  ids: Set<string>,
  pages: DesignPageSource[]
): 'waiting' | 'failed' | 'done' | 'cancelled' {
  const selected = pages.filter((page) => page.pageId && ids.has(page.pageId))
  if (selected.some((page) => ['queued', 'generating', 'stopping'].includes(page.status || '')))
    return 'waiting'
  if (selected.some((page) => page.status === 'generation_failed')) return 'failed'
  return selected.length === ids.size && selected.every((page) => page.status === 'confirmed')
    ? 'done'
    : 'cancelled'
}

/** 只跟进本次提交的页面，兼容首帧返回前已完成的生成和同步调整。 */
export function designBatchIds(
  pages: DesignPageSource[],
  action?: Record<string, unknown>,
  workflow?: Pick<WorkflowRunPayload, 'events' | 'runId'>
): Set<string> {
  const ids = new Set<string>()
  if (action?.action === 'adjust_pages') {
    // 用户未指定页面时，由后端选页。以本轮实际开始调整的页面为准。
    for (const event of workflow?.events || []) {
      if (event.runId && event.runId !== workflow?.runId) continue
      if (event.type !== 'workflow.node.progress' || event.nodeName !== 'ui_confirmation') continue
      const detail = event.data?.detail as { pageId?: unknown } | undefined
      if (typeof detail?.pageId === 'string' && detail.pageId) ids.add(detail.pageId)
    }
    if (!ids.size && Array.isArray(action.pageIds)) {
      for (const id of action.pageIds) if (typeof id === 'string' && id) ids.add(id)
    }
  } else if (action) {
    const actions =
      action.action === 'multi' && Array.isArray(action.actions) ? action.actions : [action]
    for (const item of actions) {
      if (item?.pageId && ['select_template', 'regenerate'].includes(item.action))
        ids.add(item.pageId)
    }
  } else {
    for (const page of pages) {
      if (page.pageId && ['queued', 'generating'].includes(page.status || '')) ids.add(page.pageId)
    }
  }
  return ids
}

/** 生成池在 Workflow 结束后才产出结果。即使窗口隐藏，也只跟进本机刚提交的批次。 */
export function trackDesignGeneration(
  application: ApplicationConfig,
  workflow: WorkflowRunPayload,
  action?: Record<string, unknown>
): void {
  if (
    typeof window === 'undefined' ||
    !window.devAgentStudio?.desktopNotification ||
    !application.workspaceRoot
  )
    return
  const pages = workflow.summary.clarification?.pages
  if (!Array.isArray(pages) || workflow.summary.clarification?.structural_change) return
  const ids = designBatchIds(pages, action, workflow)
  if (!ids.size) return
  const workspace = application.workspaceRoot
  const key = JSON.stringify([applicationWorkspaceKey(application), workflow.threadId])
  const existing = batches.get(key)
  const batch = existing || { pageIds: new Set<string>(), runId: workflow.runId, attempts: 0 }
  for (const id of ids) batch.pageIds.add(id)
  batch.runId = workflow.runId
  if (existing) return
  batches.set(key, batch)
  /** 共用工作台的在途读取，旧回执不得结算后续新加入的页面。 */
  async function check(): Promise<void> {
    const runId = batch.runId
    try {
      const pages = await readDesignPages(workspace)
      if (pages && runId === batch.runId) {
        batch.attempts = 0
        const result = designBatchResult(batch.pageIds, pages)
        if (result !== 'waiting') {
          batches.delete(key)
          if (result === 'cancelled') return
          const failed = result === 'failed'
          notifyTask(
            { application, phase: 'product', runId, threadId: workflow.threadId },
            'design-batch',
            failed ? 'UI 设计稿生成失败' : 'UI 设计稿已生成',
            failed ? '部分页面生成失败，请查看详情。' : '本批设计稿已就绪，请查看并确认。'
          )
          return
        }
      }
    } catch {
      // 读取失败不能冒充设计任务失败，连续失败时停止后台跟进。
      if (++batch.attempts >= 3) {
        batches.delete(key)
        return
      }
    }
    setTimeout(check, 3000)
  }
  setTimeout(check, 2000)
}
