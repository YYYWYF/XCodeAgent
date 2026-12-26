import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { useChatSessions } from '../src/renderer/src/components/AiChatPanel/hooks/useChatSessions'
import { SessionRuntimeProvider } from '../src/renderer/src/components/AiChatPanel/hooks/useSessionRuntimeStore'
import { useAssistantTabs } from '../src/renderer/src/components/AiChatPanel/hooks/useAssistantTabs'
import { useModificationConversations } from '../src/renderer/src/components/AiChatPanel/hooks/useModificationConversations'
import { useElementModification } from '../src/renderer/src/components/AiChatPanel/hooks/useElementModification'
import { isModificationSession } from '../src/shared/modificationSession'
import { WorkbenchPhaseContext, type WorkbenchPhaseContextValue } from '../src/renderer/src/context/workbenchPhaseState'
import { createChatSession } from '../src/renderer/src/service/chatSessions'
import type { ApplicationConfig, InspectedElementContext } from '../src/renderer/src/typings'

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
    // 元素会话不接管页面修改，也不提前激活；再次选择时保留当前元素会话的草稿。
    let elementId = ''
    await act(async () => { elementId = await chat.prepareElementModificationSession('v1', 'page:orders') })
    assert.equal(chat.activeSessionId, identity.sessionId)
    assert.equal(chat.allSessions.length, 3)
    assert.ok(isModificationSession(chat.allSessions.find((session) => session.id === elementId)))
    await act(async () => chat.handleOpenSession(elementId))
    assert.equal(chat.activeSessionId, elementId)
    assert.equal(chat.draft, '')
    await act(async () => { chat.setDraftByKey(chat.draftKey, '调整间距') })
    await act(async () => {
      assert.equal(await chat.prepareElementModificationSession('v1', 'page:orders'), elementId)
      assert.notEqual(await chat.prepareElementModificationSession('v1', 'application'), elementId)
      assert.notEqual(await chat.prepareElementModificationSession('v2', 'page:orders'), elementId)
    })
    assert.equal(chat.draft, '调整间距')
    assert.equal(chat.messages.length, 0)
    await act(async () => chat.ensureModificationSession(target))
    assert.equal(chat.activeSessionId, identity.sessionId)
    assert.equal(chat.draft, '下次继续修改按钮')
    // 同一页两种修改各有自己的线程，刷新后从入口身份恢复标签与草稿。
    let design!: typeof identity
    await act(async () => { design = await chat.ensureModificationSession(target, 'ui-design') })
    assert.notEqual(design.threadId, identity.threadId)
    assert.match(design.entryKey!, /^modification:ui-design:/)
    await act(async () => { chat.setDraftByKey(design.key, '调整设计稿背景') })
    await act(async () => root!.unmount())
    await mount()
    assert.ok(tabs.tabs.some((tab) => tab.type === 'conversation' && tab.sessionId === design.sessionId &&
      tab.label === `修改设计稿：${target.label}`))
    await act(async () => chat.ensureModificationSession(target, 'ui-design'))
    assert.equal(chat.activeSessionId, design.sessionId)
    assert.equal(chat.draft, '调整设计稿背景')
    await act(async () => chat.ensureModificationSession(target))
    assert.equal(chat.activeSessionId, identity.sessionId)
    assert.equal(chat.draft, '下次继续修改按钮')
    // 同一接口的代码和契约独占线程，不同分组的同名接口也不能复用。
    const api = { type: 'endpoint' as const, apiContractId: 'orders', endpointId: 'list', label: '订单列表' }
    let contract!: typeof identity
    await act(async () => { contract = await chat.ensureModificationSession(api, 'api-contract') })
    assert.match(contract.entryKey!, /^modification:api-contract:/)
    await act(async () => { chat.setDraftByKey(contract.key, '添加筛选字段') })
    await act(async () => { assert.notEqual((await chat.ensureModificationSession(api)).threadId, contract.threadId) })
    assert.equal(chat.draft, '')
    await act(async () => { assert.notEqual((await chat.ensureModificationSession(
      { ...api, apiContractId: 'other' }, 'api-contract')).threadId, contract.threadId) })
    await act(async () => root!.unmount())
    await mount()
    assert.ok(tabs.allTabs.some((tab) => tab.type === 'conversation' && tab.sessionId === contract.sessionId &&
      tab.label === '修改契约：订单列表'))
    await act(async () => { await chat.ensureModificationSession(api, 'api-contract') })
    assert.equal(chat.draft, '添加筛选字段')
    assert.equal(chat.activeSessionId, contract.sessionId)
  } finally {
    await act(async () => root?.unmount())
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: savedStorage })
  }
})

test('元素选中只打开一次，等待目标会话激活后附加最新定位，刷新或切换时丢弃迟到结果', async () => {
  const input = { tagName: 'input', sourcePath: '/src/form.tsx', line: 202, column: 3 }
  const button = { ...input, tagName: 'button', line: 209 }
  const attachments: (InspectedElementContext | undefined)[] = []
  const requests: ((sessionId: string) => void)[] = []
  let select!: ReturnType<typeof useElementModification>
  let tabs!: ReturnType<typeof useAssistantTabs>
  let root!: ReactTestRenderer
  /** 分开模拟会话准备和异步激活，验证旧输入框收不到新元素。 */
  function Probe({ activeId, scope }: { activeId: string; scope: string }): null {
    tabs = useAssistantTabs('project', undefined, scope)
    select = useElementModification({
      scope, activeTab: tabs.activeTab, activeSessionId: activeId,
      prepare: () => new Promise<string>((resolve) => { requests.push(resolve) }),
      open: (sessionId) => tabs.openTab({ type: 'conversation', key: sessionId, sessionId, label: '元素修改' }),
      attach: (context) => { attachments.push(context) },
      onError: (error) => { throw error }
    })
    return null
  }
  await act(async () => { root = create(<Probe scope="orders" activeId="other" />) })
  try {
    await act(async () => { select(input); select(button) })
    assert.equal(requests.length, 1)
    await act(async () => { requests[0]('element') })
    assert.equal(tabs.activeTab?.key, 'element')
    assert.equal(attachments.length, 0)
    await act(async () => { root.update(<Probe scope="orders" activeId="element" />) })
    assert.deepEqual(attachments, [button])
    await act(async () => { select(input); select(undefined); requests[1]('late') })
    assert.deepEqual(attachments, [button, undefined])
    assert.equal(tabs.tabs.length, 1)
    await act(async () => { select(input); root.update(<Probe scope="other" activeId="other" />) })
    await act(async () => { requests[2]('stale') })
    assert.equal(tabs.allTabs.length, 1)
    assert.deepEqual(attachments, [button, undefined])
  } finally {
    await act(async () => root.unmount())
  }
})
