import assert from 'node:assert/strict'
import { test } from 'node:test'
import { useState, type ReactElement } from 'react'
import { act, create, type ReactTestRenderer, type ReactTestInstance } from 'react-test-renderer'
import { Alert, Form, Popover, Tooltip, type FormInstance } from 'antd'
import RequirementDescriptionEditor from '../src/renderer/src/components/RequirementDescriptionEditor'
import { modelScreenshotBudget, readScreenshot } from '../src/renderer/src/components/RequirementDescriptionEditor/materialReaders'
import { FULL_REQUIREMENTS_TEMPLATE, PAGE_REQUIREMENTS_TEMPLATE } from '../src/renderer/src/constants/applicationRequirements'
import { initialApplicationDraft } from '../src/renderer/src/components/Welcome/constants'
import { buildApplicationSchema } from '../src/renderer/src/components/Welcome/utils'
import type { ApplicationDraft } from '../src/renderer/src/typings'

/** 按实际可见按钮文本定位并触发操作。 */
function click(root: ReactTestRenderer, label: string): void {
  const buttons = root.root.findAllByType('button').filter((node) => node.children.join('') === label)
  assert.equal(buttons.length, 1, `应存在唯一可见按钮：${label}`)
  act(() => buttons[0].props.onClick())
}

/** 读取主输入框或放大编辑框，保留真实组件的受控更新链路。 */
function input(root: ReactTestRenderer, expanded = false): ReactTestInstance {
  return root.root.findAllByType('textarea').find((node) => node.props['aria-label'] === (expanded ? '放大编辑需求内容' : '应用需求描述'))!
}

/** 按浮层标题定位确认和取消操作。 */
function modal(root: ReactTestRenderer, title: string): ReactTestInstance {
  return root.root.findAllByType('section').find((node) => node.props.title === title)!
}

test('受控编辑器支持安全插入、连续页面、常驻指引及可取消的放大编辑', () => {
  let root!: ReactTestRenderer
  let setExternal!: (value: string) => void
  /** 由父组件持有唯一正式需求值，测试所有编辑操作的回填。 */
  function Host(): ReactElement {
    const [value, setValue] = useState('')
    setExternal = setValue
    return <RequirementDescriptionEditor value={value} onChange={setValue} />
  }
  act(() => { root = create(<Host />) })
  try {
    click(root, '插入需求模板')
    assert.equal(input(root).props.value, FULL_REQUIREMENTS_TEMPLATE)
    act(() => input(root).props.onChange({ target: { value: '用户需求\n\n\n' } }))
    click(root, '插入需求模板')
    assert.equal(input(root).props.value, '用户需求\n\n\n')
    click(root, '取消')
    assert.equal(input(root).props.value, '用户需求\n\n\n')
    click(root, '插入需求模板')
    click(root, '追加模板')
    assert.equal(input(root).props.value, `用户需求\n\n\n${FULL_REQUIREMENTS_TEMPLATE}`)
    click(root, '插入需求模板')
    click(root, '替换内容')
    assert.equal(input(root).props.value, FULL_REQUIREMENTS_TEMPLATE)
    click(root, '+ 添加页面')
    click(root, '+ 添加页面')
    const pages = `${FULL_REQUIREMENTS_TEMPLATE}\n\n${PAGE_REQUIREMENTS_TEMPLATE}\n\n${PAGE_REQUIREMENTS_TEMPLATE}`
    assert.equal(input(root).props.value, pages)
    const guide = root.root.findByType(Popover)
    assert.deepEqual(guide.props.trigger, ['hover', 'focus'])
    assert.ok(guide.props.content)
    assert.equal(guide.findByType('button').props.onClick, undefined)
    const operationHints = root.root.findAllByType(Tooltip)
    assert.equal(operationHints.length, 2)
    assert.match(operationHints[0].props.title, /追加或替换/)
    assert.match(operationHints[1].props.title, /保留已填写/)
    assert.equal(input(root).props.value, pages)
    click(root, '放大编辑')
    act(() => input(root, true).props.onChange({ target: { value: '未确认内容' } }))
    assert.equal(input(root).props.value, pages)
    act(() => modal(root, '放大编辑应用需求描述').props.onCancel())
    assert.equal(input(root).props.value, pages)
    click(root, '放大编辑')
    act(() => input(root, true).props.onChange({ target: { value: '最终需求' } }))
    // 放大弹窗内的操作只更新临时草稿，确认前不得泄漏到正式值。
    const expanded = modal(root, '放大编辑应用需求描述')
    act(() => expanded.findAllByType('button').find((node) => node.children.join('') === '插入需求模板')!.props.onClick())
    click(root, '取消')
    assert.equal(input(root, true).props.value, '最终需求')
    act(() => expanded.findAllByType('button').find((node) => node.children.join('') === '插入需求模板')!.props.onClick())
    click(root, '追加模板')
    assert.equal(input(root, true).props.value, `最终需求\n\n${FULL_REQUIREMENTS_TEMPLATE}`)
    assert.equal(input(root).props.value, pages)
    act(() => input(root, true).props.onChange({ target: { value: '最终需求' } }))
    act(() => expanded.findAllByType('button').find((node) => node.children.join('') === '+ 添加页面')!.props.onClick())
    assert.equal(input(root).props.value, pages)
    assert.equal(input(root, true).props.value, `最终需求\n\n${PAGE_REQUIREMENTS_TEMPLATE}`)
    act(() => modal(root, '放大编辑应用需求描述').props.onOk())
    assert.equal(input(root).props.value, `最终需求\n\n${PAGE_REQUIREMENTS_TEMPLATE}`)
    act(() => setExternal('父层更新'))
    assert.equal(input(root).props.value, '父层更新')
    for (const button of root.root.findAllByType('button')) assert.equal(button.props.type, 'button')
  } finally { act(() => root.unmount()) }
})

test('多素材弹窗至少要求一项内容，取消不会修改已有需求', () => {
  let changes = 0, root!: ReactTestRenderer
  act(() => { root = create(<RequirementDescriptionEditor value="保留原需求" onChange={() => { changes++ }} />) })
  try {
    click(root, '根据页面生成')
    const dialog = modal(root, '综合素材生成需求描述')
    assert.ok(dialog)
    const supplement = root.root.findAllByType('textarea').find((node) => node.props['aria-label'] === '需求描述与补充说明')!
    const generateButton = () => dialog.findAllByType('button').find((node) => node.children.join('') === '生成需求描述')!
    assert.equal(generateButton().props.disabled, true)
    act(() => supplement.props.onChange({ target: { value: '   ' } }))
    assert.equal(generateButton().props.disabled, true)
    act(() => supplement.props.onChange({ target: { value: '只根据这段已有需求整理文档。' } }))
    assert.equal(generateButton().props.disabled, false)
    act(() => supplement.props.onChange({ target: { value: '' } }))
    assert.equal(generateButton().props.disabled, true)
    act(() => dialog.props.onCancel())
    assert.equal(root.root.findAllByType('section').some((node) => node.props.title === '综合素材生成需求描述'), false)
    assert.equal(input(root).props.value, '保留原需求')
    assert.equal(changes, 0)
  } finally { act(() => root.unmount()) }
})

test('九张图片共享三 MiB 压缩预算，单图小任务仍保留原有上限', () => {
  const perImage = modelScreenshotBudget(9)
  assert.equal(perImage, Math.floor((3 * 1024 * 1024) / 9))
  assert.ok(perImage * 9 <= 3 * 1024 * 1024)
  assert.equal(modelScreenshotBudget(1), 1_200_000)
  assert.equal(modelScreenshotBudget(0), 1_200_000)
})

test('图片声明格式不准确时按真实文件头修正预览和请求类型', async () => {
  const previousFileReader = globalThis.FileReader
  const jpeg = Buffer.from([0xff, 0xd8, 0xff, 0x69, 0x6d, 0x61, 0x67, 0x65]).toString('base64')
  /** 模拟浏览器把 JPEG 文件声明为 image/png 的读取结果。 */
  class FileReaderStub {
    result: string | null = null
    onload: (() => void) | null = null
    onerror: (() => void) | null = null
    readAsDataURL(): void {
      this.result = `data:image/png;base64,${jpeg}`
      this.onload?.()
    }
  }
  Object.assign(globalThis, { FileReader: FileReaderStub })
  try {
    const screenshot = await readScreenshot({ name: 'screen.png', type: 'image/png', size: 128 } as File)
    assert.equal(screenshot.mediaType, 'image/jpeg')
    assert.equal(screenshot.base64, jpeg)
    assert.match(screenshot.previewUrl, /^data:image\/jpeg;base64,/)
  } finally {
    Object.assign(globalThis, { FileReader: previousFileReader })
  }
})

test('超大截图在本地缩放压缩后再用于预览和模型请求', async () => {
  const previousFileReader = globalThis.FileReader
  const previousImage = globalThis.Image
  const previousDocument = globalThis.document
  const png = Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    Buffer.alloc(1_300_000)
  ]).toString('base64')
  const webp = Buffer.concat([
    Buffer.from('RIFF'), Buffer.alloc(4), Buffer.from('WEBP'), Buffer.alloc(64)
  ]).toString('base64')
  /** 模拟 FileReader 返回原始大图。 */
  class FileReaderStub {
    result: string | null = null
    onload: (() => void) | null = null
    onerror: (() => void) | null = null
    readAsDataURL(): void {
      this.result = `data:image/png;base64,${png}`
      this.onload?.()
    }
  }
  /** 模拟浏览器成功解码 4000×2000 图片。 */
  class ImageStub {
    naturalWidth = 4000
    naturalHeight = 2000
    onload: (() => void) | null = null
    onerror: (() => void) | null = null
    set src(_value: string) { this.onload?.() }
  }
  const canvases: Array<{ width: number; height: number }> = []
  Object.assign(globalThis, { FileReader: FileReaderStub })
  Object.defineProperty(globalThis, 'Image', { configurable: true, value: ImageStub })
  Object.defineProperty(globalThis, 'document', { configurable: true, value: {
    createElement: () => {
      const canvas = {
        width: 0,
        height: 0,
        getContext: () => ({
          imageSmoothingEnabled: false,
          imageSmoothingQuality: '',
          fillStyle: '',
          fillRect() {},
          drawImage() {}
        }),
        toDataURL: () => `data:image/webp;base64,${webp}`
      }
      canvases.push(canvas)
      return canvas
    }
  } })
  try {
    const screenshot = await readScreenshot({ name: 'large.png', type: 'image/png', size: 1_300_008 } as File)
    assert.equal(screenshot.mediaType, 'image/webp')
    assert.equal(screenshot.base64, webp)
    assert.match(screenshot.previewUrl, /^data:image\/webp;base64,/)
    assert.match(screenshot.sourcePreviewUrl, /^data:image\/png;base64,/)
    assert.equal(screenshot.sourceMediaType, 'image/png')
    assert.equal(canvases[0].width, 2048)
    assert.equal(canvases[0].height, 1024)
    assert.ok(screenshot.base64.length < png.length / 10)
  } finally {
    Object.defineProperty(globalThis, 'Image', { configurable: true, value: previousImage })
    Object.defineProperty(globalThis, 'document', { configurable: true, value: previousDocument })
    Object.assign(globalThis, { FileReader: previousFileReader })
  }
})

test('多截图、多 HTML、需求文档、补充说明、AG-UI 生成与确认回填形成完整链路', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  const previousFileReader = globalThis.FileReader
  const documentText = '一、应用整体描述\n二、页面详细描述'
  /** 测试用 FileReader 只返回固定图片数据，不访问磁盘或浏览器。 */
  class FileReaderStub {
    result: string | null = null
    onload: (() => void) | null = null
    onerror: (() => void) | null = null
    readAsDataURL(): void {
      this.result = 'data:;base64,aW1hZ2U='
      this.onload?.()
    }
    readAsText(file: File): void {
      this.result = `<main><h1>${file.name}</h1></main>`
      this.onload?.()
    }
  }
  let request: Record<string, unknown> = {}
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    devAgentStudio: { agentBaseUrl: 'https://example.invalid' }
  } })
  Object.assign(globalThis, {
    FileReader: FileReaderStub,
    fetch: async (_url: string, init: RequestInit) => {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>
      request = body
      const identity = { threadId: body.threadId, runId: body.runId }
      const payload = { schemaVersion: 1, ...identity, status: 'completed', description: documentText }
      const events = [
        { type: 'RUN_STARTED', ...identity },
        { type: 'CUSTOM', name: 'requirement-description', value: payload },
        { type: 'RUN_FINISHED', ...identity, result: { requirementDescription: payload } }
      ]
      const text = events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join('')
      return new Response(text, { headers: { 'Content-Type': 'text/event-stream' } })
    }
  })
  let root!: ReactTestRenderer
  /** 正式值仍由父组件持有，生成器不能绕过 onChange。 */
  function Host(): ReactElement {
    const [value, setValue] = useState('手动填写的需求')
    return <RequirementDescriptionEditor value={value} onChange={setValue} />
  }
  try {
    act(() => { root = create(<Host />) })
    click(root, '根据页面生成')
    const uploads = () => root.root.findAllByType('div').filter((node) => node.props['data-overlay'] === 'upload')
    const generateButton = () => root.root.findAllByType('button').find((node) => node.children.join('') === '生成需求描述')!
    for (const name of ['requirements.docx', 'workflow.pdf']) {
      const file = { name, type: '', size: 128 } as File
      await act(async () => { await uploads()[2].props['data-before-upload'](file, [file]) })
    }
    assert.equal(generateButton().props.disabled, false, '只有需求文档时也允许生成')
    for (const name of ['home.png', 'detail.png']) {
      const file = { name, type: '', size: 128 } as File
      await act(async () => { await uploads()[0].props['data-before-upload'](file, [file]) })
    }
    assert.equal(root.root.findAllByType('img').length, 2)
    const selectedUpload = uploads()[0]
    assert.match(selectedUpload.props.className, /selected/)
    // 多张图片仍位于截图上传框内部，不在框外生成另一组预览。
    assert.equal(selectedUpload.findAllByType('img').length, 2)
    assert.equal(generateButton().props.disabled, false, '只有图片时也允许生成')
    for (const name of ['home.html', 'detail.htm']) {
      const file = { name, type: 'text/html', size: 128 } as File
      await act(async () => { await uploads()[1].props['data-before-upload'](file, [file]) })
    }
    const editButtons = root.root.findAllByType('button').filter((node) => node.children.join('') === '查看/编辑')
    assert.equal(editButtons.length, 2)
    act(() => editButtons[0].props.onClick({ stopPropagation() {} }))
    const html = root.root.findAllByType('textarea').find((node) => node.props['aria-label'] === 'HTML 1 内容')!
    assert.match(html.props.value, /home.html/)
    act(() => html.props.onChange({ target: { value: '<main><h1>编辑后的首页</h1></main>' } }))
    assert.ok(root.root.findAllByType('span').some((node) => node.children.join('') === '文档 1 · requirements.docx'))
    assert.ok(root.root.findAllByType('span').some((node) => node.children.join('') === '文档 2 · workflow.pdf'))
    const supplement = root.root.findAllByType('textarea').find((node) => node.props['aria-label'] === '需求描述与补充说明')!
    act(() => supplement.props.onChange({ target: { value: '以 HTML 1 为主，图片 2 仅参考详情页布局。' } }))
    await act(async () => {
      generateButton().props.onClick()
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    const forwarded = (request.forwardedProps as Record<string, unknown>)
      .requirementDescription as {
        screenshots: unknown[]
        htmlDocuments: Array<{ content: string }>
        requirementDocuments: Array<{ name: string; base64: string }>
        supplement: string
      }
    assert.equal(forwarded.screenshots.length, 2)
    assert.equal(forwarded.htmlDocuments.length, 2)
    assert.equal(forwarded.htmlDocuments[0].content, '<main><h1>编辑后的首页</h1></main>')
    assert.deepEqual(forwarded.requirementDocuments.map((document) => document.name), ['requirements.docx', 'workflow.pdf'])
    assert.equal(forwarded.supplement, '以 HTML 1 为主，图片 2 仅参考详情页布局。')
    const generated = root.root.findAllByType('textarea').find((node) => node.props['aria-label'] === '生成的需求描述')!
    assert.equal(generated.props.value, documentText)
    assert.equal(uploads().length, 0, '成功后应直接切换到独立结果页')
    assert.ok(root.root.findAllByType('section').some((node) => node.props.title === '需求描述已生成'))
    click(root, '返回修改素材')
    assert.equal(uploads().length, 3, '返回修改时保留全部素材')
    assert.equal(root.root.findAllByType('textarea').some((node) => node.props['aria-label'] === '生成的需求描述'), false)
    await act(async () => {
      generateButton().props.onClick()
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    click(root, '覆盖并回填')
    assert.equal(input(root).props.value, documentText)
    assert.equal(root.root.findAllByType('section').some((node) => node.props.title === '综合素材生成需求描述'), false)
  } finally {
    act(() => root?.unmount())
    Object.defineProperty(globalThis, 'window', { configurable: true, value: previousWindow })
    Object.assign(globalThis, { fetch: previousFetch, FileReader: previousFileReader })
  }
})

test('模型失败时在素材页顶部显示具体原因并保留输入', async () => {
  const previousWindow = globalThis.window
  const previousFetch = globalThis.fetch
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    devAgentStudio: { agentBaseUrl: 'https://example.invalid' }
  } })
  Object.assign(globalThis, {
    fetch: async (_url: string, init: RequestInit) => {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>
      const identity = { threadId: body.threadId, runId: body.runId }
      const payload = {
        schemaVersion: 1, ...identity, status: 'failed',
        error: { type: 'BadRequestError', message: '供应商拒绝了本次图片输入' }
      }
      const events = [
        { type: 'RUN_STARTED', ...identity },
        { type: 'CUSTOM', name: 'requirement-description', value: payload },
        { type: 'RUN_FINISHED', ...identity, result: { requirementDescription: payload } }
      ]
      const text = events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join('')
      return new Response(text, { headers: { 'Content-Type': 'text/event-stream' } })
    }
  })
  let root!: ReactTestRenderer
  try {
    act(() => { root = create(<RequirementDescriptionEditor value="" onChange={() => {}} />) })
    click(root, '根据页面生成')
    const supplement = root.root.findAllByType('textarea').find((node) => node.props['aria-label'] === '需求描述与补充说明')!
    act(() => supplement.props.onChange({ target: { value: '需要保留的需求草稿' } }))
    const generate = root.root.findAllByType('button').find((node) => node.children.join('') === '生成需求描述')!
    await act(async () => {
      generate.props.onClick()
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    const alert = root.root.findByType(Alert)
    assert.equal(alert.props.message, '需求描述生成失败')
    assert.match(alert.props.description, /供应商拒绝了本次图片输入/)
    assert.equal(supplement.props.value, '需要保留的需求草稿')
    assert.equal(root.root.findAllByType('div').filter((node) => node.props['data-overlay'] === 'upload').length, 3)
    assert.equal(root.root.findAllByType('textarea').some((node) => node.props['aria-label'] === '生成的需求描述'), false)
  } finally {
    act(() => root?.unmount())
    Object.defineProperty(globalThis, 'window', { configurable: true, value: previousWindow })
    Object.assign(globalThis, { fetch: previousFetch })
  }
})

test('只读与禁用模式隐藏全部操作，且不能通过输入回调修改内容', () => {
  for (const props of [{ readOnly: true }, { disabled: true }]) {
    let changes = 0, root!: ReactTestRenderer
    act(() => { root = create(<RequirementDescriptionEditor value="原需求" {...props} onChange={() => { changes++ }} />) })
    try {
      assert.equal(root.root.findAllByType('button').length, 0)
      act(() => input(root).props.onChange({ target: { value: '改动' } }))
      assert.equal(changes, 0)
      assert.equal(input(root).props.value, '原需求')
      assert.equal(input(root).props.readOnly, !!props.readOnly)
      assert.equal(input(root).props.disabled, !!props.disabled)
    } finally { act(() => root.unmount()) }
  }
})

test('真实 Form.Item 保持必填校验并将最终需求交给现有创建配置转换', async () => {
  let form!: FormInstance<ApplicationDraft>, root!: ReactTestRenderer
  const previousWindow = globalThis.window
  // Ant Design 的响应式订阅需要 matchMedia；测试不模拟 Form 存储或校验。
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} })
  } })
  /** 按创建页相同方式将编辑器注册到 senario 字段。 */
  function FormHost(): ReactElement {
    ;[form] = Form.useForm<ApplicationDraft>()
    return <Form form={form} initialValues={{ ...initialApplicationDraft, senario: '' }}>
      <Form.Item name="senario" rules={[{ required: true, whitespace: true, message: '请输入应用需求描述' }]}>
        <RequirementDescriptionEditor />
      </Form.Item>
    </Form>
  }
  try {
    await act(async () => { root = create(<FormHost />) })
    await act(async () => { await assert.rejects(form.validateFields(['senario'])) })
    act(() => input(root).props.onChange({ target: { value: '   ' } }))
    await act(async () => { await assert.rejects(form.validateFields(['senario'])) })
    click(root, '插入需求模板')
    click(root, '放大编辑')
    act(() => input(root, true).props.onChange({ target: { value: '创建时提交的最终需求' } }))
    act(() => modal(root, '放大编辑应用需求描述').props.onOk())
    await act(async () => { await form.validateFields(['senario']) })
    assert.equal(form.getFieldValue('senario'), '创建时提交的最终需求')
    assert.equal(buildApplicationSchema({ ...initialApplicationDraft, ...form.getFieldsValue(true) }).senario, '创建时提交的最终需求')
    act(() => form.setFieldsValue({ senario: '父表单回填' }))
    assert.equal(input(root).props.value, '父表单回填')
  } finally {
    act(() => root?.unmount())
    Object.defineProperty(globalThis, 'window', { configurable: true, value: previousWindow })
  }
})

