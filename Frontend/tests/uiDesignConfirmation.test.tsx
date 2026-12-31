import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement, type ComponentProps } from 'react'
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer'
import { Button, Input, Modal, Select, Table, Typography, message } from 'antd'
import UiDesignConfirmationPanel from '../src/renderer/src/components/Welcome/UiDesignConfirmationPanel'
import UiDesignArtifactTable from '../src/renderer/src/components/Welcome/UiDesignArtifactTable'
import UiDesignLiveProgressCard from '../src/renderer/src/components/Welcome/UiDesignLiveProgressCard'
import UiDesignTemplatePicker from '../src/renderer/src/components/Welcome/UiDesignTemplatePicker'
import DesignErrorFallbackCard from '../src/renderer/src/components/DesignRenderer/DesignErrorFallbackCard'
import { watchUiDesignGeneration, type UiDesignLiveProgress, type UiDesignWatchSnapshot } from '../src/renderer/src/service/uiDesignLiveProgress'
import { DesignArtifactMaterialsContext } from '../src/renderer/src/components/AiChatPanel/components/DesignArtifactWorkspace/designArtifactMaterials'
import WorkflowRunCard from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard'
import { WorkbenchPhaseContext } from '../src/renderer/src/context/workbenchPhaseState'
import { WORKBENCH_PHASE_AGENTS } from '../src/renderer/src/workbenchPhase'
import type { WorkflowClarificationAnswers, WorkflowRunPayload } from '../src/renderer/src/typings'
import { RequirementMaterialReferencesContext } from '../src/renderer/src/service/requirementMaterials'
import type { RequirementMaterialReference, RequirementMaterialBinding } from '../src/renderer/src/service/requirementMaterials'
import { installRendererDom } from './rendererDomHarness'
import { useUiDesignReviewWorkflow } from '../src/renderer/src/components/AiChatPanel/components/MessageList/planningMessageWorkflow'

type Page = { pageId: string; name: string; status: string; code?: string }

/** 沿消息列表的真实展示选择器挂载卡片，覆盖运行中快照曾导致的卸载重建。 */
function ReviewHost(props: ComponentProps<typeof UiDesignConfirmationPanel>) {
  const workflow = useUiDesignReviewWorkflow(props.workflow, props.workspaceRoot)
  return workflow ? createElement(UiDesignConfirmationPanel, { ...props, workflow }) : null
}

/** 挂载真实设计稿确认面板，只控制上游工作流回执，不替换按钮或提交逻辑。 */
async function withPanel(run: (context: {
  root: () => ReactTestRenderer
  submissions: WorkflowClarificationAnswers[]
  transfers: string[]
  selections: string[]
  render: (
    pages: Page[],
    status?: string,
    disabled?: boolean,
    includePages?: boolean,
    phase?: string,
    options?: {
      runId?: string
      artifactView?: { pageId?: string }
      showPreview?: boolean
      activePageId?: string
      structuralInstruction?: string
      preserveProductReply?: boolean
      materials?: RequirementMaterialReference[]
      pageBindings?: RequirementMaterialBinding[]
      savingPageId?: string
    }
  ) => Promise<void>
}) => Promise<void>): Promise<void> {
  const restore = installRendererDom()
  // React Test Renderer 没有真实布局节点，尺寸观察器沿无 Element 宿主分支跳过测量。
  Reflect.deleteProperty(globalThis, 'Element')
  const createNode = document.createElement.bind(document)
  // 输入框自适应高度只需要固定尺寸宿主，不参与本次按钮和并发行为断言。
  document.createElement = ((tag: string) => Object.assign(createNode(tag), {
    removeAttribute: () => { }, scrollHeight: 24, style: {}
  })) as typeof document.createElement
  Object.assign(window, {
    matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }),
    getComputedStyle: () => ({
      getPropertyValue: (name: string) => name === 'box-sizing' ? 'border-box' : '0px'
    })
  })
  // 不访问真实工作区；声明 IPC 可用，避免组件启用无 IPC 的刷新定时器。
  Object.assign(window, {
    matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }),
    devAgentStudio: { workspace: { readUiDesigns: async () => ({}) } }
  })
  const submissions: WorkflowClarificationAnswers[] = []
  const transfers: string[] = []
  const selections: string[] = []
  let root: ReactTestRenderer | undefined
  /** 用真实状态帧驱动入队 Run 的开始和结束。 */
  const render = async (pages: Page[], status = 'requires_user_input', disabled = false, includePages = true,
    phase = 'ui_confirmation', options: {
      runId?: string
      artifactView?: { pageId?: string }
      showPreview?: boolean
      activePageId?: string
      structuralInstruction?: string
      preserveProductReply?: boolean
      materials?: RequirementMaterialReference[]
      pageBindings?: RequirementMaterialBinding[]
      savingPageId?: string
    } = {}): Promise<void> => {
    const runId = options.runId || 'design-run'
    const structuralInstruction = options.structuralInstruction || ''
    const workflow = {
      runId, threadId: 'design-thread',
      summary: {
        phase, status,
        clarification: includePages ? {
          mode: 'ui_design_confirmation',
          pages,
          ...(structuralInstruction ? {
            structural_change: true,
            structural_change_instruction: structuralInstruction
          } : {})
        } : undefined,
        productConversationResult: options.preserveProductReply ? {
          kind: 'out_of_scope', mutating: false, response: '暂不修改产品产物',
          presentation: { artifactPresentation: 'preserve' }
        } : undefined
      }
    } as unknown as WorkflowRunPayload
    await act(async () => {
      const panel = createElement(ReviewHost, {
        key: runId, workflow, disabled, showPreview: options.showPreview ?? false,
        artifactView: options.artifactView, activePageId: options.activePageId,
        onActivePageChange: options.artifactView ? (pageId) => { selections.push(pageId) } : undefined,
        onSubmit: (_workflow, answers) => { submissions.push(answers) },
        onTransferToProductAgent: (instruction) => { transfers.push(instruction) }
      })
      const element = options.materials ? createElement(RequirementMaterialReferencesContext.Provider, {
        value: {
          current: true, references: options.materials, pageBindings: options.pageBindings ?? [], savingPageId: options.savingPageId,
          retry: () => { }, setBinding: () => { }, readImage: async () => 'data:image/png;base64,aW1hZ2U='
        }
      }, panel) : panel
      if (root) root.update(element)
      else root = create(element, {
        /** 为真实 TextArea 的 ref 提供测量和选区所需的最小宿主。 */
        createNodeMock: () => Object.assign(new HTMLElement(), {
          getAttribute: () => null, value: '', placeholder: '', style: {},
          setSelectionRange: () => { }, focus: () => { }
        })
      })
    })
  }
  try { await run({ root: () => root!, submissions, transfers, selections, render }) } finally {
    if (root) await act(async () => { root!.unmount() })
    restore()
  }
}

/** 按样式角色定位真实 Ant Design 按钮，避免依赖页面布局或组件内部状态。 */
function buttons(root: ReactTestRenderer, role: string) {
  return root.root.findAllByType(Button).filter((button) => String(button.props.className).includes(role))
}

test('中央 UI 与进入计划阶段共用原型设计内容，不渲染旧完成卡或工作流外壳', async () => {
  const restore = installRendererDom()
  Object.assign(window, {
    matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }),
    devAgentStudio: { workspace: { readUiDesigns: async () => ({}) } }
  })
  let root: ReactTestRenderer | undefined
  const pages = [{
    pageId: 'home', name: '应用首页', status: 'confirmed',
    code: 'export default function Page() { return null }'
  }]
  const selections: string[] = []
  const submissions: WorkflowClarificationAnswers[] = []
  try {
    for (const phase of ['ui_confirmation', 'planning_stage_entry']) {
      const planningEntry = phase === 'planning_stage_entry'
      // 第三步的原生交接门没有 pages，页面展示读取当前设计产物，不能伪造 UI 确认门。
      const workflow = {
        runId: 'artifact-content-run', threadId: 'artifact-content-thread', events: [],
        state: { ui_designs: { pages, confirmation_status: planningEntry ? 'confirmed' : 'pending_user_confirmation' } },
        summary: {
          phase, status: 'requires_user_input', clarification: {
            mode: planningEntry ? 'planning_stage_entry_confirmation' : 'ui_design_confirmation',
            status: 'requires_user_input', ...(planningEntry ? {} : { pages })
          }
        }
      } as unknown as WorkflowRunPayload
      await act(async () => {
        const element = createElement(WorkbenchPhaseContext.Provider, {
          value: {
            phase: 'product', derivedPhase: 'product', reachedPhase: 'product', manualOverride: null, locked: false,
            agent: WORKBENCH_PHASE_AGENTS.product, recordReachedPhase: () => { }, switchPhase: () => { }, canEdit: () => true
          }
        }, createElement(WorkflowRunCard, {
          workflow, interactionAvailability: 'active', uiDesignArtifactView: {}, uiDesignPreview: true,
          onUiDesignActivePageChange: (pageId) => { selections.push(pageId) },
          onSubmitClarification: (_workflow, answers) => { submissions.push(answers) }
        }))
        if (root) root.update(element)
        else root = create(element)
      })
      const markup = JSON.stringify(root!.toJSON())
      assert.match(markup, /设计稿清单|共 1 个页面/)
      for (const label of ['页面', '生成方式', '模板 / 参考材料', '状态', '操作']) {
        assert.ok(markup.includes(label), `设计稿清单应包含列：${label}`)
      }
      assert.match(markup, /ui-design-artifact-table/)
      assert.match(markup, /已生成/)
      assert.match(markup, /查看设计稿/)
      if (planningEntry) {
        assert.doesNotMatch(markup, /重新配置/, '第三步只读查看不开放重新配置')
      } else {
        assert.match(markup, /重新配置/, '设计阶段已生成页面应沿原型提供重新配置入口')
      }
      assert.equal(root!.root.findAllByType(Select).length, 0, '已生成页面未点击重新配置前以纯文本展示来源，不渲染下拉框')
      assert.doesNotMatch(markup, /工作流执行|待确认事项|workflow-run-header|template-preparing-card|设计阶段已完成/)
      assert.doesNotMatch(markup, /换一换/, '已生成页面在清单中沿原型提供重新配置，换一换仍保留在单页')
      const panel = root!.root.findByType(UiDesignConfirmationPanel)
      assert.equal(panel.props.workflow, workflow, '展示不改写原交接门、阶段或当前工作流')
      const table = root!.root.findByType(UiDesignArtifactTable)
      assert.deepEqual(table.props.pages.map((page: Page) => page.pageId), ['home'])
      assert.equal(Boolean(table.props.disabled), false, '当前活动审阅门本身不额外锁定恢复动作')
      assert.equal(Boolean(table.props.readOnly), planningEntry, '第三步以纯文本查看，恢复前不能出现编辑控件')
      await act(async () => { table.props.onView('home') })
      if (planningEntry) await act(async () => { table.props.onGenerateTemplate('home', 'commonTable') })
    }
    for (const source of ['workflow', 'workbench']) {
      const workflow = {
        runId: 'entry-run', threadId: 'entry-thread', events: [],
        state: source === 'workflow' ? { ui_designs: { pages } } : {},
        summary: {
          phase: 'planning_stage_entry', status: 'requires_user_input', clarification: {
            mode: 'planning_stage_entry_confirmation', status: 'requires_user_input'
          }
        }
      } as unknown as WorkflowRunPayload
      await act(async () => {
        root!.update(createElement(WorkbenchPhaseContext.Provider, {
          value: {
            phase: 'product', derivedPhase: 'product', reachedPhase: 'product', manualOverride: null, locked: false,
            agent: WORKBENCH_PHASE_AGENTS.product, recordReachedPhase: () => { }, switchPhase: () => { }, canEdit: () => true
          }
        }, createElement(WorkflowRunCard, {
          workflow, interactionAvailability: 'active', uiDesignArtifactView: { pageId: 'home' }, uiDesignPreview: true,
          uiDesignSourcePages: source === 'workbench' ? pages : undefined,
          onSubmitClarification: (_workflow, answers) => { submissions.push(answers) }
        })))
      })
      assert.match(JSON.stringify(root!.toJSON()), /应用首页 · 设计稿|设计稿-应用首页/)
      assert.doesNotMatch(JSON.stringify(root!.toJSON()), /暂无可展示|template-preparing-card|设计阶段已完成/)
      assert.equal(root!.root.findByType(UiDesignConfirmationPanel).props.workflow, workflow)
    }
    assert.deepEqual(selections, ['home', 'home'], '两个节点都只通过原选页回调浏览')
    assert.deepEqual(submissions, [], '浏览与交接阶段的生成调用不能自动确认或推进')
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('技术规划阶段回切设计仍展示完整清单和单页面板，但历史内容只读', async () => {
  const restore = installRendererDom()
  Object.assign(window, {
    matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }),
    devAgentStudio: { workspace: { readUiDesigns: async () => ({}) } }
  })
  const pages = [{
    pageId: 'home', name: '应用首页', status: 'confirmed',
    code: 'export default function Page() { return null }'
  }]
  const submissions: WorkflowClarificationAnswers[] = []
  let root: ReactTestRenderer | undefined
  const workflow = {
    runId: 'technical-review', threadId: 'technical-thread', events: [],
    state: { ui_designs: { confirmation_status: 'confirmed', pages } },
    summary: {
      phase: 'technical_planning', status: 'requires_user_input', clarification: {
        mode: 'technical_plan_confirmation', status: 'requires_user_input'
      }
    }
  } as unknown as WorkflowRunPayload
  /** 模拟顶部手动切回设计，而后端仍停在技术规划确认门。 */
  const view = (artifactView: { pageId?: string }) => createElement(WorkbenchPhaseContext.Provider, {
    value: {
      phase: 'product', derivedPhase: 'planning', reachedPhase: 'planning', manualOverride: 'product', locked: false,
      agent: WORKBENCH_PHASE_AGENTS.product, recordReachedPhase: () => { }, switchPhase: () => { }, canEdit: () => true
    } as const
  }, createElement(WorkflowRunCard, {
    workflow, interactionAvailability: 'active', uiDesignArtifactView: artifactView, uiDesignPreview: true,
    uiDesignSourcePages: pages, uiDesignReadOnly: true, disabled: true,
    onSubmitClarification: (_workflow, answers) => { submissions.push(answers) }
  }))
  try {
    await act(async () => { root = create(view({})) })
    const table = root!.root.findByType(UiDesignArtifactTable)
    assert.equal(table.props.readOnly, true)
    assert.equal(root!.root.findAllByType(Select).length, 0, '历史完整表格直接显示来源文字，不渲染禁用下拉')
    assert.doesNotMatch(JSON.stringify(root!.toJSON()), /换一换|技术规划确认卡|确认并继续/)
    assert.match(JSON.stringify(root!.toJSON()), /应用首页|已生成|查看设计稿/)

    await act(async () => { root!.update(view({ pageId: 'home' })) })
    const heading = root!.root.find((node) => node.type === 'header' &&
      String(node.props.className).includes('ui-design-artifact-heading'))
    const labels = heading.findAllByType(Button).map((button) => button.props.children)
    assert.ok(labels.includes('放大'), '历史单页仍保留完整放大入口')
    assert.ok(!labels.includes('换一换'), '历史单页不重新开放生成')
    const expand = heading.findAllByType(Button).find((button) => button.props.children === '放大')
    assert.ok(expand)
    await act(async () => { expand.props.onClick() })
    assert.equal(root!.root.findAllByType(Modal).find((modal) =>
      String(modal.props.wrapClassName).includes('ui-design-fullscreen-modal'))?.props.open, true)
    assert.deepEqual(submissions, [])
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('已跳过页面沿原 AG-UI 门恢复，后端回到 UI 阶段后才重新编辑', async () => {
  const restore = installRendererDom()
  Object.assign(window, {
    matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }),
    devAgentStudio: { workspace: { readUiDesigns: async () => ({}) } }
  })
  const submissions: WorkflowClarificationAnswers[] = []
  let root: ReactTestRenderer | undefined
  const page = { pageId: 'orders', name: '订单列表', status: 'skipped' }
  const phaseContext = {
    phase: 'product', derivedPhase: 'product', reachedPhase: 'product', manualOverride: null, locked: false,
    agent: WORKBENCH_PHASE_AGENTS.product, recordReachedPhase: () => { }, switchPhase: () => { }, canEdit: () => true
  } as const
  /** 用同一原生门卡片驱动计划入口和恢复后的 UI 审阅帧。 */
  const view = (workflow: WorkflowRunPayload) => createElement(WorkbenchPhaseContext.Provider, { value: phaseContext },
    createElement(WorkflowRunCard, {
      workflow, interactionAvailability: 'active', uiDesignArtifactView: {}, uiDesignPreview: true,
      onSubmitClarification: (_workflow, answers) => { submissions.push(answers) }
    }))
  const planning = {
    runId: 'restore-run', threadId: 'restore-thread', events: [],
    state: { ui_designs: { confirmation_status: 'confirmed', pages: [page] } },
    summary: {
      phase: 'planning_stage_entry', status: 'requires_user_input', clarification: {
        mode: 'planning_stage_entry_confirmation', status: 'requires_user_input'
      }
    }
  } as unknown as WorkflowRunPayload
  try {
    await act(async () => { root = create(view(planning)) })
    const table = root!.root.findByType(UiDesignArtifactTable)
    assert.equal(table.props.readOnly, true)
    assert.equal(root!.root.findAllByType(Select).length, 0, '计划入口只读展示不再渲染下拉框')
    assert.doesNotMatch(JSON.stringify(root!.toJSON()), /添加 UI 截图|换一换/)
    const restoreButton = root!.root.findAllByType(Button).find((button) => button.props.children === '恢复')
    assert.ok(restoreButton, '已跳过页面在操作列提供恢复')
    await act(async () => { restoreButton.props.onClick() })
    assert.deepEqual(submissions, [{
      ui_design_action: { action: 'restore_ui_design', pageId: 'orders' }, __applicationPlanningAction: 'ui_action'
    }])
    assert.equal(root!.root.findByType(UiDesignArtifactTable).props.readOnly, true, '点击本身不能在前端解除只读')

    const restored = {
      ...planning,
      state: { ui_designs: { confirmation_status: 'pending_user_confirmation', pages: [{ ...page, status: 'pending' }] } },
      summary: {
        phase: 'ui_confirmation', status: 'requires_user_input', clarification: {
          mode: 'ui_design_confirmation', status: 'requires_user_input', pages: [{ ...page, status: 'pending' }]
        }
      }
    } as unknown as WorkflowRunPayload
    await act(async () => { root!.update(view(restored)) })
    assert.equal(root!.root.findByType(UiDesignArtifactTable).props.readOnly, false)
    assert.ok(root!.root.findAllByType(Select).length > 0, '收到后端 UI 审阅新帧后恢复下拉编辑')
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('产物设计清单不显示旧锚点或单页预览，浏览只调用选页回调', async () => {
  await withPanel(async ({ root, render, submissions, selections }) => {
    const pages = [{ pageId: 'a', name: '页面甲', status: 'pending' }, { pageId: 'b', name: '页面乙', status: 'generating' }]
    // Ant Design Table 的可见性效果需要宿主类型；本用例不启用真实布局测量。
    Object.defineProperty(globalThis, 'Element', { configurable: true, value: class { } })
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', { artifactView: {}, showPreview: true })
    assert.deepEqual(selections, [], '清单挂载不能自动定位第一页或触发生成')
    const view = root().root
    assert.equal(view.findAll((node) => node.type === 'aside').length, 0)
    assert.equal(view.findAll((node) => node.type === 'div' && String(node.props.className).endsWith('ui-design-card-preview')).length, 0)
    const table = view.findByType(UiDesignArtifactTable)
    assert.deepEqual(table.props.pages.map((page: Page) => page.pageId), ['a', 'b'])
    const browse = view.findAllByType(Button).filter((button) => button.props.children === '查看设计稿')
    assert.equal(browse.length, 1, '待生成页提供生成/跳过，生成中页保留查看设计稿进度入口')
    assert.equal(Boolean(browse[0].props.disabled), false, '生成中页面仍允许只读浏览进度')
    await act(async () => { browse[0].props.onClick() })
    assert.deepEqual(selections, ['b'], '浏览回调仅触发一次')
    assert.deepEqual(submissions, [])
  })
})

test('生成方式与参考下拉列出真实图片和 HTML，选择绑定不触发生成', async () => {
  const restore = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }) })
  let root: ReactTestRenderer | undefined
  const bindings: RequirementMaterialBinding[] = []
  let generated = 0
  const materials = [
    {
      materialId: 'image-home', name: '首页截图.png', kind: 'image' as const,
      relativePath: 'inputs/screenshots/home.png', mediaType: 'image/png', size: 1
    },
    {
      materialId: 'html-home', name: '首页原型.html', kind: 'html' as const,
      relativePath: 'inputs/materials/home.html', mediaType: 'text/html', size: 1
    }
  ]
  const view = (items = materials, key = 'with-materials') => createElement(DesignArtifactMaterialsContext.Provider, {
    value: { materials: items, loading: false }
  }, createElement(RequirementMaterialReferencesContext.Provider, {
    value: {
      current: true, references: [], pageBindings: [], retry: () => { },
      setBinding: (binding) => { bindings.push(binding) }
    }
  }, createElement(UiDesignArtifactTable, {
    key,
    pages: [{ pageId: 'page-a', name: '页面甲', status: 'pending' }],
    templates: [], templateDraftIds: {}, activePageId: '', actingPageIds: [], generationSlotsFull: false,
    savingScreenshotBinding: false, stoppingPageIds: [],
    onView: () => { }, onSelectTemplate: () => { }, onGenerateTemplate: () => { generated += 1 },
    onRegenerate: () => { generated += 1 }, onStop: () => { }
  })))
  try {
    await act(async () => { root = create(view()) })
    let selects = root.root.findAllByType(Select)
    assert.equal(selects.length, 1)
    assert.equal(selects[0].props.size, 'middle', '生成方式使用与模板按钮一致的标准控件高度')
    assert.equal(selects[0].props.popupClassName, 'xa-ui-design-artifact-select-popup', '浮层使用独立明暗主题样式')
    const modeOptionText = (label: unknown): string => {
      if (typeof label === 'string') return label
      const el = label as { props?: { children?: { props?: { children?: string } } | string } }
      if (typeof el?.props?.children === 'string') return el.props.children
      return String(el?.props?.children?.props?.children ?? '')
    }
    assert.deepEqual(selects[0].props.options.map((option: { label: unknown }) => modeOptionText(option.label)), ['默认', '页面模板', '原型或 UI 截图'])
    const defaultOptionLabel = selects[0].props.options[0].label as { props?: { title?: string } }
    assert.equal(defaultOptionLabel?.props?.title, '不参考任何材料（包括PRD文档、HTML原型、UI截图）以及页面模板')
    await act(async () => { selects[0].props.onChange('reference') })
    selects = root.root.findAllByType(Select)
    assert.equal(selects.length, 2)
    assert.deepEqual(selects[1].props.options.map((option: { label: string }) => option.label), ['首页截图.png', '首页原型.html'],
      '新建应用上传的截图和 HTML 原型都进入参考清单')
    assert.deepEqual(bindings, [], '只切换生成方式时不保存或生成')
    await act(async () => { selects[1].props.onChange('image-home') })
    assert.deepEqual(bindings, [{ pageId: 'page-a', mode: 'images', materialIds: ['image-home'], primaryMaterialId: 'image-home' }])
    await act(async () => { selects[1].props.onChange('html-home') })
    assert.deepEqual(bindings.at(-1), { pageId: 'page-a', mode: 'materials', materialIds: ['html-home'] },
      'HTML 使用单项 materials 合同，不伪造主要图片')
    assert.equal(generated, 0)

    await act(async () => root!.update(view([], 'empty')))
    selects = root.root.findAllByType(Select)
    assert.equal(selects.length, 1)
    assert.deepEqual(selects[0].props.options.map((option: { label: unknown }) => modeOptionText(option.label)), ['默认', '页面模板', '原型或 UI 截图'],
      '没有既有材料也保留参考方式，用户可直接添加 UI 截图')
    await act(async () => { selects[0].props.onChange('reference') })
    selects = root.root.findAllByType(Select)
    assert.equal(selects.length, 2)
    assert.deepEqual(selects[1].props.options, [])
    assert.equal(typeof selects[1].props.dropdownRender, 'function', '空材料下拉仍提供添加 UI 截图入口')
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('新增 UI 截图在点击生成时先保存识别结果再提交本页生成', async () => {
  const restore = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }) })
  let root: ReactTestRenderer | undefined
  const calls: string[] = []
  const materialId = 'b'.repeat(64)
  const reference: RequirementMaterialReference = {
    imageIndex: 0, kind: 'image', materialId, name: '新增.png', pageName: '页面甲',
    observations: '列表和查询区', visualNotes: '上方筛选下方表格'
  }
  const pageBindings: RequirementMaterialBinding[] = [{
    pageId: 'page-a', mode: 'images', materialIds: [materialId], primaryMaterialId: materialId
  }]
  let releaseUpload!: () => void
  const uploadGate = new Promise<void>((resolve) => { releaseUpload = resolve })
  try {
    /** 用真实表格串起新增截图保存、材料刷新和本页生成回调。 */
    const view = () => createElement(DesignArtifactMaterialsContext.Provider, {
      value: { materials: [], loading: false, refresh: () => { calls.push('refresh') } }
    }, createElement(RequirementMaterialReferencesContext.Provider, {
      value: {
        current: true, references: [], pageBindings: [], retry: () => { }, setBinding: () => { },
        addImage: async (file: File, pageId: string) => {
          calls.push(`save:${file.name}:${pageId}`)
          await uploadGate
          return { references: [reference], pageBindings }
        }
      }
    }, createElement(UiDesignArtifactTable, {
      pages: [{ pageId: 'page-a', name: '页面甲', status: 'pending' }],
      templates: [], templateDraftIds: {}, activePageId: '', actingPageIds: [], generationSlotsFull: false,
      savingScreenshotBinding: false, stoppingPageIds: [],
      onView: () => { }, onSelectTemplate: () => { }, onGenerateTemplate: () => { },
      onRegenerate: (pageId) => { calls.push(`generate:${pageId}`) }, onStop: () => { }
    })))
    await act(async () => { root = create(view()) })
    await act(async () => { root!.root.findAllByType(Select)[0].props.onChange('reference') })
    const dropdown = root!.root.findAllByType(Select)[1].props.dropdownRender(createElement('div'))
    let dropdownRoot: ReactTestRenderer | undefined
    await act(async () => { dropdownRoot = create(createElement('div', {}, dropdown)) })
    const input = dropdownRoot!.root.findAll((node) => node.type === 'input' && node.props.type === 'file')[0]
    const file = new File([new Uint8Array([1, 2, 3])], '新增.png', { type: 'image/png' })
    await act(async () => { input.props.onChange({ currentTarget: { files: [file], value: 'selected' } }) })
    await act(async () => { dropdownRoot!.unmount() })
    assert.match(JSON.stringify(root!.toJSON()), /待上传：新增\.png/)
    const generate = root!.root.findAllByType(Button).find((button) => button.props.children === '生成')
    assert.ok(generate)
    await act(async () => {
      generate.props.onClick()
      await Promise.resolve()
    })
    const inFlightMarkup = JSON.stringify(root!.toJSON())
    assert.match(inFlightMarkup, /正在识别：新增\.png/, '点击生成开始识别后应显示正在识别，不再显示待上传')
    assert.doesNotMatch(inFlightMarkup, /待上传：新增\.png/)
    assert.equal(root!.root.findAllByType(Select)[1].props.placeholder, '正在识别 UI 截图…')
    await act(async () => {
      releaseUpload()
      await Promise.resolve()
      await Promise.resolve()
    })
    assert.deepEqual(calls, ['save:新增.png:page-a', 'refresh', 'generate:page-a'],
      '保存成功后才刷新材料并生成，识别和保存不能晚于本次设计任务')
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('参考下拉支持新增单文件 HTML 与 HTML 工程 ZIP，拦截非 HTML ZIP，点击生成先识别保存再提交本页生成', async () => {
  const restore = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }) })
  let root: ReactTestRenderer | undefined
  const calls: string[] = []
  const materialId = 'b'.repeat(64)
  const reference: RequirementMaterialReference = {
    imageIndex: null, kind: 'html', materialId, name: '排期台.html', pageName: '排期台.html',
    observations: '甘特排期台原型', visualNotes: '浅灰底卡片工作台'
  }
  const pageBindings: RequirementMaterialBinding[] = [{
    pageId: 'page-a', mode: 'materials', materialIds: [materialId]
  }]
  try {
    const view = () => createElement(DesignArtifactMaterialsContext.Provider, {
      value: { materials: [], loading: false, refresh: () => { calls.push('refresh') } }
    }, createElement(RequirementMaterialReferencesContext.Provider, {
      value: {
        current: true, references: [], pageBindings: [], retry: () => { }, setBinding: () => { },
        addImage: async () => ({ references: [], pageBindings: [] }),
        addHtml: async (file: File, pageId: string) => {
          calls.push(`saveHtml:${file.name}:${pageId}`)
          return { references: [reference], pageBindings }
        }
      }
    }, createElement(UiDesignArtifactTable, {
      pages: [{ pageId: 'page-a', name: '页面甲', status: 'pending' }],
      templates: [], templateDraftIds: {}, activePageId: '', actingPageIds: [], generationSlotsFull: false,
      savingScreenshotBinding: false, stoppingPageIds: [],
      onView: () => { }, onSelectTemplate: () => { }, onGenerateTemplate: () => { },
      onRegenerate: (pageId) => { calls.push(`generate:${pageId}`) }, onStop: () => { }
    })))
    await act(async () => { root = create(view()) })
    await act(async () => { root!.root.findAllByType(Select)[0].props.onChange('reference') })
    const dropdown = root!.root.findAllByType(Select)[1].props.dropdownRender(createElement('div'))
    let dropdownRoot: ReactTestRenderer | undefined
    await act(async () => { dropdownRoot = create(createElement('div', {}, dropdown)) })
    const inputs = dropdownRoot!.root.findAll((node) => node.type === 'input' && node.props.type === 'file')
    assert.equal(inputs.length, 2, '下拉底部应同时提供 UI 截图与 HTML 原型两个上传入口')
    assert.equal(inputs[1].props.accept, '.html,.zip')

    // 1. 选入非标准 ZIP 文件应立即拦截报错，不进入待上传草稿。
    const badZip = new File([new TextEncoder().encode('not a zip')], '坏包.zip', { type: 'application/zip' })
    await act(async () => {
      inputs[1].props.onChange({ currentTarget: { files: [badZip], value: 'bad' } })
      await Promise.resolve()
      await Promise.resolve()
    })
    assert.match(JSON.stringify(root!.toJSON()), /不是有效的 ZIP/)

    // 2. 选入有效单文件 HTML 后点击生成，应先走 addHtml 保存绑定再刷新材料并生成。
    const htmlFile = new File(['<html><body><main>demo</main></body></html>'], '排期台.html', { type: 'text/html' })
    await act(async () => { inputs[1].props.onChange({ currentTarget: { files: [htmlFile], value: 'ok' } }) })
    await act(async () => { dropdownRoot!.unmount() })
    assert.match(JSON.stringify(root!.toJSON()), /待上传：排期台\.html/)
    assert.equal(root!.root.findAllByType(Select)[1].props.placeholder, '待上传 HTML 原型')
    const generate = root!.root.findAllByType(Button).find((button) => button.props.children === '生成')!
    await act(async () => {
      generate.props.onClick()
      await Promise.resolve()
      await Promise.resolve()
    })
    assert.deepEqual(calls, ['saveHtml:排期台.html:page-a', 'refresh', 'generate:page-a'])
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('默认模式清除旧参考绑定，只显示短横线并直接生成', async () => {
  const restore = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }) })
  let root: ReactTestRenderer | undefined
  const calls: string[] = []
  let pageBindings: RequirementMaterialBinding[] = [{
    pageId: 'page-a', mode: 'images', materialIds: ['image-a'], primaryMaterialId: 'image-a'
  }]
  /** 用共享绑定的真实更新驱动重新渲染，核对清除后才允许默认生成。 */
  const view = () => createElement(RequirementMaterialReferencesContext.Provider, {
    value: {
      current: true, references: [], pageBindings, retry: () => { },
      setBinding: (binding) => {
        calls.push('clear')
        pageBindings = [binding]
      }
    }
  }, createElement(UiDesignArtifactTable, {
    pages: [{ pageId: 'page-a', name: '页面甲', status: 'pending' }],
    templates: [], templateDraftIds: {}, activePageId: '', actingPageIds: [], generationSlotsFull: false,
    savingScreenshotBinding: false, stoppingPageIds: [],
    onView: () => { }, onSelectTemplate: () => { }, onGenerateTemplate: () => { },
    onRegenerate: () => { calls.push('generate') }, onStop: () => { }
  }))
  try {
    await act(async () => { root = create(view()) })
    await act(async () => { root!.root.findAllByType(Select)[0].props.onChange('default') })
    await act(async () => { root!.update(view()) })
    assert.deepEqual(pageBindings, [{ pageId: 'page-a', mode: 'none', materialIds: [] }])
    assert.equal(root!.root.findAllByType(Select).length, 1, '默认模式不再显示参考材料下拉')
    assert.equal(root!.root.findAll((node) => node.type === 'input' && node.props.type === 'file').length, 0)
    assert.equal(root!.root.findAllByType(Typography.Text)
      .filter((node) => node.props.children === '-').length, 1)
    const generate = root!.root.findAllByType(Button).find((button) => button.props.children === '生成')
    assert.ok(generate)
    assert.equal(generate.props.disabled, false)
    await act(async () => { generate.props.onClick() })
    assert.deepEqual(calls, ['clear', 'generate'], '先清除旧材料，再提交不带模板和材料的直接生成')
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('模板选择只更新草稿，操作列生成才提交所选模板', async () => {
  const restore = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }) })
  let root: ReactTestRenderer | undefined
  let drafts: Record<string, string> = {}
  const selections: string[] = []
  const generated: Array<{ pageId: string; templateId: string }> = []
  /** 用真实表格和模板按钮验证两阶段操作，不启动浏览器弹窗动画。 */
  const view = () => createElement(UiDesignArtifactTable, {
    pages: [{ pageId: 'page-a', name: '页面甲', status: 'pending' }],
    templates: [{ manifest: { id: 'layout-a', name: '通用列表' } }],
    templateDraftIds: drafts, activePageId: '', actingPageIds: [], generationSlotsFull: false,
    savingScreenshotBinding: false, stoppingPageIds: [],
    onView: () => { }, onSelectTemplate: (pageId) => { selections.push(pageId) },
    onGenerateTemplate: (pageId, templateId) => { generated.push({ pageId, templateId }) },
    onRegenerate: () => { }, onStop: () => { }
  })
  try {
    await act(async () => { root = create(view()) })
    await act(async () => { root!.root.findAllByType(Select)[0].props.onChange('template') })
    const templateButton = root.root.findAllByType(Button).find((button) => button.props.children === '选模板')
    assert.ok(templateButton, '模板单元格提供唯一选模板入口')
    await act(async () => { templateButton.props.onClick() })
    assert.deepEqual(selections, ['page-a'])
    assert.deepEqual(generated, [], '打开模板选择不能触发生成')

    drafts = { 'page-a': 'layout-a' }
    await act(async () => root!.update(view()))
    const generate = root.root.findAllByType(Button).find((button) => button.props.children === '生成')
    assert.ok(generate)
    assert.equal(generate.props.disabled, false)
    await act(async () => { generate.props.onClick() })
    assert.deepEqual(generated, [{ pageId: 'page-a', templateId: 'layout-a' }])
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('产物单页严格使用展示 pageId，中央不重复推进且原确认仍覆盖隐藏页', async () => {
  await withPanel(async ({ root, render, submissions, selections }) => {
    const pages = [{ pageId: 'a', name: '页面甲', status: 'generating' }, { pageId: 'b', name: '页面乙', status: 'pending' }]
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', { artifactView: { pageId: 'b' }, activePageId: 'a' })
    const content = JSON.stringify(root().toJSON())
    assert.match(content, /页面乙/)
    assert.doesNotMatch(content, /页面甲/)
    assert.equal(root().root.findAll((node) => node.type === 'aside').length, 0)
    assert.equal(root().root.findAll((node) => node.type === 'div' && String(node.props.className).endsWith('ui-design-card-preview')).length, 1)
    assert.match(content, /本页尚未生成设计稿|生成完成后可继续预览和调整/)
    const header = root().root.find((node) => node.type === 'div' && String(node.props.className).endsWith('ui-design-card-header'))
    const emptyActions = root().root.find((node) => node.type === 'div' && String(node.props.className).endsWith('ui-design-card-empty-actions'))
    /** 读取指定区域内的真实按钮顺序，确保操作没有同时出现在右上角和中央。 */
    const labels = (node: ReactTestInstance): string[] => node.findAllByType(Button).map((button) => String(button.props.children))
    assert.deepEqual(labels(header), [], '单页右上角不再重复选模板和生成')
    assert.deepEqual(labels(emptyActions), ['选模板', '生成'], '中央空状态按顺序提供选模板和生成')
    assert.equal(buttons(root(), 'ui-design-confirm-all-btn').length, 0, '推进按钮只在右侧产物对话展示')
    assert.deepEqual(selections, [])
    assert.deepEqual(submissions, [])

    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', { showPreview: true, activePageId: 'b' })
    assert.equal(buttons(root(), 'ui-design-confirm-all-btn')[0].props.disabled, true,
      '非嵌入消费者的隐藏页面仍属于同一全量确认门')
    await act(async () => { buttons(root(), 'ui-design-confirm-all-btn')[0].props.onClick() })
    assert.deepEqual(submissions, [])
    await render(pages.map((page) => ({ ...page, status: 'pending' })), 'requires_user_input', false, true,
      'ui_confirmation', { showPreview: true, activePageId: 'b' })
    await act(async () => { buttons(root(), 'ui-design-confirm-all-btn')[0].props.onClick() })
    assert.equal(submissions[0].__applicationPlanningAction, 'confirm')
    assert.equal(submissions[0].ui_design_confirmation, '确认全部设计稿')
  })
})

test('单页空态未选模板时生成按钮可直接按默认方式生成', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    const pages = [{ pageId: 'greeting', name: '问候展示页', status: 'pending' }]
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', { artifactView: { pageId: 'greeting' } })
    const emptyActions = root().root.find((node) => node.type === 'div' && String(node.props.className).endsWith('ui-design-card-empty-actions'))
    const generate = emptyActions.findAllByType(Button).find((button) => button.props.children === '生成')!
    assert.equal(generate.props.disabled, false, '未选模板时单页空态也允许直接按默认方式生成')
    await act(async () => { generate.props.onClick() })
    assert.equal(submissions.length, 1)
    assert.deepEqual(submissions[0].ui_design_action, { action: 'regenerate', pageId: 'greeting' })
  })
})

test('设计清单未提交的模板草稿切换至单页后自动失效，已生效的模板在清单与单页保持一致', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    Object.defineProperty(globalThis, 'Element', { configurable: true, value: class { } })
    const pendingPages = [{ pageId: 'greeting', name: '问候展示页', status: 'pending' }]
    // 1. 先在设计清单切到模板模式并挑选模板，但不点击生成。
    await render(pendingPages, 'requires_user_input', false, true, 'ui_confirmation', { artifactView: {} })
    const modeSelect = root().root.findAllByType(Select).find((item) => item.props['aria-label'] === '问候展示页的生成方式')!
    await act(async () => { modeSelect.props.onChange('template') })
    const pickBtn = root().root.findAllByType(Button).find((button) => button.props.children === '选模板')!
    await act(async () => { pickBtn.props.onClick() })
    const picker = root().root.findAllByType(Modal).find((modal) => modal.props.open)
    assert.ok(picker, '应打开模板选择弹窗')
    // 点击第一张模板卡片的「选择」按钮，再点底部「确定」保存草稿（不点生成）。
    const selectBtn = picker!.findAllByType(Button).find((button) => button.props.children === '选择')!
    assert.ok(selectBtn, '每张模板卡片应有独立的选择按钮')
    await act(async () => { selectBtn.props.onClick() })
    assert.equal(root().root.findAllByType(Modal).some((modal) => modal.props.open), true, '点击选择按钮不立即关闭弹窗')
    const okBtn = root().root.findAllByType(Modal).find((modal) => modal.props.open)!
      .findAllByType(Button).find((button) => button.props.children === '确定')!
    await act(async () => { okBtn.props.onClick() })
    assert.equal(submissions.length, 0, '确定模板仅暂存草稿，不直接生成')
    assert.equal(root().root.findAllByType(Button).some((button) => button.props.children === '选模板'), false,
      '在清单页内选完模板后当前行应先回显所选模板名')

    // 2. 未点生成即切到左侧「问候展示页」，未提交模板草稿应失效，按钮仍显示「选模板」。
    await render(pendingPages, 'requires_user_input', false, true, 'ui_confirmation', { artifactView: { pageId: 'greeting' } })
    const emptyActions = root().root.find((node) => node.type === 'div' && String(node.props.className).endsWith('ui-design-card-empty-actions'))
    const templateButton = emptyActions.findAllByType(Button)[0]
    assert.equal(templateButton.props.children, '选模板', '未点击生成时切换页面不能带入清单里的未提交模板草稿')

    // 3. 模板实际生效（后端写入 template_id）后，设计清单和单页都展示该模板名。
    const persistedPages = [{ pageId: 'greeting', name: '问候展示页', status: 'pending', template_id: 'multi-form' }] as unknown as Page[]
    await render(persistedPages, 'requires_user_input', false, true, 'ui_confirmation', { artifactView: { pageId: 'greeting' } })
    const syncedActions = root().root.find((node) => node.type === 'div' && String(node.props.className).endsWith('ui-design-card-empty-actions'))
    assert.notEqual(syncedActions.findAllByType(Button)[0].props.children, '选模板', '已生效模板应在单页显示具体模板名称')
  })
})

test('失效单页展示明确空态而不退回第一页，非嵌入消费者保留原锚点', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    const pages = [{ pageId: 'a', name: '页面甲', status: 'pending' }]
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', { artifactView: { pageId: 'missing' } })
    assert.match(JSON.stringify(root().toJSON()), /当前页面不在设计清单中/)
    assert.doesNotMatch(JSON.stringify(root().toJSON()), /页面甲/)
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', { showPreview: true })
    assert.equal(root().root.findAll((node) => node.type === 'aside').length, 1)
    assert.match(JSON.stringify(root().toJSON()), /页面甲/)
    assert.deepEqual(submissions, [])
  })
})

test('单页设计稿可从标题栏放大和缩小，预览不提交任何动作', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    const pages = [{
      pageId: 'a', name: '页面甲', status: 'confirmed',
      code: 'export default function Page() { return null }'
    }]
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', { artifactView: { pageId: 'a' } })
    const heading = root().root.find((node) => node.type === 'header' &&
      String(node.props.className).includes('ui-design-artifact-heading'))
    assert.deepEqual(heading.findAllByType(Button).map((button) => button.props.children)
      .filter((label) => ['换一换', '放大'].includes(String(label))), ['换一换', '放大'],
      '换一换位于放大左侧，卡片内不再重复操作')
    assert.equal(root().root.findAllByType(Button).filter((button) => button.props.children === '换一换').length, 1)
    const regenerateBtn = heading.findAllByType(Button).find((button) => button.props.children === '换一换')!
    const expand = root().root.findAllByType(Button).find((button) => button.props.children === '放大')
    assert.ok(expand, '单页标题区提供放大入口')
    assert.match(String(regenerateBtn.props.className), /ui-design-artifact-regenerate-btn/, '换一换使用强调样式类')
    assert.match(String(expand.props.className), /ui-design-preview-fullscreen-btn/, '放大使用轻量视觉工具样式类')
    assert.notEqual(regenerateBtn.props.className, expand.props.className, '换一换与放大按钮应区分视觉权重')
    await act(async () => { expand.props.onClick() })
    const fullscreen = root().root.findAllByType(Modal).find((modal) =>
      String(modal.props.wrapClassName).includes('ui-design-fullscreen-modal'))
    assert.ok(fullscreen)
    assert.equal(fullscreen.props.open, true)
    assert.equal(fullscreen.props.closable, false)
    let titleRoot: ReactTestRenderer | undefined
    await act(async () => { titleRoot = create(fullscreen.props.title) })
    const shrink = titleRoot!.root.findAllByType(Button).find((button) => button.props.children === '缩小')
    assert.ok(shrink, '全屏标题区提供缩小入口')
    await act(async () => { shrink.props.onClick() })
    await act(async () => { titleRoot!.unmount() })
    assert.equal(root().root.findAllByType(Modal).find((modal) =>
      String(modal.props.wrapClassName).includes('ui-design-fullscreen-modal'))?.props.open, false)
    assert.deepEqual(submissions, [])
  })
})

test('真实确认卡使用当前多图合同，保存参考期间不生成或确认', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    const pages = [{ pageId: 'a', name: '页面甲', status: 'pending' }]
    const materials: RequirementMaterialReference[] = [{
      imageIndex: 0, kind: 'image', materialId: 'image-a', name: '页面甲.png',
      pageName: '页面甲', observations: '查询与列表', visualNotes: '上方筛选下方表格'
    }]
    const pageBindings: RequirementMaterialBinding[] = [{ pageId: 'a', mode: 'images', materialIds: ['image-a'], primaryMaterialId: 'image-a' }]
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', { materials, pageBindings })
    assert.match(JSON.stringify(root().toJSON()), /设计参考/)
    assert.match(JSON.stringify(root().toJSON()), /截图参考 1/)
    assert.match(JSON.stringify(root().toJSON()), /查看原图/)
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', { materials, pageBindings, savingPageId: 'a' })
    const next = buttons(root(), 'ui-design-confirm-all-btn')[0]
    assert.equal(next.props.disabled, true)
    assert.equal(buttons(root(), 'ui-design-action-btn-regenerate')[0].props.disabled, true)
    await act(async () => { next.props.onClick(); buttons(root(), 'ui-design-action-btn-regenerate')[0].props.onClick() })
    assert.equal(submissions.length, 0)
    await render(pages, 'requires_user_input', true, true, 'ui_confirmation', { materials, pageBindings })
    assert.doesNotMatch(JSON.stringify(root().toJSON()), /设计参考|截图参考|查看原图/,
      '同会话历史卡不展示当前门的引用')
  })
})

test('部分已生成和未生成、失败、取消页面均允许下一步并提交显式确认', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    for (const status of ['pending', 'generation_failed', 'cancelled']) {
      await render([{ pageId: 'a', name: '页面甲', status: 'confirmed' }, { pageId: 'b', name: '页面乙', status }])
      const next = buttons(root(), 'ui-design-confirm-all-btn')[0]
      assert.equal(Boolean(next.props.disabled), false)
      await act(async () => { next.props.onClick() })
      assert.equal(submissions.at(-1)?.__applicationPlanningAction, 'confirm')
      assert.doesNotMatch(JSON.stringify(root().toJSON()), /请先完成全部页面设计稿/)
    }
  })
})

test('单页入队 Run 的中间空快照保留同一个面板及修改意见，刷新不提交规划动作', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    const pages = [{ pageId: 'a', name: '页面甲', status: 'pending' }]
    await render(pages)
    const original = root().root.findByType(UiDesignConfirmationPanel)
    await act(async () => { root().root.findByType(Input.TextArea).props.onChange({ target: { value: '保留修改意见' } }) })
    for (const phase of ['', 'ui_confirmation_review', 'ui_confirmation']) {
      await render([], 'running', true, false, phase)
      assert.equal(root().root.findByType(UiDesignConfirmationPanel), original)
      assert.equal(root().root.findByType(Input.TextArea).props.value, '保留修改意见')
    }
    await render([{ ...pages[0], status: 'queued' }])
    assert.equal(root().root.findByType(UiDesignConfirmationPanel), original)
    await act(async () => { buttons(root(), 'ui-design-refresh-btn')[0].props.onClick() })
    assert.equal(submissions.length, 0, '展示刷新不能通过 onSubmit 触发整轮规划同步')
    await render(pages, 'failed')
    assert.equal(root().root.findAllByType(UiDesignConfirmationPanel).length, 0, '真实失败不能被旧审阅卡遮住')
  })
})

test('排队、生成及停止未完成时禁止下一步，停止完成后可以继续', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    for (const status of ['queued', 'generating', 'stopping']) {
      await render([{ pageId: 'a', name: '页面甲', status }, { pageId: 'b', name: '页面乙', status: 'pending' }])
      assert.equal(buttons(root(), 'ui-design-confirm-all-btn')[0].props.disabled, true)
      assert.equal(Boolean(buttons(root(), 'ui-design-action-btn-regenerate')[0].props.disabled), false)
      const before = submissions.length
      await act(async () => { buttons(root(), 'ui-design-confirm-all-btn')[0].props.onClick() })
      assert.equal(submissions.length, before)
    }
    await render([{ pageId: 'a', name: '页面甲', status: 'cancelled' }, { pageId: 'b', name: '页面乙', status: 'pending' }])
    const next = buttons(root(), 'ui-design-confirm-all-btn')[0]
    assert.equal(Boolean(next.props.disabled), false)
    await act(async () => { next.props.onClick() })
    assert.equal(submissions.length, 1)
    assert.equal(submissions[0].__applicationPlanningAction, 'confirm')
  })
})

test('设计清单表格固定右侧操作列并收紧最小宽度，抽屉展开时操作列无需横向拖动即可见', async () => {
  const restore = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }) })
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => {
      root = create(
        <UiDesignArtifactTable
          pages={[{ pageId: 'home', name: '首页', status: 'pending' }]}
          templates={[]}
          templateDraftIds={{}}
          actingPageIds={[]}
          generationSlotsFull={false}
          savingScreenshotBinding={false}
          stoppingPageIds={[]}
          onView={() => { }}
          onSelectTemplate={() => { }}
          onGenerateTemplate={() => { }}
          onRegenerate={() => { }}
          onStop={() => { }}
        />
      )
    })
    const table = root!.root.findByType(Table)
    const columns = table.props.columns as Array<{ key?: string; className?: string; width?: number | string }>
    const actionsColumn = columns.find((column) => column.key === 'actions')
    assert.ok(actionsColumn)
    assert.match(String(actionsColumn.className), /ui-design-artifact-actions-col/, '操作列带右侧粘性固定样式类')
    assert.ok(Number(actionsColumn.width) >= 210 && Number(actionsColumn.width) <= 224,
      '操作列宽度既足够单行并排容纳查看设计稿与重新配置按钮，又保持右侧固定紧凑')
    const actionCells = root!.root.findAll((node) => (node.type === 'th' || node.type === 'td') &&
      String(node.props.className || '').includes('ui-design-artifact-actions-col'))
    assert.equal(actionCells.length, 2, '表头与数据行的操作单元格均应用粘性固定样式类')
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('模板选择弹窗点击图片才放大预览、点击空白处退出，卡片内按钮选中后由底部确定或取消收口', async () => {
  const restore = installRendererDom()
  const selected: string[] = []
  let closed = 0
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => {
      root = create(
        <UiDesignTemplatePicker open deferGeneration onSelect={(id) => { selected.push(id) }} onClose={() => { closed += 1 }} />
      )
    })
    const modal = root!.root.findByType(Modal)
    // 1. 卡片自身不绑定 onClick，复制介绍文案不会误选或关闭弹窗。
    const cards = modal.findAll((node) => node.type === 'div' && String(node.props.className || '').includes('ui-design-template-card') &&
      !String(node.props.className || '').includes('ui-design-template-cards') &&
      !String(node.props.className || '').includes('ui-design-template-card-'))
    assert.ok(cards.length > 0)
    for (const card of cards) assert.equal(card.props.onClick, undefined, '卡片整体不绑定点击选中，允许自由复制文案')

    // 2. 缩略图不绑定悬浮放大；点击预览图才打开放大浮层，点图本身不关闭、点空白处关闭。
    const thumbButtons = modal.findAll((node) => node.type === 'button' &&
      String(node.props.className || '').includes('ui-design-template-thumb-button'))
    assert.ok(thumbButtons.length > 0)
    assert.equal(thumbButtons[0].props.onMouseEnter, undefined, '鼠标悬停缩略图不应自动放大预览')
    await act(async () => { thumbButtons[0].props.onClick() })
    const zoom = () => root!.root.findAll((node) => node.type === 'div' &&
      String(node.props.className || '').includes('ui-design-template-image-zoom'))
    assert.equal(zoom().length, 1, '点击预览图应展示大图浮层')
    let stopped = false
    await act(async () => { zoom()[0].findByType('img').props.onClick({ stopPropagation: () => { stopped = true } }) })
    assert.equal(stopped, true)
    assert.equal(zoom().length, 1, '点击大图本身不退出放大预览')
    await act(async () => { zoom()[0].props.onClick() })
    assert.equal(zoom().length, 0, '点击空白背景应退出放大预览')
    assert.equal(closed, 0, '退出放大预览不关闭模板弹窗')

    // 3. 未选择模板时底部「确定」按钮禁用；点「选择」后变为「已选择」且不关闭弹窗，点「确定」才提交。
    const okButton = () => modal.findAllByType(Button).find((button) => button.props.children === '确定')!
    const cancelButton = () => modal.findAllByType(Button).find((button) => button.props.children === '取消')!
    assert.equal(okButton().props.disabled, true, '未选中任何模板时禁用确定按钮')
    const firstSelect = modal.findAllByType(Button).find((button) => button.props.children === '选择')!
    await act(async () => { firstSelect.props.onClick() })
    assert.equal(selected.length, 0, '点击卡片选择按钮不应立即提交或关闭弹窗')
    assert.equal(closed, 0)
    assert.ok(modal.findAllByType(Button).some((button) => button.props.children === '已选择'))
    assert.equal(okButton().props.disabled, false)

    // 4. 点击底部「取消」或右上角关闭（onCancel）均不提交模板。
    await act(async () => { cancelButton().props.onClick() })
    assert.equal(closed, 1)
    assert.equal(selected.length, 0)
    await act(async () => { modal.props.onCancel() })
    assert.equal(closed, 2)
    assert.equal(selected.length, 0)

    // 5. 点击底部「确定」才回传当前选中的模板。
    await act(async () => { okButton().props.onClick() })
    assert.equal(selected.length, 1)
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('连续提交三个页面，后两页在首个入队回执后提交，第四页等待空位', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    const pages = ['a', 'b', 'c', 'd'].map((pageId) => ({ pageId, name: pageId, status: 'pending' }))
    await render(pages)
    for (let index = 0; index < 3; index++) {
      const generate = buttons(root(), 'ui-design-action-btn-regenerate')[0]
      assert.equal(Boolean(generate.props.disabled), false, `第 ${index + 1} 个页面应可生成`)
      await act(async () => { generate.props.onClick() })
    }
    assert.equal(submissions.length, 1, '同线程只串行提交入队 Run，不能并发写 checkpoint')
    assert.equal(root().root.findAllByType(Button).filter((button) => button.props.children === '停止').length, 3,
      '尚未入队的生成意图沿用原来的停止按钮名称')
    assert.doesNotMatch(JSON.stringify(root().toJSON()), /正在提交|取消提交/)
    // Tooltip 会把禁用按钮的样式转移到包装层，第四页按实际按钮文案定位。
    const fourth = root().root.findAllByType(Button).find((button) => button.props.children === '生成')!
    assert.equal(fourth.props.disabled, true,
      '三个名额占满后，第四页才禁用')
    const active = pages.map((page, index) => index === 0 ? { ...page, status: 'generating' } : page)
    await render(active, 'running')
    await render(active)
    assert.equal(submissions.length, 2, '首个入队 Run 完成后不等待其页面生成结束，就提交后两页')
    assert.deepEqual(submissions[1].ui_design_action, {
      action: 'multi', actions: [
        { pageId: 'b', action: 'regenerate', templateId: undefined },
        { pageId: 'c', action: 'regenerate', templateId: undefined }
      ]
    })
    const generating = pages.map((page, index) => index < 3 ? { ...page, status: 'generating' } : page)
    await render(generating, 'running')
    await render(generating)
    await render(generating.map((page, index) => index === 0 ? { ...page, status: 'confirmed' } : page))
    assert.equal(Boolean(buttons(root(), 'ui-design-action-btn-regenerate').at(-1)!.props.disabled), false,
      '任一页生成完成后，第四页立即获得空位')
  })
})

test('默认截图匹配与绑定读取期间展示顶部状态条和单元格加载态，并锁定生成方式与生成按钮', async () => {
  const restore = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }) })
  let root: ReactTestRenderer | undefined
  try {
    const { Select } = await import('antd')
    const { uiDesignGenerationProgress } = await import('../src/renderer/src/service/uiDesignGenerationProgress')
    const progress = uiDesignGenerationProgress([
      {
        type: 'workflow.node.progress',
        nodeName: 'ui_confirmation',
        status: 'running',
        message: '正在分析上传截图与页面的默认参考关系…',
        data: { phase: 'ui_confirmation', detail: { ready: 0, total: 2, matchingScreenshots: true } }
      }
    ])
    assert.equal(progress?.matchingScreenshots, true)
    assert.equal(progress?.message, '正在分析上传截图与页面的默认参考关系…')

    await act(async () => {
      root = create(
        <UiDesignArtifactTable
          pages={[{ pageId: 'schedule', name: '研发人员排期总表', status: 'pending' }]}
          templates={[]}
          templateDraftIds={{}}
          actingPageIds={[]}
          generationSlotsFull={false}
          savingScreenshotBinding={false}
          matchingDefaultScreenshots={true}
          stoppingPageIds={[]}
          onView={() => { }}
          onSelectTemplate={() => { }}
          onGenerateTemplate={() => { }}
          onRegenerate={() => { }}
          onStop={() => { }}
        />
      )
    })
    const html = JSON.stringify(root!.toJSON())
    assert.match(html, /正在匹配默认需求材料…/, '匹配期间单元格展示明确加载文案而非空白短横线')
    const modeSelect = root!.root.findByType(Select)
    assert.equal(modeSelect.props.disabled, true, '匹配期间禁用生成方式下拉框防止抢点覆盖')
    const generateBtn = root!.root.findAllByType(Button).find((button) => button.props.children === '生成')!
    assert.equal(generateBtn.props.disabled, true, '匹配期间禁用生成按钮')
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('设计稿生成失败态支持展开补充建议并携带 instruction 提交重试生成', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    const failedPage = [{ pageId: 'board', name: '排期总表', status: 'generation_failed', error: '校验失败' }]
    await render(failedPage, 'requires_user_input', false, true, 'ui_confirmation', { artifactView: { pageId: 'board' } })

    // 1. 默认态并排显示「补充建议」和「重试生成」按钮。
    const adviceToggle = root().root.findAllByType(Button).find((button) => button.props.children === '补充建议')
    assert.ok(adviceToggle, '失败卡片应显示补充建议入口')
    const directRetry = root().root.findAllByType(Button).find((button) => button.props.children === '重试生成')
    assert.ok(directRetry, '失败卡片仍保留一键重试生成按钮')

    // 2. 点击「补充建议」展开编辑器，支持取消收起。
    await act(async () => { adviceToggle!.props.onClick() })
    const textarea = root().root.findAll((node) => node.type === 'textarea')[0]
    assert.ok(textarea, '展开后应渲染多行建议输入框')
    const cancelBtn = root().root.findAllByType(Button).find((button) => button.props.children === '取消')!
    await act(async () => { cancelBtn.props.onClick() })
    assert.equal(root().root.findAll((node) => node.type === 'textarea').length, 0, '取消后收起建议输入框')

    // 3. 再次展开并填写建议后提交，应把 instruction 写入 ui_design_action。
    const reopen = root().root.findAllByType(Button).find((button) => button.props.children === '补充建议')!
    await act(async () => { reopen.props.onClick() })
    const input = root().root.findAll((node) => node.type === 'textarea')[0]
    await act(async () => { input.props.onChange({ target: { value: '  单击任务条展开右侧抽屉  ' } }) })
    const submitWithAdvice = root().root.findAllByType(Button).find((button) => button.props.children === '带建议重试')
    assert.ok(submitWithAdvice, '输入建议后主按钮文案应切换为「带建议重试」')
    await act(async () => { submitWithAdvice!.props.onClick() })
    assert.equal(submissions.length, 1)
    assert.deepEqual(submissions[0].ui_design_action, {
      pageId: 'board',
      action: 'regenerate',
      instruction: '单击任务条展开右侧抽屉'
    })
  })
})

test('非修改产品回复恢复原审阅卡时不重复自动转交结构性指令', async () => {
  await withPanel(async ({ render, transfers }) => {
    const pages = [{ pageId: 'a', name: '页面甲', status: 'confirmed' }]
    const instruction = '开发一个前端页面，页面上一个接口返回字符串“早上好！”，前端展示这个字符串'
    const structuralOptions = { structuralInstruction: instruction }
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', {
      ...structuralOptions, runId: 'adjust-run'
    })
    assert.deepEqual(transfers, [instruction], '新的结构性分析只自动转交一次')

    for (const runId of ['product-reply-1', 'product-reply-2']) {
      await render(pages, 'requires_user_input', false, true, 'ui_confirmation', {
        ...structuralOptions, runId, preserveProductReply: true
      })
    }
    assert.deepEqual(transfers, [instruction], '跨 run 重挂原卡也不能反复提交同一指令')

    await render(pages, 'running', false, true, 'ui_confirmation', {
      ...structuralOptions, runId: 'new-adjust-run'
    })
    assert.deepEqual(transfers, [instruction], '新调整尚未得出结构性结果前不重放旧指令')
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', {
      ...structuralOptions, runId: 'new-adjust-run'
    })
    assert.deepEqual(transfers, [instruction, instruction], '用户重新分析同一指令仍可再次转交')
  })
})

test('结构性变更到达时若发送锁尚未释放，不提前消耗去重标记，解锁后立即触发自动转交', async () => {
  await withPanel(async ({ render, transfers }) => {
    const pages = [{ pageId: 'data_io_page', name: '需求数据导入导出', status: 'confirmed' }]
    const instruction = '关于页面“需求数据导入导出”（data_io_page）：新增一个审批备注字段'
    // 1. SSE 快照先回到 requires_user_input，但卡片仍处于 disabled（模拟发送锁尚未释放）。
    await render(pages, 'requires_user_input', true, true, 'ui_confirmation', {
      structuralInstruction: instruction, runId: 'transfer-lock-run'
    })
    assert.deepEqual(transfers, [], '锁定期间不能发起转交，也不能提前写入去重标记')

    // 2. 发送锁解除后立即触发自动转交，且同一指令只提交一次。
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', {
      structuralInstruction: instruction, runId: 'transfer-lock-run'
    })
    assert.deepEqual(transfers, [instruction])
    await render(pages, 'requires_user_input', false, true, 'ui_confirmation', {
      structuralInstruction: instruction, runId: 'transfer-lock-run'
    })
    assert.deepEqual(transfers, [instruction], '解锁后同一指令仍保持只提交一次')
  })
})

test('已生成页面支持重新配置、取消还原绑定与草稿，以及确认重新生成', async () => {
  const restore = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }) })
  let root: ReactTestRenderer | undefined
  let pageBindings: RequirementMaterialBinding[] = [{
    pageId: 'page-a', mode: 'images', materialIds: ['img-1'], primaryMaterialId: 'img-1'
  }]
  const bindingCalls: RequirementMaterialBinding[] = []
  const cancelledIds: string[] = []
  const generatedTemplates: Array<{ pageId: string; templateId: string }> = []
  let templateDraftIds: Record<string, string> = {}
  const page = {
    pageId: 'page-a', name: '页面甲', status: 'confirmed',
    code: 'export default function Page() { return null }',
    screenshot_material_ids: ['img-1']
  }
  const materials = [{
    materialId: 'img-1', name: '首页参考.png', kind: 'image' as const,
    relativePath: 'inputs/screenshots/home.png', mediaType: 'image/png', size: 1
  }]
  /** 使用真实绑定和模板草稿驱动重新配置、取消与重新生成完整流转。 */
  const view = () => createElement(DesignArtifactMaterialsContext.Provider, {
    value: { materials, loading: false }
  }, createElement(RequirementMaterialReferencesContext.Provider, {
    value: {
      current: true, references: [], pageBindings, retry: () => { },
      setBinding: (binding) => {
        bindingCalls.push(binding)
        pageBindings = [binding]
      }
    }
  }, createElement(UiDesignArtifactTable, {
    pages: [page],
    templates: [{ manifest: { id: 'layout-a', name: '通用列表' } }],
    templateDraftIds, activePageId: '', actingPageIds: [], generationSlotsFull: false,
    savingScreenshotBinding: false, stoppingPageIds: [],
    onView: () => { }, onSelectTemplate: () => { },
    onGenerateTemplate: (pageId, templateId) => { generatedTemplates.push({ pageId, templateId }) },
    onRegenerate: () => { },
    onCancelReconfigure: (pageId) => {
      cancelledIds.push(pageId)
      const next = { ...templateDraftIds }
      delete next[pageId]
      templateDraftIds = next
    },
    onStop: () => { }
  })))
  try {
    await act(async () => { root = create(view()) })
    // 1. 初始已生成态：只读展示「原型或 UI 截图」和「首页参考.png」，提供「查看设计稿」与「重新配置」。
    assert.equal(root!.root.findAllByType(Select).length, 0)
    const initialLabels = root!.root.findAllByType(Button).map((b) => String(b.props.children))
    assert.deepEqual(initialLabels, ['查看设计稿', '重新配置'])
    assert.match(JSON.stringify(root!.toJSON()), /原型或 UI 截图/)
    assert.match(JSON.stringify(root!.toJSON()), /首页参考\.png/)

    // 2. 点击「重新配置」：解锁控件，操作列切换为「重新生成」+「取消」。
    const editBtn = root!.root.findAllByType(Button).find((b) => b.props.children === '重新配置')!
    await act(async () => { editBtn.props.onClick() })
    assert.ok(root!.root.findAllByType(Select).length >= 1, '重新配置后应解锁生成方式下拉')
    assert.deepEqual(
      root!.root.findAllByType(Button).map((b) => String(b.props.children)),
      ['重新生成', '取消']
    )

    // 3. 临时切到默认模式（会写入 mode=none），随后点「取消」应恢复原截图绑定并退回只读展示。
    await act(async () => { root!.root.findAllByType(Select)[0].props.onChange('default') })
    await act(async () => { root!.update(view()) })
    assert.equal(pageBindings[0].mode, 'none')
    const cancelBtn = root!.root.findAllByType(Button).find((b) => b.props.children === '取消')!
    await act(async () => { cancelBtn.props.onClick() })
    await act(async () => { root!.update(view()) })
    assert.deepEqual(cancelledIds, ['page-a'])
    assert.deepEqual(pageBindings, [{ pageId: 'page-a', mode: 'images', materialIds: ['img-1'], primaryMaterialId: 'img-1' }],
      '取消重新配置应还原临时改动前的参考绑定')
    assert.equal(root!.root.findAllByType(Select).length, 0)
    assert.deepEqual(root!.root.findAllByType(Button).map((b) => String(b.props.children)), ['查看设计稿', '重新配置'])

    // 4. 再次「重新配置」选择模板并点击「重新生成」，应提交新模板并退出重新配置态。
    await act(async () => {
      root!.root.findAllByType(Button).find((b) => b.props.children === '重新配置')!.props.onClick()
    })
    await act(async () => { root!.root.findAllByType(Select)[0].props.onChange('template') })
    templateDraftIds = { 'page-a': 'layout-a' }
    await act(async () => { root!.update(view()) })
    const regenBtn = root!.root.findAllByType(Button).find((b) => b.props.children === '重新生成')!
    await act(async () => { regenBtn.props.onClick() })
    assert.deepEqual(generatedTemplates, [{ pageId: 'page-a', templateId: 'layout-a' }])
    assert.equal(bindingCalls.length, 2)
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('设计阶段清单支持单页跳过与恢复，单页跳过态也提供恢复入口', async () => {
  await withPanel(async ({ root, render, submissions }) => {
    Object.defineProperty(globalThis, 'Element', { configurable: true, value: class { } })
    // 1. 待生成页在设计清单显示「生成」与「跳过」，点击「跳过」提交单页 skip_ui_design。
    await render([{ pageId: 'a', name: '页面甲', status: 'pending' }], 'requires_user_input', false, true, 'ui_confirmation', {
      artifactView: {}, showPreview: true
    })
    const skipBtn = root().root.findAllByType(Button).find((b) => b.props.children === '跳过')
    assert.ok(skipBtn, '待生成页应提供单页跳过按钮')
    await act(async () => { skipBtn!.props.onClick() })
    assert.deepEqual(submissions[0], {
      ui_design_action: { action: 'skip_ui_design', pageId: 'a' },
      __applicationPlanningAction: 'ui_action'
    })

    // 2. 已跳过页在设计阶段清单隐藏配置控件，仅显示「恢复」，点击提交 restore_ui_design。
    await render([{ pageId: 'a', name: '页面甲', status: 'skipped' }], 'requires_user_input', false, true, 'ui_confirmation', {
      artifactView: {}, showPreview: true
    })
    assert.equal(root().root.findAllByType(Select).length, 0, '已跳过页不渲染生成方式或材料下拉')
    const restoreBtn = root().root.findAllByType(Button).find((b) => b.props.children === '恢复')
    assert.ok(restoreBtn, '设计阶段已跳过页应直接提供恢复按钮')
    await act(async () => { restoreBtn!.props.onClick() })
    assert.deepEqual(submissions[1], {
      ui_design_action: { action: 'restore_ui_design', pageId: 'a' },
      __applicationPlanningAction: 'ui_action'
    })

    // 3. 单页视图打开已跳过页时展示明确提示与「恢复本页」入口。
    await render([{ pageId: 'a', name: '页面甲', status: 'skipped' }], 'requires_user_input', false, true, 'ui_confirmation', {
      artifactView: { pageId: 'a' }, showPreview: true
    })
    assert.match(JSON.stringify(root().toJSON()), /本页已跳过 UI 设计/)
    const pageRestoreBtn = root().root.findAllByType(Button).find((b) => b.props.children === '恢复本页')
    assert.ok(pageRestoreBtn)
    await act(async () => { pageRestoreBtn!.props.onClick() })
    assert.deepEqual(submissions[2], {
      ui_design_action: { action: 'restore_ui_design', pageId: 'a' },
      __applicationPlanningAction: 'ui_action'
    })
  })
})

test('进入计划阶段技术配置或后续节点后回切设计，设计清单与单页仍展示只读设计稿而非技术规划提示', async () => {
  const restore = installRendererDom()
  Object.assign(window, {
    matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }),
    devAgentStudio: { workspace: { readUiDesigns: async () => ({}) } }
  })
  const pages = [
    { pageId: 'board', name: '月度排期总表页', status: 'confirmed', code: 'export default function Board() { return null }' },
    { pageId: 'calc', name: '排期影响试算弹窗', status: 'confirmed', code: 'export default function Calc() { return null }' },
    { pageId: 'audit', name: '审批记录页', status: 'skipped' }
  ]
  const selections: string[] = []
  const submissions: WorkflowClarificationAnswers[] = []
  let root: ReactTestRenderer | undefined
  /** 构造已进入计划阶段步骤 1（technicalPlanningStep=1）时手动切回设计阶段的回看场景。 */
  const renderHistoryView = (
    workflow: WorkflowRunPayload,
    artifactView: { pageId?: string },
    workflowCardResult?: 'confirmed'
  ) => createElement(WorkbenchPhaseContext.Provider, {
    value: {
      phase: 'product', derivedPhase: 'planning', reachedPhase: 'planning', manualOverride: 'product', locked: false,
      agent: WORKBENCH_PHASE_AGENTS.product, recordReachedPhase: () => { }, switchPhase: () => { }, canEdit: () => true
    } as const
  }, createElement(WorkflowRunCard, {
    workflow, interactionAvailability: 'active', workflowCardResult,
    uiDesignArtifactView: artifactView, uiDesignPreview: true,
    uiDesignSourcePages: pages, uiDesignReadOnly: true, disabled: true,
    onUiDesignActivePageChange: (pageId) => { selections.push(pageId) },
    onSubmitClarification: (_workflow, answers) => { submissions.push(answers) }
  }))
  const techStepWorkflow = {
    runId: 'tech-step-1', threadId: 'tech-step-thread', events: [],
    state: { ui_designs: { confirmation_status: 'confirmed', pages } },
    summary: {
      phase: 'planning_stage_entry', status: 'requires_user_input', clarification: {
        mode: 'planning_stage_entry_confirmation', status: 'requires_user_input', technicalPlanningStep: 1
      }
    }
  } as unknown as WorkflowRunPayload
  try {
    // 1. 技术配置步骤 1 回看设计清单：必须渲染只读五列表格，不能被「请在技术规划中确认当前步骤」拦截。
    await act(async () => { root = create(renderHistoryView(techStepWorkflow, {})) })
    const listMarkup = JSON.stringify(root!.toJSON())
    assert.doesNotMatch(listMarkup, /请在应用产物的「技术规划」中确认当前步骤/)
    assert.match(listMarkup, /设计稿清单/)
    assert.match(listMarkup, /月度排期总表页/)
    assert.match(listMarkup, /排期影响试算弹窗/)
    assert.match(listMarkup, /审批记录页/)
    assert.equal(root!.root.findByType(UiDesignArtifactTable).props.readOnly, true)
    assert.equal(root!.root.findAllByType(Select).length, 0)
    assert.equal(root!.root.findAllByType(Button).filter((b) => b.props.children === '恢复').length, 0,
      '已进入技术配置步骤后回看设计不能恢复已跳过页面')
    const viewButtons = root!.root.findAllByType(Button).filter((b) => b.props.children === '查看设计稿')
    assert.equal(viewButtons.length, 2)
    await act(async () => { viewButtons[1].props.onClick() })
    assert.deepEqual(selections, ['calc'])

    // 2. 点击已生成单页：必须展示该页设计稿预览与放大按钮，不能出现技术规划提示。
    await act(async () => { root!.update(renderHistoryView(techStepWorkflow, { pageId: 'calc' })) })
    const pageMarkup = JSON.stringify(root!.toJSON())
    assert.doesNotMatch(pageMarkup, /请在应用产物的「技术规划」中确认当前步骤/)
    assert.match(pageMarkup, /排期影响试算弹窗 · 设计稿/)
    assert.match(pageMarkup, /设计稿-排期影响试算弹窗/)
    assert.ok(root!.root.findAllByType(Button).some((b) => b.props.children === '放大'))
    assert.ok(!root!.root.findAllByType(Button).some((b) => b.props.children === '换一换'))

    // 3. 点击已跳过单页：展示已跳过只读空态，不提供恢复按钮。
    await act(async () => { root!.update(renderHistoryView(techStepWorkflow, { pageId: 'audit' })) })
    const skippedMarkup = JSON.stringify(root!.toJSON())
    assert.doesNotMatch(skippedMarkup, /请在应用产物的「技术规划」中确认当前步骤/)
    assert.match(skippedMarkup, /本页已跳过 UI 设计/)
    assert.ok(!root!.root.findAllByType(Button).some((b) => b.props.children === '恢复本页'))

    // 4. 技术规划已确认或生成失败状态下回看设计清单，同样完整展示只读表格。
    const confirmedTech = {
      runId: 'tech-confirmed', threadId: 'tech-step-thread', events: [],
      state: { ui_designs: { confirmation_status: 'confirmed', pages } },
      summary: {
        phase: 'technical_planning', status: 'completed', clarification: {
          mode: 'technical_plan_confirmation', status: 'completed'
        }
      }
    } as unknown as WorkflowRunPayload
    await act(async () => { root!.update(renderHistoryView(confirmedTech, {}, 'confirmed')) })
    assert.match(JSON.stringify(root!.toJSON()), /设计稿清单/)

    const failedTech = {
      runId: 'tech-failed', threadId: 'tech-step-thread', events: [],
      state: { ui_designs: { confirmation_status: 'confirmed', pages } },
      summary: {
        phase: 'technical_planning', status: 'requires_user_input', clarification: {
          mode: 'technical_plan_generation_error', status: 'requires_user_input'
        }
      }
    } as unknown as WorkflowRunPayload
    await act(async () => { root!.update(renderHistoryView(failedTech, {})) })
    assert.match(JSON.stringify(root!.toJSON()), /设计稿清单/)
    assert.deepEqual(submissions, [])
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('单页生成实时进度卡默认收起模型尾流，点击展开后展示思考与代码输出，并支持 AG-UI watch 消费', async () => {
  const restore = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }) })
  let root: ReactTestRenderer | undefined
  const progress: UiDesignLiveProgress = {
    stage: 'repairing',
    stageLabel: '正在局部补丁修复（第 1 轮）',
    attempt: 2,
    maxAttempts: 4,
    repairMode: 'patch',
    issueSummary: '发现 2 处校验问题（缺少 action 绑定）',
    elapsedSeconds: 42,
    idleSeconds: 1,
    thinkingChars: 1250,
    outputChars: 4800,
    thinkingTail: '先检查按钮 data-action-id 是否缺失',
    outputTail: '{"edits":[{"old_string":"<Button>","new_string":"<Button data-action-id=\\"save\\">"}]}',
    truncatedThinking: false,
    truncatedOutput: true,
    streamKind: 'output',
    seq: 8
  }
  try {
    await act(async () => { root = create(createElement(UiDesignLiveProgressCard, { progress })) })
    const collapsedMarkup = JSON.stringify(root!.toJSON())
    assert.match(collapsedMarkup, /正在局部补丁修复（第 1 轮）/)
    assert.match(collapsedMarkup, /局部补丁修复/)
    assert.match(collapsedMarkup, /已输出.*4\.8K 字/)
    assert.match(collapsedMarkup, /已用.*42s/)
    assert.match(collapsedMarkup, /发现 2 处校验问题/)
    assert.match(collapsedMarkup, /查看模型输出/)
    // 默认收起时不渲染代码/思考 <pre> 内容，避免噪音刷屏。
    assert.equal(root!.root.findAll((node) => node.type === 'pre').length, 0, '模型输出尾流默认应处于收起态')

    const toggle = root!.root.findAll((node) => node.type === 'button' && node.props['aria-expanded'] === false)[0]
    assert.ok(toggle)
    await act(async () => { toggle.props.onClick() })
    const expandedMarkup = JSON.stringify(root!.toJSON())
    assert.match(expandedMarkup, /收起模型输出/)
    assert.match(expandedMarkup, /先检查按钮 data-action-id 是否缺失/)
    assert.match(expandedMarkup, /仅展示最近片段/)
    assert.equal(root!.root.findAll((node) => node.type === 'pre').length, 2, '展开后应同时展示思考与代码尾流')

    // 验证 AG-UI watch 服务只消费本页的 ui-design-generation 自定义事件并透传 liveProgress。
    const received: UiDesignWatchSnapshot[] = []
    const controller = new AbortController()
    const snapshot = await watchUiDesignGeneration(
      { workspaceRoot: '/tmp/ws', pageId: 'orders' },
      (item) => { received.push(item) },
      controller.signal,
      {
        runAgent: async (input, subscriber) => {
          const forwarded = (input as { forwardedProps?: { uiDesignGeneration?: Record<string, unknown> } }).forwardedProps?.uiDesignGeneration
          assert.equal(forwarded?.action, 'watch')
          assert.equal(forwarded?.pageId, 'orders')
          subscriber?.onCustomEvent?.({
            event: {
              type: 'CUSTOM',
              name: 'ui-design-generation',
              value: { status: 'in_progress', pageId: 'orders', pageStatus: 'generating', taskState: 'active', liveProgress: progress }
            }
          } as never)
          return {
            result: {
              uiDesignGeneration: {
                status: 'completed', pageId: 'orders', pageStatus: 'confirmed', taskState: 'settled', liveProgress: progress
              }
            },
            newMessages: []
          }
        }
      }
    )
    assert.equal(received.length, 2)
    assert.equal(received[0].liveProgress?.stageLabel, '正在局部补丁修复（第 1 轮）')
    assert.equal(snapshot?.taskState, 'settled')
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('同版本修订或产品规划过期时放开重新配置入口，仅历史迭代未变更旧页保持禁用', async () => {
  const restore = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }) })
  let root: ReactTestRenderer | undefined
  const pages = [
    { pageId: 'current', name: '本轮修订页', status: 'confirmed', code: 'export default () => null', change_status: 'unchanged' as const },
    { pageId: 'legacy', name: '历史迭代旧页', status: 'confirmed', code: 'export default () => null', change_status: 'unchanged' as const }
  ]
  const renderTable = (productPlanStale: boolean) => createElement(UiDesignArtifactTable, {
    pages,
    templates: [],
    templateDraftIds: {},
    actingPageIds: [],
    generationSlotsFull: false,
    savingScreenshotBinding: false,
    stoppingPageIds: [],
    iterationOrigins: { legacy: { designedIn: 'v1.0' } },
    productPlanStale,
    onView: () => { },
    onSelectTemplate: () => { },
    onGenerateTemplate: () => { },
    onRegenerate: () => { },
    onStop: () => { }
  })
  try {
    await act(async () => { root = create(renderTable(false)) })
    const reconfigButtons = root!.root.findAllByType(Button).filter((b) => b.props.children === '重新配置')
    assert.equal(reconfigButtons.length, 2)
    assert.equal(Boolean(reconfigButtons[0].props.disabled), false, '本轮新建/同版本页面即使标了 unchanged 也允许重新配置')
    assert.equal(Boolean(reconfigButtons[1].props.disabled), true, '历史迭代遗留且未变更旧页保持禁用')

    await act(async () => { root!.update(renderTable(true)) })
    const staleButtons = root!.root.findAllByType(Button).filter((b) => b.props.children === '重新配置')
    assert.equal(Boolean(staleButtons[1].props.disabled), false, '产品规划已更新（productPlanStale）时全部页面放开重新配置')
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('设计稿报错卡片默认展示卡通提示并收起报错代码，支持展开查看错误详情与一键复制', async () => {
  const restore = installRendererDom()
  const copiedTexts: string[] = []
  const toasts: string[] = []
  const originalSuccess = message.success
  message.success = ((content: unknown) => {
    toasts.push(String(content))
    return undefined as unknown as ReturnType<typeof message.success>
  }) as typeof message.success
  Object.assign(window, {
    matchMedia: () => ({ matches: false, addListener() { }, removeListener() { } }),
    devAgentStudio: {
      clipboard: {
        writeText: async (text: string) => { copiedTexts.push(text) }
      }
    }
  })
  const stackError = 'visibleDemands is not defined\nReferenceError: visibleDemands is not defined\nat RdScheduleWorkbench (<anonymous>:334:29)'
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => {
      root = create(createElement(DesignErrorFallbackCard, { errorDetail: stackError }))
    })
    // 1. 默认态友好展示卡通插画与温和提示，不直接暴露底层报错代码和堆栈。
    const collapsedMarkup = JSON.stringify(root!.toJSON())
    assert.match(collapsedMarkup, /设计稿渲染开了点小差/)
    assert.doesNotMatch(collapsedMarkup, /visibleDemands is not defined/, '默认折叠态不得直接把报错代码展示在主界面')
    assert.equal(root!.root.findAllByType('pre').length, 0)
    assert.equal(
      root!.root.findAllByType('svg').filter((node) => String(node.props.className).includes('design-error-mascot-svg')).length,
      1,
      '应展示卡通小画师 SVG 插画'
    )

    // 2. 点击「查看错误详情」展开完整错误堆栈，再次点击收起。
    const toggleBtn = root!.root.findAllByType('button').find((node) =>
      String(node.props.className).includes('design-error-detail-toggle')
    )!
    assert.equal(toggleBtn.props['aria-expanded'], false)
    assert.ok(toggleBtn.findAllByType('span').some((s) => s.children.join('') === '查看错误详情'))
    await act(async () => { toggleBtn.props.onClick() })
    assert.equal(root!.root.findAllByType('pre').length, 1)
    assert.equal(root!.root.findByType('pre').children.join(''), stackError)
    const collapseBtn = root!.root.findAllByType('button').find((node) =>
      String(node.props.className).includes('design-error-detail-toggle')
    )!
    assert.equal(collapseBtn.props['aria-expanded'], true)
    assert.ok(collapseBtn.findAllByType('span').some((s) => s.children.join('') === '收起错误详情'))

    // 3. 点击「复制错误」写入完整原始报错文本并反馈「已复制」。
    const copyBtn = root!.root.findAllByType(Button).find((button) => button.props.children === '复制错误')!
    await act(async () => { await copyBtn.props.onClick() })
    assert.deepEqual(copiedTexts, [stackError])
    assert.deepEqual(toasts, ['错误详情已复制'])
    assert.ok(root!.root.findAllByType(Button).some((button) => button.props.children === '已复制'))

    await act(async () => { collapseBtn.props.onClick() })
    assert.equal(root!.root.findAllByType('pre').length, 0)
  } finally {
    message.success = originalSuccess
    if (root) await act(async () => root!.unmount())
    restore()
  }
})
