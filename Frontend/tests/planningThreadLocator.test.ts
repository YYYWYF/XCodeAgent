import assert from 'node:assert/strict'
import { test } from 'node:test'
import { resolveApplicationPlanningThread } from '../src/renderer/src/service/planningThreadLocator'
import type { ApplicationConfig } from '../src/renderer/src/typings'

/** 使用真实 AG-UI 客户端消费标准事件，隔离本机 IPC 与后端只读定位结果。 */
async function locate(sessions: unknown[], selectedThread: string) {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  let submitted: Record<string, any> | undefined
  let historyReads = 0
  Object.assign(globalThis, { window: { localStorage: { getItem: () => null }, devAgentStudio: { sessions: {
    list: async () => ({ sessions }),
    read: async () => { historyReads++; throw new Error('空会话定位不应依赖消息正文') }
  } } } })
  globalThis.fetch = async (_url, options) => {
    submitted = JSON.parse(String(options?.body))
    const value = { status: 'completed', threadId: selectedThread }
    const events = [
      { type: 'RUN_STARTED', threadId: submitted!.threadId, runId: submitted!.runId },
      { type: 'CUSTOM', name: 'planning-thread-resolved', value },
      { type: 'STATE_SNAPSHOT', snapshot: { planningThread: value } },
      { type: 'RUN_FINISHED', threadId: submitted!.threadId, runId: submitted!.runId }
    ]
    return new Response(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'content-type': 'text/event-stream' }
    })
  }
  try {
    const result = await resolveApplicationPlanningThread({ id: 'app', workspaceRoot: '/tmp/thread-locator' } as ApplicationConfig)
    return { result, submitted: submitted!, historyReads }
  } finally {
    Object.assign(globalThis, { window: previousWindow, fetch: previousFetch })
  }
}

/** 构造当前正式会话摘要；更新时间故意与业务阶段顺序不同。 */
function summary(id: string, phase: 'product' | 'planning' | 'development', createdAt: number, extra = {}) {
  return { id, threadId: id + '-thread', title: id, editorMode: 'frontend', workbenchPhase: phase,
    workflowId: 'app', stage: { product: 'DESIGN', planning: 'PLAN', development: 'DEVELOPMENT' }[phase],
    sequence: createdAt, entryKey: id + '-entry', createdAt, updatedAt: createdAt, messageCount: 0, ...extra }
}

test('空计划会话也提供 Thread，旧设计会话更新时间较新不抢占恢复', async () => {
  const { result, submitted, historyReads } = await locate([
    summary('design', 'product', 1, { updatedAt: 999, entryKey: 'design-graph-thread' }),
    summary('planning', 'planning', 2)
  ], 'planning-thread')
  assert.equal(result, 'planning-thread')
  const request = submitted.forwardedProps.applicationPlanningRecovery
  assert.equal(request.action, 'resolve_thread')
  assert.deepEqual(new Set(request.candidateThreadIds), new Set(['planning-thread', 'planning-entry', 'design-thread', 'design-graph-thread']))
  assert.equal(historyReads, 0)
  assert.equal('lifecycle' in request, false)
})

test('二次修改使用修订执行 Thread，并接受 checkpoint 定位出的目标阶段', async () => {
  const { result, submitted } = await locate([
    summary('development', 'development', 10),
    summary('revision', 'product', 20, { revisionContext: {
      kind: 'formal_revision', sessionRole: 'design', planningThreadId: 'revision-graph-thread',
      formalBranch: 'design_stage_revision', impactInteractionId: 'impact', sourceSessionId: 'development',
      sourceConversationThreadId: 'development-thread', sourceRunId: 'development-run'
    } })
  ], 'revision-planning-thread')
  assert.equal(result, 'revision-planning-thread')
  assert.ok(submitted.forwardedProps.applicationPlanningRecovery.candidateThreadIds.includes('revision-graph-thread'))
  assert.ok(!submitted.forwardedProps.applicationPlanningRecovery.candidateThreadIds.includes('development-thread'))
})

test('没有本机会话时仍能读取 checkpoint 或由现有流程按文档恢复', async () => {
  const { result, submitted } = await locate([], 'planning:app')
  assert.equal(result, 'planning:app')
  assert.deepEqual(submitted.forwardedProps.applicationPlanningRecovery.candidateThreadIds, [])
})
