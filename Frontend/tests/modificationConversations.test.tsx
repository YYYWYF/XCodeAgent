import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { useChatSessions } from '../src/renderer/src/components/AiChatPanel/hooks/useChatSessions'
import { SessionRuntimeProvider } from '../src/renderer/src/components/AiChatPanel/hooks/useSessionRuntimeStore'
import { useAssistantTabs } from '../src/renderer/src/components/AiChatPanel/hooks/useAssistantTabs'
import { useModificationConversations } from '../src/renderer/src/components/AiChatPanel/hooks/useModificationConversations'
import { WorkbenchPhaseContext, type WorkbenchPhaseContextValue } from '../src/renderer/src/context/workbenchPhaseState'
import { createChatSession } from '../src/renderer/src/service/chatSessions'
import type { ApplicationConfig } from '../src/renderer/src/typings'

test('真实会话 Hook：修改不复用开发历史，刷新后恢复消息、草稿和标签，保留原线程且不执行请求', async () => {
  const savedWindow = globalThis.window
  const savedStorage = globalThis.localStorage
  const local = new Map<string, string>(), session = new Map<string, string>()
  /** 模拟浏览器存储，而不是替换 Hook 的加载和持久化逻辑。 */
  const storage = (values: Map<string, string>) => ({
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value) },
    removeItem: (key: string) => { values.delete(key) }
  })
  const browser = Object.assign(new EventTarget(), {
    localStorage: storage(local), sessionStorage: storage(session), crypto: globalThis.crypto
  })
  Object.defineProperty(globalThis, 'window', { configurable: true, value: browser })
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: browser.localStorage })
  const application = { id: 'modification-test', workspaceRoot: '/中文 工程' } as ApplicationConfig
  const target = { type: 'page' as const, pageId: 'orders', label: '订单' }
  const phase = { phase: 'development', recordReachedPhase: () => undefined } as unknown as WorkbenchPhaseContextValue
  let chat!: ReturnType<typeof useChatSessions>, tabs!: ReturnType<typeof useAssistantTabs>
  let root: ReactTestRenderer | undefined
  /** 使用产品的会话、草稿及标签恢复入口，刷新由销毁并重建整个 Provider 模拟。 */
  function Probe(): null {
    chat = useChatSessions({ application, editorMode: 'frontend', workbenchPhase: 'development',
      onApplicationLifecycleChange: () => undefined })
    tabs = useAssistantTabs('modification-test', undefined, 'page:orders')
    useModificationConversations('modification-test', chat.allSessions, chat.loadingSessions, tabs.openTab, tabs.closeSessionTabs)
    return null
  }
  /** 挂载完整运行态，不复用上一次 Renderer 的内存缓存。 */
  async function mount(): Promise<void> {
    await act(async () => { root = create(createElement(SessionRuntimeProvider, null,
      createElement(WorkbenchPhaseContext.Provider, { value: phase }, createElement(Probe)))) })
  }
  try {
    const ordinary = await createChatSession({ workspaceRoot: application.workspaceRoot!, workflowId: application.id,
      editorMode: 'frontend', workbenchPhase: 'development', developmentTarget: target })
    await mount()
    let identity!: Awaited<ReturnType<typeof chat.ensureModificationSession>>
    await act(async () => { identity = await chat.ensureModificationSession(target) })
    assert.notEqual(identity.sessionId, ordinary.id)
    assert.match(identity.entryKey!, /^modification:/)
    await act(async () => {
      chat.setDraftByKey(identity.key, '下次继续修改按钮')
      chat.setSessionMessages(identity.key, [{ id: 10, role: 'user', content: '保留的修改要求', createdAt: 10 }])
      await chat.persistSession({ editorMode: 'frontend', sessionId: identity.sessionId,
        threadId: identity.threadId, messages: chat.getSessionMessages(identity.key) })
    })
    await act(async () => root!.unmount())
    await mount()
    await act(async () => { const restored = await chat.ensureModificationSession(target)
      assert.equal(restored.sessionId, identity.sessionId)
      assert.equal(restored.threadId, identity.threadId) })
    assert.equal(chat.draft, '下次继续修改按钮')
    assert.equal(chat.messages[0].content, '保留的修改要求')
    assert.equal(chat.allSessions.length, 2)
    assert.equal(tabs.tabs.length, 1)
    assert.equal(tabs.activeTab?.type === 'conversation' && tabs.activeTab.sessionId, identity.sessionId)
    // 再次打开仍是同一个可接新要求的对话，没有补建输出会话或工作流。
    await act(async () => chat.ensureModificationSession(target))
    assert.equal(chat.allSessions.length, 2)
  } finally {
    await act(async () => root?.unmount())
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: savedStorage })
  }
})
