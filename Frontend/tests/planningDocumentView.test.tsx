import assert from 'node:assert/strict'
import './technicalPlanDiff.test'
import './technicalPlanEditor.test'
import './tableQuestions.test'
import { installRendererDom } from './rendererDomHarness'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { renderToStaticMarkup } from 'react-dom/server'
import { usePlanningDocumentView } from '../src/renderer/src/components/AiChatPanel/hooks/usePlanningDocumentView'
import DocPanel from '../src/renderer/src/components/AiChatPanel/components/DocPanel'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'
import { hasSubstantiveArtifactReference, type ArtifactReference } from '../src/renderer/src/service/workflowArtifacts'
import { planningDocumentPanel } from '../src/renderer/src/components/AiChatPanel/planningDocumentPanel'
import {
  phaseEntryRightPanelLayout,
  useAssistantPreviewLayout
} from '../src/renderer/src/components/AiChatPanel/hooks/useAssistantPreviewLayout'
import { useDevelopmentArtifactDetail } from '../src/renderer/src/components/AiChatPanel/hooks/useDevelopmentArtifactDetail'
import RightPanelLayoutControl from '../src/renderer/src/components/AiChatPanel/components/RightPanelLayoutControl'
import RightPanelTabs from '../src/renderer/src/components/AiChatPanel/components/RightPanelTabs'
import { shouldShowRightWorkspace } from '../src/renderer/src/components/AiChatPanel/utils'
import type { WorkbenchPhase } from '../src/renderer/src/workbenchPhase'
import { technicalConfigurationFormValues } from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/TechnicalConfigurationForm'
import { declaredRequirementAuthorizationRoles } from '../src/renderer/src/components/AiChatPanel/components/DocPanel/RequirementAuthorizationData'
import type { TechnicalPlanningConfiguration } from '../src/renderer/src/service/technicalPlanningConfiguration'

/** 为不同版本构造当前内容寻址引用，不使用文件路径或完整执行状态。 */
function reference(character: string): ArtifactReference {
  return { artifactId: character.repeat(64), byteLength: 100, mediaType: 'application/json' }
}

/** 构造与真实联合确认一致的仅含资料引用的 Workflow。 */
function workflow(character = 'a'): WorkflowRunPayload {
  return {
    runId: 'run',
    threadId: 'thread',
    events: [],
    summary: { status: 'requires_user_input', phase: 'requirement_document' },
    state: {
      artifactRefs: { requirement_spec: reference(character), product_plan: reference('b') }
    }
  }
}

type HookArguments = Parameters<typeof usePlanningDocumentView>
type View = ReturnType<typeof usePlanningDocumentView>

/** 用真实 React effect 驱动生产 hook，支持切换源状态和受控的迟到响应。 */
async function harness(
  read: NonNullable<HookArguments[3]>,
  run: (
    render: (
      source: WorkflowRunPayload,
      workspace?: string,
      kind?: HookArguments[2] | null
    ) => Promise<void>,
    view: () => View
  ) => Promise<void>
): Promise<void> {
  let root: ReactTestRenderer | undefined
  let current!: View
  /** 暴露局部读取结果，保持正文与输入 Workflow 分离。 */
  function Probe({
    source,
    workspace,
    kind
  }: {
    source: WorkflowRunPayload
    workspace: string
    kind: HookArguments[2]
  }): null {
    current = usePlanningDocumentView(source, workspace, kind, read)
    return null
  }
  try {
    await run(
      async (source, workspace = '/workspace/a', kind = 'requirement-doc') => {
        await act(async () => {
          const element = createElement(Probe, { source, workspace, kind: kind ?? undefined })
          if (root) root.update(element)
          else root = create(element)
        })
      },
      () => current
    )
  } finally {
    await act(async () => root?.unmount())
  }
}

test('重新生成时隐藏原文入口及已打开的上一版正文，结束后恢复入口', (context) => {
  const restore = installRendererDom()
  let view!: ReactTestRenderer
  const props = {
    structuredDocument: 'requirement-doc' as const,
    content: '# 上一版',
    requirementSpec: { confirmation_status: 'pending_user_confirmation' },
    productPlan: { pages: [] }
  }
  act(() => { view = create(createElement(DocPanel, props)) })
  context.after(() => {
    act(() => view.unmount())
    restore()
  })
  /** 只检查文档工具栏，忽略正文内的其他操作。 */
  const actions = (): ReturnType<typeof view.root.findAllByType> =>
    view.root.findByType('header').findAllByType('button')
  const panelClass = () => String(view.root.findAllByType('div')[0].props.className)
  assert.doesNotMatch(panelClass(), /source-open/)
  act(() => actions()[0].props.onClick())
  assert.equal(view.root.findByType('textarea').props.value, props.content)
  assert.match(panelClass(), /source-open/)
  act(() => view.update(createElement(DocPanel, { ...props, sourceBlocked: true })))
  assert.equal(actions().length, 0)
  assert.doesNotMatch(panelClass(), /source-open/)
  assert.equal(view.root.findAllByType('textarea').length, 0)
  act(() => view.update(createElement(DocPanel, {
    ...props, requirementSpec: { confirmation_status: 'confirmed', sourceSha256: 'new' }
  })))
  assert.equal(actions().length, 1)
  assert.equal(view.root.findAllByType('textarea').length, 0)
})

test('合并需求保留五个视图，原文保存失败保留输入，成功后回到可视化', async () => {
  let renderer: ReactTestRenderer
  let dirty = false
  const edits: Array<Record<string, unknown>> = []
  const digest = 'a'.repeat(64)
  const props = {
    structuredDocument: 'requirement-doc' as const,
    content: '# 需求',
    requirementSpec: { sourceSha256: digest, confirmation_status: 'pending_user_confirmation' },
    requirementSpecDiff: { prdChanges: ['修改 amount 金额必须大于 0'] },
    productPlan: { pages: [] },
    onPrdDirty: (value: boolean) => { dirty = value },
    onSavePrd: async (edit: Record<string, unknown>) => {
      edits.push(edit)
      return edits.length === 1 ? undefined : { sourceSha256: 'b'.repeat(64) }
    }
  }
  /** 按面板按钮的实际名称触发操作。 */
  const click = async (label: string): Promise<void> => {
    const button = renderer.root.findAllByType('button').find((node) =>
      node.props['aria-label'] === label ||
      node.findAllByType('span').some((span) => span.children.join('').replaceAll(' ', '') === label)
    )
    assert.ok(button, label)
    await act(async () => { await button.props.onClick() })
  }
  const restore = installRendererDom()
  try {
    await act(async () => { renderer = create(createElement(DocPanel, props)) })
    assert.equal(renderer!.root.findAllByProps({ role: 'tab' }).length, 5)
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), /功能与验收变更|修改 amount 金额必须大于 0/)
    await click('编辑')
    const actions = renderer!.root.findAllByType('button')
    assert.deepEqual(actions.map((button) => button.props['aria-label']), ['保存', '取消修改'])
    assert.ok(actions.every((button) => button.findAllByType('svg').length === 1 &&
      button.findAllByType('span').every((span) => span.children.every((child) => typeof child !== 'string'))))
    assert.equal(actions[0].props.disabled, true)
    await act(async () => {
      renderer.root.findByType('textarea').props.onChange({ target: { value: '# 放弃的修改' } })
    })
    await click('取消修改')
    assert.equal(dirty, false)
    assert.equal(edits.length, 0)
    await click('编辑')
    assert.equal(renderer!.root.findByType('textarea').props.value, props.content)
    await act(async () => {
      assert.equal(renderer.root.findByType('textarea').props.readOnly, false)
      renderer.root.findByType('textarea').props.onChange({ target: { value: '# 新需求' } })
    })
    assert.equal(dirty, true)
    await click('保存')
    assert.equal(renderer!.root.findByType('textarea').props.value, '# 新需求')
    assert.equal(dirty, true)
    await click('保存')
    assert.deepEqual(edits[1], { markdown: '# 新需求', sourceSha256: digest })
    assert.equal(renderer!.root.findAllByType('textarea').length, 0)
    assert.equal(dirty, false)
    await act(async () => {
      renderer.update(createElement(DocPanel, { ...props, requirementSpec: { confirmation_status: 'confirmed' } }))
    })
    await click('原文')
    assert.equal(renderer!.root.findByType('textarea').props.readOnly, true)
  } finally {
    await act(async () => renderer?.unmount())
    restore()
  }
})

test('右侧在确认前读取需求、产品规划与 Markdown；同引用快照不重读且不污染源状态', async () => {
  const calls: string[] = []
  const source = workflow()
  source.confirmationArtifact = {
    id: 'product_plan',
    name: 'product.md',
    path: '/workspace/a/drafts/specs/product.md',
    format: 'markdown',
    content: '',
    contentRef: reference('c')
  }
  const serialized = JSON.stringify(source)
  await harness(
    async (_workspace, ref) => {
      calls.push(ref.artifactId)
      return ref.artifactId.startsWith('c')
        ? '# 完整需求文档'
        : { pages: [{ pageId: 'work_logs' }] }
    },
    async (render, view) => {
      await render(source)
      assert.equal(view().loading, false)
      assert.equal(view().error, undefined)
      assert.deepEqual(view().workflow?.state?.requirement_spec, {
        pages: [{ pageId: 'work_logs' }]
      })
      assert.equal(view().workflow?.confirmationArtifact?.content, '# 完整需求文档')
      assert.equal(JSON.stringify(source), serialized)
      await render({ ...source, summary: { ...source.summary, message: '同一版本快照' } })
      assert.equal(calls.length, 3)
      assert.equal(view().workflow?.summary.message, '同一版本快照')
    }
  )
})

test('读取失败显示错误并可重试，不拿旧正文冒充当前版本', async () => {
  let failing = true
  await harness(
    async () => {
      if (failing) throw new Error('引用的资料不存在')
      return { summary: '重新读取成功' }
    },
    async (render, view) => {
      await render(workflow())
      assert.match(view().error || '', /资料不存在/)
      assert.equal(view().loading, false)
      assert.equal(view().workflow?.state?.requirement_spec, undefined)
      failing = false
      await act(async () => view().retry())
      assert.equal(view().error, undefined)
      assert.deepEqual(view().workflow?.state?.requirement_spec, { summary: '重新读取成功' })
    }
  )
})

test('新 hash、工作区及运行切换隔离正文，迟到结果不能覆盖当前文档', async () => {
  let resolveOld!: (value: unknown) => void
  const calls: string[] = []
  await harness(
    async (workspace, ref) => {
      calls.push(`${workspace}:${ref.artifactId[0]}`)
      if (ref.artifactId.startsWith('a'))
        return new Promise((resolve) => {
          resolveOld = resolve
        })
      return { summary: workspace, version: ref.artifactId[0] }
    },
    async (render, view) => {
      await render(workflow())
      assert.equal(view().loading, true)
      await render({ ...workflow('d'), runId: 'new-run' }, '/workspace/b')
      assert.deepEqual(view().workflow?.state?.requirement_spec, {
        summary: '/workspace/b',
        version: 'd'
      })
      await act(async () => resolveOld({ summary: '过期响应' }))
      assert.equal(view().workflow?.runId, 'new-run')
      assert.deepEqual(view().workflow?.state?.requirement_spec, {
        summary: '/workspace/b',
        version: 'd'
      })
      await render({ ...workflow('e'), runId: 'new-run' }, '/workspace/b')
      assert.deepEqual(view().workflow?.state?.requirement_spec, {
        summary: '/workspace/b',
        version: 'e'
      })
      assert.equal(calls.filter((call) => call === '/workspace/b:b').length, 1)
    }
  )
})

test('技术规划只读取当前面板资料，文档关闭时不读取', async () => {
  const calls: string[] = []
  const source = workflow()
  source.state!.artifactRefs = {
    technical_plan: reference('c'),
    technical_plan_baseline: reference('e'),
    product_plan: reference('b'),
    requirement_spec: reference('a')
  }
  source.confirmationArtifact = {
    id: 'technical_plan', name: 'technical-plan.json', path: 'technical-plan.json', format: 'json', content: '',
    sourceSha256: 'd'.repeat(64)
  }
  await harness(
    async (_workspace, ref) => {
      calls.push(ref.artifactId[0])
      return { architecture: { frontend: 'React' } }
    },
    async (render, view) => {
      await render(source, '/workspace/a', 'technical-plan')
      assert.deepEqual(calls, ['c', 'b', 'e'])
      assert.equal(view().workflow?.confirmationArtifact?.sourceSha256, 'd'.repeat(64))
      assert.ok(view().workflow?.state?.technical_plan)
      assert.ok(view().workflow?.state?.technical_plan_baseline)
      await render(source, '/workspace/a', null)
      assert.equal(calls.length, 3)
    }
  )
})

test('无效引用和正文格式错误显式报错，不能误报待生成', async () => {
  await harness(
    async () => '错误的结构化正文',
    async (render, view) => {
      await render(workflow())
      assert.match(view().error || '', /正文格式无效/)
      const source = workflow()
      source.state!.artifactRefs = { requirement_spec: { ...reference('a'), artifactId: '../bad' } }
      await render(source)
      assert.match(view().error || '', /文档引用无效/)
    }
  )
})

/** 首次审阅直接展示详情，数量仅统计当前模块的功能和验收项。 */
test('需求概览默认展开功能和验收项，分模块显示数量', () => {
  const html = renderToStaticMarkup(createElement(DocPanel, {
    structuredDocument: 'requirement-doc',
    requirementSpec: {
      feature_modules: [{ id: 'browse', name: '浏览' }, { id: 'save', name: '收藏' }],
      features: [
        { moduleId: 'browse', id: 'list', name: '列表', acceptance: [{ id: 'a' }, { id: 'b' }] },
        { moduleId: 'browse', id: 'read', name: '阅读', acceptance: [{ id: 'c' }] },
        { moduleId: 'save', id: 'add', name: '收藏', acceptance: [{ id: 'd' }] }
      ]
    }
  }))
  assert.equal(html.match(/<details\b[^>]*\bopen\b/g)?.length, 2)
  const summaries = Array.from(html.matchAll(/<summary>(.*?)<\/summary>/g), (match) => match[1].replace(/<[^>]+>/g, ''))
  assert.deepEqual(summaries, ['2 个功能·3 条验收项', '1 个功能·1 条验收项'])
})

test('右侧加载与错误态可见，空态不要求先确认才能查看', () => {
  const loading = renderToStaticMarkup(
    createElement(DocPanel, {
      structuredDocument: 'requirement-doc',
      structuredDocumentLoading: true
    })
  )
  assert.match(loading, /正在读取文档/)
  assert.match(loading, /loading-state/)
  assert.doesNotMatch(loading, /待生成|empty-state/)
  const error = renderToStaticMarkup(
    createElement(DocPanel, {
      structuredDocument: 'requirement-doc',
      error: '引用缺失',
      onRetry: () => undefined
    })
  )
  assert.match(error, /文档读取失败/)
  assert.match(error, /重新读取/)
  assert.match(error, /error-state/)
  assert.doesNotMatch(error, /empty-state/)
  const generating = renderToStaticMarkup(
    createElement(DocPanel, { docName: '需求文档', generating: true })
  )
  assert.match(generating, /正在生成需求文档/)
  assert.match(generating, /loading-state/)
  assert.doesNotMatch(generating, /empty-state/)
  const empty = renderToStaticMarkup(createElement(DocPanel, { docName: '需求文档' }))
  assert.match(empty, /待生成/)
  assert.match(empty, /empty-state/)
  assert.doesNotMatch(empty, /完成当前阶段确认后/)
  // 重试生成时 checkpoint 残留空对象占位 `{}`，不能渲染「草稿」徽章或吞掉生成中转圈态。
  const retryingWithEmptySpec = renderToStaticMarkup(
    createElement(DocPanel, {
      structuredDocument: 'requirement-doc',
      docName: '需求文档',
      requirementSpec: {},
      generating: true
    })
  )
  assert.match(retryingWithEmptySpec, /正在生成需求文档/)
  assert.doesNotMatch(retryingWithEmptySpec, /草稿|待生成|empty-state/)
  const emptySpecNotGenerating = renderToStaticMarkup(
    createElement(DocPanel, {
      structuredDocument: 'requirement-doc',
      docName: '需求文档',
      requirementSpec: {}
    })
  )
  assert.match(emptySpecNotGenerating, /待生成/)
  assert.doesNotMatch(emptySpecNotGenerating, /草稿/)
})

test('2 字节空对象占位引用不触发读取也不被视作已生成文档', async () => {
  const placeholder: ArtifactReference = {
    artifactId: '4'.repeat(64),
    byteLength: 2,
    mediaType: 'application/json'
  }
  assert.equal(hasSubstantiveArtifactReference(placeholder), false)
  assert.equal(hasSubstantiveArtifactReference(reference('a')), true)
  let readCount = 0
  await harness(
    async () => {
      readCount += 1
      return {}
    },
    async (render, view) => {
      const source = workflow()
      source.state!.artifactRefs = { requirement_spec: placeholder, product_plan: placeholder }
      await render(source)
      assert.equal(readCount, 0)
      assert.equal(view().loading, false)
      assert.equal(view().error, undefined)
    }
  )
})

test('进入计划阶段以应用产物承载技术规划，保留用户打开的预览和代码', () => {
  assert.deepEqual(planningDocumentPanel('product', undefined), {
    type: 'doc', docKey: 'requirement-spec'
  })
  const design = { type: 'doc', docKey: 'ui-design' } as const
  assert.equal(planningDocumentPanel('product', design), design)
  assert.deepEqual(planningDocumentPanel('planning', design), { type: 'outline' })
  assert.deepEqual(planningDocumentPanel('planning', undefined), { type: 'outline' })
  assert.deepEqual(planningDocumentPanel('planning', { type: 'doc', docKey: 'technical-plan' }), { type: 'outline' })
  const outline = { type: 'outline' } as const
  const preview = { type: 'preview' } as const
  const source = { type: 'source' } as const
  assert.equal(planningDocumentPanel('planning', outline), outline)
  assert.equal(planningDocumentPanel('planning', preview), preview)
  assert.equal(planningDocumentPanel('planning', source), source)
  assert.equal(planningDocumentPanel('development', source), source)
})

test('文档区默认可见，隐藏、半屏和全屏由用户切换且跨设计与计划阶段保留', async () => {
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true, value: new EventTarget() })
  let root: ReactTestRenderer | undefined
  let layout!: ReturnType<typeof useAssistantPreviewLayout>
  /** 用真实布局 Hook 与文档选择器验证空文档和阶段变化不会决定区域是否显示。 */
  function Probe({ phase }: { phase: WorkbenchPhase }): ReturnType<typeof createElement> {
    layout = useAssistantPreviewLayout()
    const panel = planningDocumentPanel(phase, layout.rightPanel)
    const { artifactOutlineProps } = useDevelopmentArtifactDetail({
      applicationId: 'app', pages: [], apiContracts: [], setRightPanel: layout.setRightPanel,
      setRightPanelLayout: layout.setRightPanelLayout, defaultDocumentKey: phase === 'planning' ? 'technical-plan' : undefined
    })
    const visible = shouldShowRightWorkspace({
      versionReadOnly: false,
      rightPanelOpen: layout.rightPanelLayout !== 'hidden',
      hasRightPanel: Boolean(panel)
    })
    return createElement('main', null,
      createElement(RightPanelLayoutControl, {
        value: layout.rightPanelLayout, onChange: layout.setRightPanelLayout
      }),
      visible && createElement('article', { 'data-panel': panel?.type,
        'data-document': panel?.type === 'doc' ? panel.docKey : artifactOutlineProps.selectedDocumentKey },
        createElement(RightPanelTabs, {
          tabs: [], active: 'requirement-spec', onChange: () => undefined
        })
      )
    )
  }
  try {
    await act(async () => { root = create(createElement(Probe, { phase: 'product' })) })
    assert.equal(root!.root.findByType('article').props['data-document'], 'requirement-spec')
    assert.equal(root!.root.findAllByProps({ 'aria-label': '关闭右侧面板' }).length, 0)
    await act(async () => layout.setRightPanel({ type: 'doc', docKey: 'ui-design' }))
    await act(async () => layout.setRightPanelLayout('hidden'))
    assert.equal(root!.root.findAllByType('article').length, 0)
    assert.equal(root!.root.findAllByType(RightPanelLayoutControl).length, 1)
    await act(async () => { root!.update(createElement(Probe, { phase: 'planning' })) })
    assert.equal(layout.rightPanelLayout, 'hidden')
    await act(async () => layout.setRightPanelLayout('full'))
    assert.equal(root!.root.findByType('article').props['data-panel'], 'outline')
    assert.equal(root!.root.findByType('article').props['data-document'], 'technical-plan')
    await act(async () => layout.setRightPanel(undefined))
    assert.equal(root!.root.findAllByType('article').length, 1)
    await act(async () => { root!.update(createElement(Probe, { phase: 'product' })) })
    assert.equal(layout.rightPanelLayout, 'full')
    await act(async () => layout.setRightPanelLayout('split'))
    assert.equal(root!.root.findByType('article').props['data-document'], 'requirement-spec')
  } finally {
    await act(async () => root?.unmount())
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

test('计划阶段进入产物全屏，切回设计阶段恢复对话分栏布局', () => {
  assert.equal(phaseEntryRightPanelLayout('planning', 'split'), 'full')
  assert.equal(phaseEntryRightPanelLayout('planning', 'hidden'), 'full')
  assert.equal(phaseEntryRightPanelLayout('product', 'full'), 'split')
  assert.equal(phaseEntryRightPanelLayout('product', 'hidden'), 'split')
  assert.equal(phaseEntryRightPanelLayout('test', 'full'), 'split')
  assert.equal(phaseEntryRightPanelLayout('review', 'full'), 'split')
  assert.equal(phaseEntryRightPanelLayout('acceptance', 'full'), 'split')
  assert.equal(phaseEntryRightPanelLayout('development', 'full'), 'full')
  assert.equal(phaseEntryRightPanelLayout('development', 'hidden'), 'split')
})

/** 验证技术配置表单：前后端工程遇需求权限规则自动开启登录与权限并补齐默认地址，纯前端不自动开启。 */
test('技术配置表单按需求权限与工程类型自动开启一号通登录与权限控制', () => {
  const baseConfig: TechnicalPlanningConfiguration = {
    configRevision: 1,
    engineering: null,
    menuRootPath: '/page',
    useBuiltin: false,
    auth: {
      enable: false,
      yht: {
        clientId: '',
        publicKey: '',
        centerPublicKey: '',
        centerUri: '',
        authorizeUri: '',
        redirectUri: '',
        endUrl: '',
        logoutShareJs: ''
      }
    },
    hasPrivateKey: false,
    runiu: { enabled: false },
    authorization: {
      enabled: false,
      initialAdministratorSubjects: []
    },
    requirementCapabilities: {
      authorizationRequired: true,
      pageRuleCount: 1,
      operationRuleCount: 1
    },
    lockedCapabilities: {}
  }

  const fullstackValues = technicalConfigurationFormValues(baseConfig)
  assert.equal(fullstackValues.auth.enable, true)
  assert.equal(fullstackValues.authorization.enabled, true)
  assert.ok(fullstackValues.authorization.api?.baseUrl)
  assert.ok(fullstackValues.authorization.api?.viewId)
  assert.ok(fullstackValues.auth.yht.centerUri)

  const frontendOnlyValues = technicalConfigurationFormValues({
    ...baseConfig,
    engineering: { type: 'frontend', backendSourceId: 'ext-1', backendUrl: 'http://127.0.0.1:9000' }
  })
  assert.equal(frontendOnlyValues.auth.enable, false)
  assert.equal(frontendOnlyValues.authorization.enabled, false)

  const noRulesValues = technicalConfigurationFormValues({
    ...baseConfig,
    requirementCapabilities: { authorizationRequired: false, pageRuleCount: 0, operationRuleCount: 0 }
  })
  assert.equal(noRulesValues.auth.enable, false)
  assert.equal(noRulesValues.authorization.enabled, false)
})

/** 验证设计阶段在权限开关未启用时仍可从需求草稿投影页面与操作权限预览。 */
test('设计阶段需求权限预览投影已声明的页面与操作规则', () => {
  const spec = {
    user_roles: [{ id: 'admin', name: '管理员', description: '管理系统时间' }],
    authorization_requirements: {
      restrictedPages: [
        {
          ruleId: 'r-page',
          name: '系统时间',
          description: '受控页面',
          targetPageId: 'system_time',
          defaultGrantedRoleIds: ['admin']
        }
      ],
      restrictedOperations: [
        {
          ruleId: 'r-op',
          name: '刷新时间',
          description: '手动刷新后端时间',
          defaultGrantedRoleIds: ['admin']
        }
      ]
    }
  }
  const productPlan = {
    pages: [
      {
        pageId: 'system_time',
        name: '系统时间',
        actions: [{ actionId: 'refresh', name: '刷新时间' }]
      }
    ],
    authorizationTargets: {
      pageRules: [{ ruleId: 'r-page', pageId: 'system_time' }],
      operationRules: [{ ruleId: 'r-op', pageId: 'system_time', actionId: 'refresh', mode: 'hidden' }]
    }
  }

  const declared = declaredRequirementAuthorizationRoles(spec, productPlan)
  assert.equal(declared.hasDeclaredRules, true)
  assert.equal(declared.roles.length, 1)
  assert.equal(declared.roles[0].resources.length, 2)
  assert.equal(declared.roles[0].resources[0].permissionDescription, '允许访问「系统时间」页面。')
  assert.equal(declared.roles[0].resources[1].permissionDescription, '允许在「系统时间」页面执行「刷新时间」操作。')
})
