import { emptyPageDetails } from './pageArtifactFixtures'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { WorkbenchChangeBadge } from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/WorkbenchChangeBadge'
import { workbenchArtifactBadge } from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/workbenchArtifactBadge'
import ApiOutlineGroup from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/ApiOutlineGroup'
import { apiEndpointSelectionKey } from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/outlineUtils'
import OutlineArtifact, { outlineArtifact } from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/OutlineArtifact'
import { OutlineArtifactCard } from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/OutlineArtifactTooltip'
import DevelopmentArtifactsPanel from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel'
import { usePageDesign } from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/usePageDesign'
import { installRendererDom } from './rendererDomHarness'
import type { ComponentProps } from 'react'
import { developmentTargetKey, type PageArtifactOverview } from '../src/renderer/src/service/pageArtifacts'

const completed = { initialDevelopmentStatus: 'completed', changeStatus: 'unchanged',
  prerequisiteStatus: 'passed', unitTestStatus: 'skipped' } as const

// 同一页面从新增到运行、等待、失败和完成始终只有一个主标签。
test('只有本次执行中的状态转圈，待处理、失败和迭代变化分别使用静态图标', () => {
  const cases: [ComponentProps<typeof WorkbenchChangeBadge>, string, string, string?][] = [
    [{ status: 'added' }, '新增', 'added', 'plus'],
    [{ status: 'modified' }, '有变更', 'modified', 'edit'],
    [{ status: 'deleted', runtime: { stage: 'build' } }, '待删除', 'deleted', 'minus'],
    [{ status: 'unchanged' }, '未变更', 'unchanged'],
    [{ progress: { initialDevelopmentStatus: 'skipped' } }, '已跳过', 'unchanged'],
    [{ runtime: { stage: 'prerequisites' } }, '正在检查', 'active', 'loading'],
    [{ runtime: { stage: 'planning' } }, '正在生成', 'active', 'loading'],
    [{ runtime: { stage: 'planning', planConfirmation: 'pending' } }, '正在提交', 'active', 'loading'],
    [{ runtime: { stage: 'build' } }, '正在开发', 'active', 'loading'],
    [{ runtime: { stage: 'feature_verification' } }, '正在验收', 'active', 'loading'],
    [{ runtime: { stage: 'unit_test' } }, '正在测试', 'active', 'loading'],
    [{ progress: completed, runtime: { stage: 'completed' } }, '已完成', 'completed', 'check'],
    [{ flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' } }, '待确认任务', 'action', 'clock-circle'],
    [{ flow: { stage: 'unit_test', status: 'failed', action: 'unit_test' } }, '单测未通过', 'failed', 'exclamation-circle']
  ]
  for (const [props, label, tone, icon] of cases) {
    const html = renderToStaticMarkup(createElement(WorkbenchChangeBadge, props))
    assert.equal(html.match(/workbench-change-badge/g)?.length, 1)
    assert.ok(html.includes('is-' + tone) && html.includes('>' + label + '<'), label)
    assert.equal(html.includes('anticon-spin'), tone === 'active', label)
    if (icon) {
      assert.ok(html.includes('anticon-' + icon), label)
      assert.match(html, /aria-hidden="true"/)
    } else assert.doesNotMatch(html, /anticon/)
  }
})

// 当前步骤和实际操作共同决定是否等待用户，不能把排队、已完成或旧记录当作运行。
test('等待操作和执行错误分色，旧变更不会覆盖当前步骤失败', () => {
  const cases: [ComponentProps<typeof WorkbenchChangeBadge>, string][] = [
    [{ progress: { ...completed, prerequisiteStatus: 'blocked' } }, 'action'],
    [{ progress: { ...completed, prerequisiteStatus: 'failed' } }, 'failed'],
    [{ progress: { ...completed, unitTestStatus: 'failed' } }, 'failed'],
    [{ progress: { ...completed, changeStatus: 'unavailable' } }, 'action'],
    [{ progress: { ...completed, changeStatus: 'changed' } }, 'action'],
    [{ flow: { stage: 'planning', status: 'needs_regeneration', action: 'regenerate' } }, 'action'],
    [{ flow: { stage: 'build', status: 'invalid_plan', action: 'redevelop' } }, 'action'],
    [{ flow: { stage: 'build', status: 'paused', action: 'continue_build' } }, 'action'],
    [{ flow: { stage: 'build', status: 'failed', action: 'continue_build' } }, 'failed'],
    [{ flow: { stage: 'feature_verification', status: 'blocked', action: 'verify' } }, 'action'],
    [{ flow: { stage: 'feature_verification', status: 'failed', action: 'verify' } }, 'failed'],
    [{ flow: { stage: 'unit_test', status: 'pending', action: 'unit_test' } }, 'action'],
    [{ flow: { stage: 'unit_test', status: 'pending', action: null } }, 'added'],
    [{ progress: { ...completed, changeStatus: 'changed' },
      flow: { stage: 'planning', status: 'failed', action: 'generate' } }, 'failed']
  ]
  for (const [input, tone] of cases)
    assert.equal(workbenchArtifactBadge({ status: 'added', ...input })?.tone, tone, JSON.stringify(input))
})

test('当前要求完成后，新增和修改均显示已完成；没有开发事实才回退迭代标签', () => {
  for (const status of ['added', 'modified', 'unchanged'] as const) {
    assert.equal(workbenchArtifactBadge({ status, progress: completed })?.label, '已完成')
    assert.equal(workbenchArtifactBadge({ status, progress: completed,
      flow: { stage: 'completed', status: 'completed', action: null } })?.label, '已完成')
  }
  for (const [status, label] of [['added', '新增'], ['modified', '有变更'], ['unchanged', '未变更']] as const)
    assert.equal(workbenchArtifactBadge({ status, progress: { initialDevelopmentStatus: 'pending' } })?.label, label)
  assert.equal(workbenchArtifactBadge({})?.label, undefined)
})

test('当前缺项和实际运行优先，旧首次完成及已完成流程不能掩盖新变更', () => {
  assert.equal(workbenchArtifactBadge({ status: 'added', progress: { ...completed, prerequisiteStatus: 'blocked' } })?.label, '映射待处理')
  assert.equal(workbenchArtifactBadge({ status: 'added', progress: completed,
    flow: { stage: 'prerequisites', status: 'blocked', action: 'generate' } })?.label, '映射待处理')
  assert.equal(workbenchArtifactBadge({ status: 'added', progress: { ...completed, changeStatus: 'changed' },
    flow: { stage: 'completed', status: 'completed', action: 'redevelop' } })?.label, '待修改')
  assert.equal(workbenchArtifactBadge({ status: 'modified', progress: completed,
    flow: { stage: 'planning', status: 'needs_regeneration', action: 'redevelop' } })?.label, '需重新开发')
  assert.equal(workbenchArtifactBadge({ status: 'modified', progress: { ...completed, changeStatus: 'unavailable' } })?.label, '待检查')
  assert.equal(workbenchArtifactBadge({ status: 'added', progress: { ...completed, prerequisiteStatus: 'blocked' },
    runtime: { stage: 'prerequisites' } })?.label, '正在检查')
  assert.equal(workbenchArtifactBadge({ status: 'added', progress: { initialDevelopmentStatus: 'in_progress' } })?.label, '新增',
    '持久化的 in_progress 不能伪装为本次正在执行')
  const html = renderToStaticMarkup(createElement(WorkbenchChangeBadge, { status: 'added', progress: completed }))
  assert.match(html, /is-completed/)
  assert.match(html, />已完成</)
  assert.match(html, /title="[^"]*本轮迭代新增/)
})

test('待删除始终明确显示；计划确认、失败和实体跳过不冒充完成', () => {
  assert.equal(workbenchArtifactBadge({ status: 'deleted', progress: completed })?.label, '待删除')
  assert.equal(workbenchArtifactBadge({ status: 'modified', progress: completed,
    flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' } })?.label, '待确认任务')
  assert.equal(workbenchArtifactBadge({ status: 'added', progress: { ...completed, prerequisiteStatus: 'failed' } })?.label, '前置检查未通过')
  assert.equal(workbenchArtifactBadge({ status: 'added', progress: { ...completed, unitTestStatus: 'failed' } })?.label, '单测未通过')
  assert.equal(workbenchArtifactBadge({ status: 'added', progress: { initialDevelopmentStatus: 'skipped' } })?.label, '已跳过')
})

test('目录的变更和进度分别可见，旧版完成不能代替本轮变更或清理', () => {
  const changed = { ...completed, changeStatus: 'changed' as const, completedBranchName: 'v1' }
  const cases: [Parameters<typeof outlineArtifact>[0], string, string, string?][] = [
    [{ status: 'deleted', progress: changed }, '待删除', '未开始'],
    [{ status: 'modified', progress: changed }, '待修改', '未开始'],
    [{ status: 'modified', progress: changed,
      flow: { stage: 'planning', status: 'needs_regeneration', action: 'redevelop' } }, '待修改', '未开始'],
    [{ status: 'modified', progress: changed,
      flow: { stage: 'planning', status: 'invalid_plan', action: 'redevelop' } }, '待修改', '未开始'],
    [{ status: 'modified', progress: changed, runtime: { stage: 'planning' },
      flow: { stage: 'planning', status: 'needs_regeneration', action: 'redevelop' } }, '待修改', '进行中', '正在生成'],
    [{ status: 'modified', progress: changed, flow: { stage: 'planning', status: 'needs_regeneration',
      action: 'redevelop', failureOrigin: 'task_plan' } }, '待修改', '进行中', '需重新开发'],
    [{ status: 'modified', progress: changed, runtime: { stage: 'build' } }, '待修改', '进行中', '正在开发'],
    [{ status: 'added', progress: { initialDevelopmentStatus: 'in_progress' } }, '新', '进行中'],
    [{ status: 'added', progress: completed }, '新', '已完成'],
    [{ status: 'added', progress: changed }, '待修改', '未开始'],
    [{ status: 'added', progress: { initialDevelopmentStatus: 'pending', changeStatus: 'changed' } }, '新', '未开始'],
    [{ status: 'added', flow: { stage: 'unit_test', status: 'failed', action: 'unit_test' } }, '新', '进行中', '单测未通过'],
    [{ flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' } }, '', '进行中', '待确认任务'],
    [{ progress: { initialDevelopmentStatus: 'pending', prerequisiteStatus: 'blocked' } }, '', '进行中', '映射待处理'],
    [{ status: 'deleted', progress: completed }, '待删除', '未开始'],
    [{ status: 'deleted', progress: { ...completed, prerequisiteStatus: 'blocked' },
      flow: { stage: 'deletion', status: 'pending', action: 'delete' } }, '待删除', '未开始'],
    [{ status: 'deleted', progress: completed, flow: { stage: 'deletion', status: 'blocked', action: 'delete' } },
      '待删除', '进行中', '删除未完成'],
    [{ status: 'deleted', progress: { ...completed, prerequisiteStatus: 'blocked',
      deletionReceipt: { snapshot: 'current', status: 'completed', referencedBy: [] } } }, '已删除', '已完成'],
    [{ status: 'modified', progress: completed }, '已修改', '已完成'],
    [{ status: 'unchanged', progress: completed }, '', '已完成'],
    [{ progress: { initialDevelopmentStatus: 'skipped' } }, '', '进行中', '已跳过']
  ]
  for (const [input, change, progress, detail] of cases) {
    const artifact = outlineArtifact({ ...input, currentBranch: 'v2' })
    const html = renderToStaticMarkup(createElement(OutlineArtifact, { name: '导出工作记录', artifact }))
    assert.ok(html.includes(`>${progress}</span>`))
    if (detail) {
      assert.match(html, /artifact-progress [^"]*is-active/)
      assert.ok(!html.includes(detail))
      assert.ok(artifact.detail.includes(detail))
    }
    if (change) assert.ok(html.includes(`>${change}</span>`))
    else assert.doesNotMatch(html, /artifact-change/)
    if (input.progress === changed) assert.match(artifact.detail, /v1 已完成/)
    assert.doesNotMatch(html, /v1 已完成|未变更|workbench-change-badge/)
  }
})

test('目录卡片分行显示具体步骤图标与原因，未开始和历史进度不冒充正在执行', () => {
  /** 与两种目录共用相同的悬浮卡片内容。 */
  const card = (input: Parameters<typeof outlineArtifact>[0], endpoint?: { method: string; path: string }) =>
    renderToStaticMarkup(createElement(OutlineArtifactCard, { name: '工作记录', artifact: outlineArtifact(input), endpoint }))
  const blocked = card({ status: 'added', progress: { initialDevelopmentStatus: 'pending', prerequisiteStatus: 'blocked' } })
  assert.match(blocked, /工作记录.*新增.*anticon-clock-circle.*映射待处理.*artifact-tooltip-note.*请配置相关接口映射后重新检测/)
  assert.doesNotMatch(blocked, /title=|进行中|anticon-loading/)
  assert.match(card({ runtime: { stage: 'build' } }), /anticon-loading.*正在开发/)
  assert.match(card({ progress: { ...completed, unitTestStatus: 'failed' } }), /anticon-exclamation-circle.*单测未通过/)
  assert.match(card({ progress: completed }), /anticon-check.*已完成/)
  assert.match(card({}), /progress-circle.*未开始/)
  assert.doesNotMatch(card({ progress: { initialDevelopmentStatus: 'in_progress' } }), /anticon-loading/)
  assert.match(card({ status: 'deleted' }, { method: 'GET', path: '/records' }), /待删除.*清理该接口的代码.*GET.*\/records/)
})

test('接口目录按完整 Contract 身份应用当前映射缺项，并保留新增标记', () => {
  const contract = { id: 'b', label: '/api/b', name: '分组 B', endpoints: [{
    id: 'list', apiContractId: 'b', name: '查询 B', method: 'GET', path: '/api/b',
    summary: '', designed: true, changeStatus: 'added' as const
  }] }
  const props = { contract, allEndpoints: contract.endpoints, expanded: true, selectedKey: '',
    onToggle: () => undefined, onSelect: () => undefined,
    developmentArtifacts: { pages: {}, entities: {}, endpoints: { b: { list: completed } } } }
  /** 按真实分组定位同名接口，选中状态不参与查找。 */
  const key = (apiContractId: string) => developmentTargetKey({ apiContractId, endpointId: 'list' })
  const blocked = { flow: { stage: 'prerequisites', status: 'blocked', action: 'generate' } } as const
  const other = renderToStaticMarkup(createElement(ApiOutlineGroup, { ...props,
    artifactStatuses: new Map([[key('a'), blocked]]) }))
  assert.match(other, />已完成</)
  assert.doesNotMatch(other, /映射待处理|development-status-dot/)
  for (const selectedKey of ['', apiEndpointSelectionKey('b', 'list'), apiEndpointSelectionKey('a', 'list')]) {
    const running = renderToStaticMarkup(createElement(ApiOutlineGroup, { ...props, selectedKey,
      artifactStatuses: new Map([[key('b'), { runtime: { stage: 'build' } } as const]]) }))
    assert.match(running, /新增，进行中；正在开发/)
    assert.doesNotMatch(running, />已完成<|>未开始</)
  }
  const selected = renderToStaticMarkup(createElement(ApiOutlineGroup, { ...props,
    artifactStatuses: new Map([[key('b'), blocked]]) }))
  assert.match(selected, />进行中</)
  assert.doesNotMatch(selected, />映射待处理<|is-action|clock-circle/)
  assert.match(selected, /artifact-change [^"]*is-added">新</)
  assert.doesNotMatch(selected, /artifact-name [^"]*is-added|>新增</)
  assert.match(selected, /新增，进行中；映射待处理；请配置相关接口映射后重新检测/)
  assert.equal((selected.match(/class="[^"]*artifact-progress/g) || []).length, 1)
  assert.doesNotMatch(selected, /workbench-change-badge|api-endpoint-icon/)
  const stale = renderToStaticMarkup(createElement(ApiOutlineGroup, { ...props,
    developmentArtifacts: { ...props.developmentArtifacts, endpoints: { b: { list: { ...completed, changeStatus: 'changed' } } } },
    artifactStatuses: new Map([[key('b'), {
      flow: { stage: 'planning', status: 'needs_regeneration', action: 'redevelop' } } as const]]) }))
  assert.match(stale, /待修改，未开始/)
  assert.doesNotMatch(stale, />进行中<|>已完成<|待测试/)
  // 整组删除要覆盖接口自身的新增标记，旧版完成不能覆盖本轮清理进度。
  const deletion = renderToStaticMarkup(createElement(ApiOutlineGroup, {
    ...props, contract: { ...contract, changeStatus: 'deleted' },
    developmentArtifacts: { pages: {}, entities: {}, endpoints: {
      b: { list: { ...completed, changeStatus: 'changed' } }
    } }
  }))
  assert.match(deletion, /artifact-name [^"]*is-deleted/)
  assert.match(deletion, />待删除</)
  assert.match(deletion, />未开始</)
  assert.doesNotMatch(deletion, /disabled|>已完成<|>新</)
})

test('目录在选中前就展示进度，切换详情不重读或覆盖目录，执行结束后刷新真实步骤', async () => {
  const restore = installRendererDom()
  const originalFetch = globalThis.fetch
  let mounted: ReactTestRenderer | undefined
  let outlineReads = 0
  let releaseRead: (() => void) | undefined
  let overview: PageArtifactOverview = { page: { id: 'orders', name: '订单', path: '/orders', description: '',
    goal: '', ...emptyPageDetails(), confirmationStatus: 'confirmed' }, progress: completed,
    tasks: [], files: [], endpoints: [], entities: [], taskPlanAvailable: true, issues: {},
    flow: { stage: 'prerequisites', status: 'blocked', action: 'generate' } }
  /** 共享真实的设计稿浏览状态，未打开设计稿时不应产生额外请求。 */
  function Panel(input: Omit<ComponentProps<typeof DevelopmentArtifactsPanel>, 'pageDesign'>) {
    const pageDesign = usePageDesign({ scope: 'badge', workspaceRoot: '/workspace', pages: input.pages,
      selectedPageId: input.selectedPageId, editing: false, onModify: async () => undefined })
    return createElement(DevelopmentArtifactsPanel, { ...input, pageDesign })
  }
  const props: ComponentProps<typeof Panel> = {
    theme: 'light', workspaceRoot: '/workspace', pages: [{ pageId: 'orders', label: '订单', path: '/orders',
      hasDetailPlan: true, changeStatus: 'added' }], pageTree: [], apiContracts: [], entities: [],
    developmentArtifacts: { pages: { orders: completed }, endpoints: {}, entities: {} },
    selectedPageId: 'orders', selectedApiEndpointKey: '', selectedEntityId: '', outlineLocked: false,
    onPageSelect: () => undefined, onApiEndpointSelect: () => undefined, onEntitySelect: () => undefined,
    onShowArtifactFiles: () => undefined, onDevelopmentAction: async () => true,
    onConfirmPagePlan: () => undefined, onShowPageTaskDetails: () => undefined,
    onConfirmEndpointPlan: () => undefined, onModifyEndpoint: async () => undefined,
    onShowEndpointDetails: () => undefined, onDebugEndpoint: () => undefined, onModifyPage: async () => undefined
  }
  /** 直接读取可见主标签文本，避免悬停里的迭代说明让断言误通过。 */
  const labels = (): string[] => mounted!.root.findAllByType('span')
    .filter((node) => /workbench-change-badge|artifact-progress |artifact-change\b/.test(String(node.props.className || '')))
    .map((node) => node.children.filter((child) => typeof child === 'string').join(''))
  try {
    globalThis.fetch = async (_url, init) => {
      const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string
        forwardedProps: { pageArtifact: { action: string; workspaceRoot: string } } }
      const outline = request.forwardedProps.pageArtifact.action === 'outline'
      if (outline) outlineReads++
      const payload = outline
        ? { status: 'completed', items: [{ target: { pageId: 'orders' }, flow: overview.flow }] }
        : { status: 'completed', overview }
      if (outline && request.forwardedProps.pageArtifact.workspaceRoot === '/slow')
        await new Promise<void>((resolve) => { releaseRead = resolve })
      return new Response([
        { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
        { type: 'STATE_SNAPSHOT', snapshot: { pageArtifact: payload } },
        { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId, result: { pageArtifact: payload } }
      ].map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    const unselected = { ...props, selectedPageId: '' }
    await act(async () => { mounted = create(createElement(Panel, unselected)) })
    assert.deepEqual(labels(), ['新', '进行中'])
    await act(async () => mounted!.update(createElement(Panel, props)))
    assert.deepEqual(labels(), ['新', '进行中', '映射待处理'])
    const row = mounted!.root.findAllByType('button').find((node) => node.props['aria-current'] === 'page')
    assert.equal(row?.props.title, undefined)
    assert.match(row?.props['aria-label'], /进行中；映射待处理；请配置相关接口映射后重新检测/)
    overview = { ...overview, flow: { stage: 'completed', status: 'completed', action: null } }
    await act(async () => mounted!.update(createElement(Panel, { ...props, pageArtifactRefreshKey: 'complete' })))
    // 即使详情单独返回另一份结果，也不能仅因浏览就覆盖目录。
    assert.deepEqual(labels(), ['新', '进行中', '已完成'])
    await act(async () => mounted!.update(createElement(Panel, unselected)))
    assert.deepEqual(labels(), ['新', '进行中'])
    assert.equal(outlineReads, 1)
    await act(async () => mounted!.update(createElement(Panel, { ...props, outlineRevision: 1 })))
    assert.deepEqual(labels(), ['新', '已完成', '已完成'])
    await act(async () => mounted!.update(createElement(Panel, { ...props,
      pages: [{ ...props.pages[0], changeStatus: 'modified' }], outlineRevision: 1 })))
    assert.deepEqual(labels(), ['已修改', '已完成', '已完成'])
    overview = { ...overview, progress: { ...completed, changeStatus: 'changed', unitTestStatus: 'pending' },
      flow: { stage: 'planning', status: 'needs_regeneration', action: 'redevelop' } }
    const changed = { ...props, pageArtifactRefreshKey: 'changed', outlineRevision: 2,
      developmentArtifacts: { ...props.developmentArtifacts!, pages: { orders: overview.progress! } } }
    await act(async () => mounted!.update(createElement(Panel, changed)))
    assert.deepEqual(labels(), ['待修改', '未开始', '待修改'])
    const other = { ...changed, selectedPageId: '' }
    await act(async () => mounted!.update(createElement(Panel, other)))
    assert.deepEqual(labels(), ['待修改', '未开始'])
    const outlineExecution = { target: { pageId: 'orders' }, runtime: { stage: 'planning' as const } }
    await act(async () => mounted!.update(createElement(Panel, { ...other, outlineExecution })))
    assert.deepEqual(labels(), ['待修改', '进行中'])
    await act(async () => mounted!.update(createElement(Panel, { ...changed, outlineExecution,
      pageDevelopmentRuntime: outlineExecution.runtime })))
    assert.deepEqual(labels(), ['待修改', '进行中', '正在生成'])
    assert.equal(outlineReads, 3)
    overview = { ...overview, flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' } }
    await act(async () => mounted!.update(createElement(Panel, other)))
    assert.deepEqual(labels(), ['待修改', '进行中'])
    await act(async () => mounted!.update(createElement(Panel, changed)))
    assert.deepEqual(labels(), ['待修改', '进行中', '待确认任务'])
    assert.equal(outlineReads, 4)
    // 同名页面切换工作区时不沿用旧目录，迟到回执也不能覆盖新工作区的结果。
    await act(async () => mounted!.update(createElement(Panel, { ...other, workspaceRoot: '/slow' })))
    assert.deepEqual(labels(), ['待修改', '未开始'])
    assert.ok(releaseRead)
    overview = { ...overview, flow: { stage: 'planning', status: 'invalid_plan', action: 'redevelop' } }
    await act(async () => mounted!.update(createElement(Panel, { ...other, workspaceRoot: '/new' })))
    await act(async () => { releaseRead?.() })
    assert.deepEqual(labels(), ['待修改', '未开始'])
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})
