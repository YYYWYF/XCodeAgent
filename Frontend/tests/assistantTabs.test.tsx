import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import RightPanelTabs from '../src/renderer/src/components/AiChatPanel/components/RightPanelTabs'
import TemporaryChatOverlay from '../src/renderer/src/components/AiChatPanel/components/TemporaryChatOverlay'
import {
  assistantConversationLabel,
  useAssistantTabs
} from '../src/renderer/src/components/AiChatPanel/hooks/useAssistantTabs'
import type {
  ConversationTab,
  AssistantTab
} from '../src/renderer/src/components/AiChatPanel/hooks/useAssistantTabs'
import { installRendererDom } from './rendererDomHarness'

const chat: ConversationTab = {
  type: 'conversation',
  key: 'chat:a',
  sessionId: 'a',
  label: '生成页面任务'
}
const plan: AssistantTab = {
  type: 'page-task-plan',
  key: 'plan:a',
  pageId: 'a',
  pageLabel: '订单',
  label: '待确认任务 · 订单'
}

test('右侧工具与会话并列，重复打开不复制，切换产物保留各自的接口定位与关闭状态', async () => {
  let tabs: ReturnType<typeof useAssistantTabs>
  /** 模拟左侧产物切换，工具只能更新当前产物标签，不接管正式会话。 */
  function Probe({ view }: { view: string }): null {
    tabs = useAssistantTabs('workspace', chat, view)
    return null
  }
  const debug: AssistantTab = { type: 'internal-api-debug', key: 'internal-api-debug', label: '接口调试',
    selectionRequest: { scope: 'workspace', optionKey: '["articles","list"]', requestKey: 'request' } }
  const mapping: AssistantTab = { type: 'field-mapping', key: 'field-mapping', label: '字段映射',
    target: { apiContractId: 'articles', endpointId: 'list' } }
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => { root = create(createElement(Probe, { view: 'api:articles:list' })) })
    await act(async () => { tabs.openTab(chat); tabs.openTab(debug); tabs.openTab(mapping); tabs.openTab(mapping) })
    assert.deepEqual(tabs!.tabs.map((tab) => tab.key), [chat.key, debug.key, mapping.key])
    await act(async () => tabs.selectTab(debug.key))
    assert.equal(tabs!.activeTab?.type, 'internal-api-debug')
    await act(async () => root!.update(createElement(Probe, { view: 'api:other:list' })))
    assert.equal(tabs!.tabs.length, 0)
    await act(async () => tabs.openTab({ ...mapping, target: { apiContractId: 'other', endpointId: 'list' } }))
    await act(async () => root!.update(createElement(Probe, { view: 'api:articles:list' })))
    assert.deepEqual(tabs!.activeTab, debug)
    await act(async () => tabs.closeTab(mapping.key))
    assert.equal(tabs!.activeTab?.key, debug.key)
    await act(async () => root!.update(createElement(Probe, { view: 'api:other:list' })))
    assert.deepEqual(tabs!.activeTab?.type === 'field-mapping' ? tabs!.activeTab.target : undefined,
      { apiContractId: 'other', endpointId: 'list' })
    await act(async () => root!.update(createElement(Probe, { view: 'api:articles:list' })))
    assert.equal(tabs!.tabs.some((tab) => tab.type === 'field-mapping'), false)
    await act(async () => tabs.openTab(mapping))
    assert.deepEqual(tabs!.activeTab, mapping)
  } finally {
    await act(async () => root?.unmount())
  }
})

test('左侧工作区继续使用同一组件，只有明确可关闭的标签才显示单项关闭按钮', () => {
  const html = renderToStaticMarkup(
    createElement(RightPanelTabs<string>, {
      tabs: [
        { key: 'outline', label: '应用产物', available: true },
        { key: 'preview', label: '页面预览', available: false }
      ],
      active: 'outline',
      onChange: () => undefined,
      onClose: () => undefined
    })
  )
  assert.match(html, /工作区标签/)
  assert.match(html, /关闭工作区面板/)
  assert.doesNotMatch(html, /关闭应用产物|关闭页面预览/)
})

test('右侧复用公共标签组件，关闭单个标签不触发标签切换', async () => {
  const restore = installRendererDom()
  let changes = 0
  const closed: string[] = []
  let root: ReactTestRenderer | undefined
  await act(async () => {
    root = create(
      createElement(RightPanelTabs<string>, {
        tabs: [
          { key: 'chat', label: '生成任务', available: true, closable: true },
          { key: 'plan', label: '待确认任务', available: true, closable: true, pending: true }
        ],
        active: 'plan',
        onChange: () => {
          changes += 1
        },
        onCloseTab: (key) => closed.push(key),
        ariaLabel: '会话与任务计划'
      })
    )
  })
  try {
    assert.equal(root!.root.findAllByProps({ role: 'tab' }).length, 2)
    assert.equal(
      root!.root.findByProps({ 'aria-label': '待确认任务，有待确认内容' }).props['aria-selected'],
      true
    )
    await act(async () =>
      root!.root.findByProps({ 'aria-label': '关闭待确认任务' }).props.onClick()
    )
    assert.deepEqual(closed, ['plan'])
    assert.equal(changes, 0)
  } finally {
    await act(async () => root?.unmount())
    restore()
  }
})

test('计划可关闭并从入口重新打开，多次打开不重复，其他会话标签保留', async () => {
  let tabs: ReturnType<typeof useAssistantTabs>
  /** 用真实 Hook 验证标签行为，关闭不提供任何业务放弃回调。 */
  function Probe(): null {
    tabs = useAssistantTabs('workspace', chat)
    return null
  }
  let root: ReactTestRenderer | undefined
  await act(async () => {
    root = create(createElement(Probe))
  })
  try {
    await act(async () => tabs.openTab(chat))
    await act(async () =>
      tabs.openTab({ type: 'temporary', key: 'temp', sessionId: 'temp', label: '临时问答' })
    )
    await act(async () => tabs.openTab(plan))
    await act(async () => tabs.openTab(plan))
    assert.equal(tabs!.tabs.length, 3)
    await act(async () => tabs.closeTab(plan.key))
    assert.equal(tabs!.activeTab?.key, 'temp')
    assert.deepEqual(
      tabs!.tabs.map((item) => item.key),
      ['chat:a', 'temp']
    )
    await act(async () => tabs.openTab(plan))
    assert.equal(tabs!.activeTab?.type, 'page-task-plan')
    assert.equal(tabs!.tabs.length, 3)
  } finally {
    await act(async () => root?.unmount())
  }
})

test('关闭最后一个会话后消息更新不复活标签，新工作区不带入旧标签', async () => {
  let tabs: ReturnType<typeof useAssistantTabs>
  /** 只更新标题模拟流式消息；真正的会话选择身份保持不变。 */
  function Probe({ scope, label }: { scope: string; label: string }): null {
    tabs = useAssistantTabs(scope, { ...chat, label })
    return null
  }
  let root: ReactTestRenderer | undefined
  await act(async () => {
    root = create(createElement(Probe, { scope: 'one', label: '初始会话' }))
  })
  try {
    assert.deepEqual(tabs!.tabs, [])
    await act(async () => tabs.openTab(chat))
    assert.equal(tabs!.activeTab?.label, '初始会话')
    await act(async () => tabs.closeTab(chat.key))
    await act(async () => root!.update(createElement(Probe, { scope: 'one', label: '消息已更新' })))
    assert.equal(tabs!.tabs.length, 0)
    assert.equal(tabs!.activeTab, undefined)
    await act(async () => tabs.openTab(plan))
    await act(async () => root!.update(createElement(Probe, { scope: 'two', label: '新项目会话' })))
    assert.deepEqual(tabs!.allTabs, [])
    assert.equal(tabs!.activeTab, undefined)
  } finally {
    await act(async () => root?.unmount())
  }
})

test('空目录不自动弹出新会话，手动打开后首轮发送替换草稿，后台消息不抢走计划标签', async () => {
  let tabs: ReturnType<typeof useAssistantTabs>
  /** 模拟已有会话管理器在首轮发送时分配真实会话身份。 */
  function Probe({ current }: { current: ConversationTab }): null {
    tabs = useAssistantTabs('workspace', current)
    return null
  }
  let root: ReactTestRenderer | undefined
  const draft: ConversationTab = { type: 'conversation', key: 'draft', label: '新会话' }
  await act(async () => {
    root = create(createElement(Probe, { current: draft }))
  })
  try {
    assert.deepEqual(tabs!.tabs, [])
    await act(async () => tabs.openTab(draft))
    assert.equal(tabs!.activeTab?.key, draft.key)
    // 与开发助手的 ensureActiveSession 一致，用首轮发送返回的会话替换手动打开的草稿。
    await act(async () => {
      tabs.openTab(chat)
      root!.update(createElement(Probe, { current: chat }))
    })
    assert.deepEqual(
      tabs!.tabs.map((item) => item.key),
      [chat.key]
    )
    await act(async () => tabs.openTab(plan))
    await act(async () =>
      root!.update(createElement(Probe, { current: { ...chat, label: '生成任务完成' } }))
    )
    assert.equal(tabs!.activeTab?.key, plan.key)
  } finally {
    await act(async () => root?.unmount())
  }
})

test('临时会话嵌入右侧时没有浮层返回和关闭按钮', () => {
  const html = renderToStaticMarkup(
    createElement(TemporaryChatOverlay, {
      embedded: true,
      session: { id: 'temp', number: 1, messages: [], isRunning: false },
      onBack: () => undefined,
      onClose: () => undefined,
      onSend: async () => undefined
    })
  )
  assert.match(html, /temporary-chat-panel/)
  assert.match(html, /临时对话消息/)
  assert.doesNotMatch(html, /返回对话管理|关闭临时对话|temporary-chat-header/)
})

test('会话标签取首条用户消息，空白会话使用任务名称', () => {
  assert.equal(assistantConversationLabel([], '生成任务'), '生成任务')
  assert.equal(
    assistantConversationLabel(
      [
        { id: 1, role: 'assistant', content: '欢迎' },
        { id: 2, role: 'user', content: '查看订单\n  页面任务' },
        { id: 3, role: 'user', content: '后续消息' }
      ],
      '会话'
    ),
    '查看订单 页面任务'
  )
})

test('切换产物隐藏整组会话和计划，切回后保留原选中标签', async () => {
  let tabs: ReturnType<typeof useAssistantTabs>
  /** 左侧只改变显示范围，不改变或查询会话身份。 */
  function Probe({ view, current = chat }: { view: string; current?: ConversationTab }): null {
    tabs = useAssistantTabs('workspace', current, view)
    return null
  }
  let root: ReactTestRenderer | undefined
  await act(async () => {
    root = create(createElement(Probe, { view: 'page:a' }))
  })
  try {
    await act(async () => tabs.openTab(chat))
    await act(async () =>
      tabs.openTab({ type: 'temporary', key: 'temp:a', sessionId: 'temp:a', label: '页面 A 问答' })
    )
    await act(async () => tabs.openTab(plan))
    await act(async () => root!.update(createElement(Probe, { view: 'page:b' })))
    assert.deepEqual(tabs!.tabs, [])
    assert.equal(tabs!.activeTab, undefined)
    assert.equal(tabs!.allTabs.length, 3)
    await act(async () =>
      root!.update(
        createElement(Probe, { view: 'page:b', current: { ...chat, label: '后台消息更新' } })
      )
    )
    assert.deepEqual(tabs!.tabs, [])
    await act(async () => root!.update(createElement(Probe, { view: 'page:a' })))
    assert.deepEqual(
      tabs!.tabs.map((item) => item.key),
      [chat.key, 'temp:a', plan.key]
    )
    assert.equal(tabs!.activeTab?.key, plan.key)
  } finally {
    await act(async () => root?.unmount())
  }
})

test('创建动作完成前切走，稍后打开的会话仍保留在点击时的产物中', async () => {
  let tabs: ReturnType<typeof useAssistantTabs>
  /** 模拟异步创建会话，保留原点击处理函数，不查找会话所属产物。 */
  function Probe({ view }: { view: string }): null {
    tabs = useAssistantTabs('workspace', chat, view)
    return null
  }
  let root: ReactTestRenderer | undefined
  await act(async () => {
    root = create(createElement(Probe, { view: 'page:a' }))
  })
  try {
    const openAtClick = tabs!.openTab
    await act(async () => root!.update(createElement(Probe, { view: 'api:b' })))
    await act(async () => openAtClick(chat))
    assert.deepEqual(tabs!.tabs, [])
    await act(async () =>
      tabs.openTab({ type: 'temporary', key: 'temp:b', sessionId: 'temp:b', label: '接口 B 问答' })
    )
    await act(async () => root!.update(createElement(Probe, { view: 'page:a' })))
    assert.deepEqual(
      tabs!.tabs.map((item) => item.key),
      [chat.key]
    )
    await act(async () => root!.update(createElement(Probe, { view: 'api:b' })))
    assert.deepEqual(
      tabs!.tabs.map((item) => item.key),
      ['temp:b']
    )
    assert.equal(tabs!.activeTab?.key, 'temp:b')
  } finally {
    await act(async () => root?.unmount())
  }
})

test('关闭计划后切走再切回不会重新打开，显式去确认仍能重开', async () => {
  let tabs: ReturnType<typeof useAssistantTabs>
  /** 仅模拟产物浏览和明确打开计划的事件。 */
  function Probe({ view }: { view: string }): null {
    tabs = useAssistantTabs('workspace', chat, view)
    return null
  }
  let root: ReactTestRenderer | undefined
  await act(async () => {
    root = create(createElement(Probe, { view: 'page:a' }))
  })
  try {
    await act(async () => tabs.openTab(chat))
    await act(async () => tabs.openTab(plan))
    await act(async () => tabs.closeTab(plan.key))
    await act(async () => root!.update(createElement(Probe, { view: 'page:b' })))
    await act(async () => root!.update(createElement(Probe, { view: 'page:a' })))
    assert.deepEqual(
      tabs!.tabs.map((item) => item.key),
      [chat.key]
    )
    await act(async () => tabs.openTab(plan, 'page:a'))
    assert.equal(tabs!.activeTab?.key, plan.key)
  } finally {
    await act(async () => root?.unmount())
  }
})
