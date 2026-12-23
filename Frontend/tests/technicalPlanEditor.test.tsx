import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { Checkbox, Form } from 'antd'
import { installRendererDom } from './rendererDomHarness'
import DocPanel from '../src/renderer/src/components/AiChatPanel/components/DocPanel'
import { ArchitectureSection } from '../src/renderer/src/components/AiChatPanel/components/DocPanel/TechnicalPlanDocSections'
import TechnicalPlanningWorkspace from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace'
import TechnicalConfigurationForm from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/TechnicalConfigurationForm'
import { batchRows, contractListView, isSelected, remainingTargets, selectedDrafts } from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/planningBatch'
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

test('计划阶段首帧显示全部五个步骤并定位技术配置', () => {
  const html = renderToStaticMarkup(createElement(TechnicalPlanningWorkspace, {
    workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: true,
    generating: false, preparingTemplate: false, onSubmit: async () => undefined
  }))
  assert.match(html, /aria-current="step"[^>]*>.*?技术配置/)
  for (const step of ['技术配置', '页面/API 清单', 'API 契约', '生成规划', '确认规划']) {
    assert.ok(html.includes(step), step)
  }
  assert.doesNotMatch(html, /文档将在此生成|已完成/)
})

test('第四步执行生成规划，第五步展示规划并由确认技术规划自动进入开发阶段', async () => {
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
  assert.match(step4Html, /aria-current="step"[^>]*>.*?生成规划/)
  assert.match(step4Html, />生成规划<\/span><\/button>|>生成规划<\/button>/)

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
    assert.ok(buttons.includes('回到第一步'))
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
    await act(async () => {
      root!.update(createElement(TechnicalPlanningWorkspace, {
        workspaceRoot: '/workspace/app', applicationId: 'app', readOnly: false,
        generating: false, preparingTemplate: false,
        workflow: readyWorkflow, plan: confirmedPlan, product: productPlan,
        onSubmit: async (answers) => { submitted.push(answers) },
        onEnterDevelopment: async () => { entered += 1 }
      }))
    })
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
    openStep('页面/API 清单')
    const checkbox = root!.root.findByType(Checkbox)
    act(() => { checkbox.props.onChange({ target: { checked: true } }) })
    openStep('API 契约')
    openStep('页面/API 清单')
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
                items: [{ pageId: 'list', name: '查询列表', purpose: '分页读取列表' }], sources: []
              } }
            }
          }
        }),
        onSubmit: () => new Promise<void>((resolve) => { releaseSubmit = resolve })
      }))
    })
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
    assert.equal(currentItem.findByType('strong').children.join(''), '页面/API 清单')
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

test('批量选源只补缺项，共用接口去重，勾选生成不代表确认', () => {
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

test('步骤 2–5 统一以前后端完整契约流渲染，不含纯前端跳过分支', () => {
  const pages = [{ pageId: 'button-page', name: '按钮页面', path: '/page/button-page' }]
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
              contracts: { 查询订单: contract }, builtin: false, runiu: false
            }
          }
        }
      }
    }),
    onSubmit: async () => undefined
  }))
  assert.match(step3Html, /aria-label="契约确认进度"/)
  assert.match(step3Html, /管理数据库表/)
  assert.match(step3Html, /管理与调试外部 API/)
  assert.match(step3Html, /查看编排规则/)
  assert.doesNotMatch(step3Html, /搜索接口或页面|筛选接口状态/)
  assert.match(step3Html, /核对规划/)
  assert.match(step3Html, /aria-label="页面与接口"/)
  assert.match(step3Html, /aria-label="接口目录"/)
  assert.match(step3Html, /aria-label="契约视图"/)
  assert.match(step3Html, /aria-label="查询订单的处理页面"/)
  assert.match(step3Html, /放弃契约/)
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
  assert.match(step4Html, /生成前核对/)
  assert.match(step4Html, /按订单编号查询，无结果返回空列表/)
  assert.match(step4Html, /GET \/api\/orders/)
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
