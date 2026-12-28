import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import DatabaseOperationTag from '../src/renderer/src/components/DatabaseOperationTag'
import { requestDevelopmentTables } from '../src/renderer/src/service/developmentTables'
import type { DatabaseTableOperation } from '../src/renderer/src/typings/managedDatabase'

const table = '12ab34cd56ef_order'

/** 构造当前服务端安全操作投影，资源回收通过目标清单关联实体。 */
function operation(mode: DatabaseTableOperation['mode']): DatabaseTableOperation {
  return {
    operationId: '123', mode, tableName: mode === 'RELEASE' ? '' : table, tableNames: [table],
    status: 'SUCCEEDED', createdAt: '2026-10-15T02:00:00Z',
    executionResult: { errorCode: null, errorSummary: null, recoveryState: 'NOT_REQUESTED' }
  }
}

// 实际渲染共用标签，验证四种操作不会被混称为建表成功。
for (const [mode, label] of [['CREATE', '创建'], ['REBUILD', '重建'], ['DROP', '删除'], ['RELEASE', '资源回收']] as const) {
  const html = renderToStaticMarkup(createElement(DatabaseOperationTag, { operation: operation(mode), status: 'SUCCEEDED' }))
  assert.ok(html.includes(`最近操作：${label} · 成功`))
  assert.ok(!html.includes('当前结构一致'))
}
assert.ok(renderToStaticMarkup(createElement(DatabaseOperationTag, { status: 'RUNNING' })).includes('最近操作：执行中'))
assert.equal(renderToStaticMarkup(createElement(DatabaseOperationTag, {})), '')

const previousFetch = globalThis.fetch
const previousWindow = globalThis.window
Object.assign(globalThis, { window: { devAgentStudio: { agentBaseUrl: 'http://127.0.0.1:8000' } } })
let forwarded: Record<string, unknown> | undefined

try {
  /** 使用完整标准事件验证真实 AG-UI 客户端，刷新不携带删除或回收请求意图。 */
  globalThis.fetch = async (_input, init) => {
    const body = JSON.parse(String(init?.body))
    forwarded = body.forwardedProps.developmentTables
    const value = {
      schemaVersion: 1, runId: body.runId, threadId: body.threadId, status: 'completed',
      statuses: ['结构已核验']
    }
    const events = [
      { type: 'RUN_STARTED', threadId: body.threadId, runId: body.runId },
      { type: 'TEXT_MESSAGE_START', messageId: 'operation-message', role: 'assistant' },
      { type: 'TEXT_MESSAGE_CONTENT', messageId: 'operation-message', delta: '已读取操作记录' },
      { type: 'CUSTOM', name: 'development-tables', value },
      { type: 'STATE_SNAPSHOT', snapshot: { developmentTables: value } },
      { type: 'TEXT_MESSAGE_END', messageId: 'operation-message' },
      { type: 'RUN_FINISHED', threadId: body.threadId, runId: body.runId, result: { developmentTables: value } }
    ]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'Content-Type': 'text/event-stream' }
    })
  }
  const context = { workspaceRoot: '/workspace', apiContractId: 'orders', endpointId: 'list', technicalPlanHash: 'a'.repeat(64) }
  const command = { action: 'verifyTables' as const, target: '订单', source: { kind: 'table' as const, sourceId: 'application-database' },
    proposal: { sourceId: 'application-database', changes: [] } }
  const result = await requestDevelopmentTables(context, command)
  assert.deepEqual(result.statuses, ['结构已核验'])
  assert.deepEqual(forwarded, { ...context, ...command })
} finally {
  globalThis.fetch = previousFetch
  Object.assign(globalThis, { window: previousWindow })
}
