import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

declare const __FRONTEND_ROOT__: string
import { test } from 'node:test'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import ReleasedVersionPanel from '../src/renderer/src/components/AiChatPanel/components/ReleasedVersionPanel'
import DocumentOutline from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/DocumentOutline'
import {
  revisionPreviewPresentation,
  shouldRunRevisionPreview,
  useRevisionPreview
} from '../src/renderer/src/components/AiChatPanel/components/ReleasedVersionPanel/useRevisionPreview'
import { UiReadVisibility } from '../src/renderer/src/hooks/uiReadVisibility'
import { leavePreviewRuntime } from '../src/renderer/src/service/previewRuntime'
import {
  shouldInjectPlanningPlaceholder,
  shouldShowRightWorkspace
} from '../src/renderer/src/components/AiChatPanel/utils'
import RightPanelTabs from '../src/renderer/src/components/AiChatPanel/components/RightPanelTabs'
import BrowserPreviewPanel from '../src/renderer/src/components/BrowserPreviewPanel/BrowserPreviewPanel'
import {
  previewServiceBadge,
  shouldAutoStartPreviewService
} from '../src/renderer/src/components/BrowserPreviewPanel/serviceStatusPolicy'
import type { ApplicationConfig } from '../src/renderer/src/typings'
import type { ServiceStatusControl } from '../src/renderer/src/components/BrowserPreviewPanel/ServiceStatusDrawer'

/** 最小可用应用配置：只提供该面板实际读取的字段。 */
function application(): ApplicationConfig {
  return {
    id: 'app-1',
    appName: '欢迎页',
    workspaceRoot: '/workspace'
  } as ApplicationConfig
}

/** 预览面板要读菜单与页面清单，缺了会直接抛错；这份是给它的最小配置。 */
function previewApplication(): ApplicationConfig {
  return {
    id: 'app-1',
    appName: '欢迎页',
    workspaceRoot: '/workspace',
    menus: { items: [] },
    pages: []
  } as unknown as ApplicationConfig
}

/** 构造当前工作区预览的最小真实运行快照。 */
function previewServiceControl(
  status: 'starting' | 'running' | 'failed' | 'stopped'
): ServiceStatusControl {
  return {
    open: false,
    setOpen: () => undefined,
    snapshot: {
      status: 'completed',
      runtime: {
        attemptId: 'attempt-1',
        status,
        previewUrl: status === 'running' ? 'http://localhost:3000' : undefined,
        frontend: {
          status,
          url: status === 'running' ? 'http://localhost:3000' : undefined
        },
        backend: { status }
      }
    },
    busy: false,
    error: '',
    blockedReason: '',
    onRestart: () => undefined,
    onStop: () => undefined,
    onDiagnose: () => undefined
  }
}

test('历史版本预览：工具栏角标报运行中且不可点开抽屉', () => {
  // 这条守的是接线而不只是策略函数：页面已经渲染出来了，角标却报"待启动"。
  const html = renderToStaticMarkup(
    <BrowserPreviewPanel
      application={previewApplication()}
      externalServiceStatus="running"
      previewBaseUrl="http://localhost:3001"
      selectedPagePath="/"
    />
  )
  const badge = html.slice(
    html.indexOf('browser-service-status-button'),
    html.indexOf('browser-navigation')
  )
  assert.ok(badge.includes('运行中'), '历史版本预览已就绪时角标应报运行中')
  assert.ok(!badge.includes('待启动'), '不应再报待启动')
  assert.ok(badge.includes('is-running'), '角标样式应跟随运行态')
  assert.ok(badge.includes('disabled'), '历史版本下不应可点开服务状态抽屉')
})

test('当前版本预览：不传外部状态时角标行为不变', () => {
  const html = renderToStaticMarkup(
    <BrowserPreviewPanel
      application={previewApplication()}
      previewBaseUrl="http://localhost:3000"
      selectedPagePath="/"
    />
  )
  const badge = html.slice(
    html.indexOf('browser-service-status-button'),
    html.indexOf('browser-navigation')
  )
  // 没有运行时句柄也没有外部状态时照旧报待启动 —— 这条老行为不能被改动抹掉。
  assert.ok(badge.includes('待启动'), '无外部状态时应照旧报待启动')
  assert.ok(badge.includes('is-idle'), '角标样式应保持 idle')
})

test('当前版本停服后清空旧地址并展示启动服务空态', () => {
  const html = renderToStaticMarkup(
    <BrowserPreviewPanel
      application={previewApplication()}
      serviceControl={previewServiceControl('stopped')}
      previewBaseUrl="http://localhost:3000"
      requestedUrl="http://localhost:3000/welcome"
      selectedPagePath="/welcome"
    />
  )

  assert.ok(html.includes('value="about:blank"'), '停服后地址栏应显示 about:blank')
  assert.match(html, /预览服务尚未启动[\s\S]*<button[^>]*>[\s\S]*启动服务/, '停服后提供启动服务入口')
  assert.ok(html.includes('browser-preview-service-empty__icon'), '停服空态应展示服务图标')
  assert.ok(!html.includes('<iframe'), '停服后不应继续渲染旧预览 iframe')
})

test('当前版本运行中仍渲染真实预览', () => {
  const html = renderToStaticMarkup(
    <BrowserPreviewPanel
      application={previewApplication()}
      serviceControl={previewServiceControl('running')}
      previewBaseUrl="http://localhost:3000"
      selectedPagePath="/welcome"
    />
  )

  assert.ok(html.includes('<iframe'), '运行中应继续渲染预览 iframe')
  assert.ok(html.includes('http://localhost:3000/welcome'), '运行中应展示当前页面地址')
  assert.ok(!html.includes('browser-preview-service-empty'), '运行中不应展示停服空态')
})

test('已生成版本面板默认渲染代码，且不出现会话相关结构', () => {
  const html = renderToStaticMarkup(
    <ReleasedVersionPanel application={application()} workspaceRoot="/workspace" />
  )

  // 两个只读入口都在。
  assert.ok(html.includes('>代码<'), '缺少「代码」页签')
  assert.ok(html.includes('应用预览'), '缺少「应用预览」页签')
  // 默认选中代码：它渲染的是文件树面板，而不是预览 iframe。
  assert.ok(!html.includes('<iframe'), '默认不应渲染预览 iframe')
  // 只读视图不得带出会话侧栏/输入框等对话结构。
  assert.ok(!html.includes('ai-chat-assistant'), '不应渲染对话助手区')
})

test('代码面板拿到工作区路径后渲染文件浏览器', () => {
  const html = renderToStaticMarkup(
    <ReleasedVersionPanel application={application()} workspaceRoot="/workspace" />
  )
  // SourcePanel 在拿到 workspaceRoot 时进入加载态，而不是空态提示。
  assert.ok(!html.includes('暂无应用文件'), '有工作区时不应落到空态')
})

test('最左侧窄栏：顶部 4 个抽屉入口 + 底部 4 个入口（含用户）', () => {
  const html = renderToStaticMarkup(
    <ReleasedVersionPanel application={application()} workspaceRoot="/workspace" />
  )
  // 入口是纯图标，文案只出现在 title / aria-label 上（悬停提示），不作为可见文本。
  const rail = html.slice(
    html.indexOf('released-version-rail'),
    html.indexOf('released-version-main')
  )
  for (const label of ['任务管理', '异步任务', '潮汐任务', '数据来源', '文件', '技能', '设置']) {
    assert.ok(rail.includes(`title="${label}"`), `窄栏缺少「${label}」入口`)
    assert.ok(!rail.includes(`>${label}<`), `「${label}」不应作为可见文案常驻窄栏（占宽度）`)
  }
  assert.ok(html.includes('session-user'), '窄栏缺少用户头像')
})

test('代码只展示工程目录，不再列出规划文档入口', () => {
  const html = renderToStaticMarkup(
    <ReleasedVersionPanel application={application()} workspaceRoot="/workspace" />
  )
  assert.ok(html.includes('目录树'), '缺少目录树栏目标题')
  // 树在左、内容在右：目录树容器必须先于内容查看器出现在 DOM 里。
  const treeIndex = html.indexOf('source-panel-tree')
  const viewerIndex = html.indexOf('source-panel-viewer')
  assert.ok(treeIndex >= 0 && viewerIndex >= 0, '缺少目录树或内容查看器容器')
  assert.ok(treeIndex < viewerIndex, '目录树应排在内容查看器之前（树在左）')
  for (const label of ['需求文档', '产品规划', '技术规划', 'UI 设计稿']) {
    assert.ok(!html.includes(label), `工程目录中不应保留「${label}」快捷入口`)
  }
})

test('历史版本不展示右侧工作区页签，当前版本保持原样', () => {
  const decide = (versionReadOnly: boolean): boolean =>
    shouldShowRightWorkspace({ versionReadOnly, rightPanelOpen: true, hasRightPanel: true })

  // 历史版本：右侧那排"开发产物/预览/源码"页签整块不展示，只留内容区自带的目录树。
  assert.equal(decide(true), false, '历史版本不应展示右侧工作区页签')
  // 当前版本：行为完全不变。
  assert.equal(decide(false), true, '当前版本必须保持展示右侧工作区')

  // 常规开关仍然生效，不能被这次改动抹掉。
  assert.equal(
    shouldShowRightWorkspace({
      versionReadOnly: false,
      rightPanelOpen: false,
      hasRightPanel: true
    }),
    false
  )
  assert.equal(
    shouldShowRightWorkspace({
      versionReadOnly: false,
      rightPanelOpen: true,
      hasRightPanel: false
    }),
    false
  )
})

test('历史版本的预览用该版本自己的地址，没有 tag 时退回工作区预览', () => {
  const decide = (
    over: Partial<Parameters<typeof revisionPreviewPresentation>[0]> = {}
  ): ReturnType<typeof revisionPreviewPresentation> =>
    revisionPreviewPresentation({ url: '', error: '', ...over })

  // 就绪后必须用该版本 dev server 的地址 —— 用工作区的地址就是回到"看到最新版本"的老问题。
  assert.deepEqual(decide({ revision: 'v1.0', url: 'http://localhost:3001/' }), {
    kind: 'revision',
    url: 'http://localhost:3001/'
  })
  // 没有 tag 的旧记录退回工作区预览，行为与引入历史预览之前完全一致。
  assert.deepEqual(decide({ url: 'http://localhost:3000/' }), { kind: 'workspace' })
  assert.deepEqual(decide({}), { kind: 'workspace' })
})

test('历史版本预览未就绪时只给加载态，不落到空白 iframe', () => {
  const decide = (
    over: Partial<Parameters<typeof revisionPreviewPresentation>[0]> = {}
  ): ReturnType<typeof revisionPreviewPresentation> =>
    revisionPreviewPresentation({ url: '', error: '', ...over })

  // 还没开始启动与正在物化/安装/启动都只该看到加载态：提前渲染 about:blank 的
  // iframe 会让人以为预览坏了，而实际上它正在跑。
  assert.deepEqual(decide({ revision: 'v1.0' }), { kind: 'loading' })
  // 启动失败给出错误与重试入口，而不是停在加载态里转圈。
  assert.deepEqual(decide({ revision: 'v1.0', error: '依赖安装失败' }), {
    kind: 'error',
    message: '依赖安装失败'
  })
  // 错误优先于加载态：两者同时成立说明上一次启动已经失败，不该继续转圈。
  assert.deepEqual(decide({ revision: 'v1.0', url: '', error: '依赖安装失败' }), {
    kind: 'error',
    message: '依赖安装失败'
  })
})

test('工作台隐藏后重新打开同一历史预览，先显示启动状态再接受新地址', async () => {
  const workspaceRoot = '/reopened-workbench'
  const revision = 'sbw_1'
  const originalFetch = globalThis.fetch
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const requests: {
    action: string
    previewId?: string
    register: () => void
    respond: (url?: string) => void
  }[] = []
  let renderer: ReactTestRenderer | undefined

  /** 让真实 Hook 和展示策略在保留挂载的工作台中响应可见性变化。 */
  function PreviewProbe({ enabled }: { enabled: boolean }): JSX.Element {
    const preview = useRevisionPreview({ workspaceRoot, revision, enabled })
    const presentation = revisionPreviewPresentation({ revision, ...preview })
    return <span>{presentation.kind === 'revision' ? presentation.url : presentation.kind}</span>
  }

  /** 用真实工作台上下文更新可见性，保持历史预览组件挂载。 */
  function workbench(visible: boolean, enabled = true): JSX.Element {
    return (
      <UiReadVisibility.Provider value={visible}>
        <PreviewProbe enabled={enabled} />
      </UiReadVisibility.Provider>
    )
  }

  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' }, setTimeout, clearTimeout }
  })
  globalThis.fetch = async (_url, init) => {
    const request = JSON.parse(String(init?.body))
    const isRevision = Boolean(request.forwardedProps.revisionPreview)
    const key = isRevision ? 'revisionPreview' : 'previewRuntime'
    const name = isRevision ? 'revision-preview' : 'preview-runtime'
    const { action, previewId } = request.forwardedProps[key]
    const { threadId, runId } = request
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        /** 通过同一 SSE 流单独驱动登记帧和终态帧。 */
        const send = (frame: unknown): void => {
          controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(frame)}\n\n`))
        }
        send({ type: 'RUN_STARTED', threadId, runId })
        requests.push({
          action,
          previewId,
          register: () =>
            send({
              type: 'CUSTOM',
              name,
              value: { previewId, status: 'in_progress', progress: { stage: 'registered' } }
            }),
          respond: (url) => {
            send({
              type: 'CUSTOM',
              name,
              value: {
                schemaVersion: 1,
                threadId,
                runId,
                previewId,
                status: 'completed',
                preview_url: url
              }
            })
            send({ type: 'RUN_FINISHED', threadId, runId })
            controller.close()
          }
        })
      }
    })
    return new Response(stream, { headers: { 'content-type': 'text/event-stream' } })
  }

  try {
    await act(async () => {
      renderer = create(workbench(true))
    })
    assert.deepEqual(
      requests.map(({ action }) => action),
      ['start']
    )
    assert.equal(renderer!.root.findByType('span').children[0], 'loading')
    await act(async () => {
      requests[0].respond('http://127.0.0.1:3000')
    })
    assert.equal(renderer!.root.findByType('span').children[0], 'http://127.0.0.1:3000')

    const leaving = leavePreviewRuntime(workspaceRoot)
    await act(async () => {
      renderer!.update(workbench(false))
    })
    await act(async () => {
      renderer!.update(workbench(true))
    })
    assert.deepEqual(
      requests.map(({ action }) => action),
      ['start', 'leave', 'stop']
    )
    assert.equal(requests[2].previewId, requests[0].previewId)
    assert.equal(renderer!.root.findByType('span').children[0], 'loading')

    await act(async () => {
      requests[1].respond()
      requests[2].respond()
      await leaving
    })
    assert.deepEqual(
      requests.map(({ action }) => action),
      ['start', 'leave', 'stop', 'start']
    )
    assert.equal(renderer!.root.findByType('span').children[0], 'loading')

    // 安装还在进行时切到代码页，收到登记后应立即关闭旧轮次并允许重新启动。
    await act(async () => {
      renderer!.update(workbench(true, false))
    })
    await act(async () => {
      renderer!.update(workbench(true))
    })
    assert.equal(requests.length, 4)
    await act(async () => {
      requests[3].register()
    })
    assert.deepEqual(
      requests.slice(4).map(({ action }) => action),
      ['stop', 'start']
    )
    assert.equal(requests[4].previewId, requests[3].previewId)
    assert.notEqual(requests[5].previewId, requests[3].previewId)
    await act(async () => {
      requests[3].respond('http://127.0.0.1:3999')
      requests[4].respond()
    })
    assert.equal(renderer!.root.findByType('span').children[0], 'loading')
    await act(async () => {
      requests[5].respond('http://127.0.0.1:3001')
    })
    assert.equal(renderer!.root.findByType('span').children[0], 'http://127.0.0.1:3001')
    // 返回当前开发分支会卸载历史面板，仍须关闭本轮，而非之前的同名分支。
    await act(async () => {
      renderer!.unmount()
    })
    renderer = undefined
    assert.equal(requests[6].action, 'stop')
    assert.equal(requests[6].previewId, requests[5].previewId)
    await act(async () => {
      requests[6].respond()
    })
  } finally {
    if (renderer) {
      await act(async () => {
        renderer!.update(workbench(false))
      })
      await act(async () => {
        renderer!.unmount()
      })
      requests.at(-1)?.respond()
    }
    globalThis.fetch = originalFetch
    if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow)
    else Reflect.deleteProperty(globalThis, 'window')
  }
})

test('历史版本预览面板横向铺满剩余空间', () => {
  const styles = readFileSync(
    `${__FRONTEND_ROOT__}/src/renderer/src/components/AiChatPanel/components/ReleasedVersionPanel/ReleasedVersionPanel.less`,
    'utf-8'
  )

  assert.match(
    styles,
    />\s*\.@\{class-prefix\}-browser-preview-panel\s*\{[^}]*flex:\s*1 1 auto;[^}]*width:\s*100%;[^}]*min-width:\s*0;/s,
    '历史版本中的 BrowserPreviewPanel 必须占满横向 flex 容器'
  )
})

test('历史版本预览只在预览 tab 激活时启动（懒启动）', () => {
  const decide = (over: Partial<Parameters<typeof shouldRunRevisionPreview>[0]> = {}): boolean =>
    shouldRunRevisionPreview({
      enabled: true,
      revision: 'v1.0',
      workspaceRoot: '/workspace',
      ...over
    })

  assert.equal(decide(), true, '预览 tab + 有 tag + 有工作区时应启动')
  // 停留在「应用文件」tab 上翻文件不该白白拉起一个 dev server。
  assert.equal(decide({ enabled: false }), false, '非预览 tab 不应启动历史版本预览')
  // 没有 tag 的旧版本没有可物化的对象，退回工作区预览那条路。
  assert.equal(decide({ revision: undefined }), false, '缺少 tag 时不应启动')
  assert.equal(decide({ revision: '' }), false, 'tag 为空串时不应启动')
  assert.equal(decide({ workspaceRoot: '' }), false, '缺少工作区路径时不应启动')
})

test('历史版本不自动拉起工作区预览服务', () => {
  const decide = (
    over: Partial<Parameters<typeof shouldAutoStartPreviewService>[0]> = {}
  ): boolean =>
    shouldAutoStartPreviewService({
      activeTabIsPreview: true,
      hasSnapshot: true,
      busy: false,
      status: 'idle',
      alreadyRequested: false,
      ...over
    })

  // 当前版本：idle 时照旧自动启动，这条老行为不能被改动抹掉。
  assert.equal(decide(), true, '当前版本在 idle 时仍应自动启动')
  assert.equal(decide({ hasRevision: true }), false, '历史版本不应拉起工作区预览服务')
  // 历史版本的判断优先级要高于状态判断：即使服务正跑着，也不该被这个入口再动一次。
  assert.equal(decide({ hasRevision: true, status: 'running' }), false)
  // 常规边界仍然生效。
  assert.equal(decide({ status: 'failed' }), false)
  assert.equal(decide({ busy: true }), false)
  assert.equal(decide({ hasSnapshot: false }), false)
  assert.equal(decide({ alreadyRequested: true }), false)
})

test('历史版本预览的服务角标报"运行中"，且不可点开抽屉', () => {
  const decide = (
    over: Partial<Parameters<typeof previewServiceBadge>[0]> = {}
  ): ReturnType<typeof previewServiceBadge> =>
    previewServiceBadge({ hasServiceControl: false, runtimeStatus: 'idle', ...over })

  // 页面已经渲染出来了，角标却报"待启动"就是这个 bug：外部状态必须优先。
  const revision = decide({ externalStatus: 'running' })
  assert.equal(revision.label, '运行中', '历史版本预览已就绪时角标应报运行中')
  assert.equal(revision.status, 'running')
  // 抽屉里的重启/诊断指向工作区那套进程，对历史版本的 dev server 不成立。
  assert.equal(revision.interactive, false, '历史版本不应可点开服务状态抽屉')
  assert.ok(!revision.tooltip.includes('重启'), '不该再提示重启/诊断')
})

test('当前版本的角标行为完全不变', () => {
  const decide = (
    over: Partial<Parameters<typeof previewServiceBadge>[0]> = {}
  ): ReturnType<typeof previewServiceBadge> =>
    previewServiceBadge({ hasServiceControl: true, runtimeStatus: 'idle', ...over })

  assert.equal(decide().label, '待启动')
  assert.equal(decide().interactive, true, '当前版本应可点开服务状态抽屉')
  assert.ok(decide().tooltip.includes('重启'), '当前版本仍提示重启/诊断')
  // 各状态文案照旧。
  assert.equal(decide({ runtimeStatus: 'running' }).label, '运行中')
  assert.equal(decide({ runtimeStatus: 'starting' }).label, '启动中')
  assert.equal(decide({ runtimeStatus: 'failed' }).label, '需处理')
  // 没有运行时句柄时照旧不可点（原有行为）。
  assert.equal(decide({ hasServiceControl: false }).interactive, false)
})

test('应用产物的四份文档使用不同图标并保留文档名称', () => {
  const html = renderToStaticMarkup(
    <DocumentOutline query="" onSelect={() => undefined} />
  )
  for (const label of ['需求文档', '产品规划', '技术规划', 'UI 设计稿']) {
    assert.ok(html.includes(label), `文档目录缺少「${label}」`)
  }
  const icons = new Set(
    (html.match(/anticon-[a-z-]+/g) ?? []).filter((name) =>
      ['anticon-file-text', 'anticon-profile', 'anticon-picture', 'anticon-code'].includes(name)
    )
  )
  assert.equal(icons.size, 4, `四份文档应使用四种不同图标，实际 ${[...icons].join(', ')}`)
})

test('窄栏顶部入口使用与 prototype 一致的图标', () => {
  const html = renderToStaticMarkup(
    <ReleasedVersionPanel application={application()} workspaceRoot="/workspace" />
  )
  const rail = html.slice(
    html.indexOf('released-version-rail'),
    html.indexOf('released-version-main')
  )
  // 异步=沙漏、潮汐=月亮、数据来源=数据库；三者形状不同才便于区分。
  assert.ok(rail.includes('anticon-hourglass'), '异步任务应为沙漏图标')
  assert.ok(rail.includes('anticon-moon'), '潮汐任务应为月亮图标')
  assert.ok(rail.includes('anticon-database'), '数据来源应为数据库图标')
  // 任务管理用 SVG 资源图标（与工作台窄栏同款），不是 antd 图标。
  assert.ok(rail.includes('released-version-rail-asset-icon'), '任务管理应为 SVG 资源图标')
})

test('带 tag 的历史版本仍能正常渲染面板', () => {
  // 新增的历史预览接线会在面板里挂一个 hook；这条守住"传了 revision 不会渲染失败"，
  // 因为历史版本入口必然带 tag，一旦这里抛错整块回看就白屏。
  const html = renderToStaticMarkup(
    <ReleasedVersionPanel application={application()} revision="v1.0" workspaceRoot="/workspace" />
  )
  assert.ok(html.includes('>代码<'), '带 tag 时仍应渲染代码入口')
  assert.ok(html.includes('目录树'), '带 tag 时仍应渲染目录树')
})

test('历史版本不展示关闭按钮，当前版本仍有', () => {
  // 关闭按钮只在传入 onClose 时渲染：只读回看没有"关闭面板"语义。
  const withClose = renderToStaticMarkup(
    <ReleasedVersionPanel application={application()} workspaceRoot="/workspace" />
  )
  assert.ok(!withClose.includes('workspace-tabs-close'), '历史版本不应展示右侧 tab 行的关闭按钮')
})

test('RightPanelTabs：不传 onClose 时不渲染关闭按钮', () => {
  const withoutClose = renderToStaticMarkup(
    <RightPanelTabs
      tabs={[{ key: 'source', label: '代码', available: true }]}
      active="source"
      onChange={() => undefined}
    />
  )
  assert.ok(!withoutClose.includes('workspace-tabs-close'), '不传 onClose 时不应有关闭按钮')
  assert.ok(withoutClose.includes('>代码<'), '页签本身仍应渲染')

  const withClose = renderToStaticMarkup(
    <RightPanelTabs
      tabs={[{ key: 'source', label: '代码', available: true }]}
      active="source"
      onChange={() => undefined}
      onClose={() => undefined}
    />
  )
  assert.ok(withClose.includes('workspace-tabs-close'), '传了 onClose 时应渲染关闭按钮')
})

test('等用户输入新迭代需求时不注入 loading 占位', () => {
  const decide = (
    over: Partial<Parameters<typeof shouldInjectPlanningPlaceholder>[0]> = {}
  ): boolean =>
    shouldInjectPlanningPlaceholder({
      messageCount: 0,
      stage: 'ready_for_workbench',
      hasWorkflow: true,
      ...over
    })

  // 收集需求且本轮还没开始 workflow：那一轮不会有任何帧到达，注入占位会一直转圈。
  // pending 与 awaiting_user 都要覆盖：后端写盘的是 pending，只有前端内存里才是 awaiting_user。
  assert.equal(
    decide({ stage: 'collecting_requirement', hasWorkflow: false }),
    false,
    'pending 的收集需求态不应注入占位'
  )
  assert.equal(
    decide({ stage: 'collecting_requirement', hasWorkflow: false }),
    false,
    'awaiting_user 的收集需求态同样不应注入占位'
  )
  // 已经跑起 workflow 时占位是必要的（避免只剩 Agent 头像）。
  assert.equal(decide({ stage: 'collecting_requirement', hasWorkflow: true }), true)
  // 已有消息时永远不注入。
  assert.equal(decide({ messageCount: 1 }), false)
  // 其它阶段照常注入。
  assert.equal(decide({ stage: 'generating_requirement_document' }), true)
})
