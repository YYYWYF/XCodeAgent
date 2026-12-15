import assert from 'node:assert/strict'
import { test } from 'node:test'
import { EventType } from '@ag-ui/core'
import { AgUiChatSession } from '../src/renderer/src/service/agUiAgent'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'

test('技术规划只接收当前轮的步骤，按 ID 更新并跨确认快照保留每次校验诊断', async () => {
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
          /** 用不同的活动身份模拟修复前后的两次校验。 */
          const step = (value: object): void => emit({
            type: EventType.CUSTOM, name: 'technical-planning.output',
            value: { ...request, kind: 'activity', status: 'completed', text: '步骤完成', timestamp: '2026-11-24T04:00:02Z', ...value }
          })
          step({ step: 'generate', id: 'x', threadId: 'other' })
          step({ step: 'generate', id: 'x', runId: 'other' })
          step({ step: 'generate', id: 'g', status: 'running' })
          step({ kind: 'text', text: '## 实体\n' })
          step({ kind: 'text', threadId: 'other', text: '其他线程正文' })
          step({ kind: 'text', runId: 'other', text: '其他轮次正文' })
          step({ kind: 'text', text: '书籍' })
          step({ step: 'generate', id: 'g' })
          step({ kind: 'text', text: '迟到正文' })
          step({ step: 'validate', id: 'v1', status: 'running', timestamp: '2026-11-24T04:00:01.120000+00:00' })
          step({ kind: 'text', text: '校验时的无关正文' })
          step({ step: 'validate', id: 'v1', status: 'failed', detail: '第 47 行：根类型重复' })
          step({ step: 'repair', id: 'r', kind: 'retry', detail: '隐藏修复参数' })
          step({ step: 'validate', id: 'v2' })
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
    assert.deepEqual(updates.map((item) => item.technicalPlanningOutput?.length ?? 0), [0, 1, 1, 2, 2, 3, 4, 4])
    assert.equal(updates[3].technicalPlanningOutput?.[1].status, 'running')
    assert.equal(sawContent, false)
    assert.equal(result.workflow?.summary.status, 'requires_user_input')
    const steps = result.workflow?.technicalPlanningOutput
    assert.deepEqual(steps?.map((item) => item.id), ['g', 'v1', 'r', 'v2'])
    assert.equal(steps?.[0].markdown, '## 实体\n书籍')
    assert.equal(steps?.[1].markdown, undefined)
    assert.equal(steps?.[1].detail, '第 47 行：根类型重复')
    assert.equal(steps?.[1].timestamp, '2026-11-24T04:00:01.120000+00:00')
    assert.equal(steps?.[3].timestamp, '2026-11-24T04:00:02Z')
    assert.equal(steps?.[3].detail, undefined)
    assert.doesNotMatch(JSON.stringify([updates, result.workflow]), /技术规划过程明细|隐藏修复参数|其他线程正文|其他轮次正文|迟到正文|校验时的无关正文/)
  } finally {
    globalThis.fetch = previousFetch
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow)
    else Reflect.deleteProperty(globalThis, 'window')
  }
})
