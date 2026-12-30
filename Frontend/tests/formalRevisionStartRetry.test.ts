import assert from 'node:assert/strict'
import type { ApplicationLifecycle, WorkflowDesignStageRevisionStart, WorkflowRunPayload } from '../src/renderer/src/typings'
import type { ApplicationPlanningAuthoritativeSnapshot } from '../src/renderer/src/service/applicationPlanningRecovery'
import type { SessionIdentity } from '../src/renderer/src/components/AiChatPanel/hooks/sessionRuntime'
import { pendingFormalRevisionStart, retryFormalRevisionStart, technicalRevisionStageEntryReady } from '../src/renderer/src/components/AiChatPanel/formalRevisionStartRetry'

const session = { workflowId: 'app', threadId: 'graph', workbenchPhase: 'product', revisionContext: {
  kind: 'formal_revision', sessionRole: 'design', formalBranch: 'design_stage_revision',
  impactInteractionId: 'impact', sourceSessionId: 'source-session', sourceConversationThreadId: 'source-thread',
  sourceRunId: 'source-run', planningThreadId: 'graph'
} } as SessionIdentity
const source: WorkflowRunPayload = { runId: 'source-run', threadId: 'source-thread', events: [],
  summary: { status: 'requires_user_input' }, state: { request: '只需要自己录入自己查看的页面',
    change_target: { type: 'application' }, revision_impact: { interactionId: 'impact', status: 'pending',
      formalBranch: 'design_stage_revision', earliestArtifact: 'requirement-spec', affectedArtifacts: ['requirement-spec', 'product-plan'] } } }

/** 来源 Thread 的实际输入足够恢复原请求；不读取 lifecycle、hash 或旧 revision。 */
async function retry(workflow: WorkflowRunPayload): Promise<{ started: WorkflowDesignStageRevisionStart[]; recovered: number }> {
  const result = { started: [] as WorkflowDesignStageRevisionStart[], recovered: 0 }
  await retryFormalRevisionStart({ session,
    read: async () => ({ snapshot: { workflow } as ApplicationPlanningAuthoritativeSnapshot }),
    start: async request => { result.started.push(request) }, recover: () => { result.recovered += 1 }
  })
  return result
}
const submitted = await retry(source)
assert.equal(submitted.recovered, 0)
assert.equal(submitted.started.length, 1)
assert.equal(submitted.started[0].request, source.state!.request)
assert.deepEqual(submitted.started[0].target, { type: 'application' })
assert.equal(submitted.started[0].sourceRunId, 'source-run')

// 目标 Thread 已接纳本次输入后直接恢复该节点，不重复提交用户的原确认。
const admitted: WorkflowRunPayload = { ...source, threadId: 'graph', state: {
  ...source.state, phase: 'design_intent_analysis', change_id: 'change' } }
assert.deepEqual(await retry(admitted), { started: [], recovered: 1 })
assert.deepEqual(await retry({ ...admitted, summary: { status: 'failed' } }), { started: [], recovered: 1 })

// 没有对应输入事实时交给统一三档恢复，不因缺失旧元数据判定禁止继续。
assert.equal(pendingFormalRevisionStart(undefined, session), undefined)
assert.deepEqual(await retry({ ...source, state: {} }), { started: [], recovered: 1 })
let mutated = false
await assert.rejects(retryFormalRevisionStart({ session, read: async () => { throw new Error('offline') },
  start: async () => { mutated = true }, recover: () => { mutated = true }
}), /offline/)
assert.equal(mutated, false)

// 技术入口由真实 Thread 节点决定；旧 lifecycle 即使不可读取也不能影响入口显示。
const planSession = { ...session, threadId: 'technical-thread', workbenchPhase: 'planning' } as SessionIdentity
const begun: WorkflowRunPayload = { runId: 'actual-run', threadId: 'technical-thread', events: [],
  summary: { phase: 'technical_planning_begin', status: 'running' },
  state: { phase: 'technical_planning_begin', change_id: 'change' } }
assert.equal(technicalRevisionStageEntryReady(planSession, begun), true)
const contractEntry = { ...begun, state: { phase: 'planning_stage_entry', application_planning_interrupt: {
  phase: 'planning_stage_entry', gateId: 'contract-gate', clarification: {
    technicalPlanningStep: 4, contractRevision: { pageId: 'list', name: '查询商品', feedback: '新增价格字段' }
  }
} } }
assert.equal(technicalRevisionStageEntryReady(planSession, contractEntry), true)
assert.equal(technicalRevisionStageEntryReady(planSession, { ...contractEntry, threadId: 'old-thread' }), false)
assert.equal(technicalRevisionStageEntryReady(planSession, { ...begun, threadId: 'old-thread' }), false)
assert.equal(technicalRevisionStageEntryReady(planSession, { ...begun, state: {}, summary: { phase: 'requirements' } }), false)
assert.equal(technicalRevisionStageEntryReady(planSession, { ...begun, summary: { status: 'requires_user_input' },
  state: { phase: 'technical_planning_review', change_id: 'change' } }), true)
console.log('formal revision start retry tests passed')
