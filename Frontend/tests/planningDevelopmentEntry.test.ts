import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readApplicationPlanningAuthoritativeSnapshot } from '../src/renderer/src/service/applicationPlanningRecovery'
import { deriveWorkbenchPhase, hasApplicationEnteredDevelopment, markApplicationEnteredDevelopment,
  subscribeApplicationDevelopmentEntry } from '../src/renderer/src/workbenchPhase'
import { planningStageAccess } from '../src/renderer/src/components/AiChatPanel/planningStageAccess'
import type { ApplicationConfig } from '../src/renderer/src/typings'

test('冷读取忽略旧本地进入标记，明确进入通过 AG-UI 写 checkpoint 后才恢复开发', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  const application = { id: 'reopen-app', workspaceRoot: '/tmp/reopen-app', branchName: 'v1_34' } as ApplicationConfig
  let entered = false
  const actions: string[] = []
  const events = new EventTarget()
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    devAgentStudio: { agentBaseUrl: 'http://agent.test' },
    addEventListener: events.addEventListener.bind(events), removeEventListener: events.removeEventListener.bind(events),
    dispatchEvent: events.dispatchEvent.bind(events),
    localStorage: { getItem: () => { throw new Error('恢复不得读取旧的已进入开发标记') } }
  } })
  globalThis.fetch = async (_url, init) => {
    const request = JSON.parse(String(init?.body))
    const action = request.forwardedProps.applicationPlanningRecovery
    actions.push(action.action)
    assert.deepEqual(Object.keys(action).sort(), ['action', 'applicationId', 'workspaceRoot'])
    if (action.action === 'enter_development') entered = true
    const workflow = { schemaVersion: 1, status: 'completed', runId: 'planning-run', threadId: request.threadId,
      events: [], summary: { phase: 'completed', status: 'completed' }, state: {
        phase: 'completed', status: 'completed', planning_development_entered: entered,
        template_bootstrap: { status: 'completed', error: '' },
        applicationPlanningRecovery: { schemaVersion: 'application-planning-recovery.v1', classification: 'completed',
          sourceRunId: 'planning-run', threadId: request.threadId, canContinue: false, userActionRequired: false,
          inputCommitted: false, reasonCode: 'PLANNING_CHECKPOINT', message: '当前规划已经完成。' }
      } }
    return new Response([
      { type: 'RUN_STARTED', runId: request.runId, threadId: request.threadId },
      { type: 'CUSTOM', name: 'workflow-run', value: workflow },
      { type: 'RUN_FINISHED', runId: request.runId, threadId: request.threadId }
    ].map(event => `data: ${JSON.stringify(event)}\n\n`).join(''), { headers: { 'content-type': 'text/event-stream' } })
  }
  try {
    const before = await readApplicationPlanningAuthoritativeSnapshot(application, 'actual-planning-thread')
    assert.equal(hasApplicationEnteredDevelopment(before!.workflow), false)
    assert.equal(deriveWorkbenchPhase(undefined, before!.workflow), 'planning')
    assert.equal(planningStageAccess({ phase: 'planning', workflow: before!.workflow, enteredDevelopment: false }).historyOnly, false)
    let refreshed = 0
    const unsubscribe = subscribeApplicationDevelopmentEntry(application.id, application.workspaceRoot,
      'actual-planning-thread', () => { refreshed++ })
    await markApplicationEnteredDevelopment(application, 'actual-planning-thread')
    unsubscribe()
    assert.equal(refreshed, 1)
    const reopened = await readApplicationPlanningAuthoritativeSnapshot(application, 'actual-planning-thread')
    assert.equal(hasApplicationEnteredDevelopment(reopened!.workflow), true)
    assert.equal(deriveWorkbenchPhase(undefined, reopened!.workflow), 'development')
    assert.equal(planningStageAccess({ phase: 'planning', workflow: reopened!.workflow, enteredDevelopment: false }).historyOnly, true)
    assert.deepEqual(actions, ['get', 'enter_development', 'get'])
  } finally {
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})
