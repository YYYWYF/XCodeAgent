import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { InspectedElementContext } from '../../../typings'
import type { AssistantTab } from './useAssistantTabs'

type Options = {
  scope: string
  activeTab?: AssistantTab
  activeSessionId?: string
  blockedReason?: string
  prepare: () => Promise<string>
  open: (sessionId: string) => void
  attach: (context?: InspectedElementContext) => void
  onError: (error: unknown) => void
}

/** 让预览选中的元素只进入独立修改会话，保留原对话与尚未发送的草稿。 */
export function useElementModification({
  scope, activeTab, activeSessionId, blockedReason, prepare, open, attach, onError
}: Options): (context?: InspectedElementContext) => void {
  const opening = useRef<{ context: InspectedElementContext }>()
  const [pending, setPending] = useState<{ scope: string; sessionId: string; context: InspectedElementContext }>()

  // 切换工程、产物或离开预览后，不再打开旧选择对应的标签。
  useLayoutEffect(() => () => { opening.current = undefined }, [scope, blockedReason])

  useEffect(() => {
    if (!pending) return
    if (pending.scope !== scope || activeTab?.type !== 'conversation' || activeTab.sessionId !== pending.sessionId) {
      setPending(undefined)
      return
    }
    // 等原会话的草稿和元素清理完成后再附加，避免发送到之前的会话。
    if (activeSessionId !== pending.sessionId) return
    setPending(undefined)
    attach(pending.context)
  }, [pending, scope, activeTab, activeSessionId, attach])

  /** 首次选择准备会话，连续点选只保留最后一次定位，不发起模型调用。 */
  return (context) => {
    if (!context || !scope) {
      opening.current = undefined
      setPending(undefined)
      attach(context)
      return
    }
    if (blockedReason) {
      onError(new Error(blockedReason))
      return
    }
    if (opening.current) {
      opening.current.context = context
      return
    }
    const selection = { context }
    opening.current = selection
    void prepare().then((sessionId) => {
      if (opening.current !== selection) return
      opening.current = undefined
      open(sessionId)
      setPending({ scope, sessionId, context: selection.context })
    }, (error: unknown) => {
      if (opening.current !== selection) return
      opening.current = undefined
      onError(error)
    })
  }
}
