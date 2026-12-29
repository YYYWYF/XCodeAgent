import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { ReactElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { Button, Form, Modal, message, type FormInstance } from 'antd'
import ApplicationForm from '../src/renderer/src/components/Welcome/ApplicationForm'
import CreateApplicationAction from '../src/renderer/src/components/Welcome/CreateApplicationAction'
import RequirementMaterialInputs from '../src/renderer/src/components/RequirementDescriptionEditor/MaterialInputs'
import { initialApplicationDraft } from '../src/renderer/src/components/Welcome/constants'
import { buildApplicationSchema } from '../src/renderer/src/components/Welcome/utils'
import { initializeApplication } from '../src/renderer/src/service/applicationLifecycle'
import { prepareRequirementFileUploads } from '../src/renderer/src/service/requirementMaterialFiles'
import type { ApplicationConfig, ApplicationDraft, RequirementImageUpload } from '../src/renderer/src/typings'
import { installRendererDom } from './rendererDomHarness'

const entries = [{ materialId: 'doc-a', name: '需求.docx', kind: 'document', observations: '学习流程与角色权限', visualNotes: '', issues: [] }]

/** 仅模拟官方事件流的服务响应，测试不访问模型或真实工作区。 */
function response(result: unknown): Response {
  return new Response([
    { type: 'RUN_STARTED', threadId: 'materials', runId: 'run' },
    { type: 'RUN_FINISHED', threadId: 'materials', runId: 'run', result }
  ].map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), { headers: { 'content-type': 'text/event-stream' } })
}

/** 安装真实 Form 所需的最小宿主及可恢复的内存文件服务。 */
function services(onRequest: (props: Record<string, unknown>) => unknown): () => void {
  const restoreDom = installRendererDom()
  const originalFetch = globalThis.fetch
  const originalReader = globalThis.FileReader
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} }),
    devAgentStudio: { isElectron: true, agentBaseUrl: '/local-test' } })
  Object.assign(globalThis, {
    FileReader: class {
      result = 'data:application/octet-stream;base64,ZmlsZQ=='
      onload?: () => void
      /** 返回固定原文件字节，禁止读取用户磁盘。 */
      readAsDataURL(): void { this.onload?.() }
    },
    fetch: async (_url: string, options: RequestInit) => response(await onRequest(JSON.parse(String(options.body)).forwardedProps))
  })
  return () => { Object.assign(globalThis, { fetch: originalFetch, FileReader: originalReader }); restoreDom() }
}

/** 等待当前受控识别队列的微任务，不等待任何外部服务。 */
async function settle(): Promise<void> {
  for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
}

test('真实 ApplicationForm 注册文件和合并标记，识别后必须合并到原需求才能创建', async () => {
  const requests: Record<string, unknown>[] = []
  const restore = services((props) => {
    requests.push(props)
    return { requirementMaterial: props.requirementMaterialMerge
      ? { status: 'completed', description: '原始需求\n学习流程与角色权限' }
      : { status: 'completed', entries } }
  })
  let root: ReactTestRenderer | undefined
  let form!: FormInstance<ApplicationDraft>
  /** 使用生产 Form.Item 注册与受控传递，而不是 useState 代替表单。 */
  function Host(): ReactElement {
    ;[form] = Form.useForm<ApplicationDraft>()
    return <ApplicationForm form={form} initialValues={{ ...initialApplicationDraft, senario: '原始需求' }} />
  }
  try {
    await act(async () => { root = create(<Host />) })
    assert.ok(!root.root.findAllByType(Form.Item).some((item) => item.props.label === '需求材料'), '不再显示独立材料表单项')
    const actionButtons = root.root.findByType(RequirementMaterialInputs).findAllByType(Button)
    const actionLabels = actionButtons.map((button) => String(button.props.children))
    for (const [label, iconModifier, buttonModifier, color, background] of [
      ['PRD 文档', 'requirement-material-upload-icon--prd', 'requirement-material-upload-button--prd', 'var(--modal-info)',
        'color-mix(in srgb, var(--modal-info) 10%, var(--modal-surface))'],
      ['HTML 原型', 'requirement-material-upload-icon--html', 'requirement-material-upload-button--html', 'var(--modal-warning, var(--wb-warning))',
        'color-mix(in srgb, var(--modal-warning, var(--wb-warning)) 10%, var(--modal-surface))'],
      ['UI 截图', 'requirement-material-upload-icon--image', 'requirement-material-upload-button--image', 'var(--modal-success, var(--wb-development-completed))',
        'color-mix(in srgb, var(--modal-success, var(--wb-development-completed)) 10%, var(--modal-surface))']
    ]) {
      const button = actionButtons.find((item) => item.props.children === label)!
      assert.match(button.props.icon.props.className, new RegExp(iconModifier))
      assert.match(button.props.className, new RegExp(buttonModifier), '按钮文字与图标使用同一语义色')
      assert.equal(button.props.style.color, color, '直接绑定文字颜色，避免通用按钮样式覆盖')
      await act(async () => button.props.onMouseEnter())
      const hovered = root.root.findByType(RequirementMaterialInputs).findAllByType(Button)
        .find((item) => item.props.children === label)!
      assert.equal(hovered.props.style.background, background, '鼠标移入后直接设置分色背景')
      await act(async () => hovered.props.onMouseLeave())
      assert.ok(!('background' in hovered.props.style), '鼠标移出后恢复默认背景')
    }
    const heading = root.root.findAllByType('div')
      .find((item) => String(item.props.className).includes('requirement-editor-heading'))
    assert.ok(heading, '编辑器标题行存在')
    assert.deepEqual(heading.findAllByType(Button).map((button) => String(button.props.children)),
      ['填写指引', 'PRD 文档', 'HTML 原型', 'UI 截图', '开始识别（0）'],
      '填写指引与完整材料操作区位于同一标题行')
    assert.match(heading.props.className, /requirement-editor-heading--with-leading/)
    assert.ok(!heading.findAllByType(Button).some((button) => button.props['aria-label'] === '放大编辑'))
    const orderedLabels = ['填写指引', 'PRD 文档', 'HTML 原型', 'UI 截图'].map((label) => actionLabels.indexOf(label))
    assert.ok(orderedLabels.every((index) => index >= 0))
    assert.deepEqual([...orderedLabels].sort((left, right) => left - right), orderedLabels, '材料操作区跟随填写指引位于同一行右侧')
    assert.ok(!root.root.findByType(RequirementMaterialInputs).findAllByType('div')
      .some((item) => String(item.props.className).includes('requirement-materials--embedded')), '无材料时不显示空背景框')
    assert.doesNotMatch(JSON.stringify(root.toJSON()), /添加后点击开始识别，识别期间可继续添加材料/)
    const uploadToolbar = root.root.findByType(RequirementMaterialInputs).findAllByType('div')
      .find((item) => String(item.props.className).includes('requirement-material-toolbar--embedded'))
    assert.ok(uploadToolbar, '三个上传入口共用整体底色')
    const uploadLabel = root.root.findByType(RequirementMaterialInputs).findAllByType('span')
      .find((item) => item.children.join('') === '添加需求材料')
    assert.ok(uploadLabel, '三个上传按钮左侧显示灰色小字')
    assert.match(uploadLabel.props.className, /requirement-material-upload-label/)
    assert.ok(!uploadToolbar.findAllByType('span').some((item) => item.children.join('') === '添加需求材料'),
      '添加需求材料移出上传按钮底色框')
    const actionContainer = root.root.findByType(RequirementMaterialInputs).findAllByType('div')
      .find((item) => String(item.props.className).includes('requirement-material-actions'))!
    const uploadSequence = actionContainer.findAll((item) =>
      (item.type === 'span' && item.children.join('') === '添加需求材料') ||
      (item.type === Button && item.props.children === 'PRD 文档'))
    assert.equal(uploadSequence[0].type, 'span', '添加需求材料位于 PRD 文档按钮之前')
    assert.ok(!uploadToolbar.findAllByType(Button).some((button) => String(button.props.children).startsWith('开始识别（')),
      '开始识别位于上传底色框外')
    const startButton = root.root.findByType(RequirementMaterialInputs).findAllByType(Button)
      .find((button) => String(button.props.children).startsWith('开始识别（'))!
    assert.match(startButton.props.className, /requirement-material-start/)
    assert.ok(!startButton.props.icon, '开始识别不显示图标')
    const picker = root.root.findByType(RequirementMaterialInputs).findAllByType('input').filter((input) => input.props.type === 'file')[1]
    const file = { name: '需求.docx', type: '', size: 4, lastModified: 1 } as File
    await act(async () => picker.props.onChange({ target: { files: [file], value: '' } }))
    await settle()
    const materialRegion = root.root.findByType(RequirementMaterialInputs).findAllByType('div')
      .find((item) => String(item.props.className).includes('requirement-materials--embedded'))
    assert.ok(materialRegion, '上传按钮下方显示完整材料识别区域')
    assert.ok(materialRegion.findAllByType('strong').some((item) => item.children.join('').includes('需求.docx')))
    assert.ok(materialRegion.findAllByType('span').some((item) => String(item.props.className).includes('requirement-material-status--pending')))
    assert.ok(!root.root.findByType(RequirementMaterialInputs).findAllByType('ul')
      .some((item) => String(item.props.className).includes('requirement-material-summary')), '不再显示旧的文件名摘要')
    const inputRegions = root.root.findByType(RequirementMaterialInputs).findAll((item) =>
      item.type === 'textarea' || (item.type === 'div' && String(item.props.className).includes('requirement-materials--embedded')))
    assert.ok(String(inputRegions[0].props.className).includes('requirement-materials--embedded'), '完整识别区域位于大输入框之前')
    assert.equal(requests.length, 0, '上传后等待用户显式开始')
    const start = root.root.findByType(RequirementMaterialInputs).findAllByType(Button)
      .find((button) => String(button.props.children).startsWith('开始识别（'))!
    assert.equal(start.props.style.color, 'var(--modal-accent)')
    assert.equal(start.props.style.boxShadow, 'none', '开始识别不显示外阴影')
    assert.equal(start.props.style.textShadow, 'none', '去掉 antd primary 默认文字阴影，避免文字发虚')
    assert.equal(start.props.style.background, 'color-mix(in srgb, var(--modal-accent) 14%, var(--modal-surface))',
      '开始识别使用浅紫底而不是深紫填充')
    await act(async () => start.props.onClick())
    await settle()
    assert.equal(form.getFieldValue('requirementFiles')[0].status, 'recognized')
    assert.match(JSON.stringify(root.toJSON()), /需求.docx/)
    assert.equal(requests.length, 1)
    assert.equal(form.getFieldValue('senario'), '原始需求')
    await act(async () => { await assert.rejects(form.validateFields(['requirementImages'])) })
    assert.match(form.getFieldError('requirementImages')[0], /材料合并/)
    const merge = root.root.findByType(RequirementMaterialInputs).findAllByType(Button).find((button) => button.props.children === '材料合并')!
    await act(async () => { await merge.props.onClick() })
    await settle()
    assert.ok(!root.root.findByType(RequirementMaterialInputs).findAllByType(Modal)
      .some((item) => item.props.title === '合并到应用需求描述'), '合并不再打开预览弹窗')
    assert.equal(form.getFieldValue('requirementMaterialsMerged'), true)
    assert.match(form.getFieldValue('senario'), /学习流程/)
    await act(async () => { await form.validateFields(['requirementImages', 'senario']) })
    const schema = buildApplicationSchema(form.getFieldsValue(true) as ApplicationDraft)
    for (const key of ['requirementImages', 'requirementFiles', 'requirementMaterialsMerged']) assert.ok(!(key in schema))
    await act(async () => { form.resetFields() })
    assert.deepEqual(form.getFieldValue('requirementFiles'), [])
    assert.equal(form.getFieldValue('requirementMaterialsMerged'), false)
    assert.doesNotMatch(JSON.stringify(root.toJSON()), /需求.docx/)
    await act(async () => { root!.unmount(); root = create(<Host />) })
    assert.deepEqual(form.getFieldValue('requirementFiles'), [], '关闭重开没有旧材料')
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('创建材料原文件沿 applicationLifecycle AG-UI 提交，不混入 configuration', async () => {
  const requests: Record<string, unknown>[] = []
  const configuration = buildApplicationSchema({ ...initialApplicationDraft, appName: '示例', senario: '学习需求' })
  const restore = services((props) => {
    requests.push(props)
    const action = props.applicationLifecycle as { application: { id: string } }
    return { applicationLifecycle: { schemaVersion: 1, runId: 'run', threadId: 'create-thread', status: 'completed',
      configuration, workspaceRoot: '/local/application', lifecycle: { application: { id: action.application.id } } } }
  })
  try {
    const files = await prepareRequirementFileUploads([{ id: 'doc', file: { name: '需求.docx', type: '', size: 4 } as File,
      kind: 'document', status: 'recognized', evidence: { entries } }])
    const images: RequirementImageUpload[] = [{ name: '参考.png', pageName: '学习', observations: '进度', visualNotes: '纵向',
      image: { mediaType: 'image/png', data: 'aW1hZ2U=' } }]
    const application = { ...configuration, id: 'app', workspaceRoot: '/local/application' } as ApplicationConfig
    const created = await initializeApplication(application, configuration, 'create-thread', images, files)
    const action = requests[0].applicationLifecycle as Record<string, unknown>
    assert.deepEqual(action.requirementFiles, files)
    assert.deepEqual(action.requirementImages, images)
    assert.equal(action.action, 'initialize_application')
    assert.deepEqual(action.configuration, configuration)
    assert.equal(created.application.id, 'app')
    assert.ok(!('requirementFiles' in created.application))
    assert.equal(requests.length, 1, '创建不额外触发识别或生成')
  } finally { restore() }
})

test('真实创建动作提交已合并材料，不启用孺牛且关闭重开清除材料', async () => {
  const requests: Record<string, unknown>[] = []
  let disk = buildApplicationSchema({ ...initialApplicationDraft, appName: '示例', senario: '需求', repoUrl: '' })
  const opened: ApplicationConfig[] = []
  const restore = services((props) => {
    requests.push(props)
    if (props.applicationLifecycle) {
      const action = props.applicationLifecycle as { application: { id: string }; configuration: typeof disk }
      disk = action.configuration
      return { applicationLifecycle: { schemaVersion: 1, runId: 'run', threadId: 'create-thread', status: 'completed',
        configuration: disk, workspaceRoot: '/local/application', lifecycle: { application: { id: action.application.id } } } }
    }
    if (props.repositoryBranch) return { repositoryBranch: { status: 'completed', branches: [], exists: false } }
    return { requirementMaterial: { status: 'completed', entries } }
  })
  const storage = new Map<string, string>()
  Object.assign(window, { localStorage: { getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value) }, devAgentStudio: {
    isElectron: true, agentBaseUrl: '/local-test', telemetryEnabled: false,
    workspace: { readApplication: async () => ({ application: disk }),
      writeApplication: async ({ application }: { application: typeof disk }) => ({ application }) },
    applications: { load: async () => ({ applications: [] }), save: async () => {} }
  } })
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => { root = create(<CreateApplicationAction theme="dark" onStartPlanning={(application) => { opened.push(application) }} />) })
    await act(async () => root!.root.findAllByType(Button).find((button) => button.props.children === '新建应用')!.props.onClick())
    const form = root.root.findByType(ApplicationForm).props.form as FormInstance<ApplicationDraft>
    // 孺牛与认证不在新建弹窗启用；本用例验证材料不会改动初始化配置。
    await act(async () => form.setFieldsValue({ appName: '示例', projectPath: '/local/application', senario: '合并后的需求', repoUrl: '' }))
    const file = { name: '需求.docx', type: '', size: 4 } as File
    await act(async () => form.setFields([
      { name: 'requirementFiles', value: [{ id: 'doc', file, kind: 'document', status: 'recognized', evidence: { entries } }] },
      { name: 'requirementMaterialsMerged', value: true }
    ]))
    const createModal = root.root.findAllByType(Modal).find((modal) => modal.props.okText === '创建并规划页面')!
    await act(async () => { await createModal.props.onOk() })
    await settle()
    const action = requests.find((request) => request.applicationLifecycle)?.applicationLifecycle as Record<string, unknown>
    assert.ok(action, '实际创建按钮发起初始化')
    assert.equal((action.requirementFiles as Array<{ name: string }>)[0].name, '需求.docx')
    assert.deepEqual((action.configuration as typeof disk).runiu, { enabled: false })
    assert.equal((action.configuration as typeof disk).auth.enable, false)
    assert.ok(!('requirementFiles' in disk))
    assert.equal(opened.length, 1)
    await act(async () => createModal.props.afterClose())
    await act(async () => root!.root.findAllByType(Button).find((button) => button.props.children === '新建应用')!.props.onClick())
    assert.deepEqual(form.getFieldValue('requirementFiles'), [])
    assert.equal(form.getFieldValue('requirementMaterialsMerged'), false)
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('关闭真实材料表单中止在途识别，重开不接收旧结果', async () => {
  let release!: (value: unknown) => void
  let signal: AbortSignal | null | undefined
  const restore = services(() => new Promise((resolve) => { release = resolve }))
  const originalFetch = globalThis.fetch
  globalThis.fetch = ((_url: string, options: RequestInit) => {
    signal = options.signal
    return originalFetch(_url, options)
  }) as typeof fetch
  let root: ReactTestRenderer | undefined
  let form!: FormInstance<ApplicationDraft>
  /** 挂载实际创建表单，组件卸载是 Modal destroyOnClose 的清理边界。 */
  function Host(): ReactElement {
    ;[form] = Form.useForm<ApplicationDraft>()
    return <ApplicationForm form={form} />
  }
  try {
    await act(async () => { root = create(<Host />) })
    const picker = root.root.findByType(RequirementMaterialInputs).findAllByType('input').filter((input) => input.props.type === 'file')[1]
    await act(async () => picker.props.onChange({ target: { files: [{ name: '旧.md', type: 'text/markdown', size: 4, lastModified: 1 }], value: '' } }))
    await settle()
    const start = root.root.findByType(RequirementMaterialInputs).findAllByType(Button)
      .find((button) => String(button.props.children).startsWith('开始识别（'))!
    await act(async () => start.props.onClick())
    await settle()
    assert.equal(form.getFieldValue('requirementFiles')[0].status, 'recognizing')
    await act(async () => root!.unmount())
    assert.equal(signal?.aborted, true)
    await act(async () => { root = create(<Host />); release({ requirementMaterial: { status: 'completed', entries } }) })
    await settle()
    assert.deepEqual(form.getFieldValue('requirementFiles'), [])
  } finally {
    release?.({ requirementMaterial: { status: 'failed' } })
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('ZIP 展开条目超过 64 份时表单校验阻止提交创建', async () => {
  const restore = services(() => ({ requirementMaterial: { status: 'completed', entries } }))
  let root: ReactTestRenderer | undefined
  let form!: FormInstance<ApplicationDraft>
  /** 使用真实 ApplicationForm 校验超限材料。 */
  function Host(): ReactElement {
    ;[form] = Form.useForm<ApplicationDraft>()
    return <ApplicationForm form={form} initialValues={{ ...initialApplicationDraft, appName: '示例', projectPath: '/local/app', senario: '需求' }} />
  }
  const makeZip = (prefix: string, count: number) => ({
    id: prefix,
    file: { name: `${prefix}.zip`, type: 'application/zip', size: 32 } as File,
    kind: 'document' as const,
    status: 'recognized' as const,
    evidence: {
      entries: Array.from({ length: count }, (_, idx) => ({
        materialId: `${prefix}-${String(idx).padStart(2, '0')}`.padEnd(64, 'a'),
        name: `${prefix}/${idx}.md`,
        kind: 'document' as const,
        observations: '需求摘要',
        visualNotes: '',
        issues: []
      }))
    }
  })
  try {
    await act(async () => { root = create(<Host />) })
    await act(async () => form.setFields([
      { name: 'requirementFiles', value: [makeZip('z1', 32), makeZip('z2', 32), makeZip('z3', 1)] },
      { name: 'requirementMaterialsMerged', value: true }
    ]))
    await assert.rejects(
      () => form.validateFields(['requirementImages']),
      (error: { errorFields?: Array<{ errors: string[] }> }) =>
        Boolean(error.errorFields?.some((field) => field.errors.some((msg) => msg.includes('合计最多支持 64 份'))))
    )
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('应用需求描述超过 20,000 字时表单校验阻止提交，精简后可通过', async () => {
  const restore = services(() => ({ requirementMaterial: { status: 'completed', entries } }))
  let root: ReactTestRenderer | undefined
  let form!: FormInstance<ApplicationDraft>
  /** 使用真实 ApplicationForm 验证 senario 20,000 字上限兜底。 */
  function Host(): ReactElement {
    ;[form] = Form.useForm<ApplicationDraft>()
    return <ApplicationForm form={form} initialValues={{ ...initialApplicationDraft, appName: '示例', projectPath: '/local/app' }} />
  }
  try {
    await act(async () => { root = create(<Host />) })
    await act(async () => form.setFieldsValue({ senario: '需'.repeat(20_001) }))
    await assert.rejects(
      () => form.validateFields(['senario']),
      (error: { errorFields?: Array<{ errors: string[] }> }) =>
        Boolean(error.errorFields?.some((field) => field.errors.some((msg) => msg.includes('20,000 字'))))
    )
    await act(async () => form.setFieldsValue({ senario: '需'.repeat(20_000) }))
    await form.validateFields(['senario'])
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('未上传材料空描述提示输入需求，已识别材料未点合并时可见需求项与创建动作均明确提示点击材料合并', async () => {
  const requests: Record<string, unknown>[] = []
  const warnings: string[] = []
  const originalWarning = message.warning
  message.warning = ((content: unknown) => {
    warnings.push(String(content))
    return undefined as unknown as ReturnType<typeof message.warning>
  }) as typeof message.warning
  const restore = services((props) => {
    requests.push(props)
    if (props.repositoryBranch) return { repositoryBranch: { status: 'completed', branches: [], exists: false } }
    return { requirementMaterial: { status: 'completed', entries } }
  })
  const storage = new Map<string, string>()
  Object.assign(window, {
    localStorage: { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, value: string) => storage.set(key, value) },
    devAgentStudio: {
      isElectron: true, agentBaseUrl: '/local-test', telemetryEnabled: false,
      workspace: { readApplication: async () => ({ application: null }), writeApplication: async ({ application }: { application: unknown }) => ({ application }) },
      applications: { load: async () => ({ applications: [] }), save: async () => {} }
    }
  })
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => { root = create(<CreateApplicationAction theme="light" onStartPlanning={() => {}} />) })
    await act(async () => root!.root.findAllByType(Button).find((button) => button.props.children === '新建应用')!.props.onClick())
    const form = root!.root.findByType(ApplicationForm).props.form as FormInstance<ApplicationDraft>
    const createModal = root!.root.findAllByType(Modal).find((modal) => modal.props.okText === '创建并规划页面')!
    await act(async () => form.setFieldsValue({ appName: '排期台', projectPath: '/local/app', senario: '', repoUrl: '' }))

    // 1. 未上传任何材料且需求描述为空：可见 senario 字段提示输入需求描述，并给出顶部提示。
    await act(async () => { await createModal.props.onOk() })
    assert.deepEqual(form.getFieldError('senario'), ['请输入应用需求描述。'])
    assert.equal(warnings[warnings.length - 1], '请输入应用需求描述。')
    assert.equal(requests.some((req) => Boolean(req.applicationLifecycle)), false)

    // 2. 已上传待识别材料：可见 senario 字段提示先点击开始识别。
    const file = { name: '需求.docx', type: '', size: 4 } as File
    await act(async () => form.setFields([
      { name: 'requirementFiles', value: [{ id: 'doc', file, kind: 'document', status: 'pending' }] },
      { name: 'requirementMaterialsMerged', value: false }
    ]))
    await act(async () => { await createModal.props.onOk() })
    assert.match(form.getFieldError('senario')[0], /开始识别/)

    // 3. 材料已识别成功但未点「材料合并」：可见 senario 字段与顶部提示明确提醒点击「材料合并」，且不发起创建。
    await act(async () => form.setFields([
      { name: 'requirementFiles', value: [{ id: 'doc', file, kind: 'document', status: 'recognized', evidence: { entries } }] },
      { name: 'requirementMaterialsMerged', value: false }
    ]))
    await act(async () => { await createModal.props.onOk() })
    assert.match(form.getFieldError('senario')[0], /材料合并/)
    assert.match(warnings[warnings.length - 1], /材料合并/)
    assert.equal(requests.some((req) => Boolean(req.applicationLifecycle)), false)
  } finally {
    message.warning = originalWarning
    if (root) await act(async () => root!.unmount())
    restore()
  }
})
