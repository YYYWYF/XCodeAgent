import { getUiDesignGeneration } from '../service/uiDesignCancellation'

export type DesignPageSource = { pageId?: string; status?: string; code?: string; codeReadError?: string; screenshot_material_ids?: string[] }
export type DesignSourceSnapshot = {
  codes: Record<string, string>
  statuses: Record<string, string>
  pageErrors: Record<string, string>
  materialIds: Record<string, string[]>
  loading: boolean
  error?: string
}
export const EMPTY_DESIGN_SOURCE: DesignSourceSnapshot = { codes: {}, statuses: {}, pageErrors: {}, materialIds: {}, loading: true }
const sources = new Map<string, UiDesignPageSource>()

/** 普通对话提交改稿后刷新已打开的预览，后续排队及生成沿用原共享轮询。 */
export function refreshPageDesignSource(workspace: string): void {
  void sources.get(workspace)?.refresh()
}
const readsInFlight = new Map<string, Promise<DesignPageSource[] | undefined>>()

/** 视图隐藏后马上重新显示时也复用尚未完成的 IPC，避免旧读取与新订阅重叠。 */
export function readDesignPages(workspace: string): Promise<DesignPageSource[] | undefined> {
  const existing = readsInFlight.get(workspace)
  if (existing) return existing
  let deadline: ReturnType<typeof setTimeout> | undefined
  const reading = Promise.race([
    Promise.resolve().then(async () => {
      if (!window.devAgentStudio?.workspace?.readUiDesigns) throw new Error('当前无法读取设计稿，请重新读取。')
      const result = await window.devAgentStudio?.workspace?.readUiDesigns({
        workspaceRoot: workspace
      })
      if (result?.uiDesigns === null) return []
      const pages = (result?.uiDesigns as { pages?: DesignPageSource[] } | undefined)?.pages
      if (!Array.isArray(pages)) throw new Error('设计稿清单格式无效，请重新读取。')
      // 运行状态由后台真实任务判定，磁盘残留 queued/generating 不代表仍有 worker。
      return await Promise.all(pages.map(async (page) => {
        if (!page.pageId || !designPagesGenerating([page])) return page
        const current = await getUiDesignGeneration({ workspaceRoot: workspace, pageId: page.pageId })
        return { ...page, status: current.taskState === 'orphaned' ? 'generation_failed' : current.pageStatus }
      }))
    }),
    new Promise<never>((_resolve, reject) => {
      deadline = setTimeout(() => reject(new Error('设计稿读取超时，请重新读取。')), 15000)
    })
  ])
    .finally(() => {
      clearTimeout(deadline)
      if (readsInFlight.get(workspace) === reading) readsInFlight.delete(workspace)
    })
  readsInFlight.set(workspace, reading)
  return reading
}

/** 比较磁盘投影，未变化时保持对象身份，避免重复渲染和源码复制。 */
function sameRecord<T>(left: Record<string, T>, right: Record<string, T>): boolean {
  const keys = Object.keys(left)
  return keys.length === Object.keys(right).length && keys.every((key) =>
    left[key] === right[key] || (Array.isArray(left[key]) && Array.isArray(right[key]) &&
      JSON.stringify(left[key]) === JSON.stringify(right[key])))
}

/** 判断后台生成池是否仍有待领取或运行中的页面。 */
export function designPagesGenerating(pages: DesignPageSource[]): boolean {
  return pages.some((page) => ['queued', 'generating', 'stopping'].includes(String(page.status)))
}

/** 按工作区共享磁盘读取；只有生成期间才串行轮询，不拥有或取消后台任务。 */
export class UiDesignPageSource {
  snapshot = EMPTY_DESIGN_SOURCE
  private listeners = new Set<(value: DesignSourceSnapshot) => void>()
  private timer?: ReturnType<typeof setTimeout>
  private inFlight = false
  private refreshPending = false
  private generating = false
  private sourceKey = ''
  private disposed = false
  private refreshWaiters = new Set<() => void>()

  /** 仅在源码、状态或读取结果变化时通知共享视图，稳定轮询不制造重复渲染。 */
  private publish(next: DesignSourceSnapshot): void {
    if (next.loading === this.snapshot.loading && next.error === this.snapshot.error &&
      sameRecord(next.codes, this.snapshot.codes) && sameRecord(next.statuses, this.snapshot.statuses) &&
      sameRecord(next.pageErrors, this.snapshot.pageErrors) && sameRecord(next.materialIds, this.snapshot.materialIds)) return
    this.snapshot = next
    this.listeners.forEach((listener) => listener(next))
  }

  /** 注入读取与可见性，便于测试慢请求、后台完成和隐藏窗口边界。 */
  constructor(
    private readonly read: () => Promise<DesignPageSource[] | undefined>,
    private readonly visible: () => boolean,
    private readonly interval = 2000
  ) {}

  /** 注册展示订阅，立即复用同工作区已有投影。 */
  subscribe(listener: (value: DesignSourceSnapshot) => void): () => void {
    this.listeners.add(listener)
    listener(this.snapshot)
    return () => {
      this.listeners.delete(listener)
    }
  }

  /** 后端事件中的页面状态变化触发一次读取，不因普通 React 渲染重复请求。 */
  updateSource(key: string, generating: boolean): void {
    if (this.sourceKey === key) return
    this.sourceKey = key
    this.generating = generating
    this.refresh()
  }

  /** 恢复可见或收到新生成信号时立即校准；慢请求期间最多合并一次后续读取。 */
  refresh(): Promise<void> {
    clearTimeout(this.timer)
    if (this.disposed || !this.visible()) return Promise.resolve()
    // 请求中的刷新要等待下一次真实读取，不能用提交前的旧回执解除页面 loading。
    const completion = new Promise<void>((resolve) => this.refreshWaiters.add(resolve))
    if (this.inFlight) {
      this.refreshPending = true
      return completion
    }
    void this.poll()
    return completion
  }

  /** 隐藏只停止展示轮询，不触碰任何生成任务、消息流或执行登记。 */
  pause(): void {
    clearTimeout(this.timer)
  }

  /** 最后一个展示订阅离开时丢弃源码引用，并隔离迟到的磁盘回执。 */
  dispose(): void {
    this.disposed = true
    this.pause()
    this.listeners.clear()
    this.snapshot = EMPTY_DESIGN_SOURCE
    this.refreshWaiters.forEach((resolve) => resolve())
    this.refreshWaiters.clear()
  }

  /** 等当前读取完成才安排下一轮；稳定磁盘终态覆盖快照中残留的 generating。 */
  private async poll(): Promise<void> {
    this.inFlight = true
    const waiters = [...this.refreshWaiters]
    this.refreshWaiters.clear()
    // 稳定后台刷新保留现有预览；首次读取及失败重试才显示加载，避免进度轮询反复闪烁。
    if (this.snapshot.error || Object.keys(this.snapshot.pageErrors).length)
      this.publish({ ...this.snapshot, loading: true })
    try {
      const pages = await this.read()
      if (this.disposed) return
      if (pages) {
        // 请求期间若来了新一轮生成信号，旧磁盘结果不能终止新一轮跟进。
        if (!this.refreshPending) this.generating = designPagesGenerating(pages)
        const next: DesignSourceSnapshot = { codes: {}, statuses: {}, pageErrors: {}, materialIds: {}, loading: false }
        for (const page of pages) {
          if (!page.pageId) continue
          if (page.code) next.codes[page.pageId] = page.code
          if (page.status) next.statuses[page.pageId] = page.status
          if (page.codeReadError) next.pageErrors[page.pageId] = page.codeReadError
          // 当前稿来源取实际落盘清单，不使用下次生成的页面绑定冒充。
          if (Array.isArray(page.screenshot_material_ids)) {
            next.materialIds[page.pageId] = page.screenshot_material_ids.filter((id) => typeof id === 'string')
          }
        }
        this.publish(next)
      } else {
        throw new Error('未读取到有效设计稿清单，请重新读取。')
      }
    } catch (error) {
      if (!this.disposed) this.publish({ ...this.snapshot, loading: false,
        error: error instanceof Error ? error.message : '设计稿读取失败，请重新读取。' })
    } finally {
      this.inFlight = false
      waiters.forEach((resolve) => resolve())
      if (!this.disposed && this.visible()) {
        if (this.refreshPending) {
          this.refreshPending = false
          this.refresh()
        } else if (this.generating) {
          this.timer = setTimeout(() => this.refresh(), this.interval)
        }
      }
    }
  }
}

/** 同一工作区多个设计稿组件共用一个读取器；无订阅时不保留历史源码。 */
export function subscribeDesignSource(
  workspace: string,
  listener: (value: DesignSourceSnapshot) => void
): { source: UiDesignPageSource; release: () => void } {
  let source = sources.get(workspace)
  if (!source) {
    source = new UiDesignPageSource(
      () => readDesignPages(workspace),
      () => document.visibilityState !== 'hidden'
    )
    sources.set(workspace, source)
  }
  const entry = source
  const unsubscribe = entry.subscribe(listener)
  // 共享条目的订阅计数独立于源码内容，避免把空清单误当作未加载。
  const count = subscriptions.get(workspace) || 0
  subscriptions.set(workspace, count + 1)
  /** 隐藏窗口时暂停，重新可见或聚焦时重新读取一次。 */
  const onVisible = (): void => {
    if (document.visibilityState === 'hidden') entry.pause()
    else entry.refresh()
  }
  if (count === 0) {
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('focus', onVisible)
    visibilityCleanups.set(workspace, () => {
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('focus', onVisible)
    })
  }
  return {
    source: entry,
    release: () => {
      unsubscribe()
      const remaining = (subscriptions.get(workspace) || 1) - 1
      if (remaining) subscriptions.set(workspace, remaining)
      else {
        entry.dispose()
        sources.delete(workspace)
        subscriptions.delete(workspace)
        visibilityCleanups.get(workspace)?.()
        visibilityCleanups.delete(workspace)
      }
    }
  }
}

const subscriptions = new Map<string, number>()
const visibilityCleanups = new Map<string, () => void>()
