import assert from 'node:assert/strict'
import { test } from 'node:test'
import { EventType } from '@ag-ui/core'
import { AgUiChatSession } from '../src/renderer/src/service/agUiAgent'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'

test('技术规划过程事件不更新聊天或工作流，生成状态与确认快照仍正常到达', async () => {
  const previousFetch = globalThis.fetch
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {} })
  const updates: WorkflowRunPayload[] = []
  let sawContent = false
  try {
    /** 用真实 SDK 消费带过程事件的工作流。 */
    globalThis.fetch = async (_url, init) => {
      const { runId, threadId } = JSON.parse(String(init?.body)) as { runId: string; threadId: string }
      const request = { runId, threadId }
      const current = { ...request, events: [], summary: { phase: 'technical_planning_generate', status: 'running' } }
      const encoder = new TextEncoder()
      return new Response(new ReadableStream<Uint8Array>({
        /** 在两次正式状态之间插入正文、工具与重试事件。 */
        start(controller) {
          /** 使用标准 AG-UI 对象组装测试流，不替换生产 SDK 的事件消费。 */
          const emit = (event: object): void => { controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`)) }
          emit({ type: EventType.RUN_STARTED, ...request })
          emit({ type: EventType.CUSTOM, name: 'workflow-run', value: current })
          for (const kind of ['text', 'activity', 'retry']) {
            emit({ type: EventType.CUSTOM, name: 'technical-planning.output', value: {
              ...request, kind, text: '技术规划过程明细', id: kind, status: 'running', timestamp: '2026-11-24T04:00:00Z'
            } })
          }
          emit({ type: EventType.STATE_SNAPSHOT, snapshot: { workflow: { ...current, summary: { ...current.summary, status: 'requires_user_input' } } } })
          emit({ type: EventType.RUN_FINISHED, ...request })
          controller.close()
        }
      }), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    const result = await new AgUiChatSession('output-thread', 'http://test.invalid/workflow/run').sendMessage('生成技术规划', {
      editorMode: 'frontend',
      onContent: () => { sawContent = true },
      onWorkflow: (current) => { updates.push(current) }
    })
    assert.deepEqual(updates.map((item) => item.summary.status), ['running', 'requires_user_input'])
    assert.equal(sawContent, false)
    assert.equal(result.workflow?.summary.status, 'requires_user_input')
    assert.doesNotMatch(JSON.stringify([updates, result.workflow]), /technicalPlanningOutput|技术规划过程明细/)
  } finally {
    globalThis.fetch = previousFetch
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow)
    else Reflect.deleteProperty(globalThis, 'window')
  }
})
