import assert from 'node:assert/strict'
import { test } from 'node:test'
import { useState, type ReactElement } from 'react'
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer'
import { Button, Input, Modal, Typography, message } from 'antd'
import { InfoCircleOutlined } from '@ant-design/icons'
import rendererHtml from '../src/renderer/index.html?raw'
import { MaterialFileRow, MaterialImageRow } from '../src/renderer/src/components/RequirementDescriptionEditor/MaterialEvidence'
import RequirementMaterialInputs from '../src/renderer/src/components/RequirementDescriptionEditor/MaterialInputs'
import ActionTooltip from '../src/renderer/src/components/RequirementDescriptionEditor/ActionTooltip'
import {
  MAX_REQUIREMENT_FILES,
  countRequirementFileUnits,
  mergeRequirementMaterials,
  prepareRequirementFileUploads,
  recognizeRequirementFile
} from '../src/renderer/src/service/requirementMaterialFiles'
import type { RequirementFileDraft, RequirementImageDraft, WorkflowRunPayload } from '../src/renderer/src/typings'
import { WorkbenchPhaseContext } from '../src/renderer/src/context/workbenchPhaseState'
import { WORKBENCH_PHASE_AGENTS } from '../src/renderer/src/workbenchPhase'
import MessageList from '../src/renderer/src/components/AiChatPanel/components/MessageList'
import type { AgentChatMessage } from '../src/renderer/src/components/AiChatPanel/types'
import type { ApplicationPlanningCurrentState } from '../src/renderer/src/service/activeApplicationPlanning'
import { installRendererDom } from './rendererDomHarness'
import { listRequirementMaterials, readRequirementMaterial } from '../src/renderer/src/service/requirementMaterials'
import DesignArtifactWorkspace from '../src/renderer/src/components/AiChatPanel/components/DesignArtifactWorkspace/DesignArtifactWorkspace'
import {
  designClarificationRequiresDrawer,
  useDesignArtifactSelection,
  type DesignArtifactSelection
} from '../src/renderer/src/components/AiChatPanel/components/DesignArtifactWorkspace/designArtifactSelection'

const entries = [{
  materialId: 'a'.repeat(64), name: 'requirements.docx', kind: 'document' as const, observations: '学习流程与角色权限',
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

test('已落盘材料浏览独立走 AG-UI，按应用身份与材料标识读取且 HTML 使用受限配置', async () => {
  const scope = { workspaceRoot: '/local/application', applicationId: 'app' }
  const metadata = { materialId: 'a'.repeat(64), name: 'index.html', kind: 'html', mediaType: 'text/html',
    relativePath: `inputs/materials/${'b'.repeat(64)}/index.html`, size: 50 }
  const services = installServices((props) => {
    const action = props.requirementMaterialBrowser as { action: string }
    return { requirementMaterialBrowser: action.action === 'list'
      ? { status: 'completed', materials: [metadata], empty: false }
      : { status: 'completed', material: { ...metadata, extractedText: '[行 1] 原型内容', issues: [],
        content: '<main onclick="attack()"><script>attack()</script>原型</main>', previewHtml: '<main>原型</main>' } } }
  })
  try {
    const listed = await listRequirementMaterials(scope, new AbortController().signal)
    assert.deepEqual(listed, { materials: [metadata], empty: false })
    const material = await readRequirementMaterial({ ...scope, materialId: metadata.materialId }, new AbortController().signal)
    assert.equal(material.content?.includes('<script>'), true, '原文只作为文本查看，不作为 iframe 输入')
    assert.equal(material.htmlPreview?.sandbox, '')
    assert.equal(material.htmlPreview?.referrerPolicy, 'no-referrer')
    assert.match(material.htmlPreview?.srcDoc || '', /Content-Security-Policy/)
    assert.match(material.htmlPreview?.srcDoc || '', /script-src 'none'/)
    assert.match(material.htmlPreview?.srcDoc || '', /default-src 'none'/)
    assert.doesNotMatch(material.htmlPreview?.srcDoc || '', /attack|onclick|<script>/)
    assert.deepEqual((services.requests[0].forwardedProps as Record<string, unknown>).requirementMaterialBrowser, { ...scope, action: 'list' })
    assert.deepEqual((services.requests[1].forwardedProps as Record<string, unknown>).requirementMaterialBrowser,
      { ...scope, materialId: metadata.materialId, action: 'read' })
    assert.ok(services.requests.every((request) => !('applicationPlanning' in (request.forwardedProps as object))))
  } finally { services.restore() }
})

test('已落盘材料空、失败、缺失与截图均明确处理，取消不发请求', async () => {
  const scope = { workspaceRoot: '/local/application', applicationId: 'app' }
  const materialId = 'a'.repeat(64)
  let payload: unknown = { status: 'completed', materials: [], empty: true }
  const services = installServices(() => ({ requirementMaterialBrowser: payload }))
  try {
    assert.deepEqual(await listRequirementMaterials(scope, new AbortController().signal), { materials: [], empty: true })
    payload = { status: 'failed', error: { message: '原文件不存在' } }
    await assert.rejects(readRequirementMaterial({ ...scope, materialId }, new AbortController().signal), /原文件不存在/)
    payload = { status: 'completed', materials: [], empty: false }
    await assert.rejects(listRequirementMaterials(scope, new AbortController().signal), /完整/)
    payload = { status: 'completed', material: { materialId, name: 'shot.png', kind: 'image', mediaType: 'image/png',
      relativePath: `inputs/screenshots/${materialId}.png`, size: 5, dataUrl: 'data:image/png;base64,aW1hZ2U=',
      extractedText: '页面观察', visualNotes: '布局摘要' } }
    assert.equal((await readRequirementMaterial({ ...scope, materialId }, new AbortController().signal)).dataUrl,
      'data:image/png;base64,aW1hZ2U=')
    const controller = new AbortController()
    controller.abort()
    const count = services.requests.length
    await assert.rejects(listRequirementMaterials(scope, controller.signal), { name: 'AbortError' })
    assert.equal(services.requests.length, count)
  } finally { services.restore() }
})

test('产物树浏览只读材料不触发规划，切换后修改入口跟随当前产物', async () => {
  const metadata = { materialId: 'a'.repeat(64), name: '原型.png', kind: 'image', mediaType: 'image/png',
    relativePath: `inputs/screenshots/${'a'.repeat(64)}.png`, size: 5 }
  const services = installServices((props) => {
    const request = props.requirementMaterialBrowser as { action: string }
    return { requirementMaterialBrowser: request.action === 'list'
      ? { status: 'completed', materials: [metadata], empty: false }
      : { status: 'completed', material: { ...metadata, extractedText: '页面观察', visualNotes: '布局摘要',
        dataUrl: 'data:image/png;base64,aW1hZ2U=' } } }
  })
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} }) })
  let root: ReactTestRenderer | undefined
  let openCount = 0
  let catalogRefreshes = 0
  /** 用真实选择状态挂载产物树，修改按钮只更新本地展开状态。 */
  function Host(): ReactElement {
    const [selection, setSelection] = useState<DesignArtifactSelection>({ type: 'document', key: 'requirement-spec' })
    const [conversationOpen, setConversationOpen] = useState(false)
    return <DesignArtifactWorkspace applicationId="app" workspaceRoot="/local/application"
      onPlanningCatalogRetry={() => { catalogRefreshes += 1 }}
      selection={selection} onSelect={(next) => { setSelection(next); setConversationOpen(false) }}
      pages={[{ pageId: 'project-list', name: '项目列表', status: 'confirmed' }]} requirementsConfirmed
      conversationOpen={conversationOpen} onOpenConversation={() => { openCount += 1; setConversationOpen(true) }}
      document={<div>需求正文</div>} confirmation={<div>UI 确认与进入计划</div>} />
  }
  try {
    await act(async () => { root = create(<Host />) })
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    assert.ok(root.root.findAllByType('button').some((item) => item.props.title === metadata.name))
    assert.match(String(root.root.findByType('nav').props.className), /application-outline/)
    const search = root.root.findByType(Input)
    assert.equal(search.props['aria-label'], '搜索材料、文档或设计稿')
    await act(async () => search.props.onChange({ target: { value: '没有匹配' } }))
    assert.ok(!root.root.findAllByType('button').some((item) => item.props.title === metadata.name))
    assert.match(JSON.stringify(root.toJSON()), /没有匹配的材料|没有匹配的文档|没有匹配的设计稿/)
    await act(async () => search.props.onChange({ target: { value: '' } }))
    assert.ok(root.root.findAllByType('button').some((item) => item.props.title === metadata.name), '清空搜索后应恢复材料')
    const refresh = root.root.findAllByType('button').find((item) => item.props['aria-label'] === '刷新应用产物')!
    assert.equal(refresh.props.disabled, false)
    await act(async () => refresh.props.onClick())
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(catalogRefreshes, 1)
    const requestCount = services.requests.length
    const collapse = root.root.findAllByType('button').find((item) => item.props['aria-expanded'] === true)!
    assert.match(String(collapse.props.className), /outline-section-heading/)
    await act(async () => collapse.props.onClick())
    assert.ok(!root.root.findAllByType('button').some((item) => item.props.title === metadata.name), '折叠后应隐藏材料')
    assert.equal(services.requests.length, requestCount, '折叠产物组不重复读取或启动规划')
    await act(async () => collapse.props.onClick())

    await act(async () => root!.root.findAllByType('button').find((item) => item.props.title === metadata.name)!.props.onClick())
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(root.root.findByType('img').props.src, 'data:image/png;base64,aW1hZ2U=')
    assert.ok(!root.root.findAllByType(Button).some((item) => String(item.props.children).includes('AI 对话修改')))
    assert.ok(root.root.findAllByType(Button).some((item) => item.props.children === '返回需求文档'))
    assert.equal(openCount, 0)

    const documentItem = root.root.findAllByType('button').find((item) => item.props.title === '需求文档')!
    assert.match(String(documentItem.props.className), /document-row/)
    await act(async () => documentItem.props.onClick())
    assert.match(String(documentItem.props.className), /selected/)
    const edit = root.root.findAllByType(Button).find((item) => (Array.isArray(item.props.children)
      ? item.props.children.join('') : String(item.props.children)) === 'AI 对话修改')!
    await act(async () => edit.props.onClick())
    assert.equal(openCount, 1)
    const designItem = root.root.findAllByType('button').find((item) => item.props.title === '项目列表')!
    assert.match(String(designItem.props.className), /outline-row/)
    await act(async () => designItem.props.onClick())
    const designEdit = root.root.findAllByType(Button).find((item) => item.props.children === 'AI 对话修改')!
    assert.equal(designEdit.props.icon, undefined, 'UI 设计稿的 AI 对话修改入口不显示对话图标')
    const designMarkup = JSON.stringify(root.toJSON())
    assert.match(designMarkup, /UI 确认与进入计划|设计阶段 \/ UI 设计稿/)
    for (const label of ['返回需求文档', '已确认', '已生成 1 / 1', '未开始']) {
      assert.ok(designMarkup.includes(label), `UI 设计稿标题与进度应包含：${label}`)
    }
    assert.equal(openCount, 1)
    const back = root.root.findAllByType(Button).find((item) => item.props.children === '返回需求文档')
    assert.ok(back)
    await act(async () => { back.props.onClick() })
    assert.match(JSON.stringify(root.toJSON()), /需求正文/)
    assert.equal(openCount, 1, '返回需求文档只切换产物，不启动或提交流程')
    assert.deepEqual(services.requests.map((request) =>
      (request.forwardedProps as { requirementMaterialBrowser: { action: string } }).requirementMaterialBrowser.action), ['list', 'list', 'read'])
    assert.ok(services.requests.every((request) => !('applicationPlanning' in (request.forwardedProps as object))))
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('设计阶段产物目录树的状态文案前展示与开发阶段一致的圆圈进度图标', async () => {
  const services = installServices(() => ({ requirementMaterialBrowser: { status: 'completed', materials: [], empty: true } }))
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => {
      root = create(
        <DesignArtifactWorkspace
          applicationId="app-1"
          workspaceRoot="/tmp/ws"
          selection={{ type: 'ui-design' }}
          onSelect={() => {}}
          pages={[
            { pageId: 'p1', name: '排期总表', status: 'confirmed' },
            { pageId: 'p2', name: '审批记录', status: 'generating' },
            { pageId: 'p3', name: '导入导出', status: 'pending' },
            { pageId: 'p4', name: '待重做页', status: 'pending', code: 'export default () => null' },
            { pageId: 'p5', name: '失败页面', status: 'generation_failed' },
            { pageId: 'p6', name: '删除页面', status: 'deleted' }
          ]}
          requirementsConfirmed={true}
          conversationOpen={false}
          onOpenConversation={() => {}}
          document={<div>文档</div>}
        />
      )
    })
    const statusNodes = root!.root.findAll((node) =>
      node.type === 'small' && String(node.props.className || '').includes('design-artifact-item-status')
    )
    const serialized = statusNodes.map((node) =>
      `${String(node.props.className)}|${node.children.filter((child): child is string => typeof child === 'string').join('')}`
    )
    assert.ok(serialized.some((text) => text.includes('is-completed') && text.includes('已确认')), '需求文档已确认状态带完成绿色圆圈类')
    assert.ok(serialized.some((text) => text.includes('is-completed') && text.includes('已生成')), '设计稿已生成与中央表格文案保持一致')
    assert.ok(serialized.some((text) => text.includes('is-active') && text.includes('生成中')), '生成中状态带进行中半圆进度类')
    assert.ok(serialized.some((text) => text.includes('is-pending') && text.includes('未生成')), '无旧稿的待生成页与表格一致显示未生成')
    assert.ok(serialized.some((text) => text.includes('is-pending') && text.includes('待重新生成')), '有旧稿的待重做页与表格一致显示待重新生成')
    assert.ok(serialized.some((text) => text.includes('is-failed') && text.includes('生成失败')), '生成失败状态带失败圆圈类')
    assert.ok(serialized.some((text) => text.includes('is-failed') && text.includes('待删除')), '删除页与表格一致显示待删除')
    const circles = root!.root.findAll((node) =>
      node.type === 'span' && String(node.props.className || '').includes('progress-circle')
    )
    assert.equal(circles.length, 3, '生成中、未生成与待重新生成三项应渲染圆圈元素 progress-circle')
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('需求材料面板按「识别结果 / 原始内容」双 Tab 展示 Word、HTML 源码与截图，屏蔽内部路径和机器标签', async () => {
  const { default: RequirementMaterialPanel } = await import(
    '../src/renderer/src/components/AiChatPanel/components/DesignArtifactWorkspace/RequirementMaterialPanel'
  )
  const htmlId = 'c'.repeat(64)
  const docxId = 'e'.repeat(64)
  const imageId = 'f'.repeat(64)
  const htmlSource = '<html>\n<body>\n  <div class="app"></div>\n  <script>mount()</script>\n</body>\n</html>'
  const materials: Record<string, Record<string, unknown>> = {
    [htmlId]: {
      materialId: htmlId,
      name: '排期台.html',
      kind: 'html',
      mediaType: 'text/html',
      relativePath: `inputs/materials/${'d'.repeat(64)}/排期台.html`,
      size: 120,
      extractedText: '[行 11] script 排期台静态提取',
      issues: ['包含 1 个脚本，仅分析静态线索'],
      observations: '单文件排期台原型，含甘特图和右侧详情抽屉。',
      visualNotes: '浅灰蓝底、白色面板、100vh 五段布局。',
      content: htmlSource,
      bundleHtml: '<!DOCTYPE html><html><head><style data-material-asset="css/desk.css">body{color:#111}</style></head><body><script data-material-asset="js/main.js">mount()</script></body></html>',
      previewHtml: '<html><body><div class="app"></div></body></html>',
      previewHasContent: false
    },
    [docxId]: {
      materialId: docxId,
      name: '需求说明.docx',
      kind: 'document',
      mediaType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
      relativePath: `inputs/materials/${'a'.repeat(64)}/需求说明.docx`,
      size: 256,
      extractedText: '[段落 1] 需求说明正文',
      issues: ['DOCX 已忽略 1 个批注'],
      observations: '涵盖研发排期、需求池与资源负载统计三大核心模块。',
      visualNotes: '',
      content: '# 系统概述\n\n- 支持按周排期\n\n| 角色 | 权限 |\n| --- | --- |\n| 管理员 | 编辑 |'
    },
    [imageId]: {
      materialId: imageId,
      name: '排期截图.png',
      kind: 'image',
      mediaType: 'image/png',
      relativePath: `inputs/materials/${'b'.repeat(64)}/排期截图.png`,
      size: 512,
      dataUrl: 'data:image/png;base64,aW1hZ2U=',
      pageName: '研发排期台',
      extractedText: '截图默认摘要',
      observations: '截图展示甘特图排期看板，包含新建与筛选操作。',
      visualNotes: '浅色顶栏与高密度表格。',
      recognition: {
        pages: [{
          visible_information: ['需求编号', '排期周期'],
          visible_controls: ['新建需求', '导出']
        }]
      }
    }
  }
  const services = installServices((props) => {
    const req = props.requirementMaterialBrowser as { materialId: string; assetPath?: string }
    if (req.assetPath === 'html工程/css/desk.css') {
      return {
        requirementMaterialBrowser: {
          status: 'completed',
          asset: {
            path: 'html工程/css/desk.css',
            size: 24,
            mediaType: 'text/css',
            content: '.desk { display: grid; }'
          }
        }
      }
    }
    return { requirementMaterialBrowser: { status: 'completed', material: materials[req.materialId] } }
  })
  const copiedValues: string[] = []
  const targetWindow = ((globalThis as { window?: Record<string, unknown> }).window ?? {})
  const previousStudio = targetWindow.devAgentStudio
  targetWindow.devAgentStudio = { clipboard: { writeText: async (text: string) => { copiedValues.push(text) } } }
  const origSuccess = message.success
  ;(message as unknown as { success: () => void }).success = () => undefined
  let root: ReactTestRenderer | undefined
  try {
    // 1. HTML：默认看「识别结果」，无哈希路径、无动态提示、无 iframe、无 [行 11]；切到「HTML 源码」可看完整源码并一键复制。
    await act(async () => {
      root = create(<RequirementMaterialPanel applicationId="app" workspaceRoot="/tmp/ws" materialId={htmlId} />)
    })
    for (let index = 0; index < 4; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(root!.root.findAllByType('iframe').length, 0)
    const htmlRecognition = JSON.stringify(root!.toJSON())
    assert.match(htmlRecognition, /单文件排期台原型/)
    assert.match(htmlRecognition, /100vh 五段布局/)
    assert.doesNotMatch(htmlRecognition, /inputs\/materials/, '不向用户展示内部哈希路径')
    assert.doesNotMatch(htmlRecognition, /材料解析提示|依赖脚本动态渲染/, '不展示技术告警框')
    assert.doesNotMatch(htmlRecognition, /排期台静态提取/, '默认识别结果不混入机器提取标签')
    // 1b. HTML「页面预览」Tab 使用独立离线沙盒 iframe（不含 allow-same-origin），支持全屏切换。
    const { injectHtmlSandboxPrelude, MATERIAL_HTML_FRAME_URL } = await import(
      '../src/renderer/src/components/AiChatPanel/components/DesignArtifactWorkspace/materialHtmlSandbox'
    )
    const preparedDoc = injectHtmlSandboxPrelude(
      '<!DOCTYPE html><html><head><meta http-equiv="refresh" content="0;url=https://evil.example"><title>demo</title></head><body><script>localStorage.getItem("k")</script></body></html>',
      'test-nonce-123456'
    )
    assert.ok(preparedDoc.startsWith('<!DOCTYPE html>'), '注入离线沙盒头部后保留 DOCTYPE 与标准模式')
    assert.match(preparedDoc, /connect-src 'none'/, '注入严格离线 CSP 阻断网络请求')
    assert.match(preparedDoc, /localStorage/, '注入内存存储兜底避免不透明沙盒报错')
    assert.doesNotMatch(preparedDoc, /http-equiv="refresh"/i, '移除 meta refresh 跳转标签')

    const previewTab = root!.root.findAllByType('button').find((btn) => btn.props.children === '页面预览')!
    await act(async () => { previewTab.props.onClick() })
    const { default: MaterialHtmlPreview } = await import(
      '../src/renderer/src/components/AiChatPanel/components/DesignArtifactWorkspace/MaterialHtmlPreview'
    )
    assert.equal(root!.root.findByType(MaterialHtmlPreview).props.html, materials[htmlId].bundleHtml, 'HTML 工程预览优先使用同包内联的 bundleHtml')
    const previewIframe = root!.root.findByType('iframe')
    assert.ok(String(previewIframe.props.src).startsWith(`${MATERIAL_HTML_FRAME_URL}#nonce=`))
    assert.equal(previewIframe.props.sandbox, 'allow-scripts allow-forms', '沙盒绝不开启 allow-same-origin / allow-popups / allow-top-navigation')
    const fullscreenButton = root!.root.findAllByType(Button).find((btn) => String(btn.props.children).includes('全屏预览'))!
    await act(async () => { fullscreenButton.props.onClick() })
    assert.ok(JSON.stringify(root!.toJSON()).includes('is-fullscreen'))

    const sourceTab = root!.root.findAllByType('button').find((btn) => btn.props.children === '源码')!
    await act(async () => { sourceTab.props.onClick() })
    assert.equal(root!.root.findAllByType('aside').length, 0, '单文件 HTML 不展示多余工程目录树')
    assert.equal(root!.root.findByType('pre').props.children, htmlSource)
    const copyButton = root!.root.findAllByType(Button).find((btn) => String(btn.props.children).includes('复制源码'))!
    await act(async () => { copyButton.props.onClick() })
    assert.deepEqual(copiedValues, [htmlSource])

    // 1c. 多文件 HTML 工程 ZIP：点开「源码」按目录树展示全部工程文件，点击子文件经 AG-UI 按需读取并展示源码。
    const zipHtmlId = '9'.repeat(64)
    materials[zipHtmlId] = {
      materialId: zipHtmlId,
      name: 'html工程/index.html',
      kind: 'html',
      mediaType: 'text/html',
      relativePath: `inputs/materials/${'8'.repeat(64)}/html工程/index.html`,
      size: 120,
      extractedText: '静态提取',
      issues: [],
      observations: '多文件排期台前端工程。',
      visualNotes: '标准分栏。',
      content: htmlSource,
      previewHtml: '<html><body></body></html>',
      previewHasContent: false,
      projectFiles: [
        { path: 'html工程/css/desk.css', size: 42, mediaType: 'text/css' },
        { path: 'html工程/index.html', size: 120, mediaType: 'text/html' },
        { path: 'html工程/js/main.js', size: 36, mediaType: 'text/javascript' }
      ]
    }
    await act(async () => {
      root!.update(<RequirementMaterialPanel applicationId="app" workspaceRoot="/tmp/ws" materialId={zipHtmlId} />)
    })
    for (let index = 0; index < 4; index += 1) await act(async () => { await Promise.resolve() })
    const zipSourceTab = root!.root.findAllByType('button').find((btn) => btn.props.children === '源码')!
    await act(async () => { zipSourceTab.props.onClick() })
    assert.equal(root!.root.findByType('aside').props['aria-label'], '工程文件目录')
    assert.equal(root!.root.findByType('pre').props.children, htmlSource, '默认选中入口 HTML，直接复用已加载内容不发重复请求')
    const cssNode = root!.root.findAllByType('button').find((btn) => btn.props.title === 'html工程/css/desk.css')!
    await act(async () => { cssNode.props.onClick() })
    for (let index = 0; index < 4; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(root!.root.findByType('pre').props.children, '.desk { display: grid; }')

    // 2. Word (.docx)：默认看「识别结果」，切换材料自动重置回「识别结果」，切到「文档原文」渲染还原的 Markdown。
    await act(async () => {
      root!.update(<RequirementMaterialPanel applicationId="app" workspaceRoot="/tmp/ws" materialId={docxId} />)
    })
    for (let index = 0; index < 4; index += 1) await act(async () => { await Promise.resolve() })
    const docxRecognition = JSON.stringify(root!.toJSON())
    assert.match(docxRecognition, /涵盖研发排期/)
    assert.doesNotMatch(docxRecognition, /DOCX 已忽略|\[段落 1\]/)
    const docTab = root!.root.findAllByType('button').find((btn) => btn.props.children === '文档原文')!
    await act(async () => { docTab.props.onClick() })
    const docxOriginal = JSON.stringify(root!.toJSON())
    assert.match(docxOriginal, /系统概述/)
    assert.match(docxOriginal, /支持按周排期/)
    assert.match(docxOriginal, /管理员/)

    // 3. 截图：默认看「原图」，切到「识别结果」展示参考页面名、摘要与结构化明细。
    await act(async () => {
      root!.update(<RequirementMaterialPanel applicationId="app" workspaceRoot="/tmp/ws" materialId={imageId} />)
    })
    for (let index = 0; index < 4; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(root!.root.findByType('img').props.src, 'data:image/png;base64,aW1hZ2U=')
    const imgRecognitionTab = root!.root.findAllByType('button').find((btn) => btn.props.children === '识别结果')!
    await act(async () => { imgRecognitionTab.props.onClick() })
    const imgRecognition = JSON.stringify(root!.toJSON())
    assert.match(imgRecognition, /研发排期台/)
    assert.match(imgRecognition, /截图展示甘特图排期看板/)
    assert.match(imgRecognition, /新建需求、导出/)
  } finally {
    ;(message as unknown as { success: typeof origSuccess }).success = origSuccess
    targetWindow.devAgentStudio = previousStudio
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('需求文档生成活动卡进行中默认展开思考与正式输出，结束后自动收起且进入待确认态自动隐藏', async () => {
  const restore = installRendererDom()
  const { default: PlanningWorkflowActivity } = await import(
    '../src/renderer/src/components/AiChatPanel/components/MessageList/PlanningWorkflowActivity'
  )
  const runningThinking = {
    runId: 'r1',
    threadId: 't1',
    summary: { status: 'running', phase: 'requirements' },
    events: [],
    requirementThinking: { thinkingText: '先分析研发排期角色与规则', outputText: '', stage: 'thinking' as const }
  } as WorkflowRunPayload
  let root: ReactTestRenderer | undefined
  try {
    // 1. 思考阶段默认展开，头部展示「思考中 + 正在开动小脑筋…」，正文立即可见。
    await act(async () => { root = create(<PlanningWorkflowActivity workflow={runningThinking} />) })
    const thinkingExpanded = JSON.stringify(root!.toJSON())
    assert.match(thinkingExpanded, /思考中/)
    assert.match(thinkingExpanded, /正在开动小脑筋…/)
    assert.match(thinkingExpanded, /先分析研发排期角色与规则/, '思考中默认展开过程正文')

    // 2. 转入正式输出阶段仍保持展开，头部切换为「正在输出正文 + 正在奋笔疾书撰写需求…」，同时可见思考与正式输出。
    await act(async () => {
      root!.update(
        <PlanningWorkflowActivity
          workflow={{
            ...runningThinking,
            requirementThinking: {
              thinkingText: '先分析研发排期角色与规则',
              outputText: '# 产品概述\n排期系统正文',
              stage: 'output'
            }
          }}
        />
      )
    })
    const outputExpanded = JSON.stringify(root!.toJSON())
    assert.match(outputExpanded, /正在输出正文/)
    assert.match(outputExpanded, /正在奋笔疾书撰写需求…/)
    assert.match(outputExpanded, /思考过程/)
    assert.match(outputExpanded, /正式输出/)
    assert.match(outputExpanded, /排期系统正文/)

    // 3. 输出结束（done）后自动收起，仅留折叠头部「模型过程输出 · 输出完成」。
    await act(async () => {
      root!.update(
        <PlanningWorkflowActivity
          workflow={{
            ...runningThinking,
            requirementThinking: {
              thinkingText: '先分析研发排期角色与规则',
              outputText: '# 产品概述\n排期系统正文',
              stage: 'done'
            }
          }}
        />
      )
    })
    const collapsedDone = JSON.stringify(root!.toJSON())
    assert.match(collapsedDone, /输出完成/)
    assert.doesNotMatch(collapsedDone, /排期系统正文/, '输出结束后应自动收起')

    // 4. 生成完成落盘进入待确认态时活动卡整体卸载。
    await act(async () => {
      root!.update(
        <PlanningWorkflowActivity
          workflow={{ ...runningThinking, summary: { status: 'requires_user_input', phase: 'product_planning' } }}
        />
      )
    })
    assert.equal(root!.toJSON(), null)
  } finally {
    if (root) await act(async () => root!.unmount())
    restore()
  }
})

test('设计清单的跳过入口在 AI 对话修改右侧使用主按钮，禁用和点击不打开对话', async () => {
  const services = installServices(() => ({ requirementMaterialBrowser: { status: 'completed', materials: [], empty: true } }))
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} }) })
  let root: ReactTestRenderer | undefined
  let skipped = 0
  let confirmedAll = 0
  let opened = 0
  const workflow = { threadId: 'thread', runId: 'run', events: [],
    summary: { phase: 'ui_confirmation', status: 'requires_user_input',
      clarification: { mode: 'ui_design_confirmation', status: 'requires_user_input' } } } as WorkflowRunPayload
  /** 用真实标题组件核对跳过文案、确认全部与父级提交锁，不运行后端产品动作。 */
  const view = (pages: Array<{ pageId: string; status: string }>, disabled = false, conversationOpen = false): ReactElement => (
    <DesignArtifactWorkspace applicationId="app" workspaceRoot="/local/application" workflow={workflow}
      selection={{ type: 'ui-design' }} onSelect={() => {}} pages={pages} requirementsConfirmed
      conversationOpen={conversationOpen} onOpenConversation={() => { opened += 1 }}
      onSkipUiDesign={() => { skipped += 1 }} skipUiDesignDisabled={disabled}
      onConfirmUiDesigns={() => { confirmedAll += 1 }} confirmUiDesignsDisabled={disabled}
      document={<div>需求正文</div>} />
  )
  /** 找到标题操作区中的跳过按钮，避免误点导航或页面生成入口。 */
  const skipButton = (): ReactTestInstance | undefined => root!.root.findAllByType(Button)
    .find((button) => ['跳过 UI 设计', '跳过剩余页面'].includes(String(button.props.children)))
  try {
    await act(async () => { root = create(view([{ pageId: 'a', status: 'pending' }])) })
    const actions = root.root.findAllByType('div').find((node) => node.props.className === 'xa-design-artifact-actions')!
    assert.deepEqual(actions.findAllByType(Button).map((button) => button.props.children),
      ['返回需求文档', 'AI 对话修改', '跳过 UI 设计'])
    assert.equal(skipButton()?.props.type, 'primary')
    assert.match(String(skipButton()?.props.className), /design-artifact-primary-action.*design-artifact-skip-action/)
    const aiEditButton = actions.findAllByType(Button)
      .find((button) => button.props.children === 'AI 对话修改')!
    assert.equal(aiEditButton.props.type, 'default')
    assert.equal(aiEditButton.props.icon, undefined, 'UI 设计稿的 AI 对话修改按钮不显示审阅图标')
    assert.match(String(aiEditButton.props.className), /design-artifact-conversation-action/)
    await act(async () => { skipButton()!.props.onClick() })
    assert.equal(skipped, 1)
    assert.equal(opened, 0)
    const pages = [{ pageId: 'a', status: 'confirmed' }, { pageId: 'b', status: 'generating' }]
    await act(async () => { root!.update(view(pages, true)) })
    assert.equal(skipButton()!.props.children, '跳过剩余页面')
    assert.equal(skipButton()!.props.disabled, true)
    await act(async () => { skipButton()!.props.onClick() })
    assert.equal(skipped, 1, '在途禁用必须阻止实际提交')
    await act(async () => { root!.update(view(pages.map((page) => ({ ...page, status: 'confirmed' })))) })
    assert.equal(skipButton(), undefined, '全部已生成时不再显示跳过剩余页面')
    const confirmAll = root.root.findAllByType(Button).find((button) => button.props.children === '确认全部设计稿')!
    assert.equal(confirmAll.props.type, 'primary')
    await act(async () => { confirmAll.props.onClick() })
    assert.equal(confirmedAll, 1)
    // 右侧抽屉展开时，中央标题区的阶段常驻按钮保持可见（对齐 Prototype 254001d5）。
    await act(async () => { root!.update(view(pages.map((page) => ({ ...page, status: 'confirmed' })), false, true)) })
    const openActions = root.root.findAllByType('div').find((node) => node.props.className === 'xa-design-artifact-actions')!
    assert.deepEqual(openActions.findAllByType(Button).map((button) => button.props.children),
      ['返回需求文档', 'AI 对话修改', '确认全部设计稿'])
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('需求文档右上角按钮对齐 Prototype 254001d5 常驻规则：无论抽屉开合均随文档进度展示操作按钮', async () => {
  const services = installServices(() => ({ requirementMaterialBrowser: { status: 'completed', materials: [], empty: true } }))
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} }) })
  let root: ReactTestRenderer | undefined
  let opened = 0
  let confirmed = 0
  let skipped = 0
  let enteredPlanning = 0
  const selectedTargets: DesignArtifactSelection[] = []
  const clarifyWorkflow = {
    threadId: 'thread', runId: 'clarify', events: [],
    summary: { phase: 'requirements', status: 'requires_user_input',
      clarification: { mode: 'ask_user_question', status: 'requires_user_input', questions: [{ id: 'q1', question: '权限范围？' }] } }
  } as unknown as WorkflowRunPayload
  const confirmWorkflow = {
    threadId: 'thread', runId: 'confirm', events: [],
    summary: { phase: 'product_planning', status: 'requires_user_input',
      clarification: { mode: 'requirement_document_confirmation', status: 'requires_user_input' } }
  } as unknown as WorkflowRunPayload
  const uiWorkflow = {
    threadId: 'thread', runId: 'ui', events: [],
    summary: { phase: 'ui_confirmation', status: 'requires_user_input',
      clarification: { mode: 'ui_design_confirmation', status: 'requires_user_input' } }
  } as unknown as WorkflowRunPayload
  const planningEntryWorkflow = {
    threadId: 'thread', runId: 'enter', events: [],
    summary: { phase: 'planning_stage_entry', status: 'requires_user_input',
      clarification: { mode: 'planning_stage_entry_confirmation', status: 'requires_user_input' } }
  } as unknown as WorkflowRunPayload

  /** 按当前工作流与抽屉开关挂载设计工作台，核对标题栏动作投影。 */
  const renderDoc = (props: Partial<Parameters<typeof DesignArtifactWorkspace>[0]>): ReactElement => (
    <DesignArtifactWorkspace applicationId="app" workspaceRoot="/local/application"
      selection={{ type: 'document', key: 'requirement-spec' }}
      onSelect={(next) => { selectedTargets.push(next) }}
      pages={[{ pageId: 'home', name: '首页', status: 'pending' }]}
      requirementsConfirmed={false} conversationOpen={false}
      onOpenConversation={() => { opened += 1 }}
      onConfirmRequirements={() => { confirmed += 1 }}
      onSkipUiDesign={() => { skipped += 1 }}
      onEnterPlanning={() => { enteredPlanning += 1 }}
      document={<div>需求正文</div>} {...props} />
  )
  const headerButtons = (): ReactTestInstance[] => {
    const container = root!.root.findAllByType('div').find((node) => node.props.className === 'xa-design-artifact-actions')
    return container ? container.findAllByType(Button) : []
  }

  try {
    // 1. 待澄清且右侧抽屉展开：标题区仍常驻「继续澄清（1）」按钮。
    await act(async () => { root = create(renderDoc({ workflow: clarifyWorkflow, conversationOpen: true })) })
    assert.deepEqual(headerButtons().map((b) => b.props.children), ['继续澄清（1）'])

    // 2. 待澄清且右侧抽屉收起：仍展示「继续澄清（1）」主按钮并可重新打开抽屉。
    await act(async () => { root!.update(renderDoc({ workflow: clarifyWorkflow, conversationOpen: false })) })
    assert.deepEqual(headerButtons().map((b) => b.props.children), ['继续澄清（1）'])
    assert.equal(headerButtons()[0].props.type, 'primary')
    assert.match(JSON.stringify(root!.toJSON()), /待澄清 1/)
    await act(async () => { headerButtons()[0].props.onClick() })
    assert.equal(opened, 1)

    // 3. 需求文档待确认且抽屉展开：标题区常驻「AI 对话修改」与「确认需求文档」主按钮。
    await act(async () => { root!.update(renderDoc({ workflow: confirmWorkflow, conversationOpen: true })) })
    assert.deepEqual(headerButtons().map((b) => b.props.children), ['AI 对话修改', '确认需求文档'])

    // 4. 需求文档待确认且抽屉收起：展示「AI 对话修改」与「确认需求文档」主按钮。
    await act(async () => { root!.update(renderDoc({ workflow: confirmWorkflow, conversationOpen: false })) })
    assert.deepEqual(headerButtons().map((b) => b.props.children), ['AI 对话修改', '确认需求文档'])
    assert.equal(headerButtons()[0].props.type, 'default')
    assert.equal(headerButtons()[0].props.icon, undefined, '需求文档的 AI 对话修改按钮不显示图标')
    assert.equal(headerButtons()[1].props.type, 'primary')
    assert.match(JSON.stringify(root!.toJSON()), /草稿待确认/)
    await act(async () => { headerButtons()[0].props.onClick() })
    assert.equal(opened, 2)
    await act(async () => { headerButtons()[1].props.onClick() })
    assert.equal(confirmed, 1)

    // 5. 需求确认按钮禁用时阻止提交。
    await act(async () => { root!.update(renderDoc({ workflow: confirmWorkflow, conversationOpen: false, confirmRequirementsDisabled: true })) })
    assert.equal(headerButtons()[1].props.disabled, true)
    await act(async () => { headerButtons()[1].props.onClick() })
    assert.equal(confirmed, 1)

    // 6. 需求已确认且进入设计阶段、未完成全部设计：展示 AI 对话修改 + 配置设计稿（跳转到待设计页）。
    await act(async () => { root!.update(renderDoc({ workflow: undefined, requirementsConfirmed: true, conversationOpen: false })) })
    assert.deepEqual(headerButtons().map((b) => b.props.children), ['AI 对话修改', '配置设计稿'])
    await act(async () => { headerButtons()[1].props.onClick() })
    assert.deepEqual(selectedTargets, [{ type: 'ui-design', pageId: 'home' }])

    // 从设计清单返回需求文档时，配置在中间，最右侧保留同款跳过主按钮。
    await act(async () => { root!.update(renderDoc({
      workflow: uiWorkflow, requirementsConfirmed: true, conversationOpen: false
    })) })
    const buttonsOnReturn = headerButtons()
    assert.deepEqual(buttonsOnReturn.map((b) => b.props.children), ['AI 对话修改', '配置设计稿', '跳过 UI 设计'])
    assert.match(String(buttonsOnReturn[0].props.className), /design-artifact-conversation-action/)
    assert.equal(buttonsOnReturn[1].props.type, 'default')
    assert.match(String(buttonsOnReturn[1].props.className), /design-artifact-configure-action/)
    assert.equal(buttonsOnReturn[2].props.type, 'primary')
    assert.match(String(buttonsOnReturn[2].props.className), /design-artifact-skip-action/)
    await act(async () => { buttonsOnReturn[2].props.onClick() })
    assert.equal(skipped, 1)
    assert.equal(opened, 2, '跳过不会打开对话')

    // 7. 计划入口门禁：展示 AI 对话修改 + 进入计划阶段。
    await act(async () => { root!.update(renderDoc({ workflow: planningEntryWorkflow, requirementsConfirmed: true, conversationOpen: false })) })
    assert.deepEqual(headerButtons().map((b) => b.props.children), ['AI 对话修改', '进入计划阶段'])
    await act(async () => { headerButtons()[1].props.onClick() })
    assert.equal(enteredPlanning, 1)

    // 8. 只读模式隐藏全部变更按钮。
    await act(async () => { root!.update(renderDoc({ workflow: confirmWorkflow, requirementsConfirmed: true, readOnly: true })) })
    assert.deepEqual(headerButtons().map((b) => b.props.children), [])
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('停止技术规划后回切设计不展示计划活动或持续转圈', async () => {
  const services = installServices(() => ({ requirementMaterialBrowser: { status: 'completed', materials: [], empty: true } }))
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} }) })
  let root: ReactTestRenderer | undefined
  const workflow = {
    threadId: 'thread', runId: 'stopped-plan', events: [],
    summary: { phase: 'technical_planning', status: 'stopped', message: '正在生成技术规划' },
    state: { phase: 'technical_planning' },
    technicalPlanningOutput: [{ id: 'generate', title: '正在生成完整技术规划', status: 'running', detail: '等待新的输出…' }]
  } as unknown as WorkflowRunPayload
  try {
    await act(async () => {
      root = create(<DesignArtifactWorkspace applicationId="app" workspaceRoot="/local/application" workflow={workflow}
        selection={{ type: 'ui-design' }} onSelect={() => {}} pages={[{ pageId: 'a', name: '页面甲', status: 'confirmed' }]}
        requirementsConfirmed conversationOpen={false} onOpenConversation={() => {}}
        document={<div>需求正文</div>} confirmation={<div>设计稿清单正文</div>} designListInConfirmation />)
    })
    const markup = JSON.stringify(root!.toJSON())
    assert.match(markup, /设计稿清单正文/)
    assert.doesNotMatch(markup, /正在生成技术规划|正在生成完整技术规划|等待新的输出|planning-workflow-activity/)
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('产物切换收起对话并隔离草稿，仅存在待澄清表单项时自动弹起抽屉且确认后关闭等待下次澄清', () => {
  let current!: ReturnType<typeof useDesignArtifactSelection>
  let renderer: ReactTestRenderer | undefined
  /** 构造只影响本地浏览状态的服务端审阅快照。 */
  const artifactWorkflow = (
    phase: string,
    mode: string,
    revision = 'revision-1',
    questions?: Array<{ id: string; question: string }>
  ): WorkflowRunPayload => ({
    threadId: 'artifact-thread', runId: `run-${revision}`, events: [],
    summary: { status: 'requires_user_input', phase,
      clarification: { mode, status: 'requires_user_input', ...(questions !== undefined ? { questions } : {}) } },
    state: { phase, application_planning_interrupt: {
      artifact: phase === 'requirements' || phase === 'product_planning' ? 'requirement_spec' : 'ui_designs',
      gateId: `gate-${revision}`, artifactRevision: revision
    } }
  }) as WorkflowRunPayload
  /** 构造运行中的无澄清工作流快照，模拟用户确认后后端继续执行。 */
  const runningWorkflow = (phase: string, runId: string): WorkflowRunPayload => ({
    threadId: 'artifact-thread', runId, events: [],
    summary: { status: 'running', phase },
    state: { phase }
  }) as WorkflowRunPayload
  /** 挂载真实选择 Hook，不连接任何 AG-UI 或文件服务。 */
  function Harness({ workflow, scope = 'app-a' }: { workflow?: WorkflowRunPayload; scope?: string }): null {
    current = useDesignArtifactSelection(scope, true, workflow)
    return null
  }
  /** 更新当前应用或工作流并同步提交 Effect。 */
  const update = (workflow?: WorkflowRunPayload, scope = 'app-a'): void => {
    act(() => renderer!.update(<Harness workflow={workflow} scope={scope} />))
  }
  try {
    act(() => { renderer = create(<Harness />) })
    assert.deepEqual(current.selection, { type: 'document', key: 'requirement-spec' })
    assert.equal(current.conversationOpen, false)

    // 后端复用 questions 承载确认提示；这不是需要填写的澄清表单。
    const requirementConfirmationPrompt = [{ id: 'requirement_review', question: '请确认完整需求文档后再进入 UI 设计。' }]
    const uiConfirmationPrompt = [{ id: 'ui_review', question: '请逐页审核已生成的设计稿并确认。' }]
    const reqConfirm = artifactWorkflow('product_planning', 'requirement_document_confirmation', 'revision-doc', requirementConfirmationPrompt)
    assert.equal(designClarificationRequiresDrawer(reqConfirm), false)
    update(reqConfirm)
    assert.deepEqual(current.selection, { type: 'document', key: 'requirement-spec' })
    assert.equal(current.conversationOpen, false, '落盘需求文档且无待澄清项时不自动弹起右侧抽屉')

    const emptyQuestion = artifactWorkflow('requirements', 'ask_user_question', 'revision-empty-q', [])
    update(emptyQuestion)
    assert.equal(current.conversationOpen, false, '显式空问题列表不自动弹起右侧抽屉')
    update(artifactWorkflow('requirements', 'ask_user_question', 'revision-missing-q'))
    assert.equal(current.conversationOpen, false, '没有可填写的问题时不自动弹起右侧抽屉')

    // 存在真实待澄清问题时自动弹起抽屉；用户收起后同一澄清门不被流式刷新重开。
    const question = artifactWorkflow('requirements', 'ask_user_question', 'revision-q1', [
      { id: 'target_users', question: '目标用户是谁？' }
    ])
    update({ ...question, state: { phase: 'requirements' } })
    assert.equal(current.conversationOpen, false, '没有当前中断的历史澄清不能弹起抽屉')
    assert.equal(designClarificationRequiresDrawer(question), true)
    update(question)
    assert.equal(current.conversationOpen, true, '存在待澄清表单项时自动弹起右侧抽屉')
    act(() => current.setDraft('需求修改草稿'))
    act(() => current.closeConversation())
    update({ ...question, runId: 'later-frame-with-same-gate' })
    assert.equal(current.conversationOpen, false, '手动收起后的同一澄清门不被流式刷新重开')

    act(() => current.select({ type: 'material', materialId: 'material-a' }))
    assert.equal(current.draft, '')
    act(() => current.openConversation())
    assert.equal(current.conversationOpen, false, '只读材料不能打开修改对话')
    act(() => current.select({ type: 'document', key: 'requirement-spec' }))
    assert.equal(current.draft, '需求修改草稿')

    // 进入 UI 确认与计划阶段入口时只切换中央产物，不自动弹起右侧抽屉。
    const uiReview = artifactWorkflow('ui_confirmation', 'ui_design_confirmation', 'revision-ui', uiConfirmationPrompt)
    assert.equal(designClarificationRequiresDrawer(uiReview), false)
    update(uiReview)
    assert.deepEqual(current.selection, { type: 'ui-design' })
    assert.equal(current.conversationOpen, false, '进入 UI 设计清单时不自动弹起右侧抽屉')
    update(artifactWorkflow('ui_confirmation', 'ui_design_confirmation', 'revision-page-generated', uiConfirmationPrompt))
    assert.equal(current.conversationOpen, false, '页面生成更新审阅版本后不自动重开对话')
    act(() => current.select({ type: 'ui-design', pageId: 'page-a' }))
    update(artifactWorkflow('ui_confirmation', 'ui_design_confirmation', 'revision-second-page-generated', uiConfirmationPrompt))
    assert.deepEqual(current.selection, { type: 'ui-design', pageId: 'page-a' }, '其他页面生成不能改变当前浏览页')
    assert.equal(current.conversationOpen, false)
    act(() => current.select({ type: 'ui-design' }))
    act(() => current.openConversation())
    act(() => current.setDraft('设计清单草稿'))
    act(() => current.select({ type: 'ui-design', pageId: 'page-a' }))
    assert.equal(current.conversationOpen, false)
    assert.equal(current.draft, '')
    act(() => current.setDraft('页面 A 草稿'))
    act(() => current.select({ type: 'ui-design' }))
    assert.equal(current.draft, '设计清单草稿')
    act(() => current.select({ type: 'ui-design', pageId: 'page-a' }))
    assert.equal(current.draft, '页面 A 草稿')

    // 出现下一次需要澄清的事项时自动重新弹起抽屉；确认后关闭抽屉，再有新澄清再次弹起。
    const nextQuestion = artifactWorkflow('requirements', 'ask_user_question', 'revision-new-question', [
      { id: 'approval_flow', question: '是否需要多级审批？' }
    ])
    update(nextQuestion)
    assert.equal(current.conversationOpen, true, '新的服务端澄清仍应自动弹起抽屉')
    // 模拟用户在抽屉中确认提交后立即关闭抽屉，随后进入运行态及无澄清的需求确认态。
    act(() => current.closeConversation())
    assert.equal(current.conversationOpen, false)
    update(runningWorkflow('requirements', 'run-after-confirm'))
    assert.equal(current.conversationOpen, false)
    update(artifactWorkflow('product_planning', 'requirement_document_confirmation', 'revision-doc-2', []))
    assert.equal(current.conversationOpen, false, '澄清确认后落盘的需求文档仍保持抽屉收起')

    // 权限受限操作归属选择与数据权限不支持提示也属于需要用户处理的澄清项，自动弹起。
    const authOpQuestion = artifactWorkflow('product_planning', 'authorization_operation_action_resolution', 'revision-auth-op', [
      { id: 'authorization_operation_rule_1', question: '请选择受限操作所属页面' }
    ])
    assert.equal(designClarificationRequiresDrawer(authOpQuestion), true)
    update(authOpQuestion)
    assert.equal(current.conversationOpen, true, '权限受限操作归属表单自动弹起右侧抽屉')
    act(() => current.closeConversation())

    const authNotSupported = artifactWorkflow('requirements', 'authorization_capability_not_supported', 'revision-auth-cap', [])
    assert.equal(designClarificationRequiresDrawer(authNotSupported), true)
    update(authNotSupported)
    assert.equal(current.conversationOpen, true, '不支持的数据权限提示自动弹起右侧抽屉')
    act(() => current.closeConversation())

    update(artifactWorkflow('ui_confirmation', 'ui_design_confirmation', 'revision-after-requirements', []))
    assert.equal(current.conversationOpen, false, '重新确认需求后进入 UI 确认门不自动弹起抽屉')
    update(artifactWorkflow('planning_stage_entry', 'planning_stage_entry_confirmation', 'revision-planning-entry', []))
    assert.equal(current.conversationOpen, false, '到达计划阶段入口时不自动弹起抽屉，直接使用中央按钮推进')
    update(undefined, 'app-b')
    assert.deepEqual(current.selection, { type: 'document', key: 'requirement-spec' })
    assert.equal(current.conversationOpen, false)
    assert.equal(current.draft, '')
  } finally {
    act(() => renderer?.unmount())
  }
})

test('修改抽屉复用隐藏、分栏和全屏三档状态并保留原展开语义', () => {
  let current!: ReturnType<typeof useDesignArtifactSelection>
  let renderer: ReactTestRenderer | undefined
  /** 挂载真实产物选择状态，不启动任何产品动作。 */
  function Harness({ scope = 'app-a' }: { scope?: string }): null {
    current = useDesignArtifactSelection(scope, true)
    return null
  }
  /** 切换应用并提交对应 Effect。 */
  const update = (scope = 'app-a'): void => {
    act(() => renderer!.update(<Harness scope={scope} />))
  }
  try {
    act(() => { renderer = create(<Harness />) })
    assert.equal(current.conversationLayout, 'hidden')
    assert.equal(current.conversationOpen, false)

    act(() => current.openConversation())
    assert.equal(current.conversationLayout, 'split')
    assert.equal(current.conversationOpen, true)
    act(() => current.setConversationLayout('full'))
    assert.equal(current.conversationLayout, 'full')
    assert.equal(current.conversationOpen, true)
    act(() => current.closeConversation())
    assert.equal(current.conversationLayout, 'hidden')
    act(() => current.openConversation())
    assert.equal(current.conversationLayout, 'full', '原收起按钮重新打开时保留全屏偏好')

    act(() => current.setConversationLayout('hidden'))
    assert.equal(current.conversationLayout, 'hidden')
    assert.equal(current.conversationOpen, false)
    act(() => current.setConversationLayout('split'))
    assert.equal(current.conversationLayout, 'split')
    assert.equal(current.conversationOpen, true)

    act(() => current.select({ type: 'material', materialId: 'material-a' }))
    act(() => current.setConversationLayout('full'))
    assert.equal(current.conversationLayout, 'hidden', '只读材料不能借三档控件打开修改抽屉')
    assert.equal(current.conversationOpen, false)
    act(() => current.select({ type: 'document', key: 'requirement-spec' }))
    act(() => current.setConversationLayout('full'))
    assert.equal(current.conversationLayout, 'full')

    update('app-b')
    assert.equal(current.conversationLayout, 'hidden')
    act(() => current.openConversation())
    assert.equal(current.conversationLayout, 'split', '切换应用后恢复默认分栏宽度')
  } finally {
    act(() => renderer?.unmount())
  }
})

test('产物布局中澄清与推进都使用右侧紧凑卡片并提交原协议', async () => {
  const restoreDom = installRendererDom()
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} }),
    requestAnimationFrame: () => 1, cancelAnimationFrame: () => {} })
  let root: ReactTestRenderer | undefined
  const submissions: Array<{ workflow: WorkflowRunPayload; answers: Record<string, unknown> }> = []
  /** 构造仅用于展示的真实当前审阅门。 */
  const workflow = (phase: string, mode: string): WorkflowRunPayload => ({
    threadId: 'thread', runId: `run-${mode}`, events: [],
    summary: { status: 'requires_user_input', phase, clarification: {
      mode, status: 'requires_user_input', questions: mode === 'ask_user_question'
        ? [{ id: 'audience', question: '主要用户是谁？', header: '用户' }] : []
    } },
    state: { phase, application_planning_interrupt: {
      gateId: `gate-${mode}`, artifact: mode === 'ask_user_question' || mode === 'requirement_document_confirmation'
        ? 'requirement_spec' : 'ui_designs', artifactRevision: `revision-${mode}`
    } }
  }) as WorkflowRunPayload
  /** 在产物工作台的产品阶段渲染真实消息列表，并模拟父级的产物归属与在途门禁。 */
  const view = (current: WorkflowRunPayload, options?: {
    confirmationVisible?: boolean
    advanceDisabled?: boolean
    loading?: boolean
    messages?: AgentChatMessage[]
  }): ReactElement => {
    const planningState = { workflow: current, transportState: options?.loading ? 'running' : 'idle',
      connection: { status: 'healthy', requestGeneration: 1 } } as ApplicationPlanningCurrentState
    return <WorkbenchPhaseContext.Provider value={{
      phase: 'product', derivedPhase: 'product', reachedPhase: 'product', manualOverride: null, locked: false,
      agent: WORKBENCH_PHASE_AGENTS.product, recordReachedPhase: () => {}, switchPhase: () => {}, canEdit: () => true
    }}><MessageList designArtifactConversation designConfirmationVisible={options?.confirmationVisible ?? true}
      designAdvanceDisabled={options?.advanceDisabled} designPhasePlanning
      loading={options?.loading ?? false} messages={options?.messages ?? []}
      planningState={planningState} onOpenCodeChangeFile={() => {}}
      onSubmitClarification={async (workflow, answers) => { submissions.push({ workflow, answers }) }} />
    </WorkbenchPhaseContext.Provider>
  }
  /** 点击当前推进卡的主按钮，不断言其它历史按钮。 */
  const clickAction = async (label: string): Promise<void> => {
    const button = root!.root.findAllByType(Button).find((item) => item.props.children === label)
    assert.ok(button, `应展示操作：${label}`)
    await act(async () => { button.props.onClick() })
  }
  try {
    await act(async () => { root = create(view(workflow('requirements', 'ask_user_question'))) })
    assert.equal(root.root.findAllByProps({ 'data-testid': 'current-planning-confirmation' }).length, 1)
    const questionMarkup = JSON.stringify(root.toJSON())
    assert.match(questionMarkup, /需要补充信息|待澄清|主要用户是谁？/)
    assert.match(questionMarkup, /workflow-run-card-design-conversation/)
    assert.doesNotMatch(questionMarkup, /工作流执行/)

    await act(async () => root!.update(view(workflow('product_planning', 'requirement_document_confirmation'))))
    assert.equal(root.root.findAllByProps({ 'data-testid': 'design-conversation-action-card', 'data-action': 'requirement' }).length, 1)
    assert.doesNotMatch(JSON.stringify(root.toJSON()), /工作流执行|请审阅上方内容/)
    await clickAction('确认需求文档')
    assert.deepEqual(submissions[0].answers, { requirement_document_confirmation: '正确，继续规划' })

    const uiWorkflow = workflow('ui_confirmation', 'ui_design_confirmation')
    await act(async () => root!.update(view(uiWorkflow, { advanceDisabled: true })))
    const blocked = root.root.findAllByType(Button).find((item) => item.props.children === '确认全部设计稿')
    assert.equal(blocked?.props.disabled, true)
    await clickAction('确认全部设计稿')
    assert.equal(submissions.length, 1, '在途门禁阻止全量确认')
    await act(async () => root!.update(view(uiWorkflow)))
    await clickAction('确认全部设计稿')
    assert.deepEqual(submissions[1].answers, {
      ui_design_confirmation: '确认全部设计稿', __applicationPlanningAction: 'confirm'
    })

    // 与中央标题区保持一致：0 页已生成显示「跳过 UI 设计」，部分已生成显示「跳过剩余页面」。
    const zeroGeneratedUi = {
      ...uiWorkflow,
      state: { ...uiWorkflow.state, ui_designs: { pages: [{ pageId: 'p1', status: 'pending' }, { pageId: 'p2', status: 'pending' }] } }
    } as WorkflowRunPayload
    await act(async () => root!.update(view(zeroGeneratedUi)))
    assert.ok(root.root.findAllByType(Button).some((item) => item.props.children === '跳过 UI 设计'))
    assert.ok(!root.root.findAllByType(Button).some((item) => item.props.children === '确认全部设计稿'))

    const partialGeneratedUi = {
      ...uiWorkflow,
      state: { ...uiWorkflow.state, ui_designs: { pages: [{ pageId: 'p1', status: 'confirmed' }, { pageId: 'p2', status: 'pending' }] } }
    } as WorkflowRunPayload
    await act(async () => root!.update(view(partialGeneratedUi)))
    await clickAction('跳过剩余页面')
    assert.deepEqual(submissions[2].answers, {
      ui_design_confirmation: '跳过未生成页面，确认已有设计稿并继续', __applicationPlanningAction: 'confirm'
    })

    await act(async () => root!.update(view(workflow('planning_stage_entry', 'planning_stage_entry_confirmation'))))
    await clickAction('进入计划阶段')
    assert.deepEqual(submissions[3].answers, {
      planning_stage_entry: 'enter', __applicationPlanningAction: 'enter_planning'
    })
    await act(async () => root!.update(view(workflow('ui_confirmation', 'ui_design_confirmation'), { confirmationVisible: false })))
    assert.equal(root.root.findAllByProps({ 'data-testid': 'current-planning-confirmation' }).length, 0,
      '父级明确隐藏时不展示全量推进动作')

    const running = workflow('requirements', 'ask_user_question')
    running.summary.status = 'running'
    running.summary.intent = 'casual_chat'
    running.summary.clarification = undefined
    running.state = {}
    const runningMessages: AgentChatMessage[] = [{ id: 900, role: 'assistant', content: '已生成部分需求正文',
      workflow: running, designArtifactKey: 'requirement-spec', createdAt: 1 }]
    await act(async () => root!.update(view(running, { loading: true, messages: runningMessages })))
    const runningMarkup = JSON.stringify(root.toJSON())
    assert.doesNotMatch(runningMarkup, /正在分析需求|正在识别产品目标|正在处理…/,
      '产物对话不显示原型之外的通用分析或加载卡')
    assert.match(runningMarkup, /已生成部分需求正文/, '隐藏进度卡不能隐藏流式正文')
  } finally {
    if (root) await act(async () => root!.unmount())
    restoreDom()
  }
})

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
    assert.ok(!('entries' in (services.requests[0].forwardedProps as { requirementFile: object }).requirementFile), '识别前上传不能要求已有识别结果')
    const merged = await mergeRequirementMaterials('原始需求', [{ name: 'requirements.docx', kind: 'document',
      observations: '学习流程与角色权限', visualNotes: '', issues: [] }], new AbortController().signal)
    assert.deepEqual(merged, { description: '合并后的需求' })
    assert.deepEqual((services.requests[1].forwardedProps as { requirementMaterialMerge: unknown }).requirementMaterialMerge, {
      description: '原始需求', materials: [{ name: 'requirements.docx', kind: 'document',
        observations: '学习流程与角色权限', visualNotes: '', issues: [] }]
    })
    const uploads = await prepareRequirementFileUploads([{ id: 'doc', file, kind: 'document', status: 'recognized', evidence }])
    assert.deepEqual(uploads, [{ kind: 'document', name: 'requirements.docx', entries,
      mediaType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', data: 'ZmlsZQ==' }])
  } finally {
    services.restore()
  }
})

test('创建上传保留文档和 HTML 的原识别结果，仅投影声明字段且不再次请求识别', async () => {
  const services = installServices()
  const recognized = { ...entries[0], kind: 'document' as const,
    facts: [{ text: '识别专用事实', source: '段落 2' }], inferences: [], questions: ['识别专用问题'] }
  const htmlEntries = ['pages/首页.html', 'pages/detail.html'].map((name, index) => ({
    materialId: String(index + 1).repeat(64), name, kind: 'html' as const,
    observations: `${name} 的原识别摘要`, visualNotes: `第 ${index + 1} 页的布局`, issues: ['静态分析限制']
  }))
  try {
    const uploads = await prepareRequirementFileUploads([
      { id: 'doc', file: { name: 'requirements.docx', type: '', size: 4 } as File,
        kind: 'document', status: 'recognized', evidence: { entries: [recognized] } },
      { id: 'html', file: { name: '原型.zip', type: 'application/zip', size: 4 } as File,
        kind: 'html', status: 'recognized', evidence: { entries: htmlEntries } }
    ])
    assert.deepEqual(uploads[0].entries, entries)
    assert.deepEqual(uploads[1].entries, htmlEntries)
    assert.equal(uploads[1].name, '原型.zip')
    assert.ok(!('sourceLocations' in uploads[1].entries[0]), '可选来源定位不应凭空补入')
    for (const field of ['facts', 'inferences', 'questions']) {
      assert.ok(!(field in uploads[0].entries[0]), '识别回执的扩展字段不能进入严格创建合同')
    }
    assert.notEqual(uploads[0].entries, entries)
    assert.notEqual(uploads[0].entries[0].issues, recognized.issues)
    assert.notEqual(uploads[0].entries[0].sourceLocations?.[0], recognized.sourceLocations?.[0])
    assert.equal(services.requests.length, 0, '创建准备只读本地字节与既有结果，不新增模型调用')
  } finally {
    services.restore()
  }
})

test('创建前拒绝无识别结果、重复结果、类型错配和残缺识别摘要', async () => {
  const services = installServices()
  const recognized = { ...entries[0], kind: 'document' as const }
  const draft: RequirementFileDraft = {
    id: 'doc', file: { name: 'requirements.docx', type: '', size: 4 } as File,
    kind: 'document', status: 'recognized', evidence: { entries: [recognized] }
  }
  try {
    for (const invalid of [
      { ...draft, status: 'pending' as const }, { ...draft, evidence: undefined },
      { ...draft, evidence: { entries: [] } },
      { ...draft, evidence: { entries: [recognized, recognized] } },
      { ...draft, evidence: { entries: [{ ...recognized, kind: 'html' as const }] } },
      { ...draft, evidence: { entries: [{ ...recognized, observations: ' ' }] } }
    ]) {
      await assert.rejects(prepareRequirementFileUploads([invalid]), /请先识别材料文件/)
    }
    assert.equal(services.requests.length, 0)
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
      assert.doesNotMatch(JSON.stringify(root.toJSON()), /页面展示学习阶段/, '识别成功默认保持收起')
      const expand = root.root.findAllByType(Button).find((button) => button.props.children === '查看识别结果')!
      await act(async () => expand.props.onClick())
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

test('PRD 文档识别不展示来源定位，DOCX 和 Markdown 保留结果与来源数据', async () => {
  for (const name of ['requirements.docx', 'requirements.md']) {
    const draft: RequirementFileDraft = {
      id: name, file: { name } as File, kind: 'document', status: 'recognized',
      evidence: { entries: entries.map((entry) => ({ ...entry, kind: 'document' as const })) }
    }
    let root: ReactTestRenderer | undefined
    try {
      await act(async () => {
        root = create(<MaterialFileRow draft={draft} onStart={() => {}} onStop={() => {}} onRemove={() => {}} />)
      })
      assert.doesNotMatch(JSON.stringify(root.toJSON()), /学习流程与角色权限/, '文档识别成功默认保持收起')
      const expand = root.root.findAllByType(Button).find((button) => button.props.children === '查看识别结果')!
      await act(async () => expand.props.onClick())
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

test('实际材料表单上传后自动开始识别，不再渲染材料合并按钮且不改写原需求', async () => {
  const services = installServices(() => undefined)
  let root: ReactTestRenderer | undefined
  try {
    /** 用真实受控状态模拟 ApplicationForm 与材料字段的连接。 */
    function Host(): ReactElement {
      const [images, setImages] = useState<RequirementImageDraft[]>([])
      const [files, setFiles] = useState<RequirementFileDraft[]>([])
      return <><RequirementMaterialInputs value={images} onChange={setImages} files={files} onFilesChange={setFiles}
        description="原始需求" />
        <output>{JSON.stringify({ status: files[0]?.status, observations: files[0]?.evidence?.entries[0]?.observations })}</output></>
    }
    await act(async () => { root = create(<Host />) })
    assert.ok(!root.root.findAllByType(Button).some((button) => String(button.props.children).startsWith('开始识别')), '工具栏不再显示手动开始识别按钮')
    const documentInput = root.root.findAllByType('input').filter((input) => input.props.type === 'file')[1]
    const file = { name: 'requirements.docx', type: '', size: 4, lastModified: 1 } as File
    await act(async () => documentInput.props.onChange({ target: { files: [file], value: '' } }))
    for (let index = 0; index < 6; index += 1) await act(async () => { await Promise.resolve() })
    assert.match(JSON.stringify(root.root.findByType('output').props.children), /recognized/)
    assert.match(JSON.stringify(root.root.findByType('output').props.children), /学习流程与角色权限/)
    assert.equal(services.requests.length, 1, '上传后自动触发识别，无额外合并请求')
    assert.ok(!root.root.findAllByType(Button).some((button) => button.props.children === '材料合并'), '不再渲染材料合并按钮')
    assert.equal(root.root.findAllByType(Modal).length, 0)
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

test('混合材料上传后自动排队串行识别，识别期间新增材料自动接续队列', async () => {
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
  Object.assign(URL, { createObjectURL: () => 'blob:auto-queue', revokeObjectURL: () => {} })
  let root: ReactTestRenderer | undefined
  try {
    /** 混合材料共用真实受控列表，验证新增项自动排队且不会被在途回执覆盖。 */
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
    for (let index = 0; index < 5; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 1, '首份材料上传后立即自动开始识别')

    await select(1, { name: '需求.md', type: '', size: 4, lastModified: 2 } as File)
    await select(2, { name: '原型.html', type: '', size: 4, lastModified: 3 } as File)
    await select(1, { name: '补充.md', type: '', size: 4, lastModified: 4 } as File)
    assert.equal(services.requests.length, 1, '识别中新增材料自动排队，不并发请求')
    assert.ok(pickers().every((input) => !input.props.disabled), '识别中仍可继续添加材料')
    for (let completed = 0; completed < 4; completed += 1) {
      assert.ok(releases.length, '当前队列应有可释放的模拟请求')
      await act(async () => releases.shift()!())
      for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    }
    assert.equal(services.requests.length, 4, '所有上传与识别中追加的材料依次自动完成')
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
    /** 通过实际上传入口批量或单份添加材料，自动开始或加入队列。 */
    async function select(index: number, picked: File[]): Promise<void> {
      const input = root!.root.findAllByType('input').filter((item) => item.props.type === 'file')[index]
      await act(async () => input.props.onChange({ target: { files: picked, value: '' } }))
    }
    await act(async () => { root = create(<Host />) })
    await select(0, [
      { name: '学习.png', type: 'image/png', size: 4, lastModified: 1 } as File,
      { name: '详情.png', type: 'image/png', size: 4, lastModified: 2 } as File
    ])
    await flushQueue()
    assert.match(JSON.stringify(root.toJSON()), /识别规则：/)
    assert.equal(services.requests.length, 1)
    assert.equal((services.requests[0].forwardedProps as { requirementImages: { images: unknown[] } }).requirementImages.images.length, 2)
    assert.ok(root.root.findAllByType(MaterialImageRow).every((row) => row.props.image.status === 'recognizing'))
    await select(2, [{ name: '原型.html', type: '', size: 4, lastModified: 3 } as File])
    await select(1, [{ name: '需求.md', type: '', size: 4, lastModified: 4 } as File])
    await flushQueue()
    assert.equal(services.requests.length, 1, '识别中新增文件自动排队，不与两张截图并发')
    const html = fileRow('原型.html')
    assert.equal(html.props.queued, true)
    assert.equal(html.props.draft.status, 'pending', '排队仅是临时显示，不新增存储状态')
    assert.ok(html.findAllByType('span').some((item) => item.props.className?.includes('requirement-material-status--queued') &&
      item.findAllByType('span').some((child) => child.children.join('') === '等待识别')))
    assert.match(JSON.stringify(root.toJSON()), /已加入识别队列，当前识别结束后会自动开始/)
    assert.equal(html.findAll((item) => item.props.className?.includes('progress-character')).length, 0, '排队提示不使用识别动画')
    assert.equal(fileRow('需求.md').props.queued, true)
    assert.equal(fileRow('需求.md').props.draft.status, 'pending', 'PRD不与正在识别的两张截图并发')
    assert.ok(root.root.findAllByType(MaterialImageRow).every((row) => row.props.image.status === 'recognizing'))
    assert.match(JSON.stringify(root.toJSON()), /另有 2 份等待/)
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
      await flush()
      assert.equal(services.requests.length, 1)
      await select(0, [1, 2].map((index) => ({ name: `截图${index}.png`, type: 'image/png', size: 4, lastModified: index } as File)))
      await select(current === 'document' ? 2 : 1, [{ name: nextName, size: 4, type: '', lastModified: 2 } as File])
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

test('识别规则默认最多一行，末尾展开收起仅改变说明并保留双向排队规则', async () => {
  const restoreDom = installRendererDom()
  const draft: RequirementFileDraft = {
    id: 'rule-file', file: { name: '需求.md' } as File, kind: 'document', status: 'recognized',
    evidence: { entries }
  }
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => { root = create(<RequirementMaterialInputs files={[draft]} />) })
    const paragraph = root.root.findByType(Typography.Paragraph)
    assert.equal(paragraph.props.ellipsis.rows, 1, '使用官方排版组件按实际宽度限制默认最多一行')
    assert.equal(paragraph.props.ellipsis.expandable, true)
    assert.equal(paragraph.props.ellipsis.symbol, '展开', '展开入口由排版组件放在省略文本末尾')
    const text = paragraph.props.children[0] as string
    for (const rule of ['上传后自动识别或排队', '一次多选截图会联合识别', '每轮优先处理排队截图',
      '按列表顺序识别 PRD／HTML', '自动加入分析上下文', '失败或已停止项不会带入',
      '上传上限：UI 截图最多 4 张，PRD 与 HTML 合计最多 64 份（含 ZIP 展开条目）。']) {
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
    assert.equal(root.root.findByType(Typography.Paragraph).props.ellipsis.rows, 1)
    assert.equal(draft.status, 'recognized')
  } finally {
    if (root) await act(async () => root!.unmount())
    restoreDom()
  }
})

test('截图识别成功后默认收起摘要，支持手动展开与收起', async () => {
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
    assert.doesNotMatch(JSON.stringify(root.toJSON()), /学习阶段与进度/, '识别成功默认保持收起')
    const expand = root.root.findAllByType(Button).find((button) => button.props.children === '查看识别结果')!
    await act(async () => expand.props.onClick())
    assert.match(JSON.stringify(root.toJSON()), /学习阶段与进度/, '点击查看识别结果后展示内容')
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
      const expandButton = row.findAllByType(Button).find((item) => item.props.children === '查看识别结果')!
      await act(async () => expandButton.props.onClick())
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

test('新材料识别成功后默认保持收起，且不影响用户手动展开的其他材料', async () => {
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
    assert.equal(releases.length, 1)
    await act(async () => releases.shift()!())
    await settle()
    const rows = (): ReactTestInstance[] => root!.root.findAllByType(MaterialFileRow)
    const first = rows().find((row) => row.props.draft.file.name === '第一份.docx')!
    assert.ok(first.findAllByType(Button).some((button) => button.props.children === '查看识别结果'),
      '第一份识别成功后默认收起')
    const expandFirst = first.findAllByType(Button).find((button) => button.props.children === '查看识别结果')!
    await act(async () => expandFirst.props.onClick())
    assert.ok(first.findAllByType(Button).some((button) => button.props.children === '收起结果'))
    assert.equal(releases.length, 1, '第一份展开时不应提前完成第二份')
    await act(async () => releases.shift()!())
    await settle()
    const updatedFirst = rows().find((row) => row.props.draft.file.name === '第一份.docx')!
    const second = rows().find((row) => row.props.draft.file.name === '第二份.docx')!
    assert.ok(updatedFirst.findAllByType(Button).some((button) => button.props.children === '收起结果'),
      '第二份成功后第一份仍保持手动展开')
    assert.ok(second.findAllByType(Button).some((button) => button.props.children === '查看识别结果'),
      '新识别成功的第二份默认保持收起')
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
    // 已停止/失败项不会自动重试，但点击「重试识别」后重新进入自动队列并完成识别。
    const retry = root.root.findAllByType(Button).find((button) => button.props.children === '重试识别')!
    await act(async () => retry.props.onClick())
    await act(async () => { releaseFirst?.(); await Promise.resolve() })
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    assert.equal(services.requests.length, 3)
    assert.equal(String(root.root.findByType('output').props.children), '["recognized","recognized"]')
  } finally {
    releaseFirst?.()
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('识别进行中模型思考与输出默认折叠，点击可展开查看并在结束后自动清理', async () => {
  let root: ReactTestRenderer | undefined
  const draft: RequirementFileDraft = {
    id: 'live-file',
    file: { name: '排期原型.html' } as File,
    kind: 'html',
    status: 'recognizing'
  }
  const liveOutput = {
    thinkingChars: 14,
    outputChars: 24,
    thinkingTail: '先梳理页面顶部指标卡与甘特时间线。',
    outputTail: '{"observations":"展示团队排期总表"}',
    truncatedThinking: false,
    truncatedOutput: false,
    streamKind: 'output' as const
  }
  const actions = { onStart: () => {}, onStop: () => {}, onRemove: () => {} }
  try {
    await act(async () => {
      root = create(<MaterialFileRow {...actions} draft={draft} progress="正在识别材料，已完成 1/3 段…" liveOutput={liveOutput} />)
    })
    const toggle = root!.root.find((item) => item.type === 'button' && item.props.className?.includes('requirement-material-live-toggle'))
    assert.equal(toggle.props['aria-expanded'], false, '模型思考与输出面板默认必须折叠')
    assert.equal(root!.root.findAllByType('pre').length, 0, '折叠时不渲染模型正文 pre')
    const collapsedMarkup = JSON.stringify(root!.toJSON())
    assert.match(collapsedMarkup, /查看模型内容/)
    assert.match(collapsedMarkup, /14 字/)
    assert.match(collapsedMarkup, /24 字/)

    await act(async () => { toggle.props.onClick() })
    assert.equal(toggle.props['aria-expanded'], true, '点击后展开模型内容面板')
    const blocks = root!.root.findAllByType('pre')
    assert.equal(blocks.length, 2)
    assert.equal(blocks[0].children.join(''), liveOutput.thinkingTail)
    assert.equal(blocks[1].children.join(''), liveOutput.outputTail)

    await act(async () => { toggle.props.onClick() })
    assert.equal(toggle.props['aria-expanded'], false, '再次点击收起模型内容面板')
    assert.equal(root!.root.findAllByType('pre').length, 0)

    await act(async () => {
      root!.update(<MaterialFileRow {...actions} draft={{ ...draft, status: 'recognized', evidence: { entries } }} liveOutput={liveOutput} />)
    })
    assert.equal(
      root!.root.findAll((item) => item.type === 'button' && item.props.className?.includes('requirement-material-live-toggle')).length,
      0,
      '识别完成后自动移除进行中模型内容折叠面板'
    )
  } finally {
    if (root) await act(async () => root!.unmount())
  }
})

test('文件识别 AG-UI 流把 STATE_SNAPSHOT 中的 liveOutput 透传给进度回调', async () => {
  const restoreDom = installRendererDom()
  const originalFetch = globalThis.fetch
  const originalFileReader = globalThis.FileReader
  const captured: Array<{ message: string; liveOutput?: unknown }> = []
  globalThis.FileReader = class {
    result: string | ArrayBuffer | null = null
    onload: (() => void) | null = null
    onerror: (() => void) | null = null
    /** 返回固定 base64 编码，不访问真实本地磁盘。 */
    readAsDataURL(): void {
      this.result = 'data:text/html;base64,PG1haW4+SGVsbG88L21haW4+'
      this.onload?.()
    }
  } as unknown as typeof FileReader
  globalThis.fetch = (async () => new Response([
    { type: 'RUN_STARTED', threadId: 'live-t', runId: 'live-r' },
    { type: 'STATE_SNAPSHOT', snapshot: { requirementMaterial: {
      status: 'in_progress',
      progress: { stage: 'segment', message: '正在识别材料，已完成 1/3 段…', percent: 40 },
      liveOutput: { thinkingChars: 8, outputChars: 12, thinkingTail: '正在分析交互事件', outputTail: '{"observations":"ok"}', streamKind: 'output' }
    } } },
    { type: 'STATE_SNAPSHOT', snapshot: { requirementMaterial: { status: 'completed', entries } } },
    { type: 'RUN_FINISHED', threadId: 'live-t', runId: 'live-r', result: { requirementMaterial: { status: 'completed', entries } } }
  ].map((item) => `data: ${JSON.stringify(item)}\n\n`).join(''), { headers: { 'Content-Type': 'text/event-stream' } })) as typeof fetch
  try {
    const file = { name: 'proto.html', type: 'text/html', size: 16 } as File
    await recognizeRequirementFile(file, 'html', new AbortController().signal, (message, liveOutput) => {
      captured.push({ message, liveOutput })
    })
    assert.equal(captured.length, 1)
    assert.equal(captured[0].message, '正在识别材料，已完成 1/3 段…')
    assert.deepEqual(captured[0].liveOutput, {
      thinkingChars: 8,
      outputChars: 12,
      thinkingTail: '正在分析交互事件',
      outputTail: '{"observations":"ok"}',
      truncatedThinking: false,
      truncatedOutput: false,
      streamKind: 'output'
    })
  } finally {
    globalThis.fetch = originalFetch
    globalThis.FileReader = originalFileReader
    restoreDom()
  }
})

test('PRD 文档与 HTML 原型合计上限 64 份，选文件截断提示、禁用入口并拦截超限 ZIP 展开', async () => {
  const services = installServices(() => new Promise(() => {}))
  let root: ReactTestRenderer | undefined
  let latestFiles: RequirementFileDraft[] = []
  /** 受控承载材料列表，验证选文件、移除和 ZIP 展开超限的真实交互状态。 */
  function Host({ initial = [] }: { initial?: RequirementFileDraft[] }): ReactElement {
    const [files, setFiles] = useState<RequirementFileDraft[]>(initial)
    latestFiles = files
    return <RequirementMaterialInputs files={files} onFilesChange={setFiles} />
  }
  const makeFile = (name: string, index: number): File => ({
    name, type: name.endsWith('.html') ? 'text/html' : 'text/markdown', size: 16, lastModified: index + 1
  }) as File
  try {
    await act(async () => { root = create(<Host />) })
    const pickers = (): ReactTestInstance[] => root!.root.findAllByType('input').filter((item) => item.props.type === 'file')
    const buttonByLabel = (label: string): ReactTestInstance => root!.root.findAllByType(Button)
      .find((item) => item.props.children === label)!

    const prds = Array.from({ length: 62 }, (_, index) => makeFile(`doc-${index}.md`, index))
    await act(async () => pickers()[1].props.onChange({ target: { files: prds, value: '' } }))
    assert.equal(latestFiles.length, 62)
    assert.equal(buttonByLabel('PRD 文档').props.disabled, false)
    assert.equal(buttonByLabel('HTML 原型').props.disabled, false)

    const htmls = Array.from({ length: 5 }, (_, index) => makeFile(`page-${index}.html`, 100 + index))
    await act(async () => pickers()[2].props.onChange({ target: { files: htmls, value: '' } }))
    assert.equal(latestFiles.length, MAX_REQUIREMENT_FILES, 'PRD 与 HTML 共享 64 份总上限')
    assert.equal(buttonByLabel('PRD 文档').props.disabled, true)
    assert.equal(buttonByLabel('HTML 原型').props.disabled, true)
    const alert = root.root.findByProps({ role: 'alert' })
    assert.match(alert.children.join(''), /PRD 文档与 HTML 原型合计最多添加 64 份（含 ZIP 展开条目）/)

    // 移除 1 份后两个入口重新可用，且清理旧的选择上限提示。
    const firstRemove = root.root.findAllByType(MaterialFileRow)[0].findAllByType(Button)
      .find((item) => item.props.children === '移除')!
    await act(async () => firstRemove.props.onClick())
    assert.equal(latestFiles.length, MAX_REQUIREMENT_FILES - 1)
    assert.equal(buttonByLabel('PRD 文档').props.disabled, false)
    assert.equal(buttonByLabel('HTML 原型').props.disabled, false)
    assert.equal(root.root.findAllByProps({ role: 'alert' }).length, 0)

    await act(async () => root!.unmount())

    // 3 个已识别 ZIP 展开后达到 65 份：阻止继续上传、禁用材料合并并拒绝构建创建上传负载。
    const makeZipDraft = (id: string, count: number): RequirementFileDraft => ({
      id,
      file: { name: `${id}.zip`, type: 'application/zip', size: 64, lastModified: 1 } as File,
      kind: 'html',
      status: 'recognized',
      evidence: {
        entries: Array.from({ length: count }, (_, idx) => ({
          materialId: `${id}-${String(idx).padStart(2, '0')}`.padEnd(64, '0'),
          name: `${id}/p-${idx}.html`,
          kind: 'html' as const,
          observations: '页面结构',
          visualNotes: '',
          issues: []
        }))
      }
    })
    const expandedDrafts = [makeZipDraft('a', 32), makeZipDraft('b', 32), makeZipDraft('c', 1)]
    assert.equal(countRequirementFileUnits(expandedDrafts), 65)
    await act(async () => { root = create(<Host initial={expandedDrafts} />) })
    assert.equal(buttonByLabel('PRD 文档').props.disabled, true)
    assert.equal(buttonByLabel('HTML 原型').props.disabled, true)
    assert.match(root.root.findByProps({ role: 'alert' }).children.join(''), /已达 65 份，超过最多 64 份的上限/)
    await assert.rejects(
      () => prepareRequirementFileUploads(expandedDrafts),
      /PRD 文档与 HTML 原型合计最多支持 64 份（含 ZIP 展开条目）/
    )
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('截图识别卡片展示润色摘要与 recognition 结构化明细，且不显示材料合并按钮', async () => {
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL
  Object.assign(URL, { createObjectURL: () => 'blob:rich-screenshot', revokeObjectURL: () => {} })
  const restoreDom = installRendererDom()
  const image: RequirementImageDraft = {
    id: 'img-rich',
    file: new File(['image'], '完整主图.jpg', { type: 'image/jpeg' }),
    status: 'recognized',
    evidence: {
      pageName: '研发人员排期总表',
      observations: '展示六张指标卡、筛选栏与甘特时间轴。',
      visualNotes: '浅灰背景配白色卡片与彩色排期条。',
      recognition: {
        pages: [{
          pageId: 'schedule_overview',
          name: '研发人员排期总表',
          path: '/schedule',
          module_id: 'schedule',
          description: '研发人员排期评审主视图',
          visible_information: ['需求总数 43 项', '总工作量 2145 人天'],
          visible_controls: ['自动顺排', '定位今天', '确认并回写']
        }],
        feature_modules: [{ id: 'schedule', name: '排期总览', description: '按人员与时间轴评审排期' }],
        entities: [{
          id: 'schedule_item',
          name: '排期段',
          fields: [{ label: '研发人员' }, { label: '工期' }]
        }],
        business_flows: [{
          id: 'review_flow',
          name: '排期回写流程',
          steps: ['筛选冲突需求', '点击确认并回写']
        }],
        acceptance_criteria: ['支持按条线、部门、实施组筛选排期']
      }
    }
  }
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => { root = create(<RequirementMaterialInputs value={[image]} description="初稿" />) })
    const row = root.root.findByType(MaterialImageRow)
    const expandButton = row.findAllByType(Button).find((button) => button.props.children === '查看识别结果')!
    assert.ok(expandButton, '已识别截图挂载后默认保持收起')
    await act(async () => expandButton.props.onClick())
    const text = JSON.stringify(root.toJSON())
    assert.match(text, /可见信息项：/)
    assert.match(text, /需求总数 43 项、总工作量 2145 人天/)
    assert.match(text, /可见控件与操作：/)
    assert.match(text, /自动顺排、定位今天、确认并回写/)
    assert.match(text, /业务对象：/)
    assert.match(text, /排期段（研发人员、工期）/)
    assert.match(text, /业务流程：/)
    assert.match(text, /排期回写流程：筛选冲突需求 → 点击确认并回写/)
    assert.ok(!root.root.findAllByType(Button).some((button) => button.props.children === '材料合并'))
  } finally {
    if (root) await act(async () => root!.unmount())
    Object.assign(URL, { createObjectURL: originalCreate, revokeObjectURL: originalRevoke })
    restoreDom()
  }
})

test('组件重挂（如热更新）中止在途识别后自动复位并续跑，孤立识别中项也可点击停止恢复', async () => {
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL
  Object.assign(URL, { createObjectURL: () => 'blob:hmr-recovery', revokeObjectURL: () => {} })
  const releases: Array<() => void> = []
  const services = installServices(() => new Promise((resolve) => {
    releases.push(() => resolve({
      requirementMaterial: {
        status: 'completed',
        evidence: { pageName: '排期总表', observations: '完整识别结果', visualNotes: '宽屏甘特图' }
      }
    }))
  }))
  let sharedImages: RequirementImageDraft[] = []
  let setExternalImages!: (next: RequirementImageDraft[]) => void
  let root: ReactTestRenderer | undefined
  /** 模拟外层 Form 持有草稿状态、内层 MaterialInputs 因热更新卸载重挂。 */
  function Host({ mountKey }: { mountKey: number }): ReactElement {
    const [images, setImages] = useState<RequirementImageDraft[]>(sharedImages)
    setExternalImages = (next) => { sharedImages = next; setImages(next) }
    sharedImages = images
    return <RequirementMaterialInputs key={mountKey} value={images} onChange={setExternalImages} />
  }
  const flush = async (): Promise<void> => {
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
  }
  try {
    await act(async () => { root = create(<Host mountKey={1} />) })
    const imagePicker = root!.root.findAllByType('input').find((item) => item.props.type === 'file')!
    await act(async () => imagePicker.props.onChange({
      target: { files: [{ name: '完整主图.jpg', type: 'image/jpeg', size: 16, lastModified: 1 } as File], value: '' }
    }))
    await flush()
    assert.equal(services.requests.length, 1)
    assert.equal(sharedImages[0].status, 'recognizing')

    // 模拟内层组件因 HMR 卸载重挂：原请求被中止且状态复位，新挂载实例自动续跑完成识别。
    await act(async () => { root!.update(<Host mountKey={2} />) })
    await flush()
    assert.equal(services.requests.length, 2, '重挂后应自动续跑，不留下永久识别中僵尸态')
    await act(async () => releases.pop()!())
    await flush()
    assert.equal(sharedImages[0].status, 'recognized')

    // 若外部状态已有孤立的 recognizing 项（active.current 无记录），点击「停止识别」仍可正常停止并允许重试。
    const orphan: RequirementImageDraft = {
      id: 'orphan-img', file: new File(['img'], '孤立图.jpg', { type: 'image/jpeg' }), status: 'recognizing'
    }
    await act(async () => { setExternalImages([orphan]) })
    await act(async () => { root!.update(<Host mountKey={3} />) })
    const stopBtn = root!.root.findAllByType(Button).find((button) => button.props.children === '停止识别')!
    await act(async () => stopBtn.props.onClick())
    assert.equal(sharedImages[0].status, 'failed')
    assert.match(String(sharedImages[0].error), /已停止识别/)
  } finally {
    while (releases.length) releases.shift()!()
    if (root) await act(async () => root!.unmount())
    Object.assign(URL, { createObjectURL: originalCreate, revokeObjectURL: originalRevoke })
    services.restore()
  }
})

test('左侧需求材料树按文档、HTML、截图类型展示与新建应用一致的图标与语义类名', async () => {
  const materials = [
    { materialId: '1'.repeat(64), name: '排期说明.docx', kind: 'document' as const, relativePath: 'inputs/materials/a.docx', mediaType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', size: 10 },
    { materialId: '2'.repeat(64), name: '排期原型.html', kind: 'html' as const, relativePath: 'inputs/materials/b.html', mediaType: 'text/html', size: 20 },
    { materialId: '3'.repeat(64), name: '完整主图.jpg', kind: 'image' as const, relativePath: 'inputs/screenshots/c.jpg', mediaType: 'image/jpeg', size: 30 }
  ]
  const services = installServices(() => ({
    requirementMaterialBrowser: { status: 'completed', materials, empty: false }
  }))
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} }) })
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => {
      root = create(
        <DesignArtifactWorkspace
          applicationId="app"
          workspaceRoot="/local/application"
          selection={{ type: 'document', key: 'requirement-spec' }}
          onSelect={() => {}}
          pages={[]}
          requirementsConfirmed={false}
          conversationOpen={false}
          onOpenConversation={() => {}}
          document={<div>需求正文</div>}
        />
      )
    })
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    for (const [name, modifier] of [
      ['排期说明.docx', 'design-artifact-material-icon--document'],
      ['排期原型.html', 'design-artifact-material-icon--html'],
      ['完整主图.jpg', 'design-artifact-material-icon--image']
    ]) {
      const btn = root!.root.findAllByType('button').find((node) => node.props.title === name)!
      assert.ok(btn, `应渲染材料项：${name}`)
      assert.ok(
        btn.findAllByType('span').some((span) => String(span.props.className).includes(modifier)),
        `${name} 应渲染对应类型图标类 ${modifier}`
      )
    }
    assert.ok(
      !root!.root.findByType('nav').findAllByType('button').some((node) => node.props.title === '设计清单'),
      '左侧 UI 设计稿目录不再显示无用的「设计清单」菜单项'
    )
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

test('左侧去掉设计清单菜单项后，进度条仍支持切回 UI 设计稿总览清单视图', async () => {
  const selections: DesignArtifactSelection[] = []
  const services = installServices(() => ({
    requirementMaterialBrowser: { status: 'completed', materials: [], empty: true }
  }))
  Object.assign(window, { matchMedia: () => ({ matches: false, addListener() {}, removeListener() {} }) })
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => {
      root = create(
        <DesignArtifactWorkspace
          applicationId="app"
          workspaceRoot="/local/application"
          selection={{ type: 'ui-design', pageId: 'schedule_page' }}
          onSelect={(next) => { selections.push(next) }}
          pages={[{ pageId: 'schedule_page', name: '排期总表', status: 'pending' }]}
          requirementsConfirmed
          conversationOpen={false}
          onOpenConversation={() => {}}
          document={<div>需求正文</div>}
        />
      )
    })
    for (let index = 0; index < 8; index += 1) await act(async () => { await Promise.resolve() })
    const navButtons = root!.root.findByType('nav').findAllByType('button')
    assert.ok(!navButtons.some((node) => node.props.title === '设计清单'))
    assert.ok(navButtons.some((node) => node.props.title === '排期总表'))

    const progressSteps = root!.root.findByType('ol').findAllByType('li')
    assert.equal(progressSteps[1].props.role, 'button')
    await act(async () => progressSteps[1].props.onClick())
    assert.deepEqual(selections, [{ type: 'ui-design' }], '点击顶部进度条「UI 设计稿」可切回页面设计清单视图')
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})

/** 构造标准无压缩 ZIP 字节，用于真实校验前端中央目录预检逻辑。 */
function buildTestZip(entries: Array<{ name: string; content?: string }>): Uint8Array {
  const encoder = new TextEncoder()
  const localParts: Uint8Array[] = []
  const centralParts: Uint8Array[] = []
  let offset = 0
  for (const entry of entries) {
    const nameBytes = encoder.encode(entry.name)
    const dataBytes = encoder.encode(entry.content ?? '')
    const local = new Uint8Array(30 + nameBytes.length + dataBytes.length)
    const lv = new DataView(local.buffer)
    lv.setUint32(0, 0x04034b50, true)
    lv.setUint16(4, 20, true)
    lv.setUint32(18, dataBytes.length, true)
    lv.setUint32(22, dataBytes.length, true)
    lv.setUint16(26, nameBytes.length, true)
    local.set(nameBytes, 30)
    local.set(dataBytes, 30 + nameBytes.length)
    localParts.push(local)

    const cd = new Uint8Array(46 + nameBytes.length)
    const cv = new DataView(cd.buffer)
    cv.setUint32(0, 0x02014b50, true)
    cv.setUint16(4, 20, true)
    cv.setUint16(6, 20, true)
    cv.setUint32(20, dataBytes.length, true)
    cv.setUint32(24, dataBytes.length, true)
    cv.setUint16(28, nameBytes.length, true)
    cv.setUint32(42, offset, true)
    cd.set(nameBytes, 46)
    centralParts.push(cd)
    offset += local.length
  }
  const cdSize = centralParts.reduce((sum, part) => sum + part.length, 0)
  const eocd = new Uint8Array(22)
  const ev = new DataView(eocd.buffer)
  ev.setUint32(0, 0x06054b50, true)
  ev.setUint16(8, entries.length, true)
  ev.setUint16(10, entries.length, true)
  ev.setUint32(12, cdSize, true)
  ev.setUint32(16, offset, true)

  const total = offset + cdSize + eocd.length
  const out = new Uint8Array(total)
  let cursor = 0
  for (const part of [...localParts, ...centralParts, eocd]) {
    out.set(part, cursor)
    cursor += part.length
  }
  return out
}

test('HTML 与 PRD 入口在选文件阶段即校验 ZIP 中央目录：含 .html 放行，不含目标文件或属 React/Vue 工程直接拦截', async () => {
  const { inspectRequirementZipBytes } = await import(
    '../src/renderer/src/service/requirementMaterialZipCheck'
  )
  // 1. 包含真实 index.html 与无框架依赖 package.json 的原生 HTML 工程直接放行。
  const validHtmlZip = buildTestZip([
    { name: 'project/index.html', content: '<main>ok</main>' },
    { name: 'project/package.json', content: '{"name":"vanilla-desk","scripts":{"dev":"node scripts/dev-server.mjs"}}' },
    { name: 'project/scripts/dev-server.mjs', content: '' },
    { name: '__MACOSX/project/._index.html', content: 'appledouble' }
  ])
  assert.deepEqual(await inspectRequirementZipBytes(validHtmlZip, 'html工程.zip'), { ok: true, recognizedCount: 1 })

  // 2. React (.tsx 或 package.json 含 react) 与 Vue (.vue 或 package.json 含 vue) 工程直接拦截提示。
  const reactTsxZip = buildTestZip([
    { name: 'index.html', content: '<div id="root"></div>' },
    { name: 'src/App.tsx', content: 'export default () => <div/>' }
  ])
  const reactTsxCheck = await inspectRequirementZipBytes(reactTsxZip, 'react-demo.zip')
  assert.equal(reactTsxCheck.ok, false)
  if (!reactTsxCheck.ok) assert.match(reactTsxCheck.message, /为 React 工程，暂不支持上传 React \/ Vue 框架工程/)

  const reactPkgZip = buildTestZip([
    { name: 'demo/public/index.html', content: '<div id="root"></div>' },
    { name: 'demo/package.json', content: '{"name":"cra","dependencies":{"react":"^18.2.0","react-dom":"^18.2.0"}}' },
    { name: 'demo/src/index.js', content: 'console.log(1)' }
  ])
  const reactPkgCheck = await inspectRequirementZipBytes(reactPkgZip, 'cra-demo.zip')
  assert.equal(reactPkgCheck.ok, false)
  if (!reactPkgCheck.ok) assert.match(reactPkgCheck.message, /为 React 工程，暂不支持上传 React \/ Vue 框架工程/)

  const vueZip = buildTestZip([
    { name: 'index.html', content: '<div id="app"></div>' },
    { name: 'src/App.vue', content: '<template><div/></template>' }
  ])
  const vueCheck = await inspectRequirementZipBytes(vueZip, 'vue-demo.zip')
  assert.equal(vueCheck.ok, false)
  if (!vueCheck.ok) assert.match(vueCheck.message, /为 Vue 工程，暂不支持上传 React \/ Vue 框架工程/)

  const vuePkgZip = buildTestZip([
    { name: 'index.html', content: '<div id="app"></div>' },
    { name: 'package.json', content: '{"name":"vue-app","dependencies":{"vue":"^3.4.0"}}' }
  ])
  const vuePkgCheck = await inspectRequirementZipBytes(vuePkgZip, 'vue-pkg.zip')
  assert.equal(vuePkgCheck.ok, false)
  if (!vuePkgCheck.ok) assert.match(vuePkgCheck.message, /为 Vue 工程，暂不支持上传 React \/ Vue 框架工程/)

  // 3. 不含真实 .html（或仅有 __MACOSX 伪元数据、损坏 ZIP）直接拦截。
  const nonHtmlZip = buildTestZip([
    { name: 'readme.txt', content: 'hello' },
    { name: '__MACOSX/._index.html', content: 'appledouble' }
  ])
  const nonHtmlCheck = await inspectRequirementZipBytes(nonHtmlZip, '杂项.zip')
  assert.equal(nonHtmlCheck.ok, false)
  if (!nonHtmlCheck.ok) assert.match(nonHtmlCheck.message, /未包含可识别的 HTML 文件/)

  const badZipCheck = await inspectRequirementZipBytes(new TextEncoder().encode('not a zip'), '假包.zip')
  assert.equal(badZipCheck.ok, false)
  if (!badZipCheck.ok) assert.match(badZipCheck.message, /不是有效的 ZIP/)

  // 4. 在真实 MaterialInputs 中验证：PRD 仅接受 .docx,.md 且拒绝 .zip；HTML 拦截非 HTML/React/Vue ZIP。
  const services = installServices()
  const changes: RequirementFileDraft[][] = []
  let root: ReactTestRenderer | undefined
  try {
    await act(async () => {
      root = create(<RequirementMaterialInputs files={[]} onFilesChange={(next) => { changes.push(next) }} />)
    })
    const prdInput = root!.root.findAllByType('input').find((item) => item.props.accept === '.docx,.md')!
    assert.ok(prdInput, 'PRD 文档选择器 accept 仅允许 .docx,.md，不包含 .zip')
    await act(async () => {
      prdInput.props.onChange({
        target: { files: [{ name: 'docs.zip', type: 'application/zip', size: 64, lastModified: 9 } as File], value: '' }
      })
    })
    assert.equal(changes[0]?.length ?? 0, 0, 'PRD 入口不允许加入 ZIP 文件')
    assert.match(JSON.stringify(root!.toJSON()), /PRD 仅支持不超过 16 MB 的 DOCX 或 MD 文件/)
    changes.length = 0

    const htmlInput = root!.root.findAllByType('input').find((item) => item.props.accept === '.html,.zip')!
    const fakeNonHtmlFile = {
      name: '杂项.zip',
      type: 'application/zip',
      size: nonHtmlZip.byteLength,
      lastModified: 1,
      arrayBuffer: async () => nonHtmlZip.buffer.slice(nonHtmlZip.byteOffset, nonHtmlZip.byteOffset + nonHtmlZip.byteLength)
    } as unknown as File
    await act(async () => {
      htmlInput.props.onChange({ target: { files: [fakeNonHtmlFile], value: '' } })
      await Promise.resolve()
      await Promise.resolve()
    })
    assert.equal(changes.length, 0, '不含 HTML 的 ZIP 不能进入材料列表')
    assert.equal(services.requests.length, 0, '被前端拦截的 ZIP 不能发出后端识别请求')
    assert.match(JSON.stringify(root!.toJSON()), /未包含可识别的 HTML 文件/)

    const fakeReactFile = {
      name: 'react-demo.zip',
      type: 'application/zip',
      size: reactPkgZip.byteLength,
      lastModified: 3,
      arrayBuffer: async () => reactPkgZip.buffer.slice(reactPkgZip.byteOffset, reactPkgZip.byteOffset + reactPkgZip.byteLength)
    } as unknown as File
    await act(async () => {
      htmlInput.props.onChange({ target: { files: [fakeReactFile], value: '' } })
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })
    assert.equal(changes.length, 0, 'React 工程 ZIP 不能进入材料列表')
    assert.equal(services.requests.length, 0, 'React 工程 ZIP 不应触发后端识别请求')
    assert.match(JSON.stringify(root!.toJSON()), /暂不支持上传 React \/ Vue 框架工程/)

    // 5. 选择包含 index.html 的原生 HTML 工程 ZIP：校验通过并进入材料列表。
    const fakeValidFile = {
      name: 'html工程.zip',
      type: 'application/zip',
      size: validHtmlZip.byteLength,
      lastModified: 2,
      arrayBuffer: async () => validHtmlZip.buffer.slice(validHtmlZip.byteOffset, validHtmlZip.byteOffset + validHtmlZip.byteLength)
    } as unknown as File
    await act(async () => {
      htmlInput.props.onChange({ target: { files: [fakeValidFile], value: '' } })
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })
    assert.equal(changes.length, 1)
    assert.equal(changes[0][0].file.name, 'html工程.zip')
  } finally {
    if (root) await act(async () => root!.unmount())
    services.restore()
  }
})
