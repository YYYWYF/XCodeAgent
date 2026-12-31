import assert from 'node:assert/strict'
import './documentReviewRecovery.test'
import './workspaceRecoveryAttachments.test'
import './workbenchLifecycleRecovery.test'
import './previewRuntimeConnection.test'
import './planningStageNavigation.test'
import './planningStopPersistence.test'
import { test, beforeEach } from 'node:test'
import { workspaceRecoveryAttachments } from '../src/renderer/src/service/workspaceRecoveryAttachments'

// 每个测试模拟独立 Renderer；不能让同名测试会话共享上一个测试的权威版本。
beforeEach(() => workspaceRecoveryAttachments.invalidate())

test('Backend 停服优先于预览断线和 UI 待确认，恢复按钮必须同步 Backend', () => {
  const backend = { status: 'unavailable' as const, requestGeneration: 1, lastError: 'Failed to fetch' }
  const preview = { status: 'unavailable' as const, requestGeneration: 2, lastError: '预览断线' }
  assert.equal(prioritizedConnection(backend, preview), backend)
  assert.equal(prioritizedConnection(backend, { ...preview, status: 'healthy' }), backend)
  assert.equal(globalFallbackState({ connectionStatus: backend.status, hasRecoveryIncident: false }).visible, true)
})
import { createElement, Fragment } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ConnectionStatusBanner from '../src/renderer/src/components/ConnectionStatusBanner'
import RecoverySurface from '../src/renderer/src/components/AiChatPanel/recoverySurface'
import { planningFailureStateForSession } from '../src/renderer/src/components/AiChatPanel/planningFailureScope'
import type { ApplicationPlanningCurrentState } from '../src/renderer/src/service/activeApplicationPlanning'
import RetryEntryNotice from '../src/renderer/src/components/RetryEntryNotice'
import {
  globalFallbackState,
  prioritizedConnection,
  conversationUsesWorkflowRecovery,
  acceptancePreviewCanFocus,
  latestConversationFailure,
  planningConversationFallbackFailure,
  NO_RECOVERY_ENTRY_ERROR,
  workbenchRecoveryCoveredByExecution
} from '../src/renderer/src/components/AiChatPanel/globalFallbackState'
import {
  beginConnectionRequest,
  completeConnectionRequest,
  failConnectionRequest,
  initialConnectionState
} from '../src/renderer/src/service/connectionState'
import {
  latestApplicationLifecycle,
  reduceApplicationPlanningCurrentState
} from '../src/renderer/src/service/activeApplicationPlanning'
import type {
  ApplicationLifecycle,
  ExecutionRecoveryCandidate,
  ExecutionRecoveryProjection
} from '../src/renderer/src/typings'
import './executionRecoveryCard.test'
import './executionRecoveryLifecycleMerge.test'
import './executionRecoveryState.test'
import './workflowConversationRuntime.test'
import './workbenchRunPresentation.test'
import './workbenchRunRefresh.test'
import './templateRecovery.test'
import './planningStopNotice.test'
import './planningDevelopmentEntry.test'
import './planningFailureScope.test'
import './applicationLifecycleTimeout.test'

test('技术规划续跑已换 Run、聊天未落盘时，当前节点仍显示继续生成；待确认时让位原确认卡', () => {
  const workflow = {
    runId: 'checkpoint-run', threadId: 'planning-thread',
    summary: { phase: 'technical_planning_generate', status: 'stopped' },
    state: { phase: 'technical_planning_generate', status: 'stopped' }
  }
  const state = {
    application: { id: 'app' }, threadId: workflow.threadId, workflow, transportState: 'idle',
    recovery: {
      classification: 'ready_to_continue', sourceRunId: workflow.runId, threadId: workflow.threadId,
      canContinue: true, message: '生成已停止，可以继续生成，也可以输入新的要求。',
      recoveryActionPlan: {
        status: 'recoverable', incidentId: 'planning:planning-thread', reasonCode: 'PLANNING_NODE_CONTINUE',
        message: '生成已停止，可以继续生成，也可以输入新的要求。',
        primaryAction: { actionId: 'continue-planning', kind: 'retry_business_node',
          targetNode: 'technical_planning_generate', label: '继续生成', requiresConfirmation: false }
      }
    }
  } as ApplicationPlanningCurrentState
  const input = {
    state, currentPhase: 'planning', executionPhase: 'planning',
    session: { key: 'planning-session', sessionId: 'planning-session', threadId: workflow.threadId,
      workflowId: 'app', workbenchPhase: 'planning' as const, editorMode: 'frontend' as const,
      workspaceRoot: '/workspace' },
    sessionWorkflow: { ...workflow, runId: 'history-before-continue' }
  }
  /** 用实际恢复组件验证当前节点的入口，不发送请求或依赖 lifecycle。 */
  const render = (current: ApplicationPlanningCurrentState): string => renderToStaticMarkup(
    createElement(RecoverySurface, {
      isApplicationPlanningPhase: true,
      planningState: planningFailureStateForSession({ ...input, state: current }),
      recoveryRunning: false, onRetryPlanning: () => undefined, onExecuteRecoveryAction: () => undefined
    })
  )
  assert.match(render(state), /继续生成/)
  const awaitingReview = {
    ...state,
    workflow: { ...state.workflow!, summary: { ...state.workflow!.summary,
      phase: 'technical_planning', status: 'requires_user_input' } },
    recovery: { ...state.recovery!, classification: 'awaiting_user' as const,
      canContinue: false, recoveryActionPlan: null }
  }
  assert.equal(planningFailureStateForSession({ ...input, state: awaitingReview }), awaitingReview)
  assert.equal(render(awaitingReview), '')
})

test('二次修改断线及恢复候选始终复用 Workflow 重试，预览断线不抢入口', () => {
  const healthy = { conversationActive: true, workflowConnectionStatus: 'healthy',
    previewConnectionUnavailable: false, hasRecovery: false, hasError: false }
  assert.equal(conversationUsesWorkflowRecovery(healthy), false)
  assert.equal(conversationUsesWorkflowRecovery({ ...healthy, previewConnectionUnavailable: true }), true)
  assert.equal(conversationUsesWorkflowRecovery({ ...healthy, workflowConnectionStatus: 'unavailable' }), true)
  assert.equal(conversationUsesWorkflowRecovery({ ...healthy, workflowConnectionStatus: 'reconnecting' }), true)
  assert.equal(conversationUsesWorkflowRecovery({ ...healthy, hasRecovery: true }), true)
  assert.equal(conversationUsesWorkflowRecovery({ ...healthy, hasError: true }), true)
  assert.equal(conversationUsesWorkflowRecovery({ ...healthy, conversationActive: false,
    previewConnectionUnavailable: true }), false)
})

/** 构造 Backend 签发的唯一 durable Recovery 候选。 */
function recoveryCandidate(
  incidentId = 'incident-A',
  actionId = 'action-A'
): ExecutionRecoveryCandidate {
  return {
    sourceRunId: `run-${incidentId}`,
    ownerSessionId: 'session-A',
    threadId: 'thread-A',
    executionKind: 'workbench',
    executionStatus: 'failed',
    availability: 'ready',
    canContinue: true,
    reasonCode: 'RETRY_FAILED_NODE',
    message: '上一次执行失败。',
    recoveryActionPlan: {
      schemaVersion: 'recovery-action-plan.v1',
      incidentId,
      sourceRunId: `run-${incidentId}`,
      threadId: 'thread-A',
      executionKind: 'workbench',
      status: 'recoverable',
      reasonCode: 'RETRY_FAILED_NODE',
      message: '可以重试失败节点。',
      primaryAction: {
        actionId,
        kind: 'retry_failed_node',
        targetNode: 'backend-owned-node',
        label: '重试失败节点',
        description: '执行 Backend 签发的恢复动作。',
        requiresConfirmation: false
      },
      alternateActions: []
    },
    updatedAt: '2026-09-16T00:00:00.000Z'
  }
}

/** 构造包含显式 GET-time recovery projection 的 lifecycle。 */
function lifecycle(candidates: ExecutionRecoveryCandidate[]): ApplicationLifecycle {
  const projection: ExecutionRecoveryProjection = {
    schemaVersion: 'execution-recovery.v1',
    generatedAt: '2026-09-16T00:00:00.000Z',
    candidates
  }
  return {
    application: { id: 'app-A', name: 'App A' },
    updatedAt: '2026-09-16T00:00:00.000Z',
    revision: 3,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: Object.fromEntries(candidates.map((candidate) => [candidate.sourceRunId, {
      runId: candidate.sourceRunId,
      threadId: candidate.threadId,
      ownerSessionId: candidate.ownerSessionId,
      scope: 'application', targetId: 'app-A', phase: 'prepare_build_tasks', status: 'failed',
      startedAt: candidate.updatedAt, updatedAt: candidate.updatedAt
    }])),
    extensions: { executionRecovery: projection }
  } as ApplicationLifecycle
}

/** 同时渲染两个独立状态面，验证它们可以任意组合而不互相覆盖。 */
function renderSurfaces(
  connection: ReturnType<typeof initialConnectionState>,
  candidate?: ExecutionRecoveryCandidate
): string {
  return renderToStaticMarkup(
    createElement(
      Fragment,
      null,
      createElement(ConnectionStatusBanner, {
        connection,
        onReconnect: () => undefined
      }),
      createElement(RecoverySurface, {
        actionDisabled: connection.status !== 'healthy',
        activeExecutionRecovery: candidate,
        isApplicationPlanningPhase: false,
        onExecuteRecoveryAction: () => undefined,
        recoveryRunning: false
      })
    )
  )
}

test('J1/J4 transport state and durable Recovery render independently', () => {
  const disconnected = failConnectionRequest(initialConnectionState(true), 1, 'SSE disconnected')
  const disconnectedOnly = renderSurfaces(disconnected)
  assert.match(disconnectedOnly, /Backend 连接中断/)
  assert.doesNotMatch(disconnectedOnly, /当前执行失败/)

  const healthyRecovery = renderSurfaces(initialConnectionState(true), recoveryCandidate())
  assert.doesNotMatch(healthyRecovery, /connection-status-banner/)
  assert.match(healthyRecovery, /当前执行失败/)
})

test('J5/J7 disconnect and failed refresh preserve last-known-good Incident', () => {
  const durable = lifecycle([recoveryCandidate()])
  const disconnected = failConnectionRequest(initialConnectionState(true), 4, 'Backend unavailable')
  const markup = renderSurfaces(
    disconnected,
    durable.extensions.executionRecovery?.candidates[0]
  )
  assert.match(markup, /Backend 连接中断/)
  assert.match(markup, /当前执行失败/)
  assert.match(markup, /disabled=""/)
  assert.equal(
    durable.extensions.executionRecovery?.candidates[0]?.recoveryActionPlan.incidentId,
    'incident-A'
  )
})

test('预览订阅断开保留独立标题，不声称 Backend 不可用', () => {
  const html = renderToStaticMarkup(createElement(ConnectionStatusBanner, {
    scope: 'preview', connection: failConnectionRequest(initialConnectionState(true), 1, 'Failed to fetch'),
    onReconnect: () => undefined
  }))
  assert.match(html, /预览状态连接中断/)
  assert.doesNotMatch(html, /Backend/)
  assert.match(html, /重新同步/)
})

test('J2/J6 only a successful empty durable projection clears the Incident', () => {
  const known = lifecycle([recoveryCandidate()])
  const reconnecting = beginConnectionRequest(initialConnectionState(true), 5)
  const healthy = completeConnectionRequest(reconnecting, 5)
  assert.equal(healthy.status, 'healthy')
  assert.equal(known.extensions.executionRecovery?.candidates.length, 1)

  const cleared = latestApplicationLifecycle(known, lifecycle([]))
  assert.deepEqual(cleared.extensions.executionRecovery?.candidates, [])
})

test('J3/J9/J10 newer Backend action identity replaces the old candidate without target inference', () => {
  const oldLifecycle = lifecycle([recoveryCandidate('incident-A', 'action-A')])
  const newLifecycle = lifecycle([recoveryCandidate('incident-C', 'action-D')])
  newLifecycle.revision = oldLifecycle.revision + 1
  const merged = latestApplicationLifecycle(oldLifecycle, newLifecycle)
  const candidate = merged.extensions.executionRecovery?.candidates[0]
  assert.equal(candidate?.recoveryActionPlan.incidentId, 'incident-C')
  assert.equal(candidate?.recoveryActionPlan.primaryAction?.actionId, 'action-D')
  assert.equal(candidate?.recoveryActionPlan.primaryAction?.targetNode, 'backend-owned-node')
  assert.deepEqual(
    {
      action: 'execute',
      incidentId: candidate?.recoveryActionPlan.incidentId,
      actionId: candidate?.recoveryActionPlan.primaryAction?.actionId
    },
    { action: 'execute', incidentId: 'incident-C', actionId: 'action-D' }
  )
})

test('J11/J12 reload starts connecting and identical durable refresh is idempotent', () => {
  const connecting = initialConnectionState()
  assert.equal(connecting.status, 'connecting')
  const first = lifecycle([recoveryCandidate()])
  const second = lifecycle([recoveryCandidate()])
  const merged = latestApplicationLifecycle(first, second)
  const markup = renderSurfaces(
    completeConnectionRequest(connecting, 1),
    merged.extensions.executionRecovery?.candidates[0]
  )
  assert.equal(markup.split('data-testid="workbench-recovery-incident"').length - 1, 1)
  assert.equal(merged.extensions.executionRecovery?.candidates.length, 1)
})

test('connection request generation rejects a late failure from an older request', () => {
  const initial = initialConnectionState(true)
  const requestA = beginConnectionRequest(initial, 1)
  const requestB = beginConnectionRequest(requestA, 2)
  const succeededB = completeConnectionRequest(requestB, 2, 200)
  const lateFailureA = failConnectionRequest(succeededB, 1, 'late failure', 300)
  assert.deepEqual(lateFailureA, succeededB)
})

test('健康连接的正常同步不显示重连，真实断连后的同步仍显示重连', () => {
  const healthyRead = beginConnectionRequest(initialConnectionState(true), 1)
  assert.equal(healthyRead.status, 'healthy')
  assert.doesNotMatch(renderSurfaces(healthyRead), /正在重新连接 Backend/)
  const failed = failConnectionRequest(healthyRead, 1, 'Failed to fetch')
  const reconnect = beginConnectionRequest(failed, 2)
  assert.equal(reconnect.status, 'reconnecting')
  assert.match(renderSurfaces(reconnect), /正在重新连接 Backend/)
  assert.equal(beginConnectionRequest(initialConnectionState(), 1).status, 'connecting')
})

/** 无恢复入口只显示可关闭提示，正常连接不应重复提供重试。 */
test('healthy GET without Recovery candidate shows a dismissible notice', () => {
  const fallback = globalFallbackState({
    connectionStatus: 'healthy',
    hasRecoveryIncident: false,
    recoveryError: NO_RECOVERY_ENTRY_ERROR
  })
  const html = fallback.visible && fallback.error
    ? renderToStaticMarkup(createElement(RetryEntryNotice))
    : ''

  assert.equal(fallback.visible, true)
  assert.match(html, /role="status"/)
  assert.match(html, /找不到恢复入口，请手动发起流程。/)
  assert.match(html, /aria-label="关闭恢复提示"/)
  assert.doesNotMatch(html, />重试</)
})

test('没有恢复入口的最新消息错误也在底部展示，新请求不继承历史错误', () => {
  const failed = { id: 1, role: 'assistant' as const, content: '', createdAt: 1, error: '任务失败' }
  const error = latestConversationFailure([failed])
  const fallback = globalFallbackState({ connectionStatus: 'healthy', hasRecoveryIncident: false, globalFallbackError: error })
  assert.equal(fallback.visible, true)
  assert.equal(fallback.error, '任务失败')
  assert.equal(latestConversationFailure([failed, { id: 2, role: 'user', content: '重试', createdAt: 2 }]), undefined)
  assert.equal(latestConversationFailure([failed, { id: 3, role: 'assistant', content: '', createdAt: 3 }]), undefined)
  assert.equal(latestConversationFailure([failed, { id: 4, role: 'assistant', content: '完成', createdAt: 4 }]), undefined)
})

test('active retry hides the previous workbench failure until the new execution settles', () => {
  const base = {
    isApplicationPlanningPhase: false,
    recoveryRunning: false,
    loading: false,
    planExecutionMode: 'failed' as const
  }
  assert.equal(workbenchRecoveryCoveredByExecution(base), false)
  assert.equal(workbenchRecoveryCoveredByExecution({ ...base, recoveryRunning: true }), true)
  assert.equal(workbenchRecoveryCoveredByExecution({ ...base, planExecutionMode: 'running' }), true)
  assert.equal(workbenchRecoveryCoveredByExecution({ ...base, loading: true }), true)
  assert.equal(workbenchRecoveryCoveredByExecution({ ...base, isApplicationPlanningPhase: true }), false)
})

test('成功结束只撤下旧恢复错误，后续连接和独立流程错误仍有入口', () => {
  const input = { connectionStatus: 'healthy', hasRecoveryIncident: false, recoveryError: '无法安全执行当前恢复操作' }
  assert.equal(globalFallbackState(input).visible, true)
  assert.deepEqual(globalFallbackState({ ...input, recoveryEnded: true }), { visible: false, error: undefined })
  assert.equal(globalFallbackState({ ...input, recoveryEnded: true, connectionStatus: 'offline' }).visible, true)
  assert.equal(globalFallbackState({ ...input, recoveryEnded: true, globalFallbackError: '预览连接失败' }).error, '预览连接失败')
})

test('验收预览在断线、恢复候选或错误出现时让出分栏，入口消失后恢复全宽', () => {
  for (const input of [
    { connectionStatus: 'offline', hasRecoveryIncident: false },
    { connectionStatus: 'healthy', hasRecoveryIncident: true },
    { connectionStatus: 'healthy', hasRecoveryIncident: false, globalFallbackError: '启动失败' }
  ]) {
    assert.equal(acceptancePreviewCanFocus('acceptance', true, globalFallbackState(input).visible, 'awaiting_acceptance'), false)
  }
  assert.equal(acceptancePreviewCanFocus('acceptance', true, false, 'awaiting_acceptance'), true)
  assert.equal(acceptancePreviewCanFocus('acceptance', false, false, 'awaiting_acceptance'), false)
  assert.equal(acceptancePreviewCanFocus('build', true, false, 'awaiting_acceptance'), false)
})

test('规划进入正常待用户确认门后清理过期错误，且不再回捞历史失败聊天消息常驻覆盖产物区', () => {
  const staleError = 'Workflow failed: ValueError: 需求、应用能力或参考材料已变化，请基于当前输入重新提交。'
  const failedMessage = { id: 1, role: 'assistant' as const, content: '', createdAt: 1, error: staleError }
  const baseState: ApplicationPlanningCurrentState = {
    application: { id: 'app-1', appName: '五子棋', workspaceRoot: '/tmp/gobang' } as ApplicationPlanningCurrentState['application'],
    threadId: 'thread-1',
    transportState: 'idle',
    connection: initialConnectionState(true),
    error: staleError,
    recoveryActionError: '旧重试失败',
    workflow: {
      runId: 'run-failed',
      threadId: 'thread-1',
      events: [],
      summary: { status: 'failed', phase: 'requirements', message: staleError }
    }
  }

  // 1. 权威规划仍处于 failed 时，允许继续通过最新聊天失败兜底提示。
  assert.equal(planningConversationFallbackFailure([failedMessage], baseState), staleError)

  // 2. 流式收到正常的 UI 设计稿确认门（requires_user_input / awaiting_user）后，自动清空旧 error 与 recoveryActionError，且不再回捞历史失败消息。
  const uiAwaitingWorkflow = {
    runId: 'run-ui',
    threadId: 'thread-1',
    events: [],
    summary: { status: 'requires_user_input' as const, phase: 'ui_confirmation' },
    state: {
      phase: 'ui_confirmation',
      clarification: { mode: 'ui_design_confirmation' },
      applicationPlanningRecovery: {
        schemaVersion: 'application-planning-recovery.v1',
        classification: 'awaiting_user',
        threadId: 'thread-1',
        sourceRunId: 'run-ui',
        reasonCode: 'AWAITING_USER_CONFIRMATION',
        message: '等待用户确认 UI 设计稿。',
        canContinue: false,
        userActionRequired: true,
        inputCommitted: true
      }
    }
  }
  const recovered = reduceApplicationPlanningCurrentState(baseState, {
    type: 'workflow_received',
    applicationId: 'app-1',
    threadId: 'thread-1',
    workflow: uiAwaitingWorkflow
  })
  assert.equal(recovered.error, undefined)
  assert.equal(recovered.recoveryActionError, undefined)
  assert.equal(planningConversationFallbackFailure([failedMessage], recovered), undefined)

  // 3. 技术规划生成校验失败（mode=technical_plan_generation_error）不属于正常确认门，不清除错误也不屏蔽兜底。
  const techFailState = reduceApplicationPlanningCurrentState(baseState, {
    type: 'workflow_received',
    applicationId: 'app-1',
    threadId: 'thread-1',
    workflow: {
      runId: 'run-tech-fail',
      threadId: 'thread-1',
      events: [],
      summary: { status: 'requires_user_input', phase: 'technical_planning' },
      state: {
        phase: 'technical_planning',
        clarification: { mode: 'technical_plan_generation_error', errors: ['缺少接口'] }
      }
    }
  })
  assert.equal(techFailState.error, staleError)
  assert.equal(planningConversationFallbackFailure([failedMessage], techFailState), staleError)
})
