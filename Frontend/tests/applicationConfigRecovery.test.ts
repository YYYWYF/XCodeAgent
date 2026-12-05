import assert from 'node:assert/strict'
import { test } from 'node:test'
import { applyConfigChanges, withConfigSubmitting } from '../src/renderer/src/service/applicationConfigOperation'

/** 提供独立本地身份存储，不持久化测试提案原值。 */
function memoryStorage(): Storage {
  const data = new Map<string, string>()
  return { get length() { return data.size }, clear: () => data.clear(), getItem: (key) => data.get(key) ?? null,
    key: (index) => [...data.keys()][index] ?? null, removeItem: (key) => { data.delete(key) }, setItem: (key, value) => { data.set(key, value) } }
}

/** 通过真实 AG-UI 客户端消费最小完整测试事件流。 */
function response(operation: Record<string, unknown>): Response {
  const value = { schemaVersion: 1, status: 'completed', operation }
  const events = [{ type: 'RUN_STARTED', threadId: 'test', runId: 'test' },
    { type: 'CUSTOM', name: 'application-config', value }, { type: 'STATE_SNAPSHOT', snapshot: { applicationConfigOperation: value } },
    { type: 'RUN_FINISHED', threadId: 'test', runId: 'test' }]
  return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), { headers: { 'Content-Type': 'text/event-stream' } })
}

test('单次 apply 忽略历史 pending，附加保存和刷新仍处于互斥边界', async () => {
  const originalWindow = globalThis.window, originalFetch = globalThis.fetch
  const storage = memoryStorage(), actions: unknown[] = []
  const workspace = '/tmp/current-config'
  storage.setItem(`application-config-operation:${workspace}`, 'invalid history')
  let reads = 0
  Object.assign(globalThis, { window: { localStorage: storage, dispatchEvent: () => true, devAgentStudio: { agentBaseUrl: 'https://config.test', workspace: {
    readApplication: async () => { reads++; return { application: { configRevision: 9 } } }
  } } }, fetch: async (_url: string, init?: RequestInit) => {
    actions.push(JSON.parse(String(init?.body)).forwardedProps.applicationConfig)
    return response({ changedFiles: [] })
  } })
  try {
    await applyConfigChanges(workspace, { appName: '最新值' }, async () => {
      await assert.rejects(applyConfigChanges(workspace, { appName: '重复' }), /请勿重复提交/)
    })
    assert.deepEqual(actions, [{ action: 'apply', workspaceRoot: workspace, changes: { appName: '最新值' } }])
    assert.equal(reads, 1)
    assert.equal(storage.getItem(`application-config-operation:${workspace}`), 'invalid history')
    await applyConfigChanges(workspace, { appName: '再次提交' })
    assert.equal(actions.length, 2)
  } finally { Object.assign(globalThis, { window: originalWindow, fetch: originalFetch }) }
})

test('两个入口同工作区立即拒绝，不同工作区独立，异常后释放', async () => {
  let release!: () => void
  const wait = new Promise<void>((resolve) => { release = resolve })
  const first = withConfigSubmitting('workspace-a', async () => { await wait })
  await assert.rejects(withConfigSubmitting('workspace-a', async () => {}), /请勿重复提交/)
  await withConfigSubmitting('workspace-b', async () => {})
  release()
  await first
  await assert.rejects(withConfigSubmitting('workspace-a', async () => { throw new Error('失败') }), /失败/)
  await withConfigSubmitting('workspace-a', async () => {})
})

test('后端成功但刷新失败后允许新提交，网络失败不持久化身份', async () => {
  const originalWindow = globalThis.window, originalFetch = globalThis.fetch
  let failRead = true, failNetwork = false
  const actions: string[] = []
  Object.assign(globalThis, { window: { dispatchEvent: () => true, devAgentStudio: { agentBaseUrl: 'https://config.test', workspace: {
    readApplication: async () => { if (failRead) throw new Error('read failed'); return { application: {} } }
  } } }, fetch: async () => {
    actions.push('apply')
    if (failNetwork) throw new Error('网络异常，结果未确认')
    return response({ changedFiles: [] })
  } })
  try {
    await assert.rejects(applyConfigChanges('/tmp/failure', { appName: '值' }), /配置已更新.*刷新失败/)
    failRead = false
    failNetwork = true
    await assert.rejects(applyConfigChanges('/tmp/failure', { appName: '新值' }), /网络异常/)
    failNetwork = false
    await applyConfigChanges('/tmp/failure', { appName: '更新值' })
    assert.equal(actions.length, 3)
  } finally { Object.assign(globalThis, { window: originalWindow, fetch: originalFetch }) }
})
