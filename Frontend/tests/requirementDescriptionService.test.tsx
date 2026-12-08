import assert from 'node:assert/strict'
import { test } from 'node:test'
import { generateRequirementDescription } from '../src/renderer/src/service/requirementDescription'

/** 构造 AG-UI SSE 响应，供真实 HttpAgent 解析。 */
function eventStreamResponse(events: unknown[]): Response {
  const body = events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join('')
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
}

/** 安装本次测试的后端地址与请求替身，并返回恢复函数。 */
function stubBackend(
  eventsFor: (body: Record<string, unknown>) => unknown[],
  capture: (body: Record<string, unknown>) => void
): () => void {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      devAgentStudio: { agentBaseUrl: 'https://example.invalid' }
    }
  })
  Object.assign(globalThis, {
    fetch: async (_url: string, init: RequestInit) => {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>
      capture(body)
      return eventStreamResponse(eventsFor(body))
    }
  })
  return () => {
    Object.defineProperty(globalThis, 'window', { configurable: true, value: previousWindow })
    Object.assign(globalThis, { fetch: previousFetch })
  }
}

/** 返回同一次需求生成运行的完整 AG-UI 生命周期。 */
function lifecycle(body: Record<string, unknown>, payload: Record<string, unknown>): unknown[] {
  const identity = { threadId: body.threadId, runId: body.runId }
  return [
    { type: 'RUN_STARTED', ...identity },
    { type: 'TEXT_MESSAGE_START', messageId: 'message-1', role: 'assistant' },
    { type: 'CUSTOM', name: 'requirement-description', value: payload },
    { type: 'STATE_SNAPSHOT', snapshot: { requirementDescription: payload } },
    { type: 'TEXT_MESSAGE_CONTENT', messageId: 'message-1', delta: '需求描述已生成。' },
    { type: 'TEXT_MESSAGE_END', messageId: 'message-1' },
    { type: 'RUN_FINISHED', ...identity, result: { requirementDescription: payload } }
  ]
}

test('需求生成 service 通过 AG-UI 提交素材并读取成功正文或结构化失败', async () => {
  let request: Record<string, unknown> = {}
  const input = {
    htmlDocuments: [
      { name: 'home.html', content: '<main>首页</main>' },
      { name: 'detail.html', content: '<main>详情</main>' }
    ],
    screenshots: [
      {
        name: 'home.png',
        mediaType: 'image/png' as const,
        base64: 'aG9tZQ==',
        previewUrl: 'data:image/png;base64,aG9tZQ=='
      },
      {
        name: 'detail.png',
        mediaType: 'image/png' as const,
        base64: 'ZGV0YWls',
        previewUrl: 'data:image/png;base64,ZGV0YWls'
      }
    ],
    supplement: '以 HTML 1 为主，图片 2 只参考详情页布局。',
    requirementDocuments: [
      { name: 'requirements.docx', base64: 'ZG9jeA==' },
      { name: 'workflow.pdf', base64: 'cGRm' }
    ]
  }
  let restore = stubBackend(
    (body) => {
      const envelope = {
        schemaVersion: 1,
        runId: body.runId,
        threadId: body.threadId,
        status: 'completed',
        description: '一、应用整体描述\n二、页面详细描述'
      }
      return lifecycle(body, envelope)
    },
    (body) => {
      request = body
    }
  )
  try {
    const description = await generateRequirementDescription(input)
    assert.match(description, /应用整体描述/)
    assert.equal(request.threadId !== undefined, true)
    const forwarded = (request.forwardedProps as Record<string, unknown>)
      .requirementDescription as Record<string, unknown>
    assert.deepEqual(forwarded, {
      htmlDocuments: input.htmlDocuments,
      screenshots: input.screenshots.map(({ name, mediaType, base64 }) => ({
        name,
        mediaType,
        base64
      })),
      requirementDocuments: input.requirementDocuments,
      supplement: input.supplement
    })
  } finally {
    restore()
  }

  restore = stubBackend(
    (body) =>
      lifecycle(body, {
        schemaVersion: 1,
        runId: body.runId,
        threadId: body.threadId,
        status: 'failed',
        error: { message: '图片不受支持' }
      }),
    () => {}
  )
  try {
    await assert.rejects(generateRequirementDescription(input), /图片不受支持/)
  } finally {
    restore()
  }
})
