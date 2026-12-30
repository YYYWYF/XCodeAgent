import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ShallowRenderer from 'react-test-renderer/shallow'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { Checkbox, Form } from 'antd'
import { installRendererDom } from './rendererDomHarness'
import DocPanel from '../src/renderer/src/components/AiChatPanel/components/DocPanel'
import { ArchitectureSection } from '../src/renderer/src/components/AiChatPanel/components/DocPanel/TechnicalPlanDocSections'
import PlanningContractOutline from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/PlanningContractOutline'
import { PlanningContractContext, usePlanningContracts } from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/planningContractNavigation'
import { SourceRow } from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/InventoryFields'
import { describeImpacts, inventoryChanges, reusableContracts } from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/InventoryChanges'
import { ContractSidePanel } from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/ContractSidePanel'
import { ContractConversation } from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/ContractQuestions'
import { ContractRequirementPrompt, savedRevisions } from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/ContractRequirementPrompt'
import TechnicalPlanningWorkspace from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace'
import TechnicalConfigurationForm from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/TechnicalConfigurationForm'
import { batchCandidates, batchRows, contractListView, generatedDrafts, isSelected, remainingTargets, retryableSaves, selectedDrafts, sourceApprovals } from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/planningBatch'
import type { PlanningBatch, SourceChoice, TechnicalPlanningConfiguration } from '../src/renderer/src/service/technicalPlanningConfiguration'
import {
  reduceApplicationPlanningCurrentState,
  type ApplicationPlanningCurrentState
} from '../src/renderer/src/service/activeApplicationPlanning'
import { deriveWorkbenchPhase } from '../src/renderer/src/workbenchPhase'
import type { ApplicationConfig, ApplicationDraft, ApplicationLifecycle, WorkflowRunPayload } from '../src/renderer/src/typings'
import { initialApplicationDraft } from '../src/renderer/src/components/Welcome/constants'

/** 构造计划阶段步骤门禁或待确认审阅用的精简 Workflow。 */
function planningWorkflow(overrides: Partial<WorkflowRunPayload> = {}): WorkflowRunPayload {
  return {
    runId: 'run-1',
    threadId: 'thread-planning',
    events: [],
    summary: { status: 'requires_user_input', phase: 'planning_stage_entry', ...(overrides.summary || {}) },
    state: {
      phase: 'planning_stage_entry',
      planning_stage_handoff: { targetPhase: 'planning' },
      ...(overrides.state || {})
    }
  }
}

test('待确认及正式技术规划均展示结构化文档', () => {
  for (const status of ['pending_user_confirmation', 'confirmed']) {
    const html = renderToStaticMarkup(createElement(DocPanel, {
      content: '# 不显示的 Markdown 正文',
      structuredDocument: 'technical-plan',
      technicalPlan: { architecture: {}, entities: [], api_contracts: [], pages: [], confirmation_status: status },
      productPlan: { pages: [] }
    }))
    assert.match(html, /technical-plan\.json/)
    assert.match(html, status === 'confirmed' ? /已确认/ : /待确认/)
    assert.doesNotMatch(html, /不显示的 Markdown 正文|<textarea|>原文<|>编辑</)
  }
})

test('汇总和确认期间保留接口目录，切换线程或显式清空后不复用', () => {
  /** 只观察目录收到的接口名，模拟工作流连续推送。 */
  function Outline({ workflow }: { workflow: WorkflowRunPayload }) {
    return createElement('span', null, usePlanningContracts(workflow).inputs?.items[0]?.name)
  }
  const full = planningWorkflow({ state: { technical_planning_inputs: {
    pages: [], items: [{ name: '查询商品列表', pageId: 'list' }]
  } } })
  let root!: ReactTestRenderer
  act(() => { root = create(createElement(Outline, { workflow: full })) })
  /** 每帧都检查目录，避免只检查最终结果漏掉中途闪烁。 */
  function update(workflow: WorkflowRunPayload, visible: boolean) {
    act(() => { root.update(createElement(Outline, { workflow })) })
    assert.deepEqual(root.root.findByType('span').children, visible ? ['查询商品列表'] : [])
  }
  update(planningWorkflow({ state: { phase: 'technical_planning' } }), true)
  update(planningWorkflow({ state: { phase: 'technical_planning_confirm' } }), true)
  update(planningWorkflow({ state: { technical_planning_inputs: {} } }), false)
  update(planningWorkflow(), false)
  update(full, true)
  update({ ...planningWorkflow(), threadId: 'other' }, false)
  act(() => { root.unmount() })
})

test('左侧按页面列出共用契约，总进度去重，选中后打开独立接口', () => {
  const item = { name: '查询订单', pageId: 'list', purpose: '读取订单列表' }
  const inputs = { items: [item, { ...item, pageId: 'detail' }], sources: [null, null], builtin: false, runiu: false,
    pages: ['list', 'detail'].map(pageId => ({ pageId, name: pageId, path: '/' + pageId, actions: [] })) }
  const value = { inputs, focus: item, open: () => undefined }
  const html = renderToStaticMarkup(createElement(PlanningContractContext.Provider, { value },
    createElement(PlanningContractOutline, { query: '订单', onSelect: () => undefined })))
  assert.equal(html.match(/api-group-title/g)?.length, 2)
  assert.equal(html.match(/0 \/ 1/g)?.length, 3)
  assert.equal(html.match(/aria-current="page"/g)?.length, 1)
  assert.equal(html.match(/aria-label="查询订单 · 待配置来源 · 新增"/g)?.length, 2)
  assert.match(html, /development-status-dot[^>]*data-status="pending"/)
  assert.doesNotMatch(html, />待配置来源</)
  // 工作流回传已保存的契约后，共用接口在两页同步变绿，总数仍按接口去重。
  const saved = { markdown: '查询订单', group: { endpoints: [] }, fingerprint: 'saved' }
  const progress = renderToStaticMarkup(createElement(PlanningContractContext.Provider, {
    value: { ...value, inputs: { ...inputs, contracts: { [item.name]: saved } } }
  }, createElement(PlanningContractOutline, { query: '', onSelect: () => undefined })))
  assert.equal(progress.match(/1 \/ 1/g)?.length, 3)
  assert.equal(progress.match(/data-status="completed"/g)?.length, 2)
  const detail = renderToStaticMarkup(createElement(PlanningContractContext.Provider, { value },
    createElement(TechnicalPlanningWorkspace, {
      workspaceRoot: '/workspace/app', applicationId: 'app', generating: false, preparingTemplate: false,
      readOnly: false, onSubmit: async () => undefined, workflow: planningWorkflow({ state: {
        application_planning_interrupt: { phase: 'planning_stage_entry', gateId: 'contract',
          clarification: { technicalPlanningStep: 3, planningInputs: inputs } }
      } })
    })))
  assert.match(detail, /API 契约 · 查询订单/)
  assert.match(detail, /生成契约/)
  assert.doesNotMatch(detail, /技术规划步骤|接口目录/)
})

test('用途不变时列出访问要求、触发时机和绑定动作的差异', () => {
  const row = { pageId: 'list', name: '查询商品', purpose: '返回商品名', requiresLogin: false }
  const changes = inventoryChanges([row], [{ ...row, requiresLogin: true, trigger: '点击查询',
    bindings: [{ actionId: 'query', stepId: null }] }])
  assert.deepEqual(changes[0].details, ['访问要求：公开访问 → 登录后访问', '调用时机：未填写 → 点击查询', '绑定动作：无 → query'])
})

test('需求修订同步核对接口用途和页面引用，保留共享接口', () => {
  const shared = { pageId: 'list', name: '查询商品', purpose: '按分类筛选商品' }
  const items = [shared, { ...shared, pageId: 'detail' }, { ...shared, name: '删除商品' }]
  const after = [{ ...shared, purpose: '按名称筛选商品' }, { ...shared, name: '查询品牌', purpose: '获取品牌列表' }]
  const changes = describeImpacts({ items, pages: [] }, inventoryChanges(items, after))
  assert.deepEqual(changes.map(row => row.title), [
    '修改 · list · 查询商品', '新增接口 · list · 查询品牌', '解除引用 · detail · 查询商品', '删除接口 · list · 删除商品'
  ])
  assert.equal(changes[0].before, shared.purpose)
  assert.equal(changes[0].after, after[0].purpose)
})

test('普通澄清只在点击后打开侧栏，取消不触发生成', () => {
  const renderer = new ShallowRenderer()
  let generated = 0
  let cancelled = 0
  try {
    renderer.render(createElement(ContractConversation, {
      inventory: { pages: [], items: [] }, pages: [], onConfigure: () => undefined, flushAnswers: async () => undefined,
      name: '查询订单', question: '缺少订单状态', feedback: '', error: '',
      locked: false, frontendOnly: false, pending: false, onFeedback: () => undefined,
      onSave: () => undefined, onGenerate: () => { generated += 1 }, onCancel: () => { cancelled += 1 }
    }))
    const [trigger, closed] = renderer.getRenderOutput().props.children
    assert.equal(closed, false)
    trigger.props.onClick()
    const panel = renderer.getRenderOutput().props.children[1]
    assert.equal(panel.type, ContractSidePanel)
    assert.match(panel.props.title, /查询订单/)
    panel.props.onCancel()
    assert.equal(cancelled, 1)
    assert.equal(generated, 0)
  } finally {
    renderer.unmount()
  }
})

test('只有修订带来新增业务能力才询问同步需求，单纯技术变化不询问', () => {
  const before = { markdown: '原契约', fingerprint: 'a', group: { endpoints: [] } }
  const after = { markdown: '新契约', fingerprint: 'b', group: { endpoints: [], schemas: {
    Product: { properties: { price: { type: 'integer', description: '商品价格' } } }
  } } }
  const inputs = { builtin: true, runiu: false, items: [{ pageId: 'list', name: '查询商品', purpose: '查询' }],
    pages: [{ pageId: 'list', name: '商品列表', path: '/list', actions: [] }], contracts: { 查询商品: before } }
  const batch: PlanningBatch = { batchId: 'batch', mode: 'generate', order: [], entries: {
    查询商品: { status: 'ready', contract: after, revision: true }
  } }
  const targets = ['查询商品']
  assert.deepEqual(savedRevisions(inputs, batch, targets), [])
  batch.entries.查询商品.requirementAddition = '商品列表新增价格展示'
  const [revision] = savedRevisions(inputs, batch, targets)
  assert.match(revision.summary, /商品列表\n商品列表新增价格展示/)
  assert.equal(revision.name, '查询商品')
  const review = { ...inputs, contracts: { 查询商品: after },
    inventoryReview: { pageIds: ['list'], previousPages: inputs.pages, affected: targets } }
  const rows = [{ ...inputs.items[0], purpose: '查询商品及价格' }]
  const analysis = { items: rows, coveredContracts: targets }
  assert.deepEqual(reusableContracts(review, rows, analysis), targets)
  assert.deepEqual(reusableContracts(review, rows, { items: rows, coveredContracts: [] }), [])
  assert.deepEqual(reusableContracts(review, inputs.items, { items: inputs.items, coveredContracts: [] }), targets)
  assert.deepEqual(reusableContracts(review, [{ ...rows[0], requiresLogin: true }], analysis), [])
  assert.deepEqual(reusableContracts(review, [{ ...rows[0], purpose: '另加库存' }], analysis), [])
  assert.deepEqual(savedRevisions({ ...inputs, contracts: {} }, batch, targets), [])
  assert.deepEqual(savedRevisions({ ...inputs, contracts: { 查询商品: after } }, batch, targets), [])
  batch.entries.查询商品.status = 'question'
  assert.deepEqual(savedRevisions(inputs, batch, targets), [])
})

test('修改契约从生成到保存共用对话面板，完成后正文展示选择且默认不提交', () => {
  const renderer = new ShallowRenderer()
  const props = {
    split: true, disabled: false, onClose: () => undefined, onChange: () => undefined,
    inputs: { items: [], pages: [], builtin: false, runiu: false },
    editor: { name: '商品详情', source: { kind: 'table', tables: [] } as SourceChoice, catalog: [],
      changed: false, feedback: '新增商品价格', onSubmit: () => undefined, onChange: () => undefined }
  }
  try {
    renderer.render(createElement(ContractRequirementPrompt, { ...props, changes: [], pending: true }))
    const pending = renderer.getRenderOutput()
    assert.match(renderToStaticMarkup(pending.props.children), /正在修改契约/)
    renderer.render(createElement(ContractRequirementPrompt, { ...props, pending: false,
      changes: [{ name: '商品详情', summary: '新增商品价格' }] }))
    const saved = renderer.getRenderOutput()
    assert.equal(saved.type, pending.type)
    assert.equal(saved.key, pending.key)
    const body = renderToStaticMarkup(saved.props.children)
    assert.match(body, /新增商品价格.*API 契约已修改完成.*仅保留契约修改.*同步修订需求文档和产品规划/s)
    assert.doesNotMatch(body, /需要同步的业务变化/)
    assert.match(body, /<button[^>]*disabled/)
  } finally {
    renderer.unmount()
  }
})

test('有冲突时直接呈现右侧对话，提供收起与取消两种操作', () => {
  const html = renderToStaticMarkup(createElement(ContractConversation, {
    inventory: { pages: [], items: [] }, pages: [], onConfigure: () => undefined, flushAnswers: async () => undefined,
    name: '查询商品', question: '是否展示分类名称', feedback: '', error: '',
    review: { id: 'review', feedback: '', decisions: { mode: '', note: '', answers: [] },
      problems: { gaps: [], questions: [], conflict: { kind: 'source', question: '是否展示分类名称',
        requirement: '展示分类名称', evidence: '只有分类编号', proposal: '改为展示分类编号', impacts: [] } } },
    locked: false, frontendOnly: false, pending: false, onFeedback: () => undefined,
    onSave: () => undefined, onGenerate: () => undefined, onCancel: () => undefined
  }))
  assert.match(html, /修改：API 契约/)
  assert.match(html, /收起/)
  assert.match(html, /取消澄清/)
  assert.doesNotMatch(html, /ant-drawer-mask/)
})

test('修订缺少数据来源时区分原契约与新增字段，允许单独换源或发起需求修订', () => {
  const html = renderToStaticMarkup(createElement(ContractConversation, {
    inventory: { pages: [], items: [] }, pages: ['商品列表'], onConfigure: () => undefined, flushAnswers: async () => undefined,
    name: '查询商品', question: '如何获取价格？', feedback: '', error: '',
    review: { id: 'review', feedback: '', decisions: { mode: 'supplement', note: '', answers: [] },
      problems: { gaps: [], questions: [], conflict: { kind: 'revision_source', question: '如何获取价格？',
        change: '新增商品价格', evidence: '未提供价格字段', proposal: '商品列表展示价格', impacts: [] } } },
    locked: false, frontendOnly: false, pending: false, onFeedback: () => undefined,
    onCancelRevision: () => undefined, onSave: () => undefined, onGenerate: () => undefined, onCancel: () => undefined
  }))
  for (const label of ['新增商品价格', '放弃本次修改，保留原契约', '去调整数据源', '调整后继续修改', '将本次修改纳入需求文档', '补充来源说明']) {
    assert.ok(html.includes(label))
  }
  assert.doesNotMatch(html, /数据源与需求冲突|当前数据来源无法满足已确认需求/)
})

test('契约侧栏左拖加宽，收起和全屏切回分栏后保留宽度', () => {
  const renderer = new ShallowRenderer()
  try {
    renderer.render(createElement(ContractSidePanel, {
      title: '修改：API 契约', children: '冲突说明', disabled: false, onCancel: () => undefined
    }))
    /** 每次操作都读取最新的分隔线事件，模拟同一指针持续拖动。 */
    const handle = () => renderer.getRenderOutput().props.children[0].props
    const initial = handle()['aria-valuenow']
    handle().onPointerDown({ pointerId: 1, button: 0, isPrimary: true, clientX: 600,
      currentTarget: { setPointerCapture: () => undefined } })
    handle().onPointerMove({ pointerId: 1, clientX: 480 })
    handle().onPointerUp({ pointerId: 1 })
    assert.equal(handle()['aria-valuenow'], initial + 120)
    for (const layout of ['hidden', 'full']) {
      renderer.getRenderOutput().props.children[1].props.onChange(layout)
      assert.equal(renderer.getRenderOutput().props.children[0], false)
      renderer.getRenderOutput().props.children[1].props.onChange('split')
      assert.equal(handle()['aria-valuenow'], initial + 120)
    }
    handle().onKeyDown({ key: 'ArrowRight', preventDefault: () => undefined })
    assert.equal(handle()['aria-valuenow'], initial + 110)
  } finally {
    renderer.unmount()
  }
})

test('计划交接期间隐藏旧契约步骤和默认选型，交接完成后直接显示当前确认步骤', () => {
  const props = {
    workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: true,
    generating: false, preparingTemplate: false, onSubmit: async () => undefined
  }
  /** 构造入口与不同技术步骤的工作流快照。 */
  const workflowAt = (step: number) => planningWorkflow({ state: {
    application_planning_interrupt: { gateId: 'gate-' + step, phase: 'planning_stage_entry',
      clarification: { technicalPlanningStep: step } }
  } })
  for (const snapshot of [{}, { workflow: workflowAt(0) }, { enteringStage: true, workflow: workflowAt(4) }]) {
    const pending = renderToStaticMarkup(createElement(TechnicalPlanningWorkspace, { ...props, ...snapshot }))
    assert.match(pending, /正在同步技术规划/)
    assert.doesNotMatch(pending, /技术配置|API 契约设计|aria-current="step"/)
  }
  const revised = renderToStaticMarkup(createElement(TechnicalPlanningWorkspace, { ...props, workflow: workflowAt(2) }))
  assert.match(revised, /aria-current="step"[^>]*>.*?API 契约清单/)
  assert.doesNotMatch(revised, /正在读取技术配置|正在同步技术规划/)
  const html = renderToStaticMarkup(createElement(TechnicalPlanningWorkspace, { ...props, workflow: workflowAt(1) }))
  assert.match(html, /aria-current="step"[^>]*>.*?技术配置/)
  for (const step of ['技术配置', 'API 契约清单', 'API 契约设计', '生成规划', '确认规划']) {
    assert.ok(html.includes(step), step)
  }
  assert.doesNotMatch(html, /文档将在此生成|已完成/)
})

test('契约确认仍在第三步，第四步只展示汇总，第五步确认后独立进入开发', async () => {
  const step4Html = renderToStaticMarkup(createElement(TechnicalPlanningWorkspace, {
    workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
    generating: false, preparingTemplate: false,
    workflow: planningWorkflow({
      state: {
        phase: 'planning_stage_entry',
        planning_stage_handoff: { targetPhase: 'planning' },
        application_planning_interrupt: {
          gateId: 'ui_designs:step4', phase: 'planning_stage_entry',
          clarification: { technicalPlanningStep: 4 }
        }
      }
    }),
    onSubmit: async () => undefined
  }))
  assert.match(step4Html, /aria-current="step"[^>]*>.*?API 契约设计/)
  assert.match(step4Html, /生成技术规划/)
  assert.doesNotMatch(step4Html, /正在生成技术规划/)

  const generatingHtml = renderToStaticMarkup(createElement(TechnicalPlanningWorkspace, {
    workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
    generating: true, preparingTemplate: false,
    workflow: planningWorkflow({
      summary: { status: 'running', phase: 'technical_planning_generate' },
      state: { phase: 'technical_planning_generate' }
    }),
    onSubmit: async () => undefined
  }))
  assert.match(generatingHtml, /aria-current="step"[^>]*>.*?生成规划/)
  assert.match(generatingHtml, /正在生成技术规划/)

  // 开发修订只需衔接现有模板，首次规划仍保留创建入口。
  for (const revision of [true, false]) {
    const html = renderToStaticMarkup(createElement(TechnicalPlanningWorkspace, {
      workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
      generating: false, preparingTemplate: false, onSubmit: async () => undefined,
      workflow: planningWorkflow({
        summary: { status: 'completed', phase: 'technical_planning_confirm' },
        state: { phase: 'technical_planning_confirm', template_start_pending: true,
          template_reconcile_pending: revision, formal_revision: revision ? { sourceThreadId: 'dev' } : undefined }
      })
    }))
    assert.match(html, revision ? /返回开发阶段/ : /生成应用模板/)
    if (revision) assert.doesNotMatch(html, /生成应用模板|待生成模板|确认后生成模板/)
  }

  const draftWorkflow = planningWorkflow({
    summary: { status: 'requires_user_input', phase: 'technical_planning' },
    state: {
      phase: 'technical_planning',
      clarification: { mode: 'technical_plan_confirmation', status: 'requires_user_input' }
    }
  })
  const readyWorkflow = planningWorkflow({
    summary: { status: 'completed', phase: 'completed' },
    state: { phase: 'completed' }
  })
  const draftPlan = {
    architecture: { frontend: 'React', backend: 'Spring Boot', data: 'MySQL' },
    entities: [], api_contracts: [], pages: [], confirmation_status: 'pending_user_confirmation'
  }
  const confirmedPlan = { ...draftPlan, confirmation_status: 'confirmed' }
  const productPlan = { pages: [] }
  const submitted: unknown[] = []
  let entered = 0
  let root: ReactTestRenderer | undefined
  const restore = installRendererDom()
  try {
    await act(async () => {
      root = create(createElement(TechnicalPlanningWorkspace, {
        workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
        generating: false, preparingTemplate: false,
        workflow: draftWorkflow, plan: draftPlan, product: productPlan,
        onSubmit: async (answers) => { submitted.push(answers) },
        onEnterDevelopment: async () => { entered += 1 }
      }))
    })
    const buttons = root!.root.findAllByType('button').map((node) => node.findAllByType('span').map((s) => s.children.join('')).join('').replaceAll(' ', ''))
    assert.ok(!buttons.includes('生成技术规划'))
    assert.ok(buttons.includes('AI对话修改'))
    assert.ok(buttons.includes('确认技术规划'))
    const confirmButton = root!.root.findAllByType('button').find((node) =>
      node.findAllByType('span').map((s) => s.children.join('')).join('').replaceAll(' ', '') === '确认技术规划'
    )
    assert.ok(confirmButton)
    await act(async () => { confirmButton.props.onClick() })
    assert.equal(submitted.length, 1)
    assert.equal((submitted[0] as { __applicationPlanningAction?: string }).__applicationPlanningAction, 'confirm')
    assert.equal(entered, 0)
    // 确认时工作流会再次运行且暂时清空确认门，仍须停留在第五步。
    await act(async () => {
      root!.update(createElement(TechnicalPlanningWorkspace, {
        workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
        generating: true, preparingTemplate: false,
        workflow: planningWorkflow({
          summary: { status: 'running', phase: 'technical_planning' },
          state: { phase: 'technical_planning' }
        }),
        plan: draftPlan, product: productPlan,
        onSubmit: async (answers) => { submitted.push(answers) }
      }))
    })
    const active = root!.root.findByProps({ 'aria-current': 'step' })
    assert.equal(active.findByType('strong').children.join(''), '确认规划')
    assert.ok(!root!.root.findAllByType('strong').some(node => node.children.join('') === '正在生成技术规划'))
    await act(async () => {
      root!.update(createElement(TechnicalPlanningWorkspace, {
        workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
        generating: false, preparingTemplate: false,
        workflow: readyWorkflow, plan: confirmedPlan, product: productPlan,
        onSubmit: async (answers) => { submitted.push(answers) },
        onEnterDevelopment: async () => { entered += 1 }
      }))
    })
    assert.equal(entered, 0)
    const enter = root!.root.findAllByType('button').find(node =>
      node.findAllByType('span').some(span => span.children.join('') === '进入开发阶段'))
    assert.ok(enter)
    await act(async () => { enter.props.onClick() })
    assert.equal(entered, 1)
  } finally {
    await act(async () => root?.unmount())
    restore()
  }
})

test('从契约本地切换清单，往返保留草稿，点击确认时才提交第二步', async () => {
  const restore = installRendererDom()
  let root: ReactTestRenderer | undefined
  const submitted: unknown[] = []
  const workflow = planningWorkflow({ state: { application_planning_interrupt: {
    gateId: 'step3', phase: 'planning_stage_entry',
    clarification: { technicalPlanningStep: 3, planningInputs: {
      pages: [{ pageId: 'list', name: '列表', path: '/list', actions: [] }], items: [], sources: []
    } }
  } } })
  try {
    await act(async () => {
      root = create(createElement(TechnicalPlanningWorkspace, {
        workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
        generating: false, preparingTemplate: false, workflow,
        onSubmit: async answers => { submitted.push(answers) }
      }))
    })
    /** 通过步骤按钮切换，确保没有提交工作流操作。 */
    const openStep = (label: string): void => {
      act(() => { root!.root.findByProps({ 'aria-label': '打开' + label }).props.onClick() })
      assert.equal(submitted.length, 0)
    }
    openStep('API 契约清单')
    const checkbox = root!.root.findByType(Checkbox)
    act(() => { checkbox.props.onChange({ target: { checked: true } }) })
    openStep('API 契约设计')
    openStep('API 契约清单')
    assert.equal(root!.root.findByType(Checkbox).props.checked, true)
    const submit = root!.root.findAllByType('button').find(button =>
      button.findAllByType('span').some(span => span.children.join('') === '确认清单'))
    assert.ok(submit)
    await act(async () => { submit.props.onClick() })
    assert.deepEqual(submitted, [{ __applicationPlanningAction: 'confirm_planning_step',
      technicalPlanningStep: { step: 2, items: [] } }])
  } finally {
    await act(async () => root?.unmount())
    restore()
  }
})

test('步骤切换的稀疏运行帧保留计划阶段交接与当前步骤，避免页面闪烁', async () => {
  const application = { id: 'app', appName: '简单api应用', workspaceRoot: '/workspace/app' } as ApplicationConfig
  const lifecycle = { revision: 1 } as ApplicationLifecycle
  const current: ApplicationPlanningCurrentState = {
    application,
    lifecycle,
    threadId: 'thread-planning',
    transportState: 'running',
    connection: { state: 'connected', requestGeneration: 1 },
    workflow: planningWorkflow({
      state: {
        phase: 'planning_stage_entry',
        planning_stage_handoff: { targetPhase: 'planning' },
        application_planning_interrupt: {
          gateId: 'ui_designs:step2', phase: 'planning_stage_entry',
          clarification: { technicalPlanningStep: 2, planningInputs: { pages: [], items: [], sources: [] } }
        }
      }
    })
  }
  // 模拟步骤提交瞬间后端发送的稀疏运行首帧（不含 planning_stage_handoff 和 interrupt）。
  const next = reduceApplicationPlanningCurrentState(current, {
    type: 'workflow_received', applicationId: 'app', threadId: 'thread-planning',
    workflow: {
      runId: 'run-step-2', threadId: 'thread-planning', events: [],
      summary: { status: 'running', phase: 'planning_stage_entry' },
      state: { phase: 'planning_stage_entry' }
    }
  })
  const merged = next.workflow
  assert.equal(deriveWorkbenchPhase(lifecycle, merged, 'planning'), 'planning')

  let releaseSubmit!: () => void
  let root: ReactTestRenderer | undefined
  const restore = installRendererDom()
  try {
    await act(async () => {
      root = create(createElement(TechnicalPlanningWorkspace, {
        workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
        generating: false, preparingTemplate: false,
        workflow: planningWorkflow({
          state: {
            phase: 'planning_stage_entry',
            planning_stage_handoff: { targetPhase: 'planning' },
            application_planning_interrupt: {
              gateId: 'ui_designs:step2', phase: 'planning_stage_entry',
              clarification: { technicalPlanningStep: 2, planningInputs: {
                pages: [{ pageId: 'list', name: '列表', path: '/list' }],
                items: [], sources: []
              } }
            }
          }
        }),
        onSubmit: () => new Promise<void>((resolve) => { releaseSubmit = resolve })
      }))
    })
    // 使用无需接口的清单，隔离文本框布局测量，只验证提交过渡帧。
    act(() => root!.root.findByType(Checkbox).props.onChange({ target: { checked: true } }))
    const confirmButton = root!.root.findAllByType('button').find((node) =>
      node.findAllByType('span').map((s) => s.children.join('')).join('').replaceAll(' ', '') === '确认清单'
    )
    assert.ok(confirmButton)
    act(() => { confirmButton.props.onClick() })
    await act(async () => {
      root!.update(createElement(TechnicalPlanningWorkspace, {
        workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
        generating: true, preparingTemplate: false,
        workflow: merged,
        onSubmit: () => new Promise<void>((resolve) => { releaseSubmit = resolve })
      }))
    })
    const currentItem = root!.root.findAllByType('li').find((li) => li.props['aria-current'] === 'step')
    assert.ok(currentItem)
    assert.equal(currentItem.findByType('strong').children.join(''), 'API 契约清单')
    assert.equal(root!.root.findAllByProps({ className: 'devagent-technical-planning-progress' }).length, 0)
    await act(async () => { releaseSubmit() })
  } finally {
    await act(async () => root?.unmount())
    restore()
  }
})

test('工程类型切换后只显示对应技术配置字段', () => {
  /** 渲染使用真实 Ant Design 表单的技术配置：仅 engineering.type === 'frontend' 为纯前端模式。 */
  function Configuration({ frontendOnly }: { frontendOnly: boolean }): ReturnType<typeof createElement> {
    const [form] = Form.useForm<ApplicationDraft>()
    const config: TechnicalPlanningConfiguration = {
      configRevision: 1,
      ...(frontendOnly ? { engineering: { type: 'frontend', backendSourceId: 'ext-news', backendUrl: 'https://news-sz.example.com' } } : {}),
      menuRootPath: '/page',
      useBuiltin: false,
      auth: { enable: false, yht: initialApplicationDraft.auth.yht }, hasPrivateKey: false, runiu: { enabled: false },
      authorization: { enabled: false, initialAdministratorSubjects: [] }, lockedCapabilities: {}
    }
    return createElement(TechnicalConfigurationForm, {
      config, form, busy: false, workspaceRoot: '/workspace/app',
      onOpenExternalApis: () => undefined, onFinish: () => undefined
    })
  }
  const defaultMode = renderToStaticMarkup(createElement(Configuration, { frontendOnly: false }))
  const frontend = renderToStaticMarkup(createElement(Configuration, { frontendOnly: true }))
  for (const capability of ['模拟数据库', '一号通登录', '孺牛系统', '权限控制']) {
    assert.ok(defaultMode.includes(capability))
    assert.ok(!frontend.includes(capability))
  }
  // 两种工程类型均采用双单选卡片，并都在前端配置区块内提供页面根路由。
  for (const html of [defaultMode, frontend]) {
    assert.match(html, /前后端工程/)
    assert.match(html, /纯前端工程/)
    assert.match(html, /前端配置/)
    assert.match(html, /页面根路由/)
    assert.match(html, /\/page\/home/)
  }
  assert.match(frontend, /后端接口域/)
  assert.match(frontend, /维护接口域/)
  assert.doesNotMatch(defaultMode, /后端接口域/)
})

test('多选数据库表只改变关联资源，选源控件和只读详情均显示数据库', () => {
  const source: SourceChoice = { kind: 'table', tables: [
    { sourceId: 'db', table: 'product' }, { sourceId: 'db', table: 'category' }
  ] }
  for (const readOnly of [false, true]) {
    const html = renderToStaticMarkup(createElement(SourceRow, {
      name: '查询商品', source, readOnly, catalog: [], frontendOnly: false, runiuEnabled: false,
      runiuPending: false, disabled: false, loading: false, issue: '', onChange: () => undefined, onCreate: () => undefined
    }))
    assert.match(html, /数据库/)
    assert.doesNotMatch(html, /多表联查/)
  }
})

test('自动采用推荐时保留已有映射说明，手动换表不复用原推荐版本', () => {
  const source: SourceChoice = { kind: 'table', tables: [{ sourceId: 'db', table: 'product' }] }
  const snapshot: PlanningBatch = { mode: 'match', batchId: '', order: [], entries: {
    查询商品: { status: 'matched', source, matchId: 'match-product' }
  } }
  const edited = { ...source, usageRules: '只返回上架商品' }
  assert.deepEqual(sourceApprovals(snapshot, ['查询商品'], [edited]), [
    { target: '查询商品', matchId: 'match-product', source: edited }
  ])
  assert.deepEqual(sourceApprovals(snapshot, ['查询商品'], [
    { kind: 'table', tables: [{ sourceId: 'db', table: 'category' }] }
  ]), [])
})

test('批量生成统一勾选已绑定、手选和缺少来源的接口，仅匹配缺失项', () => {
  const items = ['已绑定', '待匹配', '已手选', '待匹配', '失效表', '待澄清'].map((name, index) =>
    ({ name, purpose: name, pageId: String(index) }))
  const table: SourceChoice = { kind: 'table', tables: [{ sourceId: 'db', table: 'product' }] }
  const issues = ['', '待选择', '', '待选择', '存在失效表', '']
  const sources = batchRows(items, [table, null, table, null, table, table], {}, issues, undefined, true)
  const batch: PlanningBatch = { batchId: '', mode: 'generate', order: [],
    entries: { 待澄清: { status: 'question', source: table, question: '需要哪些字段？' } } }
  const contracts = batchRows([items[0], items[5]], [table, table], {}, [], batch)
  const rows = batchCandidates({ items, builtin: false, runiu: false, pages: [] }, issues, sources, contracts)
  assert.deepEqual([...rows.values()].map(row => [row.target, row.selectable]), [
    ['已绑定', 'generate'], ['待匹配', 'match'], ['已手选', 'generate']
  ])
  const selected = new Map([['待匹配', '']])
  assert.ok(isSelected(rows.get('待匹配')!, selected))
  assert.ok(isSelected({ ...rows.get('待匹配')!, source: table, selectable: 'generate' }, selected))
})

test('生成失败后仍可按当前来源单独或批量生成，失效来源先处理配置', () => {
  const items = [{ name: '查询商品', pageId: 'list', purpose: '查询商品' }]
  const source: SourceChoice = { kind: 'table', tables: [{ sourceId: 'db', table: 'product' }] }
  const batch: PlanningBatch = { batchId: 'batch', mode: 'generate', order: ['查询商品'],
    entries: { 查询商品: { status: 'failed', source } } }
  const rows = batchRows(items, [source], {}, [''], batch)
  assert.equal(rows.get('查询商品')?.selectable, 'generate')
  assert.equal(batchCandidates({ items, builtin: false, runiu: false, pages: [] }, [''], new Map(), rows).size, 1)
  assert.equal(batchRows(items, [source], {}, ['表已失效'], batch).get('查询商品')?.selectable, undefined)
})

test('批量选源只补缺项，共用接口去重，保存失败时按草稿版本重试', () => {
  const names = ['商品列表', '查询库存', '已确认', '查询分类', '商品列表', '商品详情', '待编排']
  const items = names.map((name, index) => ({ name, pageId: String(index), purpose: name }))
  const table: SourceChoice = { kind: 'table', tables: [{ sourceId: 'db', table: 'product' }] }
  const contract = { markdown: '商品列表', group: { endpoints: [{}] }, fingerprint: 'product' }
  const sources: (SourceChoice | null)[] = [table, null, table, { kind: 'external' }, table, null,
    { kind: 'compose', operations: [{ sourceId: 'api', directoryId: 'stock', operationId: 'get' }] }]
  const batch: PlanningBatch = {
    batchId: 'batch', mode: 'generate', order: names.slice(0, 2),
    entries: { 商品列表: { status: 'ready', source: table, draftId: 'v2', contract },
      查询库存: { status: 'question', question: '库存来自哪个服务？' } }
  }
  const rows = Array.from(batchRows(items, sources, { 已确认: contract }, [], batch).values())
  assert.deepEqual(rows.map(row => row.target), ['商品列表', '查询库存', '查询分类', '商品详情', '待编排'])
  assert.deepEqual(rows.filter(row => row.missingSource).map(row => row.target), ['查询库存', '查询分类', '商品详情'])
  assert.deepEqual(rows.filter(row => row.selectable === 'generate').map(row => row.target), ['查询分类', '商品详情', '待编排'])
  for (const id of ['', 'v1']) {
    assert.deepEqual(selectedDrafts(rows, new Map([['商品列表', id]])), [])
  }
  const selected = new Map([['商品列表', 'v2'], ['查询库存', 'v1']])
  assert.deepEqual(selectedDrafts(rows, selected), [{ target: '商品列表', draftId: 'v2' }])
  sources[0] = { kind: 'table', tables: [{ sourceId: 'db', table: 'product2' }] }
  const changed = batchRows(items, sources, {}, [], batch)
  assert.equal(changed.get('商品列表')?.changed, true)
  assert.deepEqual(selectedDrafts([...changed.values()], selected), [])
})

test('待澄清接口不能批量确认，切换来源后旧答案失效', () => {
  const items = [{ pageId: 'list', name: '商品', purpose: '商品价格' }]
  const source: SourceChoice = { kind: 'table', tables: [{ sourceId: 'db', table: 'product' }] }
  const batch: PlanningBatch = {
    batchId: '', order: [], mode: 'generate', entries: {
      商品: { status: 'question', source, problemKind: 'clarify', review: {
        id: 'q', feedback: '', decisions: { mode: '', answers: [['元']], note: '' },
        problems: { gaps: [], questions: [{ question: '单位？', evidence: '未注明', options: [], multiple: false }] }
      } }
    }
  }
  const row = batchRows(items, [source], {}, [], batch).get('商品')!
  assert.equal(row.changed, false)
  assert.equal(row.selectable, undefined)
  assert.deepEqual(selectedDrafts([row], new Map([['商品', 'old']])), [])
  assert.equal(batchRows(items, [null], {}, [], batch).get('商品')?.changed, true)
})

test('契约目录保留清单下标，批量确认对跨页共享接口去重', () => {
  const items = ['查询价格', '查询库存', '商品分类', '查询价格', '购买记录'].map((name, index) =>
    ({ pageId: index < 3 ? 'list' : 'detail', name, purpose: name }))
  const source: SourceChoice = { kind: 'table', tables: [{ sourceId: 'db', table: 'product' }] }
  const contract = { markdown: '订货', group: { endpoints: [{}] }, fingerprint: 'fp' }
  const batch: PlanningBatch = {
    batchId: 'batch', mode: 'generate', order: ['查询价格', '查询库存', '商品分类'], entries: {
      查询价格: { status: 'ready', source, draftId: 'price', contract },
      查询库存: { status: 'question', question: '缺少库存' },
      商品分类: { status: 'ready', source, draftId: 'category', contract }
    }
  }
  // 重新进入时只允许重试完整结果，自动保存中的单项和批量结果均不显示重试入口。
  assert.deepEqual([...retryableSaves(batch, new Set())], ['查询价格', '商品分类'])
  assert.deepEqual([...retryableSaves(batch, new Set(['查询价格']))], ['商品分类'])
  assert.deepEqual([...retryableSaves(batch, new Set(['查询价格']), '商品分类')], [])
  // 本轮只生成价格，不能重复保存共用接口、待澄清接口或上一轮的分类草稿。
  assert.deepEqual(generatedDrafts(batch, ['查询价格', '查询库存', '查询价格']), [
    { target: '查询价格', draftId: 'price' }
  ])
  const rows = batchRows(items, [source, null, source, source, null], {}, [], batch)
  assert.deepEqual(Array.from(contractListView(items)), [['list', [0, 1, 2]], ['detail', [3, 4]]])
  assert.equal(rows.size, 4)
  const selected = new Map([['查询价格', 'price'], ['商品分类', 'category']])
  assert.deepEqual(selectedDrafts(Array.from(rows.values()), selected), [
    { target: '查询价格', draftId: 'price' }, { target: '商品分类', draftId: 'category' }
  ])
  assert.equal(isSelected(rows.get('商品分类')!, selected), true)
  const updated = batchRows(items, [null, null, source, null, null], {}, [], batch)
  assert.equal(isSelected(updated.get('查询价格')!, selected), false)
})

test('续跑只包含本批中断项和排队项，跳过已确认、已返回问题和失败的接口', () => {
  const batch: PlanningBatch = {
    mode: 'generate', batchId: 'batch', order: ['已确认', '草稿', '问题', '失败', '中断', '未开始'],
    entries: {
      草稿: { status: 'ready' }, 问题: { status: 'question' }, 失败: { status: 'failed' },
      中断: { status: 'interrupted' }, 未开始: { status: 'queued' }, 其他批次: { status: 'queued' }
    }
  }
  assert.deepEqual(remainingTargets(batch), ['中断', '未开始'])
  batch.entries.中断 = { status: 'ready' }
  assert.deepEqual(remainingTargets(batch), ['未开始'])
})

/** 手选编排后不触发推荐，已有说明不影响契约预览。 */
test('仅根据需求生成契约时不要求输入规则或选择资源', () => {
  const items = [{ pageId: 'orders', name: '查询订单', purpose: '订单分页查询' }]
  const source: SourceChoice = { kind: 'compose' }
  const contract = { markdown: '订单', group: { endpoints: [{}] }, fingerprint: 'fp' }
  const batch: PlanningBatch = {
    mode: 'generate', batchId: 'test', order: ['查询订单'],
    entries: { 查询订单: { status: 'ready', source, draftId: 'd', contract } }
  }
  assert.equal(batchRows(items, [source], {}, [], undefined, true).get('查询订单')?.missingSource, false)
  assert.equal(batchRows(items, [source], {}, []).get('查询订单')?.selectable, 'generate')
  assert.equal(batchRows(items, [source], {}, [], batch).get('查询订单')?.selectable, 'confirm')
  assert.equal(batchRows(items, [{ kind: 'compose', rules: '返回订单' }], {}, [], batch).get('查询订单')?.changed, false)
  const html = renderToStaticMarkup(createElement(TechnicalPlanningWorkspace, {
    workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
    generating: false, preparingTemplate: false, onSubmit: async () => undefined,
    workflow: planningWorkflow({ state: {
      phase: 'planning_stage_entry', planning_stage_handoff: { targetPhase: 'planning' },
      application_planning_interrupt: {
        gateId: 'ui_designs:step3', phase: 'planning_stage_entry',
        clarification: { technicalPlanningStep: 3, planningInputs: {
          pages: [{ pageId: 'orders', name: '订单', path: '/orders' }], items,
          sources: [source], contracts: {}, builtin: false, runiu: false
        } }
      }
    } })
  }))
  assert.match(html, /开发阶段配置编排逻辑/)
  assert.doesNotMatch(html, /请填写编排规则|AI 生成编排逻辑|选择数据表|待填写编排规则/)
})

test('步骤 2–5 统一以前后端完整契约流渲染，不含纯前端跳过分支', () => {
  const pages = [{ pageId: 'intro', name: '简介', path: '/page/intro' },
    { pageId: 'button-page', name: '按钮页面', path: '/page/button-page' }]
  const items = [{ pageId: 'button-page', name: '查询订单', purpose: '查询订单列表' }]
  const contract = {
    group: {
      id: 'order', name: '订单', base_path: '/api/orders', entity_ids: [],
      endpoints: [{ id: 'order.query', name: '查询订单', method: 'GET', path: '/api/orders' }]
    },
    fingerprint: 'fp-1'
  }
  const step3Html = renderToStaticMarkup(createElement(TechnicalPlanningWorkspace, {
    workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
    generating: false, preparingTemplate: false,
    workflow: planningWorkflow({
      state: {
        phase: 'planning_stage_entry',
        planning_stage_handoff: { targetPhase: 'planning' },
        application_planning_interrupt: {
          gateId: 'ui_designs:step3', phase: 'planning_stage_entry',
          clarification: {
            technicalPlanningStep: 3,
            planningInputs: {
              pages, items, sources: [{ kind: 'compose', rules: '按订单编号查询，无结果返回空列表' }],
              contracts: {}, builtin: false, runiu: false
            }
          }
        }
      }
    }),
    onSubmit: async () => undefined
  }))
  assert.match(step3Html, /aria-label="契约完成进度"/)
  assert.match(step3Html, /管理数据库表/)
  assert.match(step3Html, /管理与调试外部 API/)
  assert.match(step3Html, /生成契约/)
  assert.doesNotMatch(step3Html, /确认并生成|核对来源|确认来源并设计契约/)
  assert.match(step3Html, /回到第一步/)
  assert.match(step3Html, /静态页面.*无需调用接口/)
  assert.match(step3Html, /动态页面.*1 项契约/)
  assert.match(step3Html, /页面 \/ API 契约.*来源类型.*具体资源.*状态.*操作/)
  assert.doesNotMatch(step3Html, /搜索接口或页面|筛选接口状态/)
  assert.match(step3Html, /生成技术规划/)
  assert.match(step3Html, /aria-label="页面与接口"/)
  assert.doesNotMatch(step3Html, /接口目录/)
  assert.doesNotMatch(step3Html, /aria-label="契约视图"/)
  assert.match(step3Html, /aria-label="查询订单的来源类型"/)
  assert.doesNotMatch(step3Html, /放弃契约/)
  assert.doesNotMatch(step3Html, /AI 批量生成契约|确认所选契约/)
  assert.doesNotMatch(step3Html, /跳过应用 API/)

  const step4Html = renderToStaticMarkup(createElement(TechnicalPlanningWorkspace, {
    workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
    generating: false, preparingTemplate: false,
    workflow: planningWorkflow({
      state: {
        phase: 'planning_stage_entry',
        planning_stage_handoff: { targetPhase: 'planning' },
        application_planning_interrupt: {
          gateId: 'ui_designs:step4', phase: 'planning_stage_entry',
          clarification: {
            technicalPlanningStep: 4,
            planningInputs: {
              pages, items, sources: [{ kind: 'compose', rules: '按订单编号查询，无结果返回空列表' }],
              contracts: { 查询订单: contract }, builtin: false, runiu: false
            }
          }
        }
      }
    }),
    onSubmit: async () => undefined
  }))
  assert.match(step4Html, /查看契约/)
  assert.match(step4Html, /1 \/ 1 已完成/)
  assert.doesNotMatch(step4Html, /已填写编排规则|待填写编排规则/)
  assert.doesNotMatch(step4Html, /接口目录|放弃契约/)
  assert.doesNotMatch(step4Html, /跳过应用 API/)

  const step5Html = renderToStaticMarkup(createElement(DocPanel, {
    content: '',
    structuredDocument: 'technical-plan',
    technicalPlan: {
      architecture: {}, entities: [], api_contracts: [contract.group], pages: [],
      confirmation_status: 'pending_user_confirmation'
    },
    productPlan: { pages: [] }
  }))
  assert.match(step5Html, /API 契约/)
  assert.match(step5Html, /接口权限绑定/)
  assert.doesNotMatch(step5Html, /建表 DDL/)
})

test('工程类型锁定后禁用双单选与页面根路由并展示提示，纯前端后端接口域仍可切换', () => {
  /** 渲染带工程类型锁定态的技术配置表单。 */
  function LockedConfig({ frontendOnly, locked }: { frontendOnly: boolean; locked: boolean }): ReturnType<typeof createElement> {
    const [form] = Form.useForm<ApplicationDraft>()
    const config: TechnicalPlanningConfiguration = {
      configRevision: 2,
      ...(frontendOnly ? { engineering: { type: 'frontend', backendSourceId: 'ext-news', backendUrl: 'https://news-sz.example.com' } } : {}),
      menuRootPath: '/page',
      useBuiltin: false,
      auth: { enable: false, yht: initialApplicationDraft.auth.yht }, hasPrivateKey: false, runiu: { enabled: false },
      authorization: { enabled: false, initialAdministratorSubjects: [] },
      lockedCapabilities: { login: false, authorization: false, engineering: locked }
    }
    return createElement(TechnicalConfigurationForm, {
      config, form, busy: false, workspaceRoot: '/workspace/app',
      onOpenExternalApis: () => undefined, onFinish: () => undefined
    })
  }

  const unlockedHtml = renderToStaticMarkup(createElement(LockedConfig, { frontendOnly: true, locked: false }))
  const lockedFrontendHtml = renderToStaticMarkup(createElement(LockedConfig, { frontendOnly: true, locked: true }))
  const lockedFullstackHtml = renderToStaticMarkup(createElement(LockedConfig, { frontendOnly: false, locked: true }))

  assert.doesNotMatch(unlockedHtml, /已锁定，不可再修改/)
  assert.match(unlockedHtml, /type="radio"[^>]*checked=""[^>]*value="frontend"|type="radio"[^>]*value="frontend"[^>]*checked=""/)
  assert.match(lockedFrontendHtml, /已锁定，不可再修改/)
  assert.match(lockedFrontendHtml, /aria-label="页面根路由"[^>]*disabled=""/)
  assert.match(lockedFrontendHtml, /aria-label="后端接口域"/)
  assert.doesNotMatch(lockedFrontendHtml, /ant-select-disabled[^>]*aria-label="后端接口域"/)
  assert.match(lockedFullstackHtml, /已锁定，不可再修改/)
  assert.match(lockedFullstackHtml, /aria-label="页面根路由"[^>]*disabled=""/)
})

test('纯前端模式下技术架构仅展示前端层，隐藏后端与数据库', () => {
  const fullArchitecture = {
    frontend: '基于单页应用生成页面、路由和外部 API 客户端。',
    backend: '后端技术栈固定为 Java8 + Springboot，提供真实 HTTP API、资源接口和业务契约实现。',
    data: '数据库固定使用 MySQL8，缓存固定使用 Redis。'
  }
  const frontendOnlyHtml = renderToStaticMarkup(createElement(ArchitectureSection, {
    architecture: fullArchitecture,
    frontendOnly: true,
    hasBaseline: false,
    sectionKey: 'architecture'
  }))
  assert.match(frontendOnlyHtml, /前端/)
  assert.doesNotMatch(frontendOnlyHtml, /后端|数据库|Java8|MySQL8/)

  // 即使未显式传入 frontendOnly，只有 frontend 字段的纯前端规划同样只展示前端层。
  const frontendOnlyPlanHtml = renderToStaticMarkup(createElement(ArchitectureSection, {
    architecture: { frontend: '基于单页应用生成页面、路由和外部 API 客户端。' },
    hasBaseline: false,
    sectionKey: 'architecture'
  }))
  assert.match(frontendOnlyPlanHtml, /前端/)
  assert.doesNotMatch(frontendOnlyPlanHtml, /后端|数据库/)

  // 默认前后端模式继续完整展示前端、后端和数据库三层。
  const fullstackHtml = renderToStaticMarkup(createElement(ArchitectureSection, {
    architecture: fullArchitecture,
    frontendOnly: false,
    hasBaseline: false,
    sectionKey: 'architecture'
  }))
  assert.match(fullstackHtml, /前端/)
  assert.match(fullstackHtml, /后端/)
  assert.match(fullstackHtml, /数据库/)
})
