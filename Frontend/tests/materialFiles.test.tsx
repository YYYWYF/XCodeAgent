import assert from 'node:assert/strict'
import { test } from 'node:test'
import { useState, type ReactElement } from 'react'
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer'
import { Button, Modal, Typography } from 'antd'
import { InfoCircleOutlined } from '@ant-design/icons'
import rendererHtml from '../src/renderer/index.html?raw'
import { MaterialFileRow, MaterialImageRow } from '../src/renderer/src/components/RequirementDescriptionEditor/MaterialEvidence'
import RequirementMaterialInputs from '../src/renderer/src/components/RequirementDescriptionEditor/MaterialInputs'
import ActionTooltip from '../src/renderer/src/components/RequirementDescriptionEditor/ActionTooltip'
import {
  mergeRequirementMaterials,
  prepareRequirementFileUploads,
  recognizeRequirementFile
} from '../src/renderer/src/service/requirementMaterialFiles'
import type { RequirementFileDraft, RequirementImageDraft } from '../src/renderer/src/typings'
import { installRendererDom } from './rendererDomHarness'

const entries = [{
  materialId: 'doc-a', name: 'requirements.docx', kind: 'document', observations: '学习流程与角色权限',
  visualNotes: '', issues: ['待核对解锁条件'], sourceLocations: [{ text: '阶段解锁', source: '段落 2', certainty: 'fact' }]
}]

/** 用内存 SSE 代替真实 AG-UI 服务，测试中不读取用户文件或调用模型。 */
function response(result: unknown): Response {
  return new Response([
    { type: 'RUN_STARTED', threadId: 'materials', runId: 'run' },
    { type: 'RUN_FINISHED', threadId: 'materials', runId: 'run', result }
  ].map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), { headers: { 'content-type': 'text/event-stream' } })
}

/** 安装受控文件读取器和 AG-UI 响应，返回捕获的请求。 */
function installServices(onRequest?: (props: Record<string, unknown>) => unknown): { requests: Record<string, unknown>[]; restore: () => void } {
  const originalFetch = globalThis.fetch
  const originalReader = globalThis.FileReader
  const restoreDom = installRendererDom()
  const requests: Record<string, unknown>[] = []
  Object.assign(globalThis, {
    FileReader: class {
      result = 'data:application/octet-stream;base64,ZmlsZQ=='
      onload?: () => void
      /** 同步返回固定字节，避免访问本机文件系统。 */
      readAsDataURL(): void { this.onload?.() }
    },
    fetch: async (_url: string, options: RequestInit) => {
      const body = JSON.parse(String(options.body))
      requests.push(body)
      const props = body.forwardedProps as Record<string, unknown>
      return response(await onRequest?.(props) ?? { requirementMaterial: { status: 'completed', entries } })
    }
  })
  return { requests, restore: () => { Object.assign(globalThis, { fetch: originalFetch, FileReader: originalReader }); restoreDom() } }
}

/** 查找当前全部待识别材料的统一开始按钮。 */
function startAllButton(root: ReactTestRenderer): ReactTestInstance {
  const button = root.root.findAllByType(Button).find((item) => String(item.props.children).startsWith('开始识别（'))
  assert.ok(button, '材料表单应提供统一开始识别按钮')
  return button
}

test('Electron 图片策略允许本地截图 blob 预览，不放宽脚本和连接权限', () => {
  const policy = rendererHtml.match(/content="([^"]+)"/)?.[1]
  assert.ok(policy, '实际 Electron 页面必须声明 CSP')
  const directives = new Map(policy.split(';').map((directive) => {
    const [name, ...sources] = directive.trim().split(/\s+/)
    return [name, sources]
  }))
  assert.deepEqual(directives.get('img-src'), ["'self'", 'data:', 'blob:', 'https:'])
  assert.deepEqual(directives.get('script-src'), ["'self'"])
  assert.ok(!directives.get('connect-src')?.some((source) => source === '*' || source === 'blob:'))
})

test('截图缩略图使用所选文件的 blob 地址，状态更新不重建，换图和卸载释放地址', async () => {
  const services = installServices()
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL
  const created: Blob[] = []
  const released: string[] = []
  Object.assign(URL, {
    /** 为实际所选文件生成可追踪地址，不进行图片解码或网络读取。 */
    createObjectURL: (file: Blob): string => { created.push(file); return `blob:thumbnail-${created.length}` },
    /** 记录组件资源回收，避免关闭弹窗或换图后泄漏地址。 */
    revokeObjectURL: (source: string): void => { released.push(source) }
  })
  const files = ['学习截图.png', '新截图.png'].map((name) => new File([
    Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aUu0AAAAASUVORK5CYII=', 'base64')
  ], name, { type: 'image/png' }))
  const props = { onStart: () => {}, onStop: () => {}, onRemove: () => {} }
  let root: ReactTestRenderer | undefined
  try {
    const image: RequirementImageDraft = { id: 'preview', file: files[0], status: 'pending' }
    await act(async () => { root = create(<MaterialImageRow {...props} image={image} />) })
    assert.equal(root.root.findByType('img').props.src, 'blob:thumbnail-1')
    assert.equal(root.root.findByType('img').props.alt, '学习截图.png 缩略图')
    assert.equal(created[0], files[0])
    await act(async () => root!.update(<MaterialImageRow {...props} image={{ ...image, status: 'recognizing' }} />))
    assert.equal(created.length, 1)
    assert.deepEqual(released, [])
    await act(async () => root!.update(<MaterialImageRow {...props} image={{ ...image, file: files[1] }} />))
    assert.equal(root.root.findByType('img').props.src, 'blob:thumbnail-2')
    assert.equal(created[1], files[1])
    assert.deepEqual(released, ['blob:thumbnail-1'])
  } finally {
    if (root) await act(async () => root!.unmount())
    Object.assign(URL, { createObjectURL: originalCreate, revokeObjectURL: originalRevoke })
    services.restore()
  }
  assert.deepEqual(released, ['blob:thumbnail-1', 'blob:thumbnail-2'])
})

test('文档识别和合并均走官方 AG-UI forwardedProps，并保留 ZIP 条目来源', async () => {
  const services = installServices((props) => props.requirementMaterialMerge ? {
    requirementMaterial: { status: 'completed', description: '合并后的需求' }
  } : undefined)
  try {
    const file = { name: 'requirements.docx', type: '', size: 4 } as File
    const evidence = await recognizeRequirementFile(file, 'document', new AbortController().signal, () => {})
    assert.equal(evidence.entries[0].sourceLocations?.[0].source, '段落 2')
    assert.equal((services.requests[0].forwardedProps as { requirementFile: { name: string } }).requirementFile.name, 'requirements.docx')
    const merged = await mergeRequirementMaterials('原始需求', [{ name: 'requirements.docx', kind: 'document',
      observations: '学习流程与角色权限', visualNotes: '', issues: [] }], new AbortController().signal)
    assert.deepEqual(merged, { description: '合并后的需求' })
    assert.deepEqual((services.requests[1].forwardedProps as { requirementMaterialMerge: unknown }).requirementMaterialMerge, {
      description: '原始需求', materials: [{ name: 'requirements.docx', kind: 'document',
        observations: '学习流程与角色权限', visualNotes: '', issues: [] }]
    })
    const uploads = await prepareRequirementFileUploads([{ id: 'doc', file, kind: 'document', status: 'recognized', evidence }])
    assert.deepEqual(uploads, [{ kind: 'document', name: 'requirements.docx',
      mediaType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', data: 'ZmlsZQ==' }])
  } finally {
    services.restore()
  }
})

test('HTML 识别结果不展示来源定位，普通 HTML 和 ZIP 条目保留摘要与限制', async () => {
  const htmlEntry = {
    materialId: 'html-a', name: '原型.html', kind: 'html' as const, observations: '页面展示学习阶段',
    visualNotes: '顶部阶段摘要', issues: ['动态行为需核对'],
    sourceLocations: [{ text: '阶段标题', source: '行 3 <h1>', certainty: 'fact' }]
  }
  const props = { onStart: () => {}, onStop: () => {}, onRemove: () => {} }
  for (const name of ['原型.html', '原型.zip']) {
    let root: ReactTestRenderer | undefined
    try {
      const draft: RequirementFileDraft = {
        id: name, file: { name } as File, kind: 'html', status: 'recognized', evidence: { entries: [htmlEntry] }
      }
      await act(async () => { root = create(<MaterialFileRow {...props} draft={draft} />) })
      const content = JSON.stringify(root.toJSON())
      for (const text of [htmlEntry.name, htmlEntry.observations, htmlEntry.visualNotes, ...htmlEntry.issues]) {
        assert.ok(content.includes(text), `识别结果仍应展示 ${text}`)
      }
      assert.doesNotMatch(content, /查看来源定位|行 3 <h1>/)
      assert.equal(root.root.findAllByType('details').length, 0)
      assert.equal(draft.evidence?.entries[0].sourceLocations?.[0].source, '行 3 <h1>', '只隐藏展示，不修改来源数据')
    } finally {
      if (root) await act(async () => root!.unmount())
    }
  }
})

test('PRD 文档识别不展示来源定位，DOCX、Markdown 和 ZIP 保留结果与来源数据', async () => {
  for (const name of ['requirements.docx', 'requirements.md', 'requirements.zip']) {
    const draft: RequirementFileDraft = {
      id: name, file: { name } as File, kind: 'document', status: 'recognized',
      evidence: { entries: entries.map((entry) => ({ ...entry, kind: 'document' as const })) }
    }
    let root: ReactTestRenderer | undefined
    try {
      await act(async () => {
        root = create(<MaterialFileRow draft={draft} onStart={() => {}} onStop={() => {}} onRemove={() => {}} />)
      })
      const content = JSON.stringify(root.toJSON())
      for (const text of [entries[0].name, entries[0].observations, ...entries[0].issues]) {
        assert.ok(content.includes(text), `文档识别结果仍应展示 ${text}`)
      }
      assert.doesNotMatch(content, /查看来源定位|段落 2/)
      assert.equal(root.root.findAllByType('details').length, 0)
      assert.equal(draft.evidence?.entries[0].sourceLocations?.[0].source, '段落 2', '只隐藏展示，不修改来源数据')
    } finally {
      if (root) await act(async () => root!.unmount())
    }
  }
})

test('实际材料表单点击后才开始识别，合并直接更新原需求且不打开预览', async () => {
  const services = installServices((props) => props.requirementMaterialMerge ? {
    requirementMaterial: { status: 'completed', description: '原始需求\n学习流程与角色权限' }
  } : undefined)
  let root: ReactTestRenderer | undefined
  try {
    /** 用真实受控状态模拟 ApplicationForm 与三个材料字段的连接。 */
    function Host(): ReactElement {
      const [images, setImages] = useState<RequirementImageDraft[]>([])
      const [files, setFiles] = useState<RequirementFileDraft[]>([])
      const [description, setDescription] = useState('原始需求')
      const [merged, setMerged] = useState(false)
      return <><RequirementMaterialInputs value={images} onChange={setImages} files={files} onFilesChange={setFiles}
        description={description} onDescriptionChange={setDescription} onMergedChange={setMerged} />
        <output>{JSON.stringify({ description, merged, status: files[0]?.status })}</output></>
    }
    await act(async () => { root = create(<Host />) })
    const documentInput = root.root.findAllByType('input').filter((input) => input.props.type === 'file')[1]
    const file = { name: 'requirements.docx', type: '', size: 4, lastModified: 1 } as File
    await act(async () => documentInput.props.onChange({ target: { files: [file], value: '' } }))
    for (let index = 0; index < 2; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 0, '只上传不发起识别')
    assert.match(JSON.stringify(root.root.findByType('output').props.children), /pending/)
    await act(async () => startAllButton(root).props.onClick())
    for (let index = 0; index < 4; index += 1) await act(async () => { await Promise.resolve() })
    assert.match(JSON.stringify(root.root.findByType('output').props.children), /识别成功|recognized/)
    assert.equal(services.requests.length, 1, '点击开始只触发识别，不自动合并')
    assert.match(JSON.stringify(root.root.findByType('output').props.children), /原始需求/)
    const explanation = '由模型整理为连贯需求并直接回填，可继续编辑；不在此做冲突或合理性评审。'
    const merge = root.root.findAllByType(Button).find((button) => button.props.children === '材料合并')!
    assert.equal(merge.props.style.borderRadius, 6)
    const tooltip = merge.props.icon as ReactElement
    assert.equal(tooltip.type, ActionTooltip, '提示只挂在按钮内部的说明图标上')
    assert.equal(tooltip.props.title, explanation)
    const info = tooltip.props.children as ReactElement
    assert.equal(info.type, InfoCircleOutlined)
    assert.equal(info.props['aria-hidden'], 'true')
    assert.doesNotMatch(JSON.stringify(root.toJSON()), /不在此做冲突或合理性评审/, '长说明不直接占用表单空间')
    assert.equal(merge.props.disabled, false)
    await act(async () => { await merge.props.onClick() })
    for (let index = 0; index < 4; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 2)
    assert.equal(root.root.findAllByType(Modal).length, 0, '合并不再打开预览弹窗')
    const output = String(root.root.findByType('output').props.children)
    assert.match(output, /原始需求\\n学习流程与角色权限/)
    assert.match(output, /"merged":true/)
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('同批多张截图只发起一次联合识别并携带用户背景', async () => {
  const evidence = {
    pageName: '学习总览', observations: '学习阶段与进度', visualNotes: '纵向内容',
    recognition: { pages: [{ pageId: 'learning' }] }
  }
  const services = installServices(() => ({ requirementMaterial: { status: 'completed', evidence } }))
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL
  Object.assign(URL, { createObjectURL: () => 'blob:material-test', revokeObjectURL: () => {} })
  let root: ReactTestRenderer | undefined
  try {
    /** 用受控图片列表验证同批选择不会退化为逐张模型请求。 */
    function Host(): ReactElement {
      const [images, setImages] = useState<RequirementImageDraft[]>([])
      return <><RequirementMaterialInputs value={images} onChange={setImages} description="联合背景" />
        <output>{JSON.stringify(images.map((image) => image.status))}</output></>
    }
    await act(async () => { root = create(<Host />) })
    const input = root.root.findAllByType('input').find((item) => item.props.type === 'file')!
    const files = [1, 2].map((lastModified) => ({
      name: `学习${lastModified}.png`, type: 'image/png', size: 4, lastModified
    }) as File)
    await act(async () => input.props.onChange({ target: { files, value: '' } }))
    for (let index = 0; index < 2; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 0, '多张截图上传后仍等待用户开始')
    await act(async () => startAllButton(root).props.onClick())
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 1)
    const forwarded = services.requests[0].forwardedProps as {
      requirementImages: { images: unknown[]; context: string }
    }
    assert.equal(forwarded.requirementImages.images.length, 2)
    assert.equal(forwarded.requirementImages.context, '联合背景')
    assert.equal(String(root.root.findByType('output').props.children), '["recognized","recognized"]')
  } finally {
    if (root) await act(async () => root!.unmount())
    Object.assign(URL, { createObjectURL: originalCreate, revokeObjectURL: originalRevoke })
    services.restore()
  }
})

test('混合材料手动开始，识别期间新增材料不会自动入队', async () => {
  const releases: Array<() => void> = []
  const services = installServices((props) => {
    const single = props.requirementMaterial as { mediaType?: string } | undefined
    const isImage = Boolean(props.requirementImages || single?.mediaType)
    return new Promise((resolve) => {
      releases.push(() => resolve({ requirementMaterial: isImage ? {
        status: 'completed',
        evidence: { pageName: '学习总览', observations: '学习阶段', visualNotes: '纵向内容' }
      } : { status: 'completed', entries } }))
    })
  })
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL
  Object.assign(URL, { createObjectURL: () => 'blob:manual-queue', revokeObjectURL: () => {} })
  let root: ReactTestRenderer | undefined
  try {
    /** 混合材料共用真实受控列表，验证新增项不会被在途回执覆盖。 */
    function Host(): ReactElement {
      const [images, setImages] = useState<RequirementImageDraft[]>([])
      const [files, setFiles] = useState<RequirementFileDraft[]>([])
      const states = [...files, ...images].map((item) => ({ name: item.file.name, status: item.status }))
      return <><RequirementMaterialInputs value={images} onChange={setImages} files={files} onFilesChange={setFiles} />
        <output>{JSON.stringify(states)}</output></>
    }
    await act(async () => { root = create(<Host />) })
    const pickers = () => root.root.findAllByType('input').filter((input) => input.props.type === 'file')
    const select = async (index: number, file: File): Promise<void> => {
      await act(async () => pickers()[index].props.onChange({ target: { files: [file], value: '' } }))
    }
    await select(0, { name: '学习.png', type: 'image/png', size: 4, lastModified: 1 } as File)
    await select(1, { name: '需求.md', type: '', size: 4, lastModified: 2 } as File)
    await select(2, { name: '原型.html', type: '', size: 4, lastModified: 3 } as File)
    assert.equal(services.requests.length, 0)
    assert.match(String(startAllButton(root).props.children), /3/)
    await act(async () => startAllButton(root).props.onClick())
    for (let index = 0; index < 5; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 1)

    await select(1, { name: '补充.md', type: '', size: 4, lastModified: 4 } as File)
    assert.equal(services.requests.length, 1, '识别中新增材料不自动请求')
    assert.ok(pickers().every((input) => !input.props.disabled), '识别中仍可继续添加材料')
    for (let completed = 0; completed < 3; completed += 1) {
      assert.ok(releases.length, '当前队列应有可释放的模拟请求')
      await act(async () => releases.shift()!())
      for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    }
    assert.equal(services.requests.length, 3, '只完成用户最初显式开始的三项')
    assert.match(String(root.root.findByType('output').props.children), /补充.md","status":"pending/)

    await act(async () => startAllButton(root).props.onClick())
    for (let index = 0; index < 5; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 4)
    await act(async () => releases.shift()!())
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    assert.match(String(root.root.findByType('output').props.children), /补充.md","status":"recognized/)
  } finally {
    while (releases.length) releases.shift()!()
    if (root) await act(async () => root!.unmount())
    Object.assign(URL, { createObjectURL: originalCreate, revokeObjectURL: originalRevoke })
    services.restore()
  }
})

test('两张截图联合识别中加入HTML和PRD只排队，两个识别中标签仍对应一个请求', async () => {
  let inFlight = 0
  let maximum = 0
  const releases: Array<() => void> = []
  const services = installServices((props) => {
    inFlight += 1
    maximum = Math.max(maximum, inFlight)
    return new Promise((resolve) => releases.push(() => {
      inFlight -= 1
      resolve({ requirementMaterial: props.requirementMaterial || props.requirementImages ? {
        status: 'completed', evidence: { pageName: '学习总览', observations: '学习阶段', visualNotes: '' }
      } : { status: 'completed', entries } })
    }))
  })
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL
  Object.assign(URL, { createObjectURL: () => 'blob:queue-feedback', revokeObjectURL: () => {} })
  let root: ReactTestRenderer | undefined
  try {
    /** 在首张截图的真实请求未完成时上传其他类型，保留真实队列调度。 */
    function Host(): ReactElement {
      const [images, setImages] = useState<RequirementImageDraft[]>([])
      const [files, setFiles] = useState<RequirementFileDraft[]>([])
      return <RequirementMaterialInputs value={images} onChange={setImages} files={files} onFilesChange={setFiles} />
    }
    /** 按材料名称定位真实行组件，避免按钮文案相同导致点错材料。 */
    function fileRow(name: string): ReactTestInstance {
      return root!.root.findAllByType(MaterialFileRow).find((item) => item.props.draft.file.name === name)!
    }
    /** 刷新异步队列而不使用延时或发起真实请求。 */
    async function flushQueue(): Promise<void> {
      for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    }
    /** 通过实际上传入口添加材料，不自动开始识别。 */
    async function select(index: number, name: string, type = ''): Promise<void> {
      const input = root!.root.findAllByType('input').filter((item) => item.props.type === 'file')[index]
      await act(async () => input.props.onChange({ target: { files: [{ name, type, size: 4, lastModified: index } as File], value: '' } }))
    }
    await act(async () => { root = create(<Host />) })
    await select(0, '学习.png', 'image/png')
    await select(0, '详情.png', 'image/png')
    assert.match(JSON.stringify(root.toJSON()), /识别规则：/)
    await act(async () => startAllButton(root).props.onClick())
    await flushQueue()
    assert.equal(services.requests.length, 1)
    assert.equal((services.requests[0].forwardedProps as { requirementImages: { images: unknown[] } }).requirementImages.images.length, 2)
    assert.ok(root.root.findAllByType(MaterialImageRow).every((row) => row.props.image.status === 'recognizing'))
    await select(2, '原型.html')
    await select(1, '需求.md')
    assert.equal(services.requests.length, 1, '识别中只上传不自动入队或发新请求')
    assert.equal(fileRow('原型.html').props.queued, false)
    assert.equal(fileRow('需求.md').props.queued, false)
    assert.equal(startAllButton(root).props.children, '开始识别（2）')
    assert.match(startAllButton(root).props.title, /加入队列/)
    const htmlStart = fileRow('原型.html').findAllByType(Button).find((item) => item.props.children === '开始识别')!
    await act(async () => { htmlStart.props.onClick(); htmlStart.props.onClick() })
    await flushQueue()
    const html = fileRow('原型.html')
    assert.equal(html.props.queued, true)
    assert.equal(html.props.draft.status, 'pending', '排队仅是临时显示，不新增存储状态')
    assert.ok(html.findAllByType('span').some((item) => item.props.className?.includes('requirement-material-status--queued') &&
      item.children.join('') === '等待识别'))
    assert.ok(html.findAllByType(Button).some((item) => item.props.children === '已加入队列' && item.props.disabled))
    assert.match(JSON.stringify(root.toJSON()), /当前识别结束后会自动开始，无需重复点击/)
    assert.equal(html.findAll((item) => item.props.className?.includes('progress-character')).length, 0, '排队提示不使用识别动画')
    assert.equal(startAllButton(root).props.children, '开始识别（1）')
    await act(async () => { startAllButton(root!).props.onClick(); startAllButton(root!).props.onClick() })
    await flushQueue()
    assert.equal(fileRow('需求.md').props.queued, true)
    assert.equal(fileRow('原型.html').props.draft.status, 'pending')
    assert.equal(fileRow('需求.md').props.draft.status, 'pending', 'PRD不与正在识别的两张截图并发')
    assert.ok(root.root.findAllByType(MaterialImageRow).every((row) => row.props.image.status === 'recognizing'))
    assert.equal(startAllButton(root).props.children, '开始识别（0）')
    assert.equal(startAllButton(root).props.disabled, true)
    assert.match(startAllButton(root).props.title, /无需重复点击/)
    assert.match(JSON.stringify(root.toJSON()), /另有 2 份材料等待/)
    assert.equal(services.requests.length, 1, '排队阶段不并发发送HTML或PRD请求')
    for (let completed = 0; completed < 3; completed += 1) {
      assert.ok(releases.length)
      await act(async () => releases.shift()!())
      await flushQueue()
    }
    assert.equal(services.requests.length, 3)
    assert.equal(maximum, 1, '双图与文档全流程最多一个实际在途请求')
    assert.equal(inFlight, 0)
    assert.deepEqual(services.requests.slice(1).map((request) =>
      (request.forwardedProps as { requirementFile: { name: string } }).requirementFile.name), ['原型.html', '需求.md'])
    assert.doesNotMatch(JSON.stringify(root.toJSON()), /已加入识别队列，当前识别结束后/)
    assert.ok(root.root.findAllByType(MaterialFileRow).every((item) => item.props.draft.status === 'recognized' && !item.props.queued))
  } finally {
    while (releases.length) releases.shift()!()
    if (root) await act(async () => root!.unmount())
    Object.assign(URL, { createObjectURL: originalCreate, revokeObjectURL: originalRevoke })
    services.restore()
  }
})

test('PRD或HTML识别中加入两张截图和另一份文件，只在当前请求结束后继续', async () => {
  for (const current of ['document', 'html'] as const) {
    let inFlight = 0
    let maximum = 0
    const releases: Array<() => void> = []
    const services = installServices((props) => {
      inFlight += 1
      maximum = Math.max(maximum, inFlight)
      return new Promise((resolve) => releases.push(() => {
        inFlight -= 1
        resolve({ requirementMaterial: props.requirementImages ? {
          status: 'completed', evidence: { pageName: '学习总览', observations: '双图联合结果', visualNotes: '' }
        } : { status: 'completed', entries } })
      }))
    })
    const originalCreate = URL.createObjectURL
    const originalRevoke = URL.revokeObjectURL
    Object.assign(URL, { createObjectURL: () => 'blob:file-first', revokeObjectURL: () => {} })
    let root: ReactTestRenderer | undefined
    try {
      /** 用同一受控实例观察文件先开始、截图后加入的反向场景。 */
      function Host(): ReactElement {
        const [images, setImages] = useState<RequirementImageDraft[]>([])
        const [files, setFiles] = useState<RequirementFileDraft[]>([])
        return <RequirementMaterialInputs value={images} onChange={setImages} files={files} onFilesChange={setFiles} />
      }
      /** 等待本轮状态回写和队列推进，不用实际延时。 */
      async function flush(): Promise<void> {
        for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
      }
      /** 从原表单入口添加材料，仍由用户手动开始。 */
      async function select(index: number, files: File[]): Promise<void> {
        const input = root!.root.findAllByType('input').filter((item) => item.props.type === 'file')[index]
        await act(async () => input.props.onChange({ target: { files, value: '' } }))
      }
      await act(async () => { root = create(<Host />) })
      const currentName = current === 'document' ? '需求.md' : '原型.html'
      const nextName = current === 'document' ? '补充.html' : '补充.md'
      await select(current === 'document' ? 1 : 2, [{ name: currentName, size: 4, type: '', lastModified: 1 } as File])
      await act(async () => startAllButton(root).props.onClick())
      await flush()
      assert.equal(services.requests.length, 1)
      await select(0, [1, 2].map((index) => ({ name: `截图${index}.png`, type: 'image/png', size: 4, lastModified: index } as File)))
      await select(current === 'document' ? 2 : 1, [{ name: nextName, size: 4, type: '', lastModified: 2 } as File])
      await act(async () => startAllButton(root).props.onClick())
      await flush()
      assert.equal(services.requests.length, 1, '新增截图和文件不能抢占正在识别的PRD或HTML')
      assert.ok(root.root.findAllByType(MaterialImageRow).every((row) => row.props.queued && row.props.image.status === 'pending'))
      const fileRows = root.root.findAllByType(MaterialFileRow)
      assert.equal(fileRows.find((row) => row.props.draft.file.name === currentName)!.props.draft.status, 'recognizing')
      assert.equal(fileRows.find((row) => row.props.draft.file.name === nextName)!.props.draft.status, 'pending')
      await act(async () => releases.shift()!())
      await flush()
      assert.equal(services.requests.length, 2)
      assert.equal((services.requests[1].forwardedProps as { requirementImages: { images: unknown[] } }).requirementImages.images.length, 2)
      assert.ok(root.root.findAllByType(MaterialImageRow).every((row) => row.props.image.status === 'recognizing'))
      assert.equal(root.root.findAllByType(MaterialFileRow).find((row) => row.props.draft.file.name === nextName)!.props.draft.status, 'pending')
      await act(async () => releases.shift()!())
      await flush()
      assert.equal(services.requests.length, 3)
      assert.equal((services.requests[2].forwardedProps as { requirementFile: { name: string } }).requirementFile.name, nextName)
      assert.ok(root.root.findAllByType(MaterialImageRow).every((row) => row.props.image.status === 'recognized'), 'PRD或HTML开始时两张截图不再显示识别中')
      await act(async () => releases.shift()!())
      await flush()
      assert.equal(maximum, 1, '整个流程最多一个实际在途请求')
      assert.equal(inFlight, 0)
    } finally {
      while (releases.length) releases.shift()!()
      if (root) await act(async () => root!.unmount())
      Object.assign(URL, { createObjectURL: originalCreate, revokeObjectURL: originalRevoke })
      services.restore()
    }
  }
})

test('识别规则默认最多两行，末尾展开收起仅改变说明并保留双向排队规则', async () => {
  const restoreDom = installRendererDom()
  const draft: RequirementFileDraft = {
    id: 'rule-file', file: { name: '需求.md' } as File, kind: 'document', status: 'pending'
  }
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => { root = create(<RequirementMaterialInputs files={[draft]} />) })
    const paragraph = root.root.findByType(Typography.Paragraph)
    assert.equal(paragraph.props.ellipsis.rows, 2, '使用官方排版组件按实际宽度限制最多两行')
    assert.equal(paragraph.props.ellipsis.expandable, true)
    assert.equal(paragraph.props.ellipsis.symbol, '展开', '展开入口由排版组件放在省略文本末尾')
    const text = paragraph.props.children[0] as string
    for (const rule of ['同一时间只处理一个识别任务', '并非多个请求并发', '图片识别时添加 PRD／HTML',
      'PRD／HTML 识别时添加图片', '每轮调度优先联合识别已入队截图', '并非按点击顺序', '上传不会自动入队']) {
      assert.ok(text.includes(rule), `规则应说明：${rule}`)
    }
    assert.equal(root.root.findAllByType(Button).some((button) => button.props.children === '收起'), false)
    await act(async () => paragraph.props.ellipsis.onExpand())
    const expanded = root.root.findByType(Typography.Paragraph)
    assert.equal(expanded.props.ellipsis, false)
    assert.equal(expanded.props.children[0], text, '展开不变更任何识别规则')
    const collapse = expanded.findByType('button')
    assert.equal(collapse.props.children, '收起')
    assert.equal(collapse.props.type, 'button')
    assert.equal(expanded.findAllByType(Button).length, 0, '收起不使用继承弹窗紫色边框的 Ant Design 按钮')
    assert.equal(collapse.props['aria-expanded'], 'true')
    await act(async () => collapse.props.onClick())
    assert.equal(root.root.findByType(Typography.Paragraph).props.ellipsis.rows, 2)
    assert.equal(startAllButton(root).props.children, '开始识别（1）', '展开收起不启动材料识别或修改队列')
    assert.equal(draft.status, 'pending')
  } finally {
    if (root) await act(async () => root!.unmount())
    restoreDom()
  }
})

test('截图识别成功后自动展开摘要且允许手动收起', async () => {
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL
  Object.assign(URL, { createObjectURL: () => 'blob:recognized-preview', revokeObjectURL: () => {} })
  const image: RequirementImageDraft = {
    id: 'recognized', file: new File(['image'], '学习截图.png', { type: 'image/png' }),
    status: 'recognized',
    evidence: { pageName: '学习总览', observations: '学习阶段与进度', visualNotes: '纵向内容' }
  }
  const props = { onStart: () => {}, onStop: () => {}, onRemove: () => {} }
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => { root = create(<MaterialImageRow {...props} image={image} />) })
    assert.match(JSON.stringify(root.toJSON()), /学习阶段与进度/, '识别成功默认展示识别内容')
    assert.match(JSON.stringify(root.toJSON()), /参考页面名：/, '参考页面名标签保留只读展示')
    assert.match(JSON.stringify(root.toJSON()), /学习总览/, '模型识别的页面名保留展示')
    assert.equal(root.root.findAllByType('input').length, 0, '参考页面名不再提供编辑输入框')
    assert.doesNotMatch(JSON.stringify(root.toJSON()), /可修改/)
    // 整块收起由工具栏「收起结果」按钮控制（就地箭头折叠已移除）。
    assert.ok(!root.root.findAllByType(Button).some((button) => button.props.className?.includes('requirement-material-detail-toggle')), '不再有就地折叠箭头按钮')
    const collapse = root.root.findAllByType(Button).find((button) => button.props.children === '收起结果')!
    await act(async () => collapse.props.onClick())
    assert.doesNotMatch(JSON.stringify(root.toJSON()), /学习阶段与进度/)
    await act(async () => root!.update(<MaterialImageRow {...props} image={{ ...image }} />))
    assert.ok(root.root.findAllByType(Button).some((button) => button.props.children === '查看识别结果'))
    assert.doesNotMatch(JSON.stringify(root.toJSON()), /学习阶段与进度/)
  } finally {
    if (root) await act(async () => root!.unmount())
    Object.assign(URL, { createObjectURL: originalCreate, revokeObjectURL: originalRevoke })
  }
})

test('各类材料结果底部图标按钮只滚回本材料，保留展开状态且不触发识别', async () => {
  const restoreDom = installRendererDom()
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL
  Object.assign(URL, { createObjectURL: () => 'blob:back-to-top', revokeObjectURL: () => {} })
  let reducedMotion = false
  Object.assign(window, { matchMedia: (query: string) => ({ matches: reducedMotion && query === '(prefers-reduced-motion: reduce)' }) })
  const scrolled: Array<{ name: string; options: ScrollIntoViewOptions }> = []
  let actions = 0
  /** 记录业务动作，返回开头不应识别、停止或修改任何材料。 */
  const action = (): void => { actions += 1 }
  const image: RequirementImageDraft = {
    id: 'image', file: new File(['image'], '截图.png', { type: 'image/png' }), status: 'recognized',
    evidence: { pageName: '学习总览', observations: '较长的截图识别内容', visualNotes: '纵向布局' }
  }
  const drafts: RequirementFileDraft[] = ['需求.docx', '原型.html', '材料.zip'].map((name) => ({
    id: name, file: { name } as File, kind: name.endsWith('.html') ? 'html' : 'document', status: 'recognized',
    evidence: { entries: [{ materialId: name, name, kind: name.endsWith('.html') ? 'html' : 'document',
      observations: '较长的材料识别内容', visualNotes: '结构清晰', issues: [] }] }
  }))
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => {
      root = create(<ul><MaterialImageRow image={image} onStart={action} onStop={action} onRemove={action} />
        {drafts.map((draft) => <MaterialFileRow key={draft.id} draft={draft} onStart={action} onStop={action} onRemove={action} />)}
      </ul>, {
        /** 为每个标题栏提供独立滚动目标，验证不跳到列表开头或其他材料。 */
        createNodeMock: (element) => element.props.className?.includes('requirement-material-toolbar') ? {
          scrollIntoView: (options: ScrollIntoViewOptions): void => {
            const children = element.props.children as ReactElement[]
            const title = children.find((child) => child?.type === 'strong')!
            scrolled.push({ name: title.props.children, options })
          }
        } : null
      })
    })
    const rows = root.root.findAll((item) => item.type === 'li' && item.props.className?.includes('requirement-material-row'))
    assert.equal(rows.length, 4)
    for (const [index, row] of rows.entries()) {
      const footer = row.find((item) => item.type === 'div' && item.props.className?.includes('requirement-material-result-footer'))
      const evidence = row.find((item) => item.type === 'div' && item.props.className?.includes('requirement-material-evidence'))
      assert.equal(evidence.children.at(-1), footer.parent, '按钮位于本材料完整结果的最底部')
      const button = footer.findByType(Button)
      assert.equal(button.props['aria-label'], '回到本材料开头')
      assert.equal(button.props.htmlType, 'button', '滚动按钮不提交创建表单')
      assert.ok(button.props.icon, '入口使用纯图标按钮')
      assert.equal(button.props.children, undefined)
      await act(async () => button.props.onClick())
      assert.equal(scrolled.at(-1)?.name, ['截图.png', ...drafts.map((draft) => draft.file.name)][index])
      assert.deepEqual(scrolled.at(-1)?.options, { behavior: 'smooth', block: 'start', inline: 'nearest' })
      assert.ok(row.findAllByType(Button).some((item) => item.props.children === '收起结果'), '滚动后仍保持展开')
    }
    reducedMotion = true
    await act(async () => rows[0].findAllByType(Button).find((item) => item.props['aria-label'] === '回到本材料开头')!.props.onClick())
    assert.equal(scrolled.at(-1)?.options.behavior, 'auto', '减少动态效果时立即定位')
    assert.equal(actions, 0)
    const collapse = rows[0].findAllByType(Button).find((item) => item.props.children === '收起结果')!
    await act(async () => collapse.props.onClick())
    assert.ok(!rows[0].findAllByType(Button).some((item) => item.props['aria-label'] === '回到本材料开头'), '收起后隐藏底部入口')
  } finally {
    if (root) await act(async () => root!.unmount())
    Object.assign(URL, { createObjectURL: originalCreate, revokeObjectURL: originalRevoke })
    restoreDom()
  }
})

test('所有识别阶段统一逐字波动，完整提示可朗读且失败、待识别与成功不带动画', async () => {
  const restoreDom = installRendererDom()
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL
  Object.assign(URL, { createObjectURL: () => 'blob:progress', revokeObjectURL: () => {} })
  const imageFile = new File(['image'], '截图.png', { type: 'image/png' })
  const messages = [
    '正在读取材料…', '正在校验截图并准备识别视图…', '正在请求识图模型，等待上游响应…',
    '上游已建立响应流，等待模型分析或返回结果…', '已收到模型分析增量，正在识别页面和布局…',
    '已收到模型识别结果，正在接收完整内容…', '模型结果接收完成，正在校验识别内容…',
    '识别结果结构不完整，正在进行一次纯文本修复…', '已处理 0/2 份材料。', '正在识别…'
  ]
  /** 同时覆盖截图、PRD、HTML 和归档，测试只切换当前状态和进度文本。 */
  function row(kind: 'image' | 'document' | 'html' | 'zip', status: RequirementImageDraft['status'], progress?: string): ReactElement {
    const error = status === 'failed' ? '材料识别服务暂时不可用，请稍后重试。' : undefined
    const actions = { onStart: () => {}, onStop: () => {}, onRemove: () => {} }
    return kind === 'image' ? <MaterialImageRow {...actions} progress={progress}
      image={{ id: 'progress-image', file: imageFile, status, error,
        evidence: { pageName: '学习页面', observations: '识别结果', visualNotes: '' } }} /> :
      <MaterialFileRow {...actions} progress={progress} draft={{ id: 'progress-file',
        file: { name: kind === 'zip' ? '材料.zip' : kind === 'html' ? '原型.html' : '需求.md' } as File,
        kind: kind === 'html' ? 'html' : 'document', status, error,
        evidence: { entries: entries.map((entry) => ({ ...entry, kind: kind === 'html' ? 'html' as const : 'document' as const })) } }} />
  }
  let root: ReactTestRenderer | undefined
  try {
    for (const kind of ['image', 'document', 'html', 'zip'] as const) {
      await act(async () => { root = create(row(kind, 'recognizing')) })
      for (const message of messages) {
        await act(async () => root!.update(row(kind, 'recognizing', message)))
        const status = root.root.findByProps({ role: 'status' })
        assert.match(status.props.className, /xa-requirement-material-recognition-progress/)
        assert.equal(status.props['aria-live'], 'polite')
        assert.equal(status.props['aria-atomic'], 'true')
        const readable = status.find((item) => item.type === 'span' && item.props.className?.includes('progress-readable'))
        assert.equal(readable.children.join(''), message, '辅助阅读器接收完整提示，不逐字播报')
        const wave = status.find((item) => item.type === 'span' && item.props.className?.includes('progress-wave'))
        const characters = wave.findAll((item) => item.type === 'span' && item.props.className?.includes('progress-character'))
        assert.equal(characters.map((item) => item.children.join('')).join(''), message, '动画不省略空格或标点')
        assert.deepEqual(characters.map((item) => item.props.style.animationDelay), Array.from(message).map((_, index) => `${index * 0.055}s`))
        const elapsed = status.find((item) => item.type === 'span' && item.props.className?.includes('recognition-time'))
        assert.match(elapsed.children.join(''), /^\d+s$/, '图片和文件识别行都显示秒级耗时')
        assert.equal(elapsed.props['aria-hidden'], 'true', '每秒变化不触发辅助阅读器重复播报')
      }
      for (const status of ['failed', 'pending', 'recognized'] as const) {
        await act(async () => root!.update(row(kind, status, messages[2])))
        assert.equal(root.root.findAllByProps({ role: 'status' }).length, 0, '识别结束后不保留旧进度')
        assert.equal(root.root.findAll((item) => item.props.className?.includes('progress-character')).length, 0, '非识别状态没有动画字符')
        assert.equal(root.root.findAll((item) => item.props.className?.includes('recognition-time')).length, 0, '识别结束后清理耗时')
        if (status === 'failed') {
          const alert = root.root.findByProps({ role: 'alert' })
          assert.match(alert.props.className, /requirement-material-error/)
          assert.equal(alert.children.join(''), '材料识别服务暂时不可用，请稍后重试。')
        }
      }
      await act(async () => root!.unmount())
      root = undefined
    }
  } finally {
    if (root) await act(async () => root!.unmount())
    Object.assign(URL, { createObjectURL: originalCreate, revokeObjectURL: originalRevoke })
    restoreDom()
  }
})

test('新材料识别成功只展开当前材料，不改变其他材料的手动收起状态', async () => {
  const releases: Array<() => void> = []
  const services = installServices(() => new Promise((resolve) => {
    releases.push(() => resolve({ requirementMaterial: { status: 'completed', entries } }))
  }))
  let root: ReactTestRenderer | undefined
  /** 用两份受控 PRD 走真实队列，状态更新方式与创建表单一致。 */
  function Host(): ReactElement {
    const [files, setFiles] = useState<RequirementFileDraft[]>([])
    return <RequirementMaterialInputs files={files} onFilesChange={setFiles} />
  }
  const settle = async (): Promise<void> => {
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
  }
  try {
    await act(async () => { root = create(<Host />) })
    const picker = root.root.findAllByType('input').filter((item) => item.props.type === 'file')[1]
    const files = ['第一份.docx', '第二份.docx'].map((name, index) => ({
      name, type: '', size: 4, lastModified: index + 1,
    }) as File)
    await act(async () => picker.props.onChange({ target: { files, value: '' } }))
    await settle()
    await act(async () => startAllButton(root!).props.onClick())
    await settle()
    assert.equal(releases.length, 1)
    await act(async () => releases.shift()!())
    await settle()
    const rows = (): ReactTestInstance[] => root!.root.findAllByType(MaterialFileRow)
    const first = rows().find((row) => row.props.draft.file.name === '第一份.docx')!
    const collapse = first.findAllByType(Button).find((button) => button.props.children === '收起结果')!
    await act(async () => collapse.props.onClick())
    assert.ok(first.findAllByType(Button).some((button) => button.props.children === '查看识别结果'))
    assert.equal(releases.length, 1, '第一份收起时不应提前完成第二份')
    await act(async () => releases.shift()!())
    await settle()
    const updatedFirst = rows().find((row) => row.props.draft.file.name === '第一份.docx')!
    const second = rows().find((row) => row.props.draft.file.name === '第二份.docx')!
    assert.ok(updatedFirst.findAllByType(Button).some((button) => button.props.children === '查看识别结果'),
      '第二份成功后第一份仍保持手动收起')
    assert.ok(second.findAllByType(Button).some((button) => button.props.children === '收起结果'),
      '只有本次成功的第二份自动展开')
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('识别耗时按实际秒数更新，阶段切换不重置且完成后清理定时器', async () => {
  const restoreDom = installRendererDom()
  const originalNow = Date.now
  const originalSetInterval = globalThis.setInterval
  const originalClearInterval = globalThis.clearInterval
  let now = 10_000
  let intervalCount = 0
  let tick: (() => void) | undefined
  let cleared: unknown
  Date.now = () => now
  Object.assign(globalThis, {
    setInterval: (callback: () => void) => { intervalCount += 1; tick = callback; return intervalCount },
    clearInterval: (timer: unknown) => { cleared = timer }
  })
  const renderRow = (status: RequirementFileDraft['status'], progress: string): ReactElement => <MaterialFileRow
    draft={{ id: 'timer', file: { name: '原型.html' } as File, kind: 'html', status,
      evidence: { entries: entries.map((entry) => ({ ...entry, kind: 'html' as const })) } }}
    progress={progress} onStart={() => {}} onStop={() => {}} onRemove={() => {}} />
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => { root = create(renderRow('recognizing', '已处理 0/1 份材料。')) })
    assert.ok(tick, '识别开始后建立秒级计时器')
    const elapsed = () => root!.root.find((item) => item.type === 'span' && item.props.className?.includes('recognition-time'))
    assert.equal(elapsed().children.join(''), '0s')
    now = 14_200
    await act(async () => tick!())
    assert.equal(elapsed().children.join(''), '4s')
    await act(async () => root!.update(renderRow('recognizing', '已处理 1/1 份材料。')))
    assert.equal(intervalCount, 1, '进度文案变化不重新计时')
    now = 16_900
    await act(async () => tick!())
    assert.equal(elapsed().children.join(''), '6s')
    now = 70_000
    await act(async () => tick!())
    assert.equal(elapsed().children.join(''), '60s', '恰好一分钟仍保持秒数格式')
    now = 71_000
    await act(async () => tick!())
    assert.equal(elapsed().children.join(''), '1分1秒', '超过一分钟切换为分秒格式')
    await act(async () => root!.update(renderRow('recognized', '已处理 1/1 份材料。')))
    assert.equal(root.root.findAllByProps({ role: 'status' }).length, 0)
    assert.equal(cleared, 1, '识别完成后清理原定时器')
  } finally {
    if (root) await act(async () => root!.unmount())
    Date.now = originalNow
    Object.assign(globalThis, { setInterval: originalSetInterval, clearInterval: originalClearInterval })
    restoreDom()
  }
})

test('停止和移除使用轻量语义按钮并保留原操作', async () => {
  let stopped = 0
  let removed = 0
  const draft: RequirementFileDraft = {
    id: 'actions', file: { name: 'requirements.md' } as File, kind: 'document', status: 'recognizing'
  }
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => {
      root = create(<MaterialFileRow draft={draft} onStart={() => {}}
        onStop={() => { stopped += 1 }} onRemove={() => { removed += 1 }} />)
    })
    const buttons = root.root.findAllByType(Button)
    const stop = buttons.find((button) => button.props.children === '停止识别')!
    const remove = buttons.find((button) => button.props.children === '移除')!
    assert.equal(stop.props.type, 'text')
    assert.match(stop.props.className, /requirement-material-action--stop/)
    assert.ok(!stop.props.icon, '停止识别按钮不显示图标，与开始识别按钮保持一致')
    assert.notEqual(remove.props.type, 'text', '移除按钮是默认形态，有边框有底色，与开始识别按钮一致')
    assert.equal(remove.props.danger, true)
    assert.ok(!remove.props.icon, '移除按钮不显示图标，与开始识别按钮保持一致')
    assert.match(remove.props.className, /requirement-material-action--remove/)
    assert.equal(remove.props.style.color, 'var(--modal-danger, var(--wb-danger), #ff4d4f)', '移除按钮固定用 danger 红色，不跟随主题色')
    assert.equal(remove.props.style.borderRadius, 6, '移除按钮圆角与行内开始识别按钮一致')
    assert.equal(remove.props.style.borderColor, 'var(--modal-danger, var(--wb-danger), #ff4d4f)', '移除按钮边框用 danger 红色，与文字一致')
    assert.equal(remove.props.style.background, undefined, '移除按钮默认保留 antd 默认底色，与开始识别按钮一致')
    // hover 时用与 danger 文字同色系的淡红底，不出现 antd 默认的灰蓝背景。
    await act(async () => { remove.props.onMouseEnter() })
    const hovered = root!.root.findAllByType(Button).find((button) => button.props.children === '移除')!
    assert.equal(
      hovered.props.style.background,
      'color-mix(in srgb, var(--modal-danger, var(--wb-danger), #ff4d4f) 12%, transparent)',
      '移除按钮 hover 背景用与 danger 文字一致的淡红底'
    )
    await act(async () => { hovered.props.onMouseLeave() })
    await act(async () => { stop.props.onClick(); remove.props.onClick() })
    assert.equal(stopped, 1)
    assert.equal(removed, 1)
  } finally {
    if (root) await act(async () => root!.unmount())
  }
})

test('停止当前材料后仍继续已开始的识别队列', async () => {
  let releaseFirst: (() => void) | undefined
  const services = installServices((props) => {
    const file = props.requirementFile as { name: string }
    if (file.name === 'first.md') return new Promise((resolve) => {
      releaseFirst = () => resolve({ requirementMaterial: { status: 'completed', entries } })
    })
    return undefined
  })
  let root: ReactTestRenderer | undefined
  try {
    /** 两个文件串行识别，停止第一个不能把第二个永久留在待识别。 */
    function Host(): ReactElement {
      const [files, setFiles] = useState<RequirementFileDraft[]>([])
      return <><RequirementMaterialInputs files={files} onFilesChange={setFiles} />
        <output>{JSON.stringify(files.map((file) => file.status))}</output></>
    }
    await act(async () => { root = create(<Host />) })
    const input = root.root.findAllByType('input').filter((item) => item.props.type === 'file')[1]
    const files = ['first.md', 'second.md'].map((name, index) => ({
      name, type: 'text/markdown', size: 4, lastModified: index + 1
    }) as File)
    await act(async () => input.props.onChange({ target: { files, value: '' } }))
    for (let index = 0; index < 2; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 0)
    await act(async () => startAllButton(root).props.onClick())
    for (let index = 0; index < 5; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 1)
    const stop = root.root.findAllByType(Button).find((button) => button.props.children === '停止识别')!
    await act(async () => stop.props.onClick())
    await act(async () => { releaseFirst?.(); await Promise.resolve() })
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 2)
    const second = services.requests[1].forwardedProps as { requirementFile: { name: string } }
    assert.equal(second.requirementFile.name, 'second.md')
    assert.equal(String(root.root.findByType('output').props.children), '["failed","recognized"]')
  } finally {
    releaseFirst?.()
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})
