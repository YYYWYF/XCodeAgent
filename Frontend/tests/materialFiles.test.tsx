import assert from 'node:assert/strict'
import { test } from 'node:test'
import { useState, type ReactElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { Button, Modal } from 'antd'
import RequirementMaterialInputs from '../src/renderer/src/components/RequirementDescriptionEditor/MaterialInputs'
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

test('文档识别和合并均走官方 AG-UI forwardedProps，并保留 ZIP 条目来源', async () => {
  const services = installServices((props) => props.requirementMaterialMerge ? {
    requirementMaterial: { status: 'completed', description: '合并后的需求', conflicts: ['冲突'], questions: ['问题'] }
  } : undefined)
  try {
    const file = { name: 'requirements.docx', type: '', size: 4 } as File
    const evidence = await recognizeRequirementFile(file, 'document', new AbortController().signal, () => {})
    assert.equal(evidence.entries[0].sourceLocations?.[0].source, '段落 2')
    assert.equal((services.requests[0].forwardedProps as { requirementFile: { name: string } }).requirementFile.name, 'requirements.docx')
    const merged = await mergeRequirementMaterials('原始需求', [{ name: 'requirements.docx', kind: 'document',
      observations: '学习流程与角色权限', visualNotes: '', issues: [] }], new AbortController().signal)
    assert.deepEqual(merged, { description: '合并后的需求', conflicts: ['冲突'], questions: ['问题'] })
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

test('实际材料表单选择文档后自动识别，只有应用合并预览才更新需求', async () => {
  const services = installServices((props) => props.requirementMaterialMerge ? {
    requirementMaterial: { status: 'completed', description: '原始需求\n学习流程与角色权限', conflicts: [], questions: ['解锁条件是什么？'] }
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
    for (let index = 0; index < 4; index += 1) await act(async () => { await Promise.resolve() })
    assert.match(JSON.stringify(root.root.findByType('output').props.children), /识别成功|recognized/)
    assert.equal(services.requests.length, 1, '选择文件只触发自动识别，不自动合并')
    assert.match(JSON.stringify(root.root.findByType('output').props.children), /原始需求/)
    const merge = root.root.findAllByType(Button).find((button) => button.props.children === '合并到需求描述')!
    assert.equal(merge.props.disabled, false)
    await act(async () => { await merge.props.onClick() })
    for (let index = 0; index < 4; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 2)
    assert.match(JSON.stringify(root.toJSON()), /解锁条件是什么/)
    await act(async () => root!.root.findByType(Modal).props.onOk())
    const output = String(root.root.findByType('output').props.children)
    assert.match(output, /学习流程与角色权限/)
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

test('停止当前材料后仍继续后续自动识别队列', async () => {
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
