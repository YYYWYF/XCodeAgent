import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'
import { planningAdmissionFailureMessage, planningTaskBlock } from '../src/renderer/src/components/AiChatPanel/planningTaskAdmission'
import PlanningTaskNotice from '../src/renderer/src/components/AiChatPanel/components/PlanningTaskNotice'
import { reduceApplicationPlanningCurrentState, type ApplicationPlanningCurrentState } from '../src/renderer/src/service/activeApplicationPlanning'
import { workflowMessageContentForDisplay } from '../src/renderer/src/service/processStepHistory'
import { latestConversationFailure } from '../src/renderer/src/components/AiChatPanel/globalFallbackState'

test('后端业务失败保留原说明，前端不再通过 lifecycle 另造阶段拦截', () => {
  const message = '当前请求未完成。'
  const workflow: WorkflowRunPayload = { runId: 'blocked', threadId: 'development', events: [],
    summary: { status: 'failed', phase: 'conversation', errorCode: 'APPLICATION_PLAN_IN_PROGRESS', message } }
  assert.equal(planningAdmissionFailureMessage(workflow), message)
  assert.equal(workflowMessageContentForDisplay(`自由对话执行失败：ApplicationPlanningInProgressError: ${message}`, workflow, false), message)
  assert.equal(latestConversationFailure([{ id: 1, role: 'assistant', content: '', workflow }]), message)
})

/** 构造二次修改现场；共享元数据不参与开发输入区的运行判断。 */
function planningState(): ApplicationPlanningCurrentState {
  return { application: { id: 'task-block-app' }, threadId: 'revision-thread',
    transportState: 'idle', connection: { status: 'healthy', requestGeneration: 0 },
    workflow: { runId: 'revision-run', threadId: 'revision-thread', events: [],
      summary: { phase: 'technical_planning_generate', status: 'stopped' },
      state: { phase: 'technical_planning_generate' } },
    recovery: { classification: 'ready_to_continue' }
  } as ApplicationPlanningCurrentState
}

test('规划运行锁优先使用实时 Runtime，停止完成后释放开发输入且保留原提示交互', () => {
  let state = planningState()
  const identity = { applicationId: state.application.id, threadId: state.threadId }
  assert.equal(planningTaskBlock(state), undefined)
  state = reduceApplicationPlanningCurrentState(state, { ...identity, type: 'run_started' })
  const block = planningTaskBlock(state)
  assert.ok(block, '实时运行必须优先于上一轮待继续事实')
  assert.equal(block.phase, 'planning')
  const html = renderToStaticMarkup(createElement(PlanningTaskNotice, { block, onReturn: () => undefined }))
  assert.match(html, /计划阶段正在运行，请先完成或结束当前计划/)
  assert.match(html, /返回计划阶段/)
  assert.doesNotMatch(html, /textarea|继续生成/)
  state = reduceApplicationPlanningCurrentState(state, { ...identity, type: 'planning_end_started' })
  state = reduceApplicationPlanningCurrentState(state, { ...identity, type: 'reconcile_started', requestGeneration: 1 })
  assert.ok(planningTaskBlock(state), '停止过程中等待后台退出，不能提前释放')
  state = reduceApplicationPlanningCurrentState(state, { ...identity, type: 'reconcile_received',
    workflow: planningState().workflow!, recovery: planningState().recovery!, requestGeneration: 1 })
  assert.equal(planningTaskBlock(state), undefined, '后台确认退出后恢复开发输入')
  assert.equal(state.recovery?.classification, 'ready_to_continue', '原计划的继续入口不被开发锁消费')
})

test('规划冷打开按当前 Thread 事实锁定，退出后的待继续、确认及文档不能留下运行锁', () => {
  const state = planningState()
  // 历史 running 正文不能覆盖当前 Thread 已停止或等待用户的事实。
  state.workflow = { ...state.workflow!, summary: { phase: 'technical_planning_generate', status: 'running' } }
  for (const classification of ['ready_to_continue', 'stopped', 'failed', 'awaiting_user', 'completed'] as const) {
    assert.equal(planningTaskBlock({ ...state, recovery: { ...state.recovery!, classification } }), undefined)
  }
  assert.ok(planningTaskBlock({ ...state, recovery: { ...state.recovery!, classification: 'running' } }))
  assert.equal(planningTaskBlock({ ...state, recovery: undefined }), undefined, '仅文档或历史节点不证明仍在运行')
  assert.equal(planningTaskBlock({ ...state, transportState: 'reconciling', recovery: undefined }), undefined)
  assert.equal(planningTaskBlock(undefined), undefined)
  const design = { ...state, transportState: 'running' as const,
    workflow: { ...state.workflow!, state: { phase: 'product_planning' } } }
  assert.equal(planningTaskBlock(design)?.actionLabel, '返回需求阶段')
})
