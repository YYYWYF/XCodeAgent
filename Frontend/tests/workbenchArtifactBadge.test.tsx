import { emptyPageDetails } from './pageArtifactFixtures'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { WorkbenchChangeBadge } from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/WorkbenchChangeBadge'
import { workbenchArtifactBadge } from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/workbenchArtifactBadge'
import ApiOutlineGroup from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/ApiOutlineGroup'
import DevelopmentArtifactsPanel from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel'
import { installRendererDom } from './rendererDomHarness'
import type { ComponentProps } from 'react'
import type { PageArtifactOverview } from '../src/renderer/src/service/pageArtifacts'

const completed = { initialDevelopmentStatus: 'completed', changeStatus: 'unchanged',
  prerequisiteStatus: 'passed', unitTestStatus: 'skipped' } as const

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
    flow: { stage: 'completed', status: 'completed', action: 'redevelop' } })?.label, '需重新开发')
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

test('接口目录按完整 Contract 身份应用当前映射缺项，每行只保留一个主标签', () => {
  const contract = { id: 'b', label: '/api/b', name: '分组 B', endpoints: [{
    id: 'list', apiContractId: 'b', name: '查询 B', method: 'GET', path: '/api/b',
    summary: '', designed: true, changeStatus: 'added' as const
  }] }
  const props = { contract, allEndpoints: contract.endpoints, expanded: true, selectedKey: '',
    onToggle: () => undefined, onSelect: () => undefined,
    developmentArtifacts: { pages: {}, entities: {}, endpoints: { b: { list: completed } } } }
  const other = renderToStaticMarkup(createElement(ApiOutlineGroup, { ...props,
    currentArtifactStatus: { target: { apiContractId: 'a', endpointId: 'list' },
      flow: { stage: 'prerequisites', status: 'blocked', action: 'generate' } } }))
  assert.match(other, />已完成</)
  assert.doesNotMatch(other, /映射待处理|development-status-dot/)
  const selected = renderToStaticMarkup(createElement(ApiOutlineGroup, { ...props,
    currentArtifactStatus: { target: { apiContractId: 'b', endpointId: 'list' }, progress: completed,
      flow: { stage: 'prerequisites', status: 'blocked', action: 'generate' } } }))
  assert.match(selected, />映射待处理</)
  assert.equal((selected.match(/class="[^"]*workbench-change-badge/g) || []).length, 1)
})

test('真实 AG-UI 概览同步左侧与标题，检测后的完成回执覆盖新增和修改', async () => {
  const restore = installRendererDom()
  const originalFetch = globalThis.fetch
  let mounted: ReactTestRenderer | undefined
  let overview: PageArtifactOverview = { page: { id: 'orders', name: '订单', path: '/orders', description: '',
    goal: '', ...emptyPageDetails(), confirmationStatus: 'confirmed' }, progress: completed,
    tasks: [], files: [], endpoints: [], entities: [], taskPlanAvailable: true, issues: {},
    flow: { stage: 'prerequisites', status: 'blocked', action: 'generate' } }
  const props: ComponentProps<typeof DevelopmentArtifactsPanel> = {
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
    .filter((node) => String(node.props.className || '').includes('workbench-change-badge'))
    .map((node) => node.children.join(''))
  try {
    globalThis.fetch = async (_url, init) => {
      const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
      const payload = { status: 'completed', overview }
      return new Response([
        { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
        { type: 'STATE_SNAPSHOT', snapshot: { pageArtifact: payload } },
        { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId, result: { pageArtifact: payload } }
      ].map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    await act(async () => { mounted = create(createElement(DevelopmentArtifactsPanel, props)) })
    assert.deepEqual(labels(), ['映射待处理', '映射待处理'])
    overview = { ...overview, flow: { stage: 'completed', status: 'completed', action: null } }
    await act(async () => mounted!.update(createElement(DevelopmentArtifactsPanel, { ...props, pageArtifactRefreshKey: 'complete' })))
    assert.deepEqual(labels(), ['已完成', '已完成'])
    await act(async () => mounted!.update(createElement(DevelopmentArtifactsPanel, { ...props,
      pages: [{ ...props.pages[0], changeStatus: 'modified' }], pageArtifactRefreshKey: 'complete' })))
    assert.deepEqual(labels(), ['已完成', '已完成'])
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})
