import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'
import { readWorkflowArtifact } from '../src/renderer/src/service/workflowArtifacts'
import { useWorkflowDocuments } from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/useWorkflowDocuments'

/** 用官方客户端可消费的协议回执完成一次受控资料读取。 */
function reply(content: unknown, failed = false): Response {
  const payload = failed
    ? { status: 'failed', error: { message: '资料内容校验失败。' } }
    : { status: 'completed', content }
  const events = [
    { type: 'RUN_STARTED', threadId: 'documents', runId: 'read' },
    { type: 'STATE_SNAPSHOT', snapshot: { workflowArtifact: payload } },
    {
      type: 'RUN_FINISHED',
      threadId: 'documents',
      runId: 'read',
      result: { workflowArtifact: payload }
    }
  ]
  return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
    headers: { 'Content-Type': 'text/event-stream' }
  })
}

test('确认卡和右侧文档只合并同工作区的在途读取，失败或完成后可重新读取', async () => {
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const originalFetch = globalThis.fetch
  const reference = { artifactId: 'a'.repeat(64), byteLength: 10, mediaType: 'application/json' } as const
  const calls: string[] = []
  Object.defineProperty(globalThis, 'window', {
    configurable: true, value: { devAgentStudio: { agentBaseUrl: 'http://fixture.invalid' } }
  })
  globalThis.fetch = async (_url, init) => {
    const workspace = JSON.parse(String(init?.body)).forwardedProps.artifact.workspaceRoot
    calls.push(workspace)
    return reply(workspace, workspace === 'C:\\项目 A' && calls.filter((item) => item === workspace).length === 1)
  }
  try {
    const results = await Promise.allSettled([
      readWorkflowArtifact('C:\\项目 A', reference), readWorkflowArtifact('C:\\项目 A', { ...reference }),
      readWorkflowArtifact('/project', reference)
    ])
    assert.deepEqual(results.map((result) => result.status), ['rejected', 'rejected', 'fulfilled'])
    assert.equal(calls.length, 2)
    assert.equal(await readWorkflowArtifact('C:\\项目 A', reference), 'C:\\项目 A')
    assert.equal(await readWorkflowArtifact('/project', reference), '/project')
    assert.equal(calls.length, 4)
  } finally {
    globalThis.fetch = originalFetch
    if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow)
    else Reflect.deleteProperty(globalThis, 'window')
  }
})

test('技术确认和正式修订只读取结构化技术规划及产品规划，不读取 Markdown', async () => {
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const originalFetch = globalThis.fetch
  const calls: string[] = []
  const reference = (character: string) => ({ artifactId: character.repeat(64), byteLength: 10, mediaType: 'application/json' })
  let view: ReturnType<typeof useWorkflowDocuments>
  let renderer: ReactTestRenderer | undefined
  /** 以真实确认模式加载服务端引用，额外文档引用不进入读取集合。 */
  function Harness({ source }: { source: WorkflowRunPayload }): null {
    view = useWorkflowDocuments(source, '/workspace', true)
    return null
  }
  Object.defineProperty(globalThis, 'window', {
    configurable: true, value: { devAgentStudio: { agentBaseUrl: 'http://fixture.invalid' } }
  })
  globalThis.fetch = async (_input, init) => {
    const id = JSON.parse(String(init?.body)).forwardedProps.artifact.reference.artifactId[0]
    calls.push(id)
    return reply(id === 'c' ? { architecture: { frontend: 'React' } } : { pages: [] })
  }
  try {
    // 需求正文由工作台统一读取，左侧操作卡不能再各自拉取三份资料。
    const requirement = {
      threadId: 'thread', runId: 'draft', events: [], summary: { status: 'requires_user_input' },
      state: { clarification: { mode: 'requirement_document_confirmation' },
        artifactRefs: { requirement_spec: reference('a'), product_plan: reference('b') } },
      confirmationArtifact: { content: '', contentRef: reference('d') }
    } as unknown as WorkflowRunPayload
    await act(async () => {
      renderer = create(createElement(Harness, { source: requirement }))
      await flush()
    })
    assert.deepEqual(calls, [])
    assert.equal(view!.workflow, requirement)
    act(() => renderer!.unmount())
    for (const mode of ['technical_plan_confirmation', 'revision_draft_confirmation']) {
      calls.length = 0
      const source = {
        threadId: 'thread', runId: mode, events: [],
        summary: { phase: 'technical_planning', status: 'requires_user_input' },
        state: { clarification: { mode }, artifactRefs: {
          technical_plan: reference('c'), product_plan: reference('b'), requirement_spec: reference('a')
        } },
        confirmationArtifact: { id: 'technical_plan', format: 'markdown', content: '', contentRef: reference('d') }
      } as unknown as WorkflowRunPayload
      await act(async () => {
        renderer = create(createElement(Harness, { source }))
        await flush()
      })
      assert.deepEqual(calls, ['c', 'b'])
      assert.equal(view!.loading, false)
      assert.deepEqual(view!.workflow?.state?.technical_plan, { architecture: { frontend: 'React' } })
      // 会话同步可能更新确认信息但资料引用相同，此时保留新状态并复用卡片已读取的内容。
      const refreshed = { ...source, state: { ...source.state, message: '已同步' } }
      await act(async () => {
        renderer!.update(createElement(Harness, { source: refreshed }))
        await flush()
      })
      assert.deepEqual(calls, ['c', 'b'])
      assert.equal(view!.workflow.state?.message, '已同步')
      assert.deepEqual(view!.workflow.state?.technical_plan, { architecture: { frontend: 'React' } })
      const changed = { ...refreshed, state: { ...refreshed.state, artifactRefs: { technical_plan: reference('e') } } }
      await act(async () => {
        renderer!.update(createElement(Harness, { source: changed }))
        await flush()
      })
      assert.deepEqual(calls, ['c', 'b', 'e'])
      assert.deepEqual(view!.workflow.state?.technical_plan, { pages: [] })
      assert.equal(view!.workflow.state?.product_plan, undefined)
      act(() => renderer!.unmount())
    }
  } finally {
    act(() => renderer?.unmount())
    globalThis.fetch = originalFetch
    if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow)
    else Reflect.deleteProperty(globalThis, 'window')
  }
})

/** 等待 SDK 消费帧和 React 状态更新，不使用真实网络或计时等待。 */
async function flush(): Promise<void> {
  for (let count = 0; count < 4; count += 1)
    await new Promise<void>((resolve) => setImmediate(resolve))
}

test('确认卡按引用加载并隔离工作区、迟到回执与失败，禁用后不预取', async () => {
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const originalFetch = globalThis.fetch
  const pending: Array<{ workspace: string; id: string; resolve: (value: Response) => void }> = []
  const reference = { artifactId: 'a'.repeat(64), byteLength: 10, mediaType: 'application/json' }
  const source = {
    runId: 'current',
    threadId: 'thread',
    summary: { status: 'requires_user_input', phase: 'technical_planning' },
    state: { clarification: { mode: 'technical_plan_confirmation' },
      artifactRefs: { technical_plan: reference, product_plan: reference } }
  } as WorkflowRunPayload
  let view: ReturnType<typeof useWorkflowDocuments>
  let renderer: ReactTestRenderer | undefined
  /** 只渲染生产 Hook，允许模拟同一快照切换工作区。 */
  function Harness({ workspace, enabled = true }: { workspace: string; enabled?: boolean }): null {
    view = useWorkflowDocuments(source, workspace, enabled)
    return null
  }
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://fixture.invalid' } }
  })
  globalThis.fetch = async (input, init) => {
    assert.equal(String(input), 'http://fixture.invalid/workflow-artifacts/run')
    const body = JSON.parse(String(init?.body))
    return new Promise<Response>((resolve) =>
      pending.push({
        workspace: body.forwardedProps.artifact.workspaceRoot,
        id: body.forwardedProps.artifact.reference.artifactId,
        resolve
      })
    )
  }
  try {
    await act(async () => {
      renderer = create(createElement(Harness, { workspace: '/first' }))
      await flush()
    })
    assert.equal(view!.loading, true)
    assert.equal(pending.length, 1)
    // 请求尚未返回就切换工作区，旧正文不得显示到新工作区。
    await act(async () => {
      renderer!.update(createElement(Harness, { workspace: '/second' }))
      await flush()
    })
    assert.equal(pending.length, 2)
    await act(async () => {
      pending[0].resolve(reply({ name: '旧正文' }))
      await flush()
    })
    assert.equal(view!.workflow?.state?.technical_plan, undefined)
    assert.equal(pending.length, 2)
    await act(async () => {
      pending[1].resolve(reply({ name: '当前规划' }))
      await flush()
    })
    assert.equal(pending[2].workspace, '/second')
    await act(async () => {
      pending[2].resolve(reply({ pages: ['current'] }))
      await flush()
    })
    assert.equal(view!.loading, false)
    assert.deepEqual(view!.workflow?.state?.technical_plan, { name: '当前规划' })
    assert.deepEqual(view!.workflow?.state?.product_plan, { pages: ['current'] })
    assert.equal(source.state?.technical_plan, undefined)
    await act(async () => {
      renderer!.update(createElement(Harness, { workspace: '/failed' }))
      await flush()
    })
    assert.equal(view!.workflow?.state?.technical_plan, undefined)
    await act(async () => {
      pending[3].resolve(reply(null, true))
      await flush()
    })
    assert.equal(view!.error, '资料内容校验失败。')
    await act(async () => { view!.retry(); await flush() })
    assert.equal(view!.loading, true)
    assert.equal(view!.error, undefined)
    assert.equal(pending.length, 5)
    await act(async () => { pending[4].resolve(reply({ name: '重读规划' })); await flush() })
    await act(async () => { pending[5].resolve(reply({ pages: ['retry'] })); await flush() })
    assert.equal(view!.loading, false)
    assert.equal(view!.error, undefined)
    assert.deepEqual(view!.workflow?.state?.product_plan, { pages: ['retry'] })
    await act(async () => {
      renderer!.update(createElement(Harness, { workspace: '/disabled', enabled: false }))
      await flush()
    })
    assert.equal(pending.length, 6)
    assert.equal(view!.loading, false)
    assert.equal(view!.workflow, source)
  } finally {
    act(() => renderer?.unmount())
    globalThis.fetch = originalFetch
    if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow)
    else Reflect.deleteProperty(globalThis, 'window')
  }
})
