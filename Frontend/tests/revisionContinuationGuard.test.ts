import assert from 'node:assert/strict'
import { continueRevisionOnce, revisionContinuationRecoveryVisible } from '../src/renderer/src/service/revisionContinuationGuard'
import type { WorkflowRevisionContinuation } from '../src/renderer/src/typings'

const continuation: WorkflowRevisionContinuation = { action: 'continue_revision_build', changeId: 'change',
  formalBranch: 'workbench_plan_revision', planningThreadId: 'planning' }
assert.equal(revisionContinuationRecoveryVisible(continuation, 'planning'), true)
assert.equal(revisionContinuationRecoveryVisible(continuation, 'development', 'development'), true)
assert.equal(revisionContinuationRecoveryVisible(continuation, 'old-thread'), false)

/** 模拟 checkpoint 接纳事实，覆盖响应丢失、未入场失败及重挂载后的重复交付。 */
function harness(workspace: string) {
  let entered = false
  let calls = 0
  let submit = async (): Promise<boolean> => { entered = true; return true }
  const input = { workspace, applicationId: 'app', developmentThreadId: 'development', continuation,
    /** 每次读取模拟磁盘事实，不使用内存成功标记或 lifecycle。 */
    readEntry: async () => entered,
    /** 记录实际提交次数，以区分展示恢复和重新执行。 */
    submit: async () => { calls++; return submit() } }
  return { input, calls: () => calls, setSubmit: (value: typeof submit) => { submit = value },
    enter: () => { entered = true } }
}
{
  const h = harness('/same-handoff')
  const first = continueRevisionOnce(h.input)
  assert.equal(continueRevisionOnce({ ...h.input }), first)
  await first
  await continueRevisionOnce({ ...h.input })
  assert.equal(h.calls(), 1)
}
{
  const h = harness('/retry-before-entry')
  h.setSubmit(async () => { throw new Error('未入场') })
  await assert.rejects(continueRevisionOnce(h.input), /未入场/)
  h.setSubmit(async () => { h.enter(); return true })
  await continueRevisionOnce(h.input)
  assert.equal(h.calls(), 2)
}
{
  const h = harness('/lost-response')
  h.setSubmit(async () => { h.enter(); throw new Error('响应丢失') })
  assert.equal(await continueRevisionOnce(h.input), true)
  assert.equal(await continueRevisionOnce({ ...h.input }), true)
  assert.equal(h.calls(), 1)
}
console.log('revision continuation checkpoint guard tests passed')
