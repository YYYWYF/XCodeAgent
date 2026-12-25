import { useEffect, useState } from 'react'
import {
  watchUiDesignGeneration,
  type UiDesignLiveProgress,
  type UiDesignWatchSnapshot
} from '../service/uiDesignLiveProgress'

type WatchFn = typeof watchUiDesignGeneration

/**
 * 订阅当前正在生成的单页设计稿实时阶段与模型输出尾流。
 *
 * 仅在单页处于活跃生成态时打开一条独立 AG-UI `/ui-design-generation/run`（watch）流；
 * 切页、完成或卸载时立刻中止连接，45 秒服务端切片自然收口后若任务仍在运行则平滑续订。
 */
export function useUiDesignLiveProgress(
  workspaceRoot: string | undefined,
  pageId: string | undefined,
  active: boolean,
  watchFn: WatchFn = watchUiDesignGeneration
): UiDesignLiveProgress | undefined {
  const [live, setLive] = useState<{ key: string; progress?: UiDesignLiveProgress }>({ key: '' })
  const scopeKey = workspaceRoot && pageId && active ? `${workspaceRoot}\0${pageId}` : ''

  useEffect(() => {
    if (!scopeKey || !workspaceRoot || !pageId || !active) {
      setLive({ key: '' })
      return
    }
    const controller = new AbortController()
    let retryTimer: ReturnType<typeof setTimeout> | undefined

    /** 等待指定毫秒或提前响应中止信号，保证组件卸载时不残留定时器。 */
    const delay = (ms: number): Promise<void> =>
      new Promise((resolve) => {
        if (controller.signal.aborted) { resolve(); return }
        const onAbort = (): void => {
          if (retryTimer !== undefined) { clearTimeout(retryTimer); retryTimer = undefined }
          resolve()
        }
        controller.signal.addEventListener('abort', onAbort, { once: true })
        retryTimer = setTimeout(() => {
          retryTimer = undefined
          controller.signal.removeEventListener('abort', onAbort)
          resolve()
        }, ms)
      })

    /** 持续消费 watch 切片直到任务落定或订阅中止。 */
    const run = async (): Promise<void> => {
      while (!controller.signal.aborted) {
        try {
          const finalSnapshot: UiDesignWatchSnapshot | undefined = await watchFn(
            { workspaceRoot, pageId },
            (snapshot) => {
              if (controller.signal.aborted) return
              if (snapshot.liveProgress) {
                setLive({ key: scopeKey, progress: snapshot.liveProgress })
              }
            },
            controller.signal
          )
          if (controller.signal.aborted) return
          if (finalSnapshot?.taskState === 'settled' || finalSnapshot?.taskState === 'orphaned') {
            return
          }
          await delay(250)
        } catch {
          if (controller.signal.aborted) return
          await delay(800)
        }
      }
    }

    void run()
    return () => {
      controller.abort()
      if (retryTimer !== undefined) {
        clearTimeout(retryTimer)
        retryTimer = undefined
      }
    }
  }, [active, pageId, scopeKey, watchFn, workspaceRoot])

  return live.key === scopeKey ? live.progress : undefined
}
