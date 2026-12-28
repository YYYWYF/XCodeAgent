import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { Input, Popconfirm } from 'antd'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { renderToStaticMarkup } from 'react-dom/server'
import { installRendererDom } from './rendererDomHarness'
import { emptyPageCatalog, emptyPageDetails } from './pageArtifactFixtures'
import PageArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactOverview'
import EndpointArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/EndpointArtifactOverview'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import PageTaskPlanPanel from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageTaskPlanPanel'
import { pageDevelopmentPresentation, pageUnitTestConfirmationWorkflow } from '../src/renderer/src/components/AiChatPanel/pageDevelopmentPresentation'
import { readEndpointArtifactOverview, type PageDevelopmentRequest } from '../src/renderer/src/service/pageArtifacts'
import { AgUiRunError, buildWorkflowForwardedProps } from '../src/renderer/src/service/agUiAgent'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'

const target = { apiContractId: 'articles', endpointId: 'list' }
const overview = {
  endpoint: { ...target, name: '查询文章', contractName: '文章', method: 'GET', path: '/api/articles', summary: '查询文章列表',
    contractSummary: { authentication: { required: false }, requestFieldCount: 1, responseFieldCount: 1, errorCodeCount: 1 } },
  tasks: [], files: [], issues: {}, taskPlanAvailable: false,
  flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm',
    confirmation: { draftIdentity: { planningRunId: 'article-run', draftDigest: 'article-draft' },
      taskPlan: { reviewTasks: [{ id: 'list', title: '分页查询文章', description: '查询文章', status: 'pending' }] } } } as const
}

/** 通过真实官方客户端读取标准 AG-UI 回执，同时记录请求的完整产物身份。 */
function mockStream(calls: unknown[], result: unknown = overview, decision?: unknown): typeof fetch {
  return async (url, init) => {
    const request = JSON.parse(String(init?.body)) as {
      threadId: string; runId: string; forwardedProps: Record<string, unknown>
    }
    calls.push(request.forwardedProps)
    const mapping = String(url).includes('endpoint-designs')
    const plan = request.forwardedProps.technicalPlanDocument
    const chat = request.forwardedProps.pageArtifact as {
      action: string; planningRunId: string; draftDigest: string; message: string
    } | undefined
    const key = plan ? 'technicalPlanDocument' : mapping ? 'endpointDesigns' : 'pageArtifact'
    const payload = chat?.action === 'plan_message' ? {
      status: 'completed', draftIdentity: { planningRunId: chat.planningRunId, draftDigest: chat.draftDigest },
      planDecision: decision ?? { intent: 'revise', revisionInstruction: chat.message }
    } : plan ? {
      status: 'completed', sourceSha256: 'confirmed', technicalPlan: { api_contracts: [
        { id: 'other', endpoints: [{ id: 'list', name: '其他分组接口' }] },
        { id: 'articles', name: '文章', authentication: { required: false },
          endpoints: [{ ...overview.endpoint, id: 'list', error_codes: ['INVALID_PAGE'],
            parameters: [{ name: 'pageNo', in: 'query', schema: { type: 'integer' } }],
            response_schema_ref: 'ListResponse' }],
          schemas: { ListResponse: { type: 'object', properties: { articleTitle: { type: 'string' } } } } }
      ] }
    } : mapping ? {
      schemaVersion: 1, threadId: request.threadId, runId: request.runId, status: 'completed',
      detail: { ...target, status: 'confirmed', design: {
        implementationDescription: '返回全部文章的编号和标题。', databaseOperation: 'select', requestMappings: [], responseMappings: []
      } }
    } : { status: 'completed', overview: result }
    const events = [
      { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
      { type: 'STATE_SNAPSHOT', snapshot: { [key]: payload } },
      { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId, result: { [key]: payload } }
    ]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'Content-Type': 'text/event-stream' }
    })
  }
}

test('接口概览使用页面五步流程，文案指向接口并保留显式确认', () => {
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    subject: '接口', flow: { stage: 'planning', status: 'needs_regeneration', action: 'regenerate' },
    onAction: () => undefined
  }))
  assert.equal((html.match(/<li /g) || []).length, 5)
  assert.match(html, /接口开发流程|拆解接口开发任务|接口要求已更新/)
  assert.match(html, /重新生成后仍需你确认/)
  assert.doesNotMatch(html, /页面/)
})

test('页面与接口从开发概览开始删除，阻断后可复查，关联项二次确认后一起提交', async () => {
  const restoreDom = installRendererDom()
  const originalFetch = globalThis.fetch
  const digest = 'a'.repeat(64)
  try {
    for (const item of [target, { pageId: 'articles' }] as const) {
      const calls: unknown[] = []
      const actions: PageDevelopmentRequest[] = []
      const page = 'pageId' in item
      const props = { workspaceRoot: '/workspace', changeStatus: 'deleted' as const,
        onConfirmPlan: () => undefined, onShowFiles: () => undefined }
      /** 点击后模拟服务端根据实时文件复查的结果，下一次读取才改变状态。 */
      const confirm = async (request: PageDevelopmentRequest): Promise<boolean> => {
        actions.push(request)
        respond(actions.length === 1 ? 'blocked' : 'completed')
        return true
      }
      /** 已有的映射错误和开发完成记录不能代替删除回执。 */
      const respond = (status: 'pending' | 'blocked' | 'completed'): void => {
        globalThis.fetch = mockStream(calls, {
          ...overview, page: { id: 'articles', name: '文章', ...emptyPageDetails() }, endpoints: [], entities: [],
          flow: { stage: status === 'completed' ? 'completed' : 'deletion', status, action: status === 'completed' ? null : 'delete' },
          progress: { initialDevelopmentStatus: 'completed', prerequisiteStatus: 'blocked',
            deletionReceipt: status === 'completed' ? { status } : undefined },
          tasks: ['analysis', 'cleanup', 'verification'].map((id) => ({
            id, title: id, status: status === 'completed' ? 'completed' : 'pending', failureReason: ''
          })),
          files: [{ path: 'file.ts', taskIds: ['cleanup'] }],
          deletion: { digest, files: ['file.ts'], directories: [], referencedBy: status === 'blocked' ? ['menu.ts'] : [],
            alsoDeletes: status === 'pending' && actions.length ? ['关联页'] : [] }
        })
      }
      respond('pending')
      let mounted: ReactTestRenderer | undefined
      await act(async () => {
        mounted = create(page ? createElement(PageArtifactOverview, {
          ...props, pageId: 'articles', catalog: emptyPageCatalog, onDevelopmentAction: confirm,
          onModifyPage: async () => undefined, onShowGenerationDetails: () => undefined,
          onShowDesign: () => undefined, onEndpointSelect: () => undefined
        }) : createElement(EndpointArtifactOverview, {
          ...props, target, onAction: confirm, onModify: async () => undefined,
          onConfigure: () => undefined, onDebug: () => undefined, onShowDetails: () => undefined
        }))
      })
      try {
        assert.equal(calls.length, 1)
        /** 按界面文案点击，避免把刷新、取消或展开文件误当成提交。 */
        const button = (label: string) => mounted!.root.findAllByType('button').find((node) =>
          node.findAllByType('span').some((span) => span.children.join('').replaceAll(' ', '') === label))
        const initial = JSON.stringify(mounted!.toJSON())
        assert.match(initial, /开始开发.*开发进度.*分析删除范围.*执行代码清理.*检查清理结果.*删除完成.*开发任务列表.*关联文件/)
        assert.doesNotMatch(initial, /字段映射|生成任务|功能验收|单元测试|打开调试|确认删除接口|确认删除页面/)
        await act(async () => { button('开始开发')!.props.onClick() })
        assert.deepEqual(actions, [{ ...item, action: 'delete', deletionDigest: digest }])
        assert.match(JSON.stringify(mounted!.toJSON()), /menu.ts.*重新检查/)
        respond('pending')
        await act(async () => { button('重新检查')!.props.onClick() })
        await act(async () => { button('开始开发')!.props.onClick() })
        assert.equal(actions.length, 1)
        assert.match(JSON.stringify(mounted!.toJSON()), /关联页.*确认一起删除/)
        await act(async () => { button('取消')!.props.onClick() })
        assert.equal(actions.length, 1)
        await act(async () => { button('开始开发')!.props.onClick() })
        await act(async () => { button('确认一起删除')!.props.onClick() })
        assert.deepEqual(actions[1], { ...item, action: 'delete', deletionDigest: digest, confirmRelatedDeletion: true })
        assert.match(JSON.stringify(mounted!.toJSON()), /已删除/)
        assert.equal(button('开始开发'), undefined)
        assert.equal(button('确认一起删除'), undefined)
      } finally {
        await act(async () => { mounted?.unmount() })
      }
    }
  } finally {
    globalThis.fetch = originalFetch
    restoreDom()
  }
})

test('删除复查失败定位到实际步骤，回滚后从错误卡重新执行整批清理', async () => {
  const restoreDom = installRendererDom()
  const originalFetch = globalThis.fetch
  let mounted: ReactTestRenderer | undefined
  const actions: PageDevelopmentRequest[] = []
  const digest = 'b'.repeat(64)
  const workflow: WorkflowRunPayload = {
    runId: 'delete', threadId: 'thread', summary: { status: 'failed' }, state: {},
    events: ['analysis', 'cleanup', 'verification'].map((step) => ({
      type: 'workflow.node.progress', nodeName: 'delete_development_endpoint', data: { detail: { deletionStep: step } }
    }))
  }
  try {
    globalThis.fetch = mockStream([], {
      ...overview, flow: { stage: 'deletion', status: 'pending', action: 'delete' },
      deletion: { digest, files: [], directories: [], referencedBy: [] },
      tasks: ['analysis', 'cleanup', 'verification'].map((id) => ({ id, title: id, status: 'pending' }))
    })
    await act(async () => {
      mounted = create(createElement(EndpointArtifactOverview, {
        workspaceRoot: '/workspace', target, changeStatus: 'deleted',
        onAction: async (request) => {
          actions.push(request)
          throw new AgUiRunError('其他源码发生变化', { workflow })
        },
        onConfirmPlan: () => undefined, onShowFiles: () => undefined, onModify: async () => undefined,
        onConfigure: () => undefined, onDebug: () => undefined, onShowDetails: () => undefined
      }))
    })
    /** 使用共用的开发按钮和错误卡，不创建独立的删除确认入口。 */
    const click = (label: string) => act(async () => {
      mounted!.root.findAllByType('button').find((node) =>
        node.findAllByType('span').some((span) => span.children.includes(label)))!.props.onClick()
    })
    await click('开始开发')
    assert.match(JSON.stringify(mounted!.toJSON()), /检查清理结果失败.*其他源码发生变化.*重试删除/)
    assert.equal(mounted!.root.findAllByType('tr').filter((row) =>
      row.findAllByType('span').some((node) => node.children.includes('已完成'))).length, 0)
    await click('重试删除')
    assert.deepEqual(actions, Array(2).fill({ ...target, action: 'delete', deletionDigest: digest }))
  } finally {
    await act(async () => { mounted?.unmount() })
    globalThis.fetch = originalFetch
    restoreDom()
  }
})

test('API 功能展示接口摘要，开发和确认携带完整接口身份', async () => {
  const restoreDom = installRendererDom()
  const originalFetch = globalThis.fetch
  const requests: unknown[] = []
  const actions: PageDevelopmentRequest[] = []
  const opened: unknown[] = []
  let mounted: ReactTestRenderer | undefined
  const props = {
    workspaceRoot: '/workspace', target, changeStatus: 'added' as const,
    onAction: async (request: PageDevelopmentRequest) => { actions.push(request); return true },
    onConfirmPlan: (next: typeof target) => { opened.push(['confirm', next]) },
    onModify: async (next: typeof target) => { opened.push(['modify', next]) },
    onShowDetails: (next: typeof target) => { opened.push(['details', next]) },
    onConfigure: (next: typeof target) => { opened.push(['mapping', next]) },
    onDebug: (next: typeof target) => { opened.push(['debug', next]) },
    onShowFiles: () => undefined
  }
  try {
    globalThis.fetch = mockStream(requests)
    await act(async () => { mounted = create(createElement(EndpointArtifactOverview, props)) })
    /** 从当前宿主按钮取文字，确保测试真正触发页面暴露的操作。 */
    const button = (label: string) => mounted!.root.findAllByType('button')
      .find((node) => node.children.some((child) => typeof child === 'object' && child && child.children.includes(label)))!
    const text = JSON.stringify(mounted!.toJSON())
    assert.match(text, /查询文章列表/)
    assert.doesNotMatch(text, /返回全部文章的编号和标题。/)
    assert.doesNotMatch(text, /查看完整 API 契约|接口摘要/)
    const badge = mounted!.root.findAllByType('span').find((node) =>
      String(node.props.className || '').includes('workbench-change-badge'))
    // 待确认只显示静态待办图标和文字。
    assert.deepEqual(badge?.children.filter((child) => typeof child === 'string'), ['待确认任务'])
    assert.match(String(badge?.props.className), /is-action/)
    assert.match(String(badge?.props.title), /本轮迭代新增/)
    assert.match(text, /暂未生成开发任务/)
    assert.doesNotMatch(text, /接口工具/)
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0)
    assert.match(text, /分页查询文章/)
    assert.deepEqual(opened, [])
    await act(async () => mounted!.root.findAllByType(Popconfirm).find((item) => item.props.okText === '确认重新规划')!.props.onConfirm())
    for (const label of ['打开调试', '打开字段映射', 'AI调整任务', '修改', '确认并执行任务', '开发']) {
      await act(async () => { button(label).props.onClick() })
    }
    assert.deepEqual(actions, [{ ...target, action: 'regenerate', ...overview.flow.confirmation.draftIdentity },
      { ...target, action: 'confirm', ...overview.flow.confirmation.draftIdentity },
      { ...target, action: 'restart' }])
    assert.deepEqual(opened.slice(0, 3), [['debug', target], ['mapping', { ...target, label: '查询文章' }], ['confirm', target]])
    assert.ok(requests.some((value) => JSON.stringify(value).includes('pageArtifact')))
    await act(async () => mounted!.update(createElement(EndpointArtifactOverview, { ...props, runtime: { stage: 'build' } })))
    assert.equal(mounted!.root.findByProps({ 'aria-label': '从头开发当前接口' }).props.disabled, true)
    assert.equal(mounted!.root.findByProps({ 'aria-label': '修改当前接口' }).props.disabled, true)
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0)
    await act(async () => mounted!.update(createElement(EndpointArtifactOverview, { ...props, runtime: { stage: 'planning' } })))
    await act(async () => mounted!.root.findByProps({ 'aria-label': '查看生成详情' }).props.onClick())
    assert.deepEqual(opened.at(-1), ['details', target])
    for (const stage of ['build', 'unit_test', 'prerequisites'] as const) {
      await act(async () => mounted!.update(createElement(EndpointArtifactOverview, { ...props, runtime: { stage } })))
      assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0, stage)
    }
    await act(async () => mounted!.update(createElement(EndpointArtifactOverview, props)))
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0)
    // 上次随页面完成的接口按当前接口身份提交，差异只在概览展示。
    globalThis.fetch = mockStream(requests, {
      ...overview, progress: { initialDevelopmentStatus: 'completed', changeStatus: 'changed', unitTestStatus: 'skipped' },
      flow: { stage: 'completed', status: 'completed', action: 'redevelop',
        changes: [{ label: '返回字段「内容描述」更名', before: 'contentDescription', after: 'description' }] }
    })
    await act(async () => mounted!.update(createElement(EndpointArtifactOverview, { ...props, refreshKey: 'changed' })))
    const changed = JSON.stringify(mounted!.toJSON())
    assert.match(changed, /上次开发进度.*返回字段「内容描述」更名.*contentDescription.*→.*description.*开始修改.*上次开发任务/)
    assert.doesNotMatch(changed, /接口开发已完成|重新开发/)
    assert.equal(button('开始修改').findAllByProps({ role: 'img' }).length, 0)
    await act(async () => { button('开始修改').props.onClick() })
    assert.deepEqual(actions.at(-1), { ...target, action: 'redevelop' })
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restoreDom()
  }
})

test('开发阶段从接口用途和字段摘要进入完整契约，修改契约与实现分开，返回保留原概览', async () => {
  const restoreDom = installRendererDom()
  const originalFetch = globalThis.fetch
  const requests: unknown[] = []
  const opened: unknown[] = []
  let mounted: ReactTestRenderer | undefined
  try {
    globalThis.fetch = mockStream(requests)
    await act(async () => { mounted = create(createElement(EndpointArtifactOverview, {
      workspaceRoot: '/workspace', target, onAction: async () => false,
      onModify: async () => { opened.push('code') },
      onModifyContract: async (next, label) => { opened.push([next, label]) },
      onConfirmPlan: () => undefined, onDebug: () => undefined, onShowDetails: () => undefined,
      onShowFiles: () => undefined, onConfigure: () => undefined
    })) })
    /** 通过实际按钮操作下钻，检查每一步发起的请求。 */
    const click = async (label: string) => {
      const button = mounted!.root.findAllByType('button').find((item) =>
        item.children.some((child) => typeof child === 'string' ? child === label : child.children.includes(label)))!
      await act(async () => { button.props.onClick() })
    }
    const summary = mounted!.root.findByProps({ 'aria-label': '接口摘要' })
    assert.deepEqual(summary.findByType('p').children, ['查询文章列表'])
    assert.deepEqual(summary.findAllByType('span').map((node) =>
      node.children.filter((child) => typeof child === 'string').join('')).filter(Boolean),
    ['无需认证', '请求字段 1', '响应字段 1', '错误码 1'])
    assert.equal(summary.findByType('button').children[0], '查看完整 API 契约')
    assert.match(summary.findByType('button').props.className, /page-artifact-text-link/)
    const firstPage = JSON.stringify(mounted!.toJSON())
    assert.equal(firstPage.match(/查看完整 API 契约/g)?.length, 1)
    assert.doesNotMatch(firstPage, /查看 API 契约|API 功能|AI 修改契约|articleTitle|返回全部文章的编号和标题/)
    assert.equal(requests.length, 1)
    await click('查看完整 API 契约')
    assert.deepEqual((requests[1] as any).technicalPlanDocument, { action: 'read', workspaceRoot: '/workspace', confirmed: true })
    const detail = JSON.stringify(mounted!.toJSON())
    assert.match(detail, /接口概述.*无需认证.*INVALID_PAGE.*查询参数.*pageNo.*响应体.*articleTitle/)
    assert.doesNotMatch(detail, /其他分组接口|打开字段映射|开发任务|请求体/)
    assert.deepEqual(opened, [])
    await click('AI 修改契约')
    assert.deepEqual(opened, [[target, '查询文章']])
    await click('返回接口')
    assert.equal(mounted!.root.findByProps({ 'aria-label': '接口摘要' }).findByType('button').children[0], '查看完整 API 契约')
    await click('修改')
    assert.equal(opened.at(-1), 'code')
    assert.equal(requests.length, 2)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restoreDom()
  }
})

test('API 请求与右侧计划读取完整接口身份，不使用 pageId 或 checkpoint', async () => {
  const restoreDom = installRendererDom()
  const originalFetch = globalThis.fetch
  const calls: unknown[] = []
  let mounted: ReactTestRenderer | undefined
  try {
    globalThis.fetch = mockStream(calls)
    await readEndpointArtifactOverview('/workspace', target)
    await act(async () => { mounted = create(createElement(PageTaskPlanPanel, {
      workspaceRoot: '/workspace', pageId: target.endpointId, apiContractId: target.apiContractId, label: '查询文章',
      onAction: async () => true
    })) })
    for (const call of calls) assert.deepEqual(call, { pageArtifact: { action: 'get', workspaceRoot: '/workspace', ...target } })
    const props = buildWorkflowForwardedProps({ editorMode: 'backend', pageDevelopment: { ...target, action: 'confirm' } })
    assert.deepEqual(props.pageDevelopment, { ...target, action: 'confirm' })
    assert.equal(props.resumeReference, undefined)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restoreDom()
  }
})

test('调整任务直接从输入框提交最新草稿版本，重读后反馈结果并继续修改', async () => {
  const restore = installRendererDom()
  const original = globalThis.fetch
  let mounted: ReactTestRenderer | undefined
  const draftIdentity = { planningRunId: 'new-plan', draftDigest: 'new-digest' }
  const taskPlan = {
    reviewTasks: [{ id: 'query', title: '查询文章', status: 'pending', description: '分页查询' }],
    revision: { message: '补充空结果提示', changed: ['query'], addedSteps: [{ taskId: 'query', text: '空状态' }], removedSteps: [] }
  }
  const actions: PageDevelopmentRequest[] = []
  try {
    globalThis.fetch = mockStream([], { ...overview, flow: { ...overview.flow, confirmation: { draftIdentity, taskPlan } } })
    await act(async () => { mounted = create(createElement(PageTaskPlanPanel, {
      workspaceRoot: '/workspace', pageId: target.endpointId, apiContractId: target.apiContractId, label: '查询文章',
      onAction: async (request: PageDevelopmentRequest) => {
        actions.push(request)
        globalThis.fetch = mockStream([], { ...overview, flow: { ...overview.flow, confirmation: {
          draftIdentity: { planningRunId: 'next', draftDigest: 'next-digest' },
          taskPlan: { ...taskPlan, revision: { ...taskPlan.revision, message: '已增加分页' } }
        } } })
        return true
      },
    })) })
    const text = JSON.stringify(mounted!.toJSON())
    assert.match(text, /补充空结果提示/)
    assert.match(text, /已修改/)
    assert.doesNotMatch(text, /修改任务计划|确认并执行任务|本次开发目标与范围|任务计划待确认/)
    assert.deepEqual(actions, [])
    /** 直接在常驻输入框修改，不能打开弹窗或发起确认。 */
    const send = async (value: string) => {
      await act(async () => mounted!.root.findByType(Input.TextArea).props.onChange({ target: { value } }))
      await act(async () => mounted!.root.findByProps({ 'aria-label': '发送' }).props.onClick())
    }
    await send('添加分页')
    const request = { ...target, ...draftIdentity, action: 'revise' as const, revisionInstruction: '添加分页' }
    assert.deepEqual(actions, [request])
    assert.match(JSON.stringify(mounted!.toJSON()), /已增加分页/)
    await send('补充验收')
    assert.deepEqual(actions[1], { ...request, planningRunId: 'next', draftDigest: 'next-digest', revisionInstruction: '补充验收' })
    assert.match(JSON.stringify(mounted!.toJSON()), /尚未读取到新的待确认计划/)
    assert.equal(mounted!.root.findByType(Input.TextArea).props.value, '补充验收')
    assert.deepEqual(buildWorkflowForwardedProps({ pageDevelopment: request }).pageDevelopment, request)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = original
    restore()
  }
})

test('任务对话自动识别意图，仅明确修改时提交当前草稿', async () => {
  const restore = installRendererDom()
  const original = globalThis.fetch
  let mounted: ReactTestRenderer | undefined
  const actions: unknown[] = []
  const calls: unknown[] = []
  const next = { planningRunId: 'new-run', draftDigest: 'new-version' }
  try {
    globalThis.fetch = mockStream(calls)
    await act(async () => { mounted = create(createElement(PageTaskPlanPanel, {
      workspaceRoot: '/workspace', pageId: target.endpointId, apiContractId: target.apiContractId, label: '查询文章',
      onAction: async (request) => {
        actions.push(request)
        globalThis.fetch = mockStream(calls, { ...overview, flow: { ...overview.flow,
          confirmation: { ...overview.flow.confirmation, draftIdentity: next } } })
        return true
      },
    })) })
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /放弃当前规划|只读提问|修改任务/)
    const send = async (value: string, decision: unknown) => {
      globalThis.fetch = mockStream(calls, overview, decision)
      await act(async () => mounted!.root.findByType(Input.TextArea).props.onChange({ target: { value } }))
      await act(async () => mounted!.root.findByProps({ 'aria-label': '发送' }).props.onClick())
    }
    await send('任务1做什么？', { intent: 'reply', message: '查询文章列表。' })
    await send('感觉有点复杂', { intent: 'clarify', message: '需要修改哪一项？' })
    await send('开始执行', { intent: 'unsupported', message: '请在主流程确认。' })
    const { pageArtifact } = calls[2] as { pageArtifact: { action: string; history: unknown } }
    assert.equal(pageArtifact.action, 'plan_message')
    assert.deepEqual(pageArtifact.history, [{ user: '任务1做什么？', assistant: '查询文章列表。' }])
    assert.deepEqual(actions, [])
    const revisionInstruction = '给任务1补充分页验收'
    await send('请补充分页验收', { intent: 'revise', revisionInstruction })
    assert.deepEqual(actions, [{ ...target, ...overview.flow.confirmation.draftIdentity, action: 'revise', revisionInstruction }])
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = original
    restore()
  }
})

test('接口运行与原生门禁按分组隔离，同名接口及页面不能借用', () => {
  const workflow: WorkflowRunPayload = { runId: 'run', threadId: 'thread', events: [], summary: { status: 'requires_user_input' }, state: {
    clarification: { mode: 'unit_test_confirmation' }
  } }
  const selected = { type: 'endpoint' as const, ...target, label: '查询文章' }
  assert.equal(pageUnitTestConfirmationWorkflow(workflow, selected, '', target), workflow)
  assert.equal(pageUnitTestConfirmationWorkflow(workflow, selected, '', { ...target, apiContractId: 'other' }), undefined)
  assert.equal(pageUnitTestConfirmationWorkflow(workflow, selected, target.endpointId), undefined)
  const entries = [{ identity: { key: 'key', sessionId: 'session', workflowId: 'workflow', threadId: 'thread',
    workbenchPhase: 'development' as const, editorMode: 'backend' as const, workspaceRoot: '/workspace', developmentTarget: selected },
    status: 'running' as const, conversation: false, phase: 'build' }]
  assert.equal(pageDevelopmentPresentation(entries, '/workspace', '', () => [], target).runtime?.stage, 'build')
  const other = pageDevelopmentPresentation(entries, '/workspace', '', () => [], { ...target, apiContractId: 'other' })
  assert.ok(other.disabledReason)
  assert.equal(other.runtime, undefined)
  assert.equal(other.executionIdentity, undefined)
  assert.deepEqual(other.outlineExecution?.target, target)
  assert.equal(other.outlineExecution?.runtime.stage, 'build')
})
