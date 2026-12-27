import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { installRendererDom } from './rendererDomHarness'
import { beginDevelopmentProcess, developmentProcessSnapshot, endDevelopmentProcess,
  receiveDevelopmentProcess, type DevelopmentProcessTarget } from '../src/renderer/src/service/developmentProcess'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import { AgUiChatSession } from '../src/renderer/src/service/agUiAgent'
import { normalizePersistentSessionMessage } from '../src/main/sessionMessageNormalization'

const target: DevelopmentProcessTarget = { workspaceRoot: '/workspace', type: 'page', targetId: 'orders' }

test('功能验收按真实事件更新，筛选不改变总数，问题可展开且结束后按报告核对', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const runId = 'verify-page'
  const node = 'feature_verification'
  const rows = [
    { id: 'sort.order', title: '倒序显示订单', status: 'passed' as const, detail: '已按时间倒序', evidence: [] },
    { id: 'home.return', title: '返回列表', status: 'failed' as const, detail: '按钮未绑定事件',
      guidance: { title: '修复返回操作', items: [{ label: '建议', text: '绑定返回列表事件' }] },
      evidence: [
        { path: 'frontend/src/Home.tsx', start: 1, end: 2, sha256: 'a'.repeat(64) },
        { path: 'frontend/src/Home.tsx', start: 9, end: 9, sha256: 'a'.repeat(64) }
      ] },
    { id: 'items.price', title: '点击重置后，显示默认价格区间。', status: 'review' as const,
      detail: '需要验证组件默认值', evidence: [] }
  ]
  const report = { id: 'report-id', pageId: 'orders', rows, elapsedMs: 18000, reviewed: false, error: '' }
  let confirmed = ''
  let reruns = 0
  const element = createElement(PageDevelopmentFlow, {
    processTarget: target, flow: { stage: node, status: 'blocked', action: 'verify', verification: report },
    onAction: () => { reruns++ }, onReviewVerification: (id) => { confirmed = id }
  })
  beginDevelopmentProcess(runId, target.workspaceRoot)
  try {
    await act(async () => { mounted = create(element) })
    await act(async () => receiveDevelopmentProcess(runId, frame(runId, node, {
      rows: [...rows, { id: 'reset.input', title: '重置输入', status: 'running', detail: '正在核对输入框', evidence: [] },
        { id: 'search.find', title: '查询订单', status: 'pending', detail: '', evidence: [] }]
    })))
    const list = mounted!.root.findByProps({ 'aria-label': '功能验收清单' })
    assert.equal(list.findByType('progress').props.value, 3)
    assert.equal(list.findByType('progress').props.max, 5)
    assert.match(JSON.stringify(mounted!.toJSON()), /正在核对输入框/)
    assert.match(JSON.stringify(mounted!.toJSON()), /按钮未绑定事件/)
    assert.match(JSON.stringify(mounted!.toJSON()), /修复返回操作.*绑定返回列表事件/)
    assert.match(JSON.stringify(mounted!.toJSON()), /需要验证组件默认值/)
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /使用测试数据，点击重置|建议验证方式|本次验收未生成该项建议/)
    // 文件默认折叠，按路径去重计数，展开后每个行号可独立查看。
    const evidence = list.findAllByType('button').find((button) => button.children.includes('查看 AI 核查依据（'))
    assert.ok(evidence)
    assert.equal(evidence.props['aria-expanded'], false)
    assert.ok(evidence.children.includes('1'))
    assert.equal(list.findAllByProps({ 'aria-label': '查看代码 frontend/src/Home.tsx L9' }).length, 0)
    await act(async () => evidence.props.onClick())
    assert.equal(list.findAllByType('span').filter((span) => span.children.includes('frontend/src/Home.tsx')).length, 1)
    assert.ok(list.findByProps({ 'aria-label': '查看代码 frontend/src/Home.tsx L1–2' }))
    assert.ok(list.findByProps({ 'aria-label': '查看代码 frontend/src/Home.tsx L9' }))
    assert.equal(list.findAllByType('footer').length, 0)
    await act(async () => list.findByType('input').props.onChange({ target: { checked: true } }))
    assert.equal(list.findAllByType('li').length, 2)
    assert.equal(list.findByType('progress').props.max, 5)
    await act(async () => receiveDevelopmentProcess(runId, frame(runId, node, {
      repairRound: 1, rows: [rows[0], { ...rows[1], status: 'repairing' }, rows[2]]
    })))
    assert.equal(list.findAllByType('li').length, 2)
    assert.match(JSON.stringify(mounted!.toJSON()), /第 1 轮自动修复/)
    assert.match(JSON.stringify(mounted!.toJSON()), /修复中/)
    assert.equal(list.findAllByType('footer').length, 0)
    await act(async () => list.findByType('input').props.onChange({ target: { checked: false } }))
    await act(async () => receiveDevelopmentProcess(runId, frame(runId, node, {
      repairRound: 2, rows: rows.map((row) => ({ ...row, status: 'rechecking' }))
    })))
    assert.match(JSON.stringify(mounted!.toJSON()), /第 2 轮整页复验/)
    assert.match(JSON.stringify(mounted!.toJSON()), /复验中/)
    assert.equal(list.findByType('progress').props.value, 0)
    assert.equal(list.findAllByType('li').length, 3)
    await act(async () => receiveDevelopmentProcess(runId, frame(runId, node, { status: 'cleared' })))
    assert.equal(developmentProcessSnapshot(target), undefined)
    assert.match(JSON.stringify(mounted!.toJSON()), /00:18/)
    assert.match(JSON.stringify(mounted!.toJSON()), /本次验收未生成该项建议/)
    const actions = mounted!.root.findByType('footer').findAllByType('button')
    const rerun = actions.find((button) =>
      button.findAllByType('span').some((span) => span.children.includes('重新验收')))
    assert.ok(rerun)
    await act(async () => rerun.props.onClick({}))
    assert.equal(reruns, 1)
    assert.equal(confirmed, '')
    const review = actions.find((button) =>
      button.findAllByType('span').some((span) => span.children.includes('已知晓，继续单元测试')))
    assert.ok(review)
    await act(async () => review.props.onClick({}))
    assert.equal(confirmed, report.id)
    assert.equal(reruns, 1)
  } finally {
    await act(async () => { endDevelopmentProcess(runId); mounted?.unmount() })
    restore()
  }
})

test('需求冲突和单测建议独立展示，均保留人工核对', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const rows = [
    { id: 'scope', title: '仅看本人记录', status: 'conflict' as const, detail: '未定义身份来源', evidence: [],
      guidance: { title: '谁会使用？', items: [{ label: '多人共用', text: '明确身份来源' }] } },
    { id: 'sort', title: '排序', status: 'review' as const, detail: '需运行', unitAssertion: '同日后录入排在前面', evidence: [] }
  ]
  try {
    await act(async () => { mounted = create(createElement(PageDevelopmentFlow, {
      processTarget: target, flow: { stage: 'feature_verification', status: 'blocked', action: 'verify',
        verification: { id: 'report', pageId: 'orders', rows, reviewed: false, elapsedMs: 10, error: '' } }
    })) })
    const list = mounted!.root.findByProps({ 'aria-label': '功能验收清单' })
    await act(async () => list.findByType('input').props.onChange({ target: { checked: true } }))
    assert.equal(list.findAllByType('li').length, 2)
    assert.equal(list.findByType('progress').props.value, 2)
    const html = JSON.stringify(mounted!.toJSON())
    assert.match(html, /待确认.*为什么需要确认.*question-circle.*未定义身份来源.*谁会使用？.*多人共用.*明确身份来源/)
    assert.match(html, /为什么需要验证.*question-circle.*需运行.*建议单测验证.*同日后录入排在前面/)
    assert.doesNotMatch(html, /查看 AI 核查依据/)
    const summary = list.findByType('footer')
    assert.equal(summary.findByProps({ 'data-status': 'review' }).children.join(''), '1 项待验证')
    assert.equal(summary.findByProps({ 'data-status': 'conflict' }).children.join(''), '1 项待确认')
    assert.equal(summary.findAllByProps({ 'data-status': 'failed' }).length, 0)
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})

test('验收清单超过 200 条仍完整保留，重复序号不能覆盖清单', () => {
  const id = 'large-verification'
  beginDevelopmentProcess(id, target.workspaceRoot)
  try {
    const rows = Array.from({ length: 205 }, (_, n) =>
      ({ id: String(n), title: '验收原文', status: 'pending', evidence: [] }))
    receiveDevelopmentProcess(id, frame(id, 'feature_verification', { rows, repairRound: 4 }))
    assert.equal(developmentProcessSnapshot(target)?.verification?.repairRound, 4)
    receiveDevelopmentProcess(id, frame(id, 'feature_verification', { rows: [rows[0], rows[0]] }))
    assert.equal(developmentProcessSnapshot(target)?.verification?.rows.length, 205)
  } finally {
    endDevelopmentProcess(id)
  }
})

/** 构造当前协议现场，便于验证节点边界、身份和迟到帧的真实处理。 */
function frame(runId: string, nodeName = 'prepare_build_tasks', overrides: Record<string, unknown> = {}) {
  return { runId, nodeName, attempt: 1, status: 'running',
    scope: { type: 'page', targetId: 'orders' }, message: '正在生成订单任务', summary: '已生成 2 项候选任务',
    rows: [{ id: 'orders', title: '订单页面', status: 'generating', detail: '已生成 2 项候选任务' }], ...overrides }
}

test('仅真实请求可创建现场，待确认后清空且拒收迟到帧，下一轮重新开始', () => {
  const runId = 'process-boundary'
  receiveDevelopmentProcess(runId, frame(runId))
  assert.equal(developmentProcessSnapshot(target), undefined)
  beginDevelopmentProcess(runId, target.workspaceRoot)
  try {
    receiveDevelopmentProcess(runId, frame(runId))
    assert.equal(developmentProcessSnapshot(target)?.stage, 'planning')
    receiveDevelopmentProcess(runId, frame(runId, 'prepare_build_tasks', { status: 'cleared' }))
    receiveDevelopmentProcess(runId, frame(runId))
    assert.equal(developmentProcessSnapshot(target), undefined)
    receiveDevelopmentProcess(runId, frame(runId, 'prepare_build_tasks', { attempt: 2 }))
    assert.equal(developmentProcessSnapshot(target)?.attempt, 2)
    assert.equal(developmentProcessSnapshot(target)?.recent.length, 2)
    receiveDevelopmentProcess(runId, frame(runId, 'prepare_build_tasks', { attempt: 1, status: 'cleared' }))
    assert.equal(developmentProcessSnapshot(target)?.attempt, 2)
  } finally { endDevelopmentProcess(runId) }
  assert.equal(developmentProcessSnapshot(target), undefined)
})

test('工程和完整接口身份隔离，节点切换丢弃旧记录，旧运行收尾不会清掉新现场', () => {
  beginDevelopmentProcess('old', target.workspaceRoot)
  beginDevelopmentProcess('other-workspace', '/other')
  beginDevelopmentProcess('new', target.workspaceRoot)
  const endpoint: DevelopmentProcessTarget = { ...target, type: 'endpoint', apiContractId: 'orders-api', targetId: 'get' }
  try {
    receiveDevelopmentProcess('old', frame('old'))
    receiveDevelopmentProcess('other-workspace', frame('other-workspace'))
    assert.equal(developmentProcessSnapshot({ ...target, workspaceRoot: '/other' })?.runId, 'other-workspace')
    receiveDevelopmentProcess('new', frame('new', 'build', { message: '正在修改页面',
      scope: { type: 'endpoint', targetId: 'get', apiContractId: 'orders-api' } }))
    assert.equal(developmentProcessSnapshot(endpoint)?.stage, 'build')
    assert.equal(developmentProcessSnapshot({ ...endpoint, apiContractId: 'other-api' }), undefined)
    receiveDevelopmentProcess('new', frame('new', 'build'))
    receiveDevelopmentProcess('old', frame('old', 'build', { message: '旧请求迟到动作' }))
    assert.equal(developmentProcessSnapshot(endpoint), undefined)
    assert.equal(developmentProcessSnapshot(target)?.recent.length, 2)
    assert.equal(developmentProcessSnapshot(target)?.runId, 'new')
    endDevelopmentProcess('old')
    assert.equal(developmentProcessSnapshot(target)?.runId, 'new')
    for (let index = 0; index < 100; index++)
      receiveDevelopmentProcess('new', frame('new', 'build', { message: `实际动作 ${index}` }))
    assert.equal(developmentProcessSnapshot(target)?.recent.length, 60)
  } finally {
    for (const id of ['old', 'new', 'other-workspace']) endDevelopmentProcess(id)
  }
})

test('过程在页面六步条下实时显示，节点返回后卸载，确认操作仍保留', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const runId = 'render-process'
  beginDevelopmentProcess(runId, target.workspaceRoot)
  try {
    await act(async () => { mounted = create(createElement(PageDevelopmentFlow, {
      flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' },
      processTarget: target, onAction: () => undefined
    })) })
    await act(async () => receiveDevelopmentProcess(runId, frame(runId)))
    assert.match(JSON.stringify(mounted!.toJSON()), /正在生成订单任务/)
    assert.equal(mounted!.root.findByProps({ 'aria-label': '当前开发过程' }).type, 'section')
    assert.equal(mounted!.root.findAllByType('ol')[0].findAllByType('li').length, 6)
    await act(async () => receiveDevelopmentProcess(runId, frame(runId, 'prepare_build_tasks', { status: 'cleared' })))
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '当前开发过程' }).length, 0)
    assert.match(JSON.stringify(mounted!.toJSON()), /任务已生成，等待确认/)
  } finally {
    await act(async () => { endDevelopmentProcess(runId); mounted?.unmount() })
    restore()
  }
})

test('构建现场列全本轮任务，并按右侧规则区分前后端及保留独立状态', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const runId = 'render-build-groups'
  beginDevelopmentProcess(runId, target.workspaceRoot)
  try {
    receiveDevelopmentProcess(runId, frame(runId, 'build', { rows: [
      { id: 'client', title: '实现列表客户端', owner: 'frontend', status: 'running',
        detail: '工具操作失败：删除文件：/frontend/src/apis/recordsApi.ts', path: '/frontend/src/apis/recordsApi.ts' },
      { id: 'page', title: '实现查询页面', unit_id: 'page:orders', status: 'pending' },
      { id: 'api', title: '实现查询接口', owner: 'data_source', status: 'already_satisfied',
        detail: '已完成浏览目录：/backend', path: '/backend' },
      { id: 'db', title: '准备数据库', unit_id: 'backend:database', status: 'failed', detail: '读取失败', path: '/backend/db' },
      { id: 'other', title: '补充说明', status: 'skipped', path: '/docs' }
    ] }))
    await act(async () => { mounted = create(createElement(PageDevelopmentFlow, {
      flow: { stage: 'build', status: 'ready', action: 'continue_build' },
      processTarget: target, onAction: () => undefined
    })) })
    const process = mounted!.root.findByProps({ 'aria-label': '当前开发过程' })
    const groups = process.findAllByType('h4')
    assert.deepEqual(groups.map((heading) => heading.children[0]), ['前端任务', '后端任务', '其他任务'])
    const lists = process.findAllByType('ul')
    assert.deepEqual(lists.map((list) => list.findAllByType('li').length), [2, 2, 1])
    // 前后端都只展示一行操作，缺少说明时保留路径。
    const operations = lists.flatMap((list) => list.findAllByType('p'))
    assert.deepEqual(operations.map((node) => node.children.join('')), [
      '工具操作失败：删除文件：/frontend/src/apis/recordsApi.ts', '已完成浏览目录：/backend', '读取失败 · /backend/db', '/docs'
    ])
    assert.equal(lists.flatMap((list) => list.findAllByType('code')).length, 0)
    assert.deepEqual(lists.flatMap((list) => list.findAllByType('small').map((status) => status.children[0])),
      ['执行中', '待执行', '已满足', '失败', '已跳过'])
    await act(async () => receiveDevelopmentProcess(runId, frame(runId, 'build', { status: 'cleared' })))
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '当前开发过程' }).length, 0)
  } finally {
    await act(async () => { endDevelopmentProcess(runId); mounted?.unmount() })
    restore()
  }
})

test('停止按钮仅在下方执行过程显示，携带当前 Run 并等待停止回执', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  let resolveStop!: (stopped: boolean) => void
  const calls: Array<string | undefined> = []
  const props = {
    flow: { stage: 'build', status: 'paused', action: 'continue_build' } as const,
    processTarget: target,
    onAction: () => undefined,
    onStop: (runId?: string) => {
      calls.push(runId)
      return new Promise<boolean>((resolve) => { resolveStop = resolve })
    }
  }
  try {
    await act(async () => { mounted = create(createElement(PageDevelopmentFlow, props)) })
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /停止执行/)
    await act(async () => mounted!.update(createElement(PageDevelopmentFlow, {
      ...props, runtime: { stage: 'build', runId: 'current-build' }
    })))
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /停止执行/)
    beginDevelopmentProcess('current-build', target.workspaceRoot)
    await act(async () => receiveDevelopmentProcess('current-build', frame('current-build', 'build')))
    assert.equal(mounted!.root.findAllByType('button').filter((item) =>
      String(item.props.className).includes('page-development-stop')).length, 1)
    assert.equal(mounted!.root.findAllByType('header')[0].findAllByType('button').length, 0)
    const button = mounted!.root.findAllByType('button').find((item) => String(item.props.className).includes('page-development-stop'))!
    assert.match(button.props.className, /ant-btn-text/)
    await act(async () => { button.props.onClick(); button.props.onClick() })
    assert.deepEqual(calls, ['current-build'])
    assert.equal(button.props.disabled, true)
    assert.match(JSON.stringify(mounted!.toJSON()), /正在停止/)
    await act(async () => resolveStop(false))
    assert.match(JSON.stringify(mounted!.toJSON()), /尚未确认任务停止/)
    assert.equal(button.props.disabled, false)
    await act(async () => button.props.onClick())
    await act(async () => {
      resolveStop(true)
      endDevelopmentProcess('current-build')
      mounted!.update(createElement(PageDevelopmentFlow, props))
    })
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /停止执行/)
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /正在停止/)
  } finally {
    await act(async () => { endDevelopmentProcess('current-build'); mounted?.unmount() })
    restore()
  }
})

test('官方 SDK 将临时事件分流到内存，等待确认后不进入返回值或聊天保存', async () => {
  const restore = installRendererDom()
  const original = globalThis.fetch
  let sawLive = false
  try {
    globalThis.fetch = async (_url, init) => {
      const request = JSON.parse(String(init?.body)) as { runId: string; threadId: string }
      const encoder = new TextEncoder()
      return new Response(new ReadableStream({
        async start(controller) {
          /** 按官方 AG-UI SSE 合同发送测试帧，并为 SDK 回调留出处理时序。 */
          const send = (event: unknown): void => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
          send({ type: 'RUN_STARTED', runId: request.runId, threadId: request.threadId })
          send({ type: 'CUSTOM', name: 'development-process', value: frame(request.runId) })
          await new Promise((resolve) => setTimeout(resolve, 20))
          sawLive = developmentProcessSnapshot(target)?.runId === request.runId
          send({ type: 'CUSTOM', name: 'development-process', value: frame(request.runId, 'prepare_build_tasks', { status: 'cleared' }) })
          send({ type: 'RUN_FINISHED', runId: request.runId, threadId: request.threadId })
          controller.close()
        }
      }), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    const result = await new AgUiChatSession('temporary-thread').sendMessage('生成任务', {
      workspaceRoot: target.workspaceRoot, editorMode: 'frontend', pageDevelopment: { pageId: 'orders', action: 'generate' }
    })
    assert.equal(sawLive, true)
    assert.equal(result.processSteps.length, 0)
    assert.doesNotMatch(JSON.stringify(result), /候选任务|正在生成订单任务/)
    assert.equal(developmentProcessSnapshot(target), undefined)
  } finally { globalThis.fetch = original; restore() }
})

test('保存任务结果时排除生成现场和工具活动，但保留任务状态', () => {
  const saved = normalizePersistentSessionMessage({ id: 1, role: 'assistant', content: '', processSteps: [
    { id: 'planning', kind: 'workflow', status: 'completed', nodeName: 'prepare_build_tasks',
      dagGeneration: { units: [{ id: 'unit', status: 'generating' }] } },
    { id: 'build', kind: 'workflow', status: 'completed', nodeName: 'build', buildExecutionSlice: {
      tasks: [{ id: 'task', status: 'completed', activeToolActivity: { message: 'temporary-file-operation' } }]
    } }
  ] })
  assert.doesNotMatch(JSON.stringify(saved), /dagGeneration|activeToolActivity|temporary-file-operation/)
  assert.match(JSON.stringify(saved), /completed/)
})

test('失败回执或提前断流都会清空 SDK 请求内的过程，不能依赖正常完成事件', async () => {
  const restore = installRendererDom()
  const original = globalThis.fetch
  try {
    for (const failedEvent of [true, false]) {
      let sawLive = false
      globalThis.fetch = async (_url, init) => {
        const request = JSON.parse(String(init?.body)) as { runId: string; threadId: string }
        const encoder = new TextEncoder()
        return new Response(new ReadableStream({
          async start(controller) {
            /** 保留一帧在途现场，然后分别模拟业务失败与没有完成标记的断流。 */
            const send = (event: unknown): void => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
            send({ type: 'RUN_STARTED', runId: request.runId, threadId: request.threadId })
            send({ type: 'CUSTOM', name: 'development-process', value: frame(request.runId, 'build') })
            await new Promise((resolve) => setTimeout(resolve, 20))
            sawLive = Boolean(developmentProcessSnapshot(target))
            if (failedEvent) send({ type: 'RUN_ERROR', message: '执行失败' })
            controller.close()
          }
        }), { headers: { 'Content-Type': 'text/event-stream' } })
      }
      await assert.rejects(new AgUiChatSession().sendMessage('开发', {
        workspaceRoot: target.workspaceRoot, editorMode: 'frontend',
        pageDevelopment: { pageId: 'orders', action: 'continue_build' }
      }))
      assert.equal(sawLive, true)
      assert.equal(developmentProcessSnapshot(target), undefined)
    }
  } finally { globalThis.fetch = original; restore() }
})

test('详细设计和 DAG 共用现场，阶段切换拒绝迟到设计帧，取消清理现场', () => {
  const id = 'design-to-dag'
  beginDevelopmentProcess(id, target.workspaceRoot)
  const design = frame(id, 'prepare_build_tasks', { planningPhase: 'frontend_design',
    message: '等待模型响应', summary: '累计耗时 1 秒 · 已接收正文 0 字符 · DAG 尚未开始',
    rows: [{ id: 'design', title: '详细设计生成', status: 'running', detail: '等待模型响应' }] })
  receiveDevelopmentProcess(id, design)
  assert.equal(developmentProcessSnapshot(target)?.planningPhase, 'frontend_design')
  receiveDevelopmentProcess(id, { ...design, message: '正在生成', rows: [
    { id: 'design', title: '详细设计生成', status: 'running', detail: '正文 50 字符' }] })
  assert.match(developmentProcessSnapshot(target)!.rows[0].detail, /50/)
  receiveDevelopmentProcess(id, frame(id, 'prepare_build_tasks', { planningPhase: 'dag',
    rows: [{ id: 'page:orders', title: '订单', status: 'generating' }] }))
  receiveDevelopmentProcess(id, design)
  assert.equal(developmentProcessSnapshot(target)?.planningPhase, 'dag')
  assert.equal(developmentProcessSnapshot(target)?.rows[0].id, 'page:orders')
  endDevelopmentProcess(id)
  receiveDevelopmentProcess(id, design)
  assert.equal(developmentProcessSnapshot(target), undefined)
})

test('详细设计四步和失败原因在原进度组件渲染，成功切换沿用同一面板', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const id = 'render-design-progress'
  beginDevelopmentProcess(id, target.workspaceRoot)
  try {
    await act(async () => { mounted = create(createElement(PageDevelopmentFlow, {
      processTarget: target, flow: { stage: 'planning', status: 'running' }
    })) })
    await act(async () => receiveDevelopmentProcess(id, frame(id, 'prepare_build_tasks', {
      planningPhase: 'frontend_design', message: '执行失败',
      summary: '累计耗时 12 秒 · 已接收正文 320 字符 · 设计重试 3 次 · DAG 尚未开始',
      rows: ['上下文准备', '详细设计生成', '详细设计校验', '设计草稿保存'].map((title, index) => ({
        id: `design-${index}`, title, status: index === 2 ? 'failed' : index < 2 ? 'completed' : 'pending',
        detail: index === 2 ? '缺少 Files 章节' : ''
      }))
    })))
    const rendered = JSON.stringify(mounted!.toJSON())
    for (const title of ['上下文准备', '详细设计生成', '详细设计校验', '设计草稿保存', '缺少 Files 章节', 'DAG 尚未开始'])
      assert.ok(rendered.includes(title))
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '当前开发过程' }).length, 1)
    await act(async () => receiveDevelopmentProcess(id, frame(id, 'prepare_build_tasks', {
      planningPhase: 'dag', message: '正在生成页面任务', rows: [{ id: 'orders', title: '订单页面任务', status: 'generating' }]
    })))
    assert.match(JSON.stringify(mounted!.toJSON()), /订单页面任务/)
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '当前开发过程' }).length, 1)
  } finally {
    await act(async () => { endDevelopmentProcess(id); mounted?.unmount() })
    restore()
  }
})
