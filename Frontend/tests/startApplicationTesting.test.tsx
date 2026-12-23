import assert from 'node:assert/strict'
import { test } from 'node:test'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import RightPanelTabs from '../src/renderer/src/components/AiChatPanel/components/RightPanelTabs'
import StartTestingButton from '../src/renderer/src/components/AiChatPanel/components/StartTestingButton'
import DevelopmentServiceButton from '../src/renderer/src/components/AiChatPanel/components/DevelopmentServiceButton'
import { startApplicationTesting } from '../src/renderer/src/components/AiChatPanel/hooks/startApplicationTesting'
import type { SessionIdentity } from '../src/renderer/src/components/AiChatPanel/hooks/sessionRuntime'
import type { TestEntryGate } from '../src/renderer/src/typings'

const ready: TestEntryGate = { allowed: true, total: 3, completed: 3, pending: 0, inProgress: 0, blockers: [] }

test('应用产物栏用全局测试按钮替代关闭按钮，未加载、未完成时禁用，重新挂载仍由门禁启用', () => {
  for (const gate of [undefined, { ...ready, allowed: false, completed: 2, pending: 1,
    reason: '完成全部开发产物后可进入测试，当前 2/3。' }, ready]) {
    const html = renderToStaticMarkup(createElement(RightPanelTabs, {
      tabs: [{ key: 'outline', label: '应用产物', available: true }], onChange: () => undefined,
      onClose: () => undefined,
      action: createElement(StartTestingButton, { gate, onStart: async () => true })
    }))
    assert.match(html, /开始测试/)
    assert.doesNotMatch(html, /关闭工作区面板/)
    assert.equal(/disabled/.test(html), gate?.allowed !== true)
  }
})

test('服务入口位于开始测试左边，测试尚未开放时仍能管理服务', () => {
  const html = renderToStaticMarkup(<RightPanelTabs tabs={[]} onChange={() => {}}
    serviceAction={<DevelopmentServiceButton status="idle" onOpen={() => {}} />}
    action={<StartTestingButton onStart={async () => false} />} />)
  const buttons = html.match(/<button\b.*?<\/button>/g) || []
  assert.equal(buttons.length, 2)
  assert.match(buttons[0], /启动服务/)
  assert.doesNotMatch(buttons[0], /disabled/)
  assert.match(buttons[1], /disabled.*开始测试/)
})

test('无开发会话也可发起应用级新测试，只在后端接纳后切阶段，拒绝会删除预建会话', async () => {
  const identity = { key: 'test-key', sessionId: 'test-session', threadId: 'test-thread' } as SessionIdentity
  for (const accepted of [false, true]) {
    const events: string[] = []
    const result = await startApplicationTesting({ gate: ready,
      createSession: async (target) => { assert.deepEqual(target, { targetLabel: '整个应用' }); return identity },
      send: async (_text, options) => {
        assert.equal(options.workflowAction, 'start_testing')
        assert.deepEqual(options.buildExecutionScope, { type: 'application', targetId: 'application' })
        assert.equal(options.selectedPageId, '')
        assert.equal('resumeReference' in options, false)
        assert.equal(events.length, 0)
        if (accepted) options.onExecutionStarted()
        return accepted
      }, enter: () => { events.push('entered') },
      rollback: async (value) => { assert.equal(value, identity); events.push('rolled-back') }
    })
    assert.equal(result, accepted)
    assert.deepEqual(events, [accepted ? 'entered' : 'rolled-back'])
  }
  assert.equal(await startApplicationTesting({ gate: { ...ready, allowed: false },
    createSession: async () => { throw new Error('未完成不能创建测试会话') },
    send: async () => { throw new Error('未完成不能发送测试请求') },
    enter: () => assert.fail('未完成不能切阶段'), rollback: async () => undefined
  }), false)
})
