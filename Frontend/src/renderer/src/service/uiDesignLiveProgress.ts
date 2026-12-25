import { randomUUID, type HttpAgent } from '@ag-ui/client'
import { createAgUiHttpAgent } from './authentication'

/** 后端后台池推送的单页设计稿实时阶段与模型尾流快照。 */
export type UiDesignLiveProgress = {
  stage: string
  stageLabel: string
  attempt: number
  maxAttempts: number
  repairMode: '' | 'patch' | 'full' | 'continuation' | string
  issueSummary: string
  elapsedSeconds: number
  idleSeconds: number
  thinkingChars: number
  outputChars: number
  thinkingTail: string
  outputTail: string
  truncatedThinking: boolean
  truncatedOutput: boolean
  streamKind: '' | 'thinking' | 'output' | string
  seq: number
}

export type UiDesignWatchSnapshot = {
  pageId: string
  generationId?: string | null
  pageStatus: string
  taskState: 'active' | 'preparing' | 'orphaned' | 'settled'
  liveProgress?: UiDesignLiveProgress
}

type WatchRequest = {
  workspaceRoot: string
  pageId: string
}

/** 把字符数格式化为紧凑可读的字数或 KB 文本。 */
export function formatUiDesignChars(chars: number): string {
  const safe = Math.max(0, Math.floor(chars || 0))
  if (safe >= 1000) return `${(safe / 1000).toFixed(1)}K 字`
  return `${safe} 字`
}

/** 把已耗时秒数格式化为简明中文时长。 */
export function formatUiDesignElapsed(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds || 0))
  if (safe < 60) return `${safe}s`
  const mins = Math.floor(safe / 60)
  const rest = safe % 60
  return rest > 0 ? `${mins}分${rest}秒` : `${mins}分`
}

/** 校验并提取合法的单页实时观察回执，过滤无关或残缺帧。 */
function parseWatchSnapshot(value: unknown, expectedPageId: string): UiDesignWatchSnapshot | undefined {
  if (!value || typeof value !== 'object') return undefined
  const record = value as Record<string, unknown>
  if (record.pageId !== expectedPageId) return undefined
  const taskState = record.taskState
  if (taskState !== 'active' && taskState !== 'preparing' && taskState !== 'orphaned' && taskState !== 'settled') {
    return undefined
  }
  const rawLive = record.liveProgress
  const liveProgress = rawLive && typeof rawLive === 'object' ? (rawLive as UiDesignLiveProgress) : undefined
  return {
    pageId: expectedPageId,
    generationId: typeof record.generationId === 'string' ? record.generationId : undefined,
    pageStatus: typeof record.pageStatus === 'string' ? record.pageStatus : 'generating',
    taskState,
    liveProgress
  }
}

/** 经官方 AG-UI SDK 订阅单页设计稿生成实时阶段与尾流，中止信号触发时立刻断开流。 */
export async function watchUiDesignGeneration(
  request: WatchRequest,
  onUpdate: (snapshot: UiDesignWatchSnapshot) => void,
  signal: AbortSignal,
  transport?: Pick<HttpAgent, 'runAgent'> & { abortRun?: () => void }
): Promise<UiDesignWatchSnapshot | undefined> {
  signal.throwIfAborted()
  const origin = window.devAgentStudio?.agentBaseUrl?.replace(/\/$/, '')
  const agent = transport || createAgUiHttpAgent({
    url: origin ? `${origin}/ui-design-generation/run` : '/api/agent/ui-design-generation/run',
    threadId: `ui-design-watch-${randomUUID()}`
  })
  let latest: UiDesignWatchSnapshot | undefined
  /** 仅消费归属本页的自定义事件和状态快照，不干扰主规划会话。 */
  const accept = (value: unknown): void => {
    if (signal.aborted) return
    const parsed = parseWatchSnapshot(value, request.pageId)
    if (!parsed) return
    latest = parsed
    onUpdate(parsed)
  }
  const onAbort = (): void => { agent.abortRun?.() }
  signal.addEventListener('abort', onAbort, { once: true })
  try {
    const result = await agent.runAgent(
      { forwardedProps: { uiDesignGeneration: { action: 'watch', ...request } } },
      {
        onCustomEvent: ({ event }) => {
          if (event.name === 'ui-design-generation') accept(event.value)
        },
        onStateSnapshotEvent: ({ event }) => {
          accept((event.snapshot as { uiDesignGeneration?: unknown }).uiDesignGeneration)
        }
      }
    )
    accept((result.result as { uiDesignGeneration?: unknown } | undefined)?.uiDesignGeneration)
    return latest
  } finally {
    signal.removeEventListener('abort', onAbort)
  }
}
