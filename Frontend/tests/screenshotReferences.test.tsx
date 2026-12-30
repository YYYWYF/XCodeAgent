import assert from 'node:assert/strict'
import { test } from 'node:test'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { Button, Modal, Radio, Select } from 'antd'
import {
  RequirementMaterialReferencesContext,
  prepareRequirementImageUploads,
  readRequirementMaterialImage,
  runRequirementMaterialReferences
} from '../src/renderer/src/service/requirementMaterials'
import type { RequirementMaterialBinding, RequirementMaterialReference } from '../src/renderer/src/service/requirementMaterials'
import {
  UiDesignScreenshotReferenceBadge,
  UiDesignScreenshotReferences
} from '../src/renderer/src/components/RequirementDescriptionEditor/ScreenshotReferences'
import { useRequirementMaterialReferences } from '../src/renderer/src/service/requirementMaterials'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'
import { installRendererDom } from './rendererDomHarness'

test('共享引用 hook 核对审阅身份，旧门迟到结果不能覆盖新门且保存不启动规划', async () => {
  const restore = installRendererDom()
  const originalFetch = globalThis.fetch
  const requests: Record<string, unknown>[] = []
  let releaseOld!: () => void
  let root: ReactTestRenderer | undefined
  let controller!: ReturnType<typeof useRequirementMaterialReferences>
  /** 只切换真实 hook 的权威审阅门，不手动灌入 Context 状态。 */
  function Host({ revision }: { revision: string }) {
    controller = useRequirementMaterialReferences('/local/application', {
      threadId: 'design', runId: 'run', summary: { status: 'requires_user_input' },
      state: { application_planning_interrupt: { phase: 'ui_confirmation', artifact: 'ui_designs',
        gateId: 'gate', artifactRevision: revision } }
    } as unknown as WorkflowRunPayload, true)
    return <output>{JSON.stringify(controller.references)}</output>
  }
  try {
    Object.assign(globalThis, { fetch: async (_url: string, options: RequestInit) => {
      const request = JSON.parse(String(options.body))
      requests.push(request)
      const action = request.forwardedProps.requirementMaterialReferences
      if (action.artifactRevision === 'old') return new Promise((resolve) => {
        releaseOld = () => resolve(sse({ requirementMaterialReferences: { status: 'completed', references: [references[0]], pageBindings: [] } }))
      })
      return sse({ requirementMaterialReferences: { status: 'completed', references: [references[1]],
        pageBindings: action.binding ? [action.binding] : [] } })
    } })
    await act(async () => { root = create(<Host revision="old" />) })
    await act(async () => { root!.update(<Host revision="new" />) })
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(controller.references?.[0].materialId, 'image-b')
    await act(async () => { releaseOld(); await Promise.resolve() })
    assert.equal(controller.references?.[0].materialId, 'image-b')
    await act(async () => controller.setBinding({ pageId: 'home', mode: 'none', materialIds: [] }))
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    assert.deepEqual(controller.pageBindings, [{ pageId: 'home', mode: 'none', materialIds: [] }])
    assert.equal(requests.length, 3)
    const action = requests[2].forwardedProps as { requirementMaterialReferences: Record<string, unknown> }
    assert.equal(action.requirementMaterialReferences.action, 'set_binding')
    assert.equal(action.requirementMaterialReferences.artifactRevision, 'new')
    assert.ok(!('applicationPlanning' in action) && !('ui_design_action' in action))
  } finally {
    releaseOld?.()
    if (root) await act(async () => root!.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})

const references: RequirementMaterialReference[] = [
  { imageIndex: 0, kind: 'image', materialId: 'image-a', name: 'home.png', pageName: '首页', observations: '顶部欢迎内容', visualNotes: '居中卡片' },
  { imageIndex: 1, kind: 'image', materialId: 'image-b', name: 'detail.jpg', pageName: '详情', observations: '内容与状态', visualNotes: '双栏布局' }
]
const bindings: RequirementMaterialBinding[] = [
  { pageId: 'home', mode: 'images', materialIds: ['image-a', 'image-b'], primaryMaterialId: 'image-b' }
]
const pages = [
  { pageId: 'home', name: '首页', currentMaterialIds: ['image-a'] },
  { pageId: 'orders', name: '订单', currentMaterialIds: [] }
]

/** 返回受控 AG-UI SSE，避免测试访问真实模型或工作区。 */
function sse(result: unknown): Response {
  return new Response([
    { type: 'RUN_STARTED', threadId: 'materials', runId: 'image' },
    { type: 'RUN_FINISHED', threadId: 'materials', runId: 'image', result }
  ].map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), { headers: { 'content-type': 'text/event-stream' } })
}

test('原图读取支持 PNG，创建上传保留原文件名和完整识别候选', async () => {
  const originalFetch = globalThis.fetch
  const originalReader = globalThis.FileReader
  const restore = installRendererDom()
  const requests: Record<string, unknown>[] = []
  try {
    Object.assign(globalThis, { fetch: async (_url: string, options: RequestInit) => {
      requests.push(JSON.parse(String(options.body)))
      return sse({ requirementMaterialReferences: { status: 'completed', image: { mediaType: 'image/png', data: 'aW1hZ2U=' } } })
    } })
    const review = { workspaceRoot: '/local/application', planningThreadId: 'design', gateId: 'gate', artifactRevision: 'revision' }
    assert.equal(await readRequirementMaterialImage(review, 0, new AbortController().signal), 'data:image/png;base64,aW1hZ2U=')
    assert.deepEqual((requests[0].forwardedProps as { requirementMaterialReferences: unknown }).requirementMaterialReferences,
      { ...review, action: 'get_image', imageIndex: 0 })
    Object.assign(globalThis, { FileReader: class {
      result = 'data:image/png;base64,Ynl0ZXM='
      onload?: () => void
      /** 返回受控文件读取结果，不访问真实文件。 */
      readAsDataURL(): void { this.onload?.() }
    } })
    const uploads = await prepareRequirementImageUploads([{ id: 'image', status: 'recognized', file: {
      name: 'home.png', type: 'image/png', size: 5
    } as File, evidence: { ...references[0], recognition: { application: { name: '示例' } } } }])
    assert.equal(uploads[0].name, 'home.png')
    assert.equal(uploads[0].image.data, 'Ynl0ZXM=')
    assert.deepEqual(uploads[0].recognition, { application: { name: '示例' } })
    await assert.rejects(prepareRequirementImageUploads([{ id: 'failed', status: 'failed', file: { type: 'image/png', size: 5 } as File }]))
  } finally {
    Object.assign(globalThis, { fetch: originalFetch, FileReader: originalReader })
    restore()
  }
})

test('不使用图片的后端 null 主参考归一化为当前前端可选字段', async () => {
  const originalFetch = globalThis.fetch
  const restore = installRendererDom()
  try {
    Object.assign(globalThis, { fetch: async () => sse({ requirementMaterialReferences: {
      status: 'completed', references: [], pageBindings: [{ pageId: 'home', mode: 'none', materialIds: [], primaryMaterialId: null }]
    } }) })
    const result = await runRequirementMaterialReferences({ workspaceRoot: '/local/application', planningThreadId: 'design',
      gateId: 'gate', artifactRevision: 'revision' }, new AbortController().signal)
    assert.deepEqual(result.pageBindings, [{ pageId: 'home', mode: 'none', materialIds: [] }])
  } finally {
    Object.assign(globalThis, { fetch: originalFetch })
    restore()
  }
})

/** 以共享 Context 挂载真实页面绑定组件，保存动作由测试捕获。 */
async function withReferences(run: (root: ReactTestRenderer, saved: unknown[], reads: number[]) => Promise<void>): Promise<void> {
  const restore = installRendererDom()
  const saved: unknown[] = []
  const reads: number[] = []
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => {
      root = create(<RequirementMaterialReferencesContext.Provider value={{ current: true, references, pageBindings: bindings,
        retry: () => {}, setBinding: (binding) => saved.push(binding),
        readImage: async (index) => { reads.push(index); return 'data:image/png;base64,aW1hZ2U=' }
      }}><UiDesignScreenshotReferences pages={pages} /></RequirementMaterialReferencesContext.Provider>)
    })
    await run(root!, saved, reads)
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
}

test('页面参考区显示当前稿来源和下次绑定，缩略图只读原图', async () => {
  await withReferences(async (root, saved, reads) => {
    assert.deepEqual(reads, [], '折叠时不读取图片')
    await act(async () => root.root.findAllByType(Button)[0].props.onClick())
    assert.deepEqual(reads.sort(), [0, 1])
    const text = JSON.stringify(root.toJSON())
    assert.match(text, /当前稿使用的参考：.*home\.png/)
    assert.match(text, /已选择 2 张图片/)
    assert.deepEqual(saved, [], '展开和读取原图不会保存或生成')
  })
})

test('未选择页面必须显式选图并保存稳定 pageId 与主要参考', async () => {
  await withReferences(async (root, saved) => {
    await act(async () => root.root.findAllByType(Button)[0].props.onClick())
    const pageSelect = root.root.findByType(Select)
    assert.deepEqual(
      pageSelect.props.options,
      pages.map((item) => ({ value: item.pageId, label: item.name })),
      '选择页面下拉只显示页面名称，不拼接路由 URL'
    )
    await act(async () => pageSelect.props.onChange('orders'))
    await act(async () => root.root.findByType(Radio.Group).props.onChange({ target: { value: 'images' } }))
    const checkboxes = root.root.findAllByType('input').filter((input) => input.props.type === 'checkbox')
    assert.ok(checkboxes.length >= 2)
    await act(async () => checkboxes[1].props.onChange({ target: { checked: true } }))
    const save = root.root.findAllByType(Button).find((button) => button.props.children === '保存本页参考')!
    await act(async () => save.props.onClick())
    assert.deepEqual(saved, [{ pageId: 'orders', mode: 'images', materialIds: ['image-b'], primaryMaterialId: 'image-b' }])
  })
})

test('页面徽章区分未选择、不使用图片和多图主要参考', async () => {
  const restore = installRendererDom()
  let root!: ReactTestRenderer
  try {
    await act(async () => {
      root = create(<RequirementMaterialReferencesContext.Provider value={{ current: true, references,
        pageBindings: [...bindings, { pageId: 'orders', mode: 'none', materialIds: [] }],
        retry: () => {}, setBinding: () => {}, readImage: async () => 'data:image/png;base64,aW1hZ2U='
      }}><><UiDesignScreenshotReferenceBadge pageId="home" /><UiDesignScreenshotReferenceBadge pageId="orders" />
        <UiDesignScreenshotReferenceBadge pageId="other" /></></RequirementMaterialReferencesContext.Provider>)
    })
    const text = JSON.stringify(root.toJSON())
    assert.match(text, /截图参考 2/)
    assert.match(text, /不使用图片/)
    assert.match(text, /未选择参考/)
    await act(async () => root.root.findByType('button').props.onClick())
    assert.equal(root.root.findByType(Modal).props.title, '需求材料 · detail.jpg')
  } finally {
    if (root) await act(async () => root.unmount())
    restore()
  }
})

test('失效审阅门隐藏旧入口，保存期间禁止改绑但仍可查看', async () => {
  const restore = installRendererDom()
  let root!: ReactTestRenderer
  try {
    await act(async () => {
      root = create(<RequirementMaterialReferencesContext.Provider value={{ current: false, references, pageBindings: bindings,
        retry: () => {}, setBinding: () => {}
      }}><UiDesignScreenshotReferences pages={pages} /><UiDesignScreenshotReferenceBadge pageId="home" /></RequirementMaterialReferencesContext.Provider>)
    })
    assert.equal(root.toJSON(), null)
    await act(async () => {
      root.update(<RequirementMaterialReferencesContext.Provider value={{ current: true, references, pageBindings: bindings,
        savingPageId: 'home', retry: () => {}, setBinding: () => {}, readImage: async () => 'data:image/png;base64,aW1hZ2U='
      }}><UiDesignScreenshotReferences pages={pages} /></RequirementMaterialReferencesContext.Provider>)
    })
    await act(async () => root.root.findAllByType(Button)[0].props.onClick())
    assert.ok(root.root.findByType(Select).props.disabled)
    assert.ok(root.root.findByType(Radio.Group).props.disabled)
    assert.ok(root.root.findAllByType(Button).some((button) => button.props.children === '保存本页参考' && button.props.disabled))
  } finally {
    if (root) await act(async () => root.unmount())
    restore()
  }
})
