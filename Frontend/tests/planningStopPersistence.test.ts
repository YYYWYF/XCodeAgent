import assert from 'node:assert/strict'
import { test } from 'node:test'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { createElement } from 'react'
import { act, create } from 'react-test-renderer'
import { renderToStaticMarkup } from 'react-dom/server'
import { saveSession, readSessionPage } from '../src/main/sessionHistory'
import { usePlanningSessionPersistence } from '../src/renderer/src/components/AiChatPanel/hooks/usePlanningSessionPersistence'
import { ApplicationPlanningRuntime } from '../src/renderer/src/service/applicationPlanningRuntime'
import { reduceApplicationPlanningCurrentState, type ApplicationPlanningCurrentState } from '../src/renderer/src/service/activeApplicationPlanning'
import { readWorkflowPayload } from '../src/renderer/src/service/agUiAgent'
import { retainApplicationPlanningInterrupt } from '../src/renderer/src/service/applicationPlanningWorkflowState'
import RecoverySurface from '../src/renderer/src/components/AiChatPanel/recoverySurface'
import type { SessionIdentity } from '../src/renderer/src/components/AiChatPanel/hooks/sessionRuntime'
import type { AgentChatMessage } from '../src/renderer/src/components/AiChatPanel/types'
import type { ApplicationPlanningAuthoritativeSnapshot } from '../src/renderer/src/service/applicationPlanningRecovery'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'

test('停止二次修改等待后台退出并立即保存，冷读原会话保留过程内容和继续卡', async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'planning-stop-history-'))
  const file = path.join(directory, 'session.json')
  const previousWindow = globalThis.window
  globalThis.window = { setTimeout, clearTimeout } as unknown as Window & typeof globalThis
  const identity = { key: 'revision-key', sessionId: 'revision-session', threadId: 'revision-thread',
    workflowId: 'app', workspaceRoot: directory, editorMode: 'frontend', workbenchPhase: 'planning',
    revisionContext: { kind: 'formal_revision', planningThreadId: 'revision-thread' }
  } as SessionIdentity
  const live: WorkflowRunPayload = { runId: 'revision-run', threadId: identity.threadId, events: [],
    summary: { phase: 'technical_planning_generate', status: 'running' },
    state: { phase: 'technical_planning_generate', request: '将列表接口改为 /api/cakes', change_id: 'change' },
    technicalPlanningOutput: { entries: [{ id: 'text', kind: 'text', text: '正在修改列表接口', timestamp: '2026-11-29T02:00:00Z' }], truncated: false } }
  let messages: AgentChatMessage[] = [{ id: 1, role: 'assistant', content: '', createdAt: 1, workflow: live }]
  let current = { application: { id: 'app', workspaceRoot: directory }, threadId: identity.threadId,
    workflow: live, transportState: 'running', connection: { status: 'healthy', requestGeneration: 0 }
  } as ApplicationPlanningCurrentState
  const stopped = { ...live, technicalPlanningOutput: undefined, summary: { ...live.summary, status: 'stopped' } }
  const recovery = { schemaVersion: 'application-planning-recovery.v1', classification: 'ready_to_continue',
    sourceRunId: live.runId, threadId: identity.threadId, canContinue: true, userActionRequired: false,
    inputCommitted: true, reasonCode: 'PLANNING_CHECKPOINT', message: '生成已停止，可以继续生成，也可以输入新的要求。',
    recoveryActionPlan: { status: 'recoverable', incidentId: 'planning:revision-thread', reasonCode: 'PLANNING_NODE_CONTINUE',
      message: '生成已停止，可以继续生成，也可以输入新的要求。',
      primaryAction: { kind: 'retry_business_node', label: '继续生成', requiresConfirmation: false } }
  } as ApplicationPlanningAuthoritativeSnapshot['recovery']
  let releaseBackend!: () => void
  const backend = new Promise<void>((resolve) => { releaseBackend = resolve })
  const runtime = new ApplicationPlanningRuntime({ applicationId: 'app', threadId: identity.threadId,
    getCurrentState: () => current,
    dispatchCurrentEvent: event => { current = reduceApplicationPlanningCurrentState(current, event) },
    publishContent: () => {}, publishReply: () => {},
    publishWorkflow: workflow => { messages = [{ ...messages[0], workflow: retainApplicationPlanningInterrupt(messages[0].workflow, workflow) }] },
    onTechnicalPlanConfirmed: async () => true, onRevisionContinuation: async () => {},
    session: { hasActiveRun: () => false, stop: async () => {}, sendMessage: async () => { throw new Error('停止与恢复历史不能调用生成') } },
    endPlanningExecution: async () => { await backend; return current.lifecycle },
    readAuthoritativeSnapshot: async () => ({ workflow: stopped, recovery } as ApplicationPlanningAuthoritativeSnapshot)
  })
  let controls!: ReturnType<typeof usePlanningSessionPersistence>
  let saves = 0
  /** 使用真实保存 Hook 与 Electron 会话文件路径，只隔离后端停止回执。 */
  function Probe(): null {
    controls = usePlanningSessionPersistence({ identity, workflow: current.workflow,
      getMessages: key => { assert.equal(key, identity.key); return messages },
      setMessages: (key, value) => { assert.equal(key, identity.key); messages = value },
      persist: async input => {
        saves++
        await saveSession(file, { ...input, id: identity.sessionId, workflowId: 'app', workbenchPhase: 'planning', workspaceRoot: directory })
      }
    })
    return null
  }
  let root: ReturnType<typeof create> | undefined
  try {
    await act(async () => { root = create(createElement(Probe)) })
    controls.persistPlanningSession(identity.key)
    let stopping!: Promise<void>
    await act(async () => {
      stopping = (async () => { await runtime.stop(); await controls.flushPlanningSession(identity) })()
    })
    assert.equal(saves, 0, '后台停止未完成时不提前结束和保存')
    await act(async () => { releaseBackend(); await stopping })
    assert.equal(saves, 1, '停止返回前已经写盘，不等待 800ms')
    assert.deepEqual(current.workflow?.technicalPlanningOutput, live.technicalPlanningOutput)
    assert.equal(current.recovery?.canContinue, true)
    await act(async () => { root!.unmount(); root = undefined })
    const page = await readSessionPage(file)
    assert.equal(page.session.id, identity.sessionId)
    assert.equal(page.session.threadId, identity.threadId)
    const restored = readWorkflowPayload(page.session.messages[0].workflow)!
    assert.deepEqual(restored.technicalPlanningOutput, live.technicalPlanningOutput)
    assert.equal(restored.summary.status, 'stopped')
    // 冷打开仍按 checkpoint 恢复继续入口，历史只提供原消息和过程正文。
    const reopened = { ...current, workflow: stopped, recovery }
    const markup = renderToStaticMarkup(createElement(RecoverySurface, { isApplicationPlanningPhase: true,
      planningState: reopened, recoveryRunning: false, onRetryPlanning: () => {}, onExecuteRecoveryAction: () => {} }))
    assert.match(markup, /继续生成/)
    assert.match(markup, /已停止任务/)
    const rebound = retainApplicationPlanningInterrupt(restored, stopped)
    assert.deepEqual(rebound.technicalPlanningOutput, live.technicalPlanningOutput, '冷读节点快照不能擦掉原会话正文')
  } finally {
    releaseBackend()
    await act(async () => { root?.unmount() })
    runtime.dispose()
    globalThis.window = previousWindow
    await fs.rm(directory, { recursive: true, force: true })
  }
})
