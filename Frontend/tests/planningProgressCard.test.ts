import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import MessageList from '../src/renderer/src/components/AiChatPanel/components/MessageList'
import { WorkbenchPhaseContext } from '../src/renderer/src/context/workbenchPhaseState'
import { WORKBENCH_PHASE_AGENTS } from '../src/renderer/src/workbenchPhase'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'
import type { ApplicationPlanningCurrentState } from '../src/renderer/src/service/activeApplicationPlanning'
import type { ApplicationPlanningRecoveryProjection } from '../src/renderer/src/service/applicationPlanningRecovery'
import type { AgentChatMessage } from '../src/renderer/src/components/AiChatPanel/types'
import { persistentWorkflowView } from '../src/shared/workflowPresentation'
import { readWorkflowPayload } from '../src/renderer/src/service/agUiAgent'

import { appendPlanningEndMessage } from '../src/renderer/src/components/AiChatPanel/components/MessageList/planningEndMessage'
import { ModelUsageFooter } from '../src/renderer/src/components/AiChatPanel/components/MessageList/PlanningWorkflowActivity'

test('停止回执追加在历史卡后，保留正文、提交结果并在冷绑定时去重', () => {
  const workflow: WorkflowRunPayload = {
    runId: 'stopped-run', threadId: 'planning-thread', events: [],
    summary: { status: 'completed', phase: 'plan_control', message: '本轮任务已结束，已有文件已保留。',
      planControl: { action: 'end', status: 'ended', targetRunId: 'stopped-run' } }
  }
  const history: AgentChatMessage[] = [{
    id: 1, role: 'assistant', createdAt: 1, content: '原技术规划说明',
    workflow: { ...workflow, summary: { status: 'requires_user_input' } }, workflowCardResult: 'submitted'
  }, { id: 2, role: 'assistant', createdAt: 2, content: '', planningLoading: true }]
  const next = appendPlanningEndMessage(history, workflow, 3)
  assert.equal(next.length, 3)
  assert.equal(next[0], history[0])
  assert.equal(next[1].planningLoading, false)
  assert.equal(history[1].planningLoading, true)
  assert.equal(next[2].content, workflow.summary.message)
  assert.equal(appendPlanningEndMessage(next, workflow, 4), next)
  assert.equal(appendPlanningEndMessage(next, { ...workflow, runId: 'other-run' }, 5).length, 4)
})

/** 渲染测试不执行任何用户动作。 */
function ignoreAction(): void {}

/** 渲染测试不提交规划确认。 */
async function ignoreConfirmation(): Promise<void> {}

/** 构造与后端运行中快照相同的子节点完成消息。 */
function planningProgress(phase: string, status: string): WorkflowRunPayload {
  return {
    runId: 'planning-run',
    threadId: 'planning-thread',
    summary: { status, phase },
    events: [{
      id: 'completed-node', protocol: 'devagentstudio.workflow.event.v1', sequence: 1,
      type: 'workflow.node.completed', nodeName: phase, status: 'completed',
      runId: 'planning-run', threadId: 'planning-thread', message: '',
      node: { id: phase, label: '技术规划' }
    }],

    state: { ...({ status, phase }), ...({ status, phase }) }
  }
}

/** 用现有消息列表与阶段上下文检查原卡片的实际渲染结果。 */
function renderPlanningMessage(
  workflow: WorkflowRunPayload,
  recovery?: ApplicationPlanningRecoveryProjection,
  revisionHandoff?: AgentChatMessage['revisionHandoff'],
  executionRunning = workflow.summary.status === 'running',
  withoutHistory = false,
  history?: AgentChatMessage[]
): string {
  return renderToStaticMarkup(createElement(
    WorkbenchPhaseContext.Provider,
    { value: {
      phase: 'planning', derivedPhase: 'planning', reachedPhase: 'planning',
      manualOverride: null, locked: false, agent: WORKBENCH_PHASE_AGENTS.planning,
      recordReachedPhase: ignoreAction, switchPhase: ignoreAction,
      /** 测试只检查展示，不开放正式工件编辑。 */
      canEdit: () => false
    } },
    createElement(MessageList, {
      conversationRunning: false, designPhasePlanning: true, loading: executionRunning,
      planningState: {
        workflow, recovery, transportState: executionRunning ? 'running' : 'idle', connection: { status: 'healthy', requestGeneration: 1 }
      } as ApplicationPlanningCurrentState,
      messages: history ?? (withoutHistory ? [] : [{ id: 1, role: 'assistant', content: '', createdAt: 1, workflow, revisionHandoff }]),
      revertingCodeChangeIds: new Set<string>(),
      onRevertCodeChanges: ignoreAction, onOpenCodeChangeFile: ignoreAction,
      onSubmitClarification: ignoreConfirmation,
      onReviseConfirmedTechnicalPlan: ignoreAction
    })
  ))
}

/** 子节点完成事件不能让正在生成的技术规划会话变成空白。 */
test('技术规划子节点完成后继续显示原进度卡', () => {
  for (const phase of ['technical_planning_begin', 'technical_planning_generate']) {
    const markup = renderPlanningMessage(planningProgress(phase, 'running'))
    assert.match(markup, /正在生成技术规划/)
    assert.match(markup, /planning-workflow-activity/)
    assert.match(markup, /anticon-loading/)
  }
})

/** 检查真实消息列表的 HTML 祖先，防止输出结束后被移到卡片外或重复展示。 */
function assertOutputInsideCard(markup: string, cardClass: string): void {
  const ancestors: string[] = []
  const outputAncestors: string[][] = []
  for (const match of markup.matchAll(/<\/?(?:div|section)\b[^>]*>/g)) {
    const tag = match[0]
    if (tag.startsWith('</')) {
      ancestors.pop()
      continue
    }
    const classes = /class="([^"]*)"/.exec(tag)?.[1] || ''
    if (classes.split(' ').includes('xa-technical-planning-output')) outputAncestors.push([...ancestors])
    ancestors.push(classes)
  }
  assert.equal(outputAncestors.length, 1, '每次规划只展示一个内嵌实时输出窗口')
  assert.ok(outputAncestors[0].some((classes) => classes.split(' ').includes(cardClass)),
    `实时输出必须在 ${cardClass} 卡片边框内，实际祖先：${outputAncestors[0].join(' > ')}`)
}

test('技术规划实时输出在生成中、待确认和失败后始终嵌在对应卡片内', () => {
  for (const status of ['running', 'requires_user_input', 'failed']) {
    const workflow = planningProgress(status === 'failed' ? 'technical_planning_generate' : 'technical_planning', status)
    workflow.technicalPlanningOutput = { entries: [{
      id: 'read-1', kind: 'activity', text: '读取规划片段完成', status: 'completed', timestamp: '2026-11-24T04:00:00Z'
    }], truncated: false }
    if (status === 'requires_user_input') {
      workflow.summary.clarification = { mode: 'technical_plan_confirmation', status, questions: [] }
      workflow.state = { ...workflow.state, application_planning_interrupt: {
        gateId: 'output-gate', artifact: 'technical_plan', artifactRevision: 'output-revision'
      } }
    }
    const markup = renderPlanningMessage(workflow)
    assertOutputInsideCard(markup, status === 'requires_user_input' ? 'xa-workflow-run-card' : 'xa-planning-workflow-activity')
    if (status !== 'running') assert.doesNotMatch(markup, /anticon-loading/)
    const restored = readWorkflowPayload(persistentWorkflowView({ ...workflow }))!
    const restoredMarkup = renderPlanningMessage(restored)
    assert.doesNotMatch(restoredMarkup, /technical-planning-output|查看过程记录/)
    if (status === 'requires_user_input') assert.match(restoredMarkup, /确认保存/)
  }
})

/** 模板重试不能被仍停留在技术规划确认的 lifecycle 误报为重新生成规划。 */
test('模板重试显示真实模板阶段，保留已确认规划的生命周期', () => {
  const workflow = planningProgress('template_reconcile', 'running')
  workflow.state = { lifecycle: { initialization: {
    stage: 'awaiting_technical_plan_confirmation', status: 'failed'
  } } }
  const markup = renderPlanningMessage(workflow)
  assert.match(markup, /正在更新应用模板/)
  assert.doesNotMatch(markup, /正在生成技术规划/)
})

/** 结束修订恢复开发准入，不代表本次候选已确认或模板已重新生成。 */
test('规划结束回执不展示模板成功卡或继续生成入口', () => {
  const workflow = planningProgress('plan_control', 'completed')
  workflow.summary.planControl = { action: 'end', status: 'ended', targetRunId: workflow.runId }
  workflow.summary.lifecycle = { application: { id: 'app', name: 'app' }, revision: 2,
    updatedAt: '2026-11-03T00:00:00Z', activeExecutions: {}, extensions: {},
    initialization: { stage: 'ready_for_workbench', status: 'completed', threadId: workflow.threadId } }
  const markup = renderPlanningMessage(workflow)
  assert.doesNotMatch(markup, /应用模板已就绪|技术规划已确认|继续生成/)
})

/** 已提交卡保持说明和锁定按钮，停止回执单独提供新的修改入口。 */
test('停止后保留已提交技术规划卡并新增可修改卡', () => {
  const historical = planningProgress('technical_planning', 'requires_user_input')
  historical.summary.clarification = {
    mode: 'technical_plan_confirmation', status: 'requires_user_input', questions: []
  }
  const ended = planningProgress('plan_control', 'completed')
  ended.summary.message = '本轮任务已结束，已有文件已保留。'
  ended.summary.planControl = { action: 'end', status: 'ended', targetRunId: ended.runId }
  const markup = renderPlanningMessage(ended, undefined, undefined, false, false, [
    { id: 1, role: 'assistant', content: '', createdAt: 1, workflow: historical, workflowCardResult: 'submitted' },
    { id: 2, role: 'user', content: '技术规划确认：保留记录时间', createdAt: 2 },
    { id: 3, role: 'assistant', content: ended.summary.message, createdAt: 3, workflow: ended }
  ])
  assert.match(markup, /已提交/)
  assert.match(markup, /技术规划已生成，已展示在右侧/)
  assert.match(markup, /本轮任务已结束/)
  assert.match(markup, /已有技术规划已保留/)
  assert.match(markup, /可继续修改/)
  // 历史修改按钮锁定；结束回执只有新的修改入口，没有新的确认保存按钮。
  assert.match(markup, /disabled=""[^>]*><span>修\s*改/)
  assert.match(markup, /<button type="button" class="ant-btn ant-btn-default xa-requirement-spec-edit-btn"><span>修\s*改/)
})

/** 规划中断由底部恢复区域承载，空进度消息连同 Agent 头像一起隐藏。 */
test('当前规划中断不显示进度卡和孤立 Agent 头像，运行中仍显示进度', () => {
  const workflow = planningProgress('technical_planning_begin', 'failed')
  const recovery: ApplicationPlanningRecoveryProjection = {
    schemaVersion: 'application-planning-recovery.v1', classification: 'ready_to_continue',
    sourceRunId: workflow.runId, threadId: workflow.threadId, canContinue: true,
    userActionRequired: false, inputCommitted: true, reasonCode: 'INTERRUPTED_CONTINUE_READY',
    message: '已验证当前 checkpoint，可以继续执行。'
  }
  const markup = renderPlanningMessage(workflow, recovery)
  assert.doesNotMatch(markup, /技术规划已中断|planning-workflow-activity|规划 Agent|anticon-loading/)
  const handoffMarkup = renderPlanningMessage(workflow, recovery, {
    kind: 'revision_planning', formalBranch: 'design_stage_revision', targetSessionId: 'planning-session',
    targetConversationThreadId: 'planning-thread', impactInteractionId: 'impact', request: '新增页面'
  })
  assert.match(handoffMarkup, /已转入独立技术规划会话/)
  assert.doesNotMatch(handoffMarkup, /技术规划已中断|ai-message-agent-avatar|规划 Agent/)
  assert.doesNotMatch(renderPlanningMessage(workflow, { ...recovery, sourceRunId: 'other-run' }), /技术规划已中断/)
  assert.doesNotMatch(renderPlanningMessage(workflow, { ...recovery, threadId: 'other-thread' }), /技术规划已中断/)
  assert.doesNotMatch(renderPlanningMessage(workflow, { ...recovery, classification: 'failed' }), /技术规划已中断/)
  assert.match(renderPlanningMessage(planningProgress('technical_planning_begin', 'running'), recovery), /正在生成技术规划/)
})

/** 真正完成和失败必须收掉原 loading，避免修复后持续转圈。 */
test('技术规划终态不残留 loading 卡', () => {
  for (const status of ['completed', 'failed']) {
    const markup = renderPlanningMessage(planningProgress('technical_planning', status))
    assert.doesNotMatch(markup, /anticon-loading/)
    assert.doesNotMatch(markup, /正在生成技术规划/)
  }
})

/** 生成失败不再作为消息或产物确认，原生重试门仍由底部消费。 */
test('生成校验失败只交给底部，消息区无确认卡、错误卡和孤立 Agent 头', () => {
  const workflow = planningProgress('technical_planning', 'requires_user_input')
  workflow.summary.clarification = {
    mode: 'technical_plan_generation_error', status: 'requires_user_input', questions: [],
    errors: ['技术规划 Endpoint ID 存在重复值。']
  }
  workflow.state = { application_planning_interrupt: {
    gateId: 'failure-gate', artifact: 'technical_plan', artifactRevision: 'failure-revision'
  } }
  for (const withoutHistory of [false, true]) {
    const markup = renderPlanningMessage(workflow, undefined, undefined, false, withoutHistory)
    assert.doesNotMatch(markup, /agent-error-card|workflow-run-card|current-planning-confirmation|规划 Agent|技术规划生成失败|重新生成技术规划/)
  }
})

/** 空历史与旧 running 快照都不能冒充当前 Agent 在执行。 */
test('空会话和陈旧运行消息不产生恢复卡或 loading', () => {
  const workflow = planningProgress('technical_planning_generate', 'running')
  for (const withoutHistory of [false, true]) {
    const markup = renderPlanningMessage(workflow, undefined, undefined, false, withoutHistory)
    assert.doesNotMatch(markup, /anticon-loading|正在恢复|正在处理|正在生成技术规划|尚未进入/)
  }
  assert.match(renderPlanningMessage(workflow, undefined, undefined, true, true), /anticon-loading/)
})

/** 本机没有聊天历史时，后端的真实确认门禁仍提供正式确认操作。 */
test('无本地会话仍展示后端当前确认操作', () => {
  const workflow = planningProgress('technical_planning', 'requires_user_input')
  workflow.summary.clarification = {
    mode: 'technical_plan_confirmation', status: 'requires_user_input',
    questions: []
  }
  workflow.state = {
    application_planning_interrupt: {
      gateId: 'current-gate', artifact: 'technical_plan', artifactRevision: 'current-revision'
    }
  }
  const markup = renderPlanningMessage(workflow, undefined, undefined, false, true)
  assert.match(markup, /确认保存/)
  assert.doesNotMatch(markup, /anticon-loading|正在恢复|暂无会话记录/)
  assert.doesNotMatch(markup, /<button[^>]*disabled[^>]*>[^<]*确认保存/)
})

/** 旧聊天不能遮住当前门禁，也不能继续提交已过期的确认。 */
test('历史消息未回填时当前后端确认仍独立可用且只出现一次', () => {
  const current = planningProgress('technical_planning', 'requires_user_input')
  current.summary.clarification = {
    mode: 'technical_plan_confirmation', status: 'requires_user_input', questions: []
  }
  current.state = { application_planning_interrupt: {
    gateId: 'new-gate', artifact: 'technical_plan', artifactRevision: 'new-revision'
  } }
  const old = { ...current, runId: 'old-run', state: { application_planning_interrupt: {
    gateId: 'old-gate', artifact: 'technical_plan', artifactRevision: 'old-revision'
  } } }
  for (const history of [
    [{ id: 1, role: 'user', content: '之前的消息', createdAt: 1 }],
    [{ id: 1, role: 'assistant', content: '', createdAt: 1, workflow: old }],
    [{ id: 1, role: 'assistant', content: '', createdAt: 1, workflow: current }]
  ] as AgentChatMessage[][]) {
    const markup = renderPlanningMessage(current, undefined, undefined, false, false, history)
    assert.equal((markup.match(/data-testid="current-planning-confirmation"/g) || []).length, 1)
    const currentMarkup = markup.slice(markup.indexOf('data-testid="current-planning-confirmation"'))
    assert.match(currentMarkup, /确认保存/)
    assert.doesNotMatch(currentMarkup, /<button[^>]*disabled/)
    if (history[0].workflow === current) {
      assert.equal((markup.match(/确认保存/g) || []).length, 1)
    }
  }
})

/** 模板故障只进入底部控制面，不能把已完成规划误报为中断；其他运行保持隔离。 */
test('当前模板失败不显示技术规划中断卡', () => {
  const workflow = planningProgress('technical_planning', 'failed')
  const recovery: ApplicationPlanningRecoveryProjection = {
    schemaVersion: 'application-planning-recovery.v1', classification: 'ready_to_continue',
    sourceRunId: workflow.runId, threadId: workflow.threadId, canContinue: true,
    userActionRequired: false, inputCommitted: true, reasonCode: 'FAILURE_RETRY_READY',
    message: '可以重试失败节点。',
    failureDiagnostic: { sourceRunId: workflow.runId, origin: 'external_dependency',
      code: 'templateengineerror', dependency: 'template_engine',
      operation: 'template_reconcile', message: 'Template Engine 地址未配置。' }
  }
  assert.doesNotMatch(renderPlanningMessage(workflow, recovery), /技术规划已中断|anticon-loading/)
  assert.doesNotMatch(renderPlanningMessage(workflow, { ...recovery,
    failureDiagnostic: { ...recovery.failureDiagnostic!, sourceRunId: 'other-run' }
  }), /技术规划已中断/)
})

/** 检查底部小号统计的真实文案、格式化、部分 Token 覆盖和关闭行为。 */
test('模型用量底部行按开关展示耗时和 Token', () => {
  const sources = {
    'run:a': {
      callCount: 1, durationMs: 1500, inputTokens: 12, outputTokens: 8,
      totalTokens: 20, tokenCallCount: 1, tokenCoverage: 'complete' as const
    },
    'run:b': {
      callCount: 2, durationMs: 2000, inputTokens: 20, outputTokens: 10,
      totalTokens: 30, tokenCallCount: 2, tokenCoverage: 'complete' as const
    }
  }
  const markup = renderToStaticMarkup(createElement(ModelUsageFooter, { enabled: true, sources }))
  assert.match(markup, /模型调用 3 次/)
  assert.match(markup, /累计耗时 3.5s/)
  assert.match(markup, /Token 50/)
  assert.match(markup, /输入 32/)
  assert.match(markup, /输出 18/)
  assert.equal(renderToStaticMarkup(createElement(ModelUsageFooter, { enabled: false, sources })), '')
  const partial = renderToStaticMarkup(createElement(ModelUsageFooter, {
    enabled: true,
    sources: { 'run:partial': {
      callCount: 2, durationMs: 2000, inputTokens: 12, outputTokens: null,
      totalTokens: 20, tokenCallCount: 1, tokenCoverage: 'partial' as const
    } }
  }))
  assert.match(partial, /1\/2 次有 Token 数据/)
  assert.doesNotMatch(partial, /输出 0/)
})
