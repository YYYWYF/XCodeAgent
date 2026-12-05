import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'
import { useEffect, useState, type ReactElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { feedback } from './applicationConfigUiFixture'
import SettingsPage from '../src/renderer/src/components/SettingsPage/SettingsPage'
import { useApplicationConfigRefresh } from '../src/renderer/src/pages/useApplicationConfigRefresh'
import { APPLICATION_CONFIG_REFRESHED_EVENT, applyConfigChanges, useConfigSubmitting } from '../src/renderer/src/service/applicationConfigOperation'
import { branchIterationScope, currentBranch } from '../src/renderer/src/service/applicationBranches'
import { planningWorkflowScope } from '../src/renderer/src/service/applicationPlanningWorkflowState'
import { WorkbenchPhaseProvider } from '../src/renderer/src/context/WorkbenchPhaseContext'
import type { ApplicationConfig, ApplicationSchemaConfig, ApplicationDraft } from '../src/renderer/src/typings'
import { initialApplicationDraft } from '../src/renderer/src/components/Welcome/constants'
import { buildApplicationSchema } from '../src/renderer/src/components/Welcome/utils'

/** 创建磁盘和运行时字段明确分离的当前工作台。 */
function application(): ApplicationConfig {
  return { ...buildApplicationSchema(structuredClone(initialApplicationDraft) as ApplicationDraft),
    id: 'refresh-test', name: '原名称', appName: '原名称', workspaceRoot: '/tmp/config-refresh',
    planningThreadId: 'planning-original', branchName: 'v1_0',
    branches: [{ name: 'v1_0', createdAt: 1, lifecycle: { application: { id: 'refresh-test', name: '原名称' }, revision: 1, updatedAt: '', activeExecutions: {} } }],
    pages: ['运行页面'], defaultPage: '运行页面' }
}

/** 与工作台生产代码采用相同的分支和规划作用域计算，监视配置刷新是否改变挂载身份。 */
function providerKey(app: ApplicationConfig): string {
  return branchIterationScope(currentBranch(app)?.name || app.id, planningWorkflowScope(undefined, app.planningThreadId))
}

/** 使用标准 AG-UI 生命周期模拟后端，不替换配置提交函数。 */
function response(failed: boolean): Response {
  const value = { schemaVersion: 1, status: failed ? 'failed' : 'completed',
    ...(failed ? { error: { message: '工程参数写入失败：frontend/.env' } } : { operation: { changedFiles: ['frontend/.env'], installedCapabilities: ['login'] } }) }
  const events = [{ type: 'RUN_STARTED', threadId: 'config', runId: 'config' },
    { type: 'CUSTOM', name: 'application-config', value },
    { type: 'STATE_SNAPSHOT', snapshot: { applicationConfigOperation: value } },
    { type: 'RUN_FINISHED', threadId: 'config', runId: 'config' }]
  return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), { headers: { 'Content-Type': 'text/event-stream' } })
}

type Server = { disk: ApplicationSchemaConfig; reads: number; writes: number; requests: number; failApply: boolean; failRead: boolean; holdRead?: () => Promise<ApplicationSchemaConfig>; events: CustomEvent[] }
/** 仅模拟浏览器事件、Electron IPC 与网络边界，保存、通知、监听和 Provider 都执行生产代码。 */
async function withEnvironment(run: (server: Server) => Promise<void>): Promise<void> {
  const originalWindow = globalThis.window, originalFetch = globalThis.fetch
  const storage = new Map<string, string>()
  const localStorage = { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, value: string) => { storage.set(key, value) }, removeItem: (key: string) => { storage.delete(key) } }
  const events = new EventTarget()
  const server: Server = { disk: { ...application(), appName: '磁盘最新名称', branches: [], branchName: 'disk-branch', configRevision: 9 }, reads: 0, writes: 0, requests: 0, failApply: false, failRead: false, events: [] }
  feedback.success.length = feedback.errors.length = feedback.modal.length = feedback.fills.length = 0
  feedback.values = { ...structuredClone(initialApplicationDraft), appName: '磁盘最新名称' }
  Object.assign(globalThis, { window: { localStorage, dispatchEvent: (event: Event) => {
    if (event.type === APPLICATION_CONFIG_REFRESHED_EVENT) server.events.push(event as CustomEvent)
    return events.dispatchEvent(event)
  }, addEventListener: events.addEventListener.bind(events), removeEventListener: events.removeEventListener.bind(events),
  devAgentStudio: { agentBaseUrl: 'https://config.test', applications: { load: async () => ({ applications: [] }), save: async () => ({}) }, workspace: {
    readApplication: async () => { server.reads++; if (server.failRead) throw new Error('read failed'); return { application: server.holdRead ? await server.holdRead() : server.disk } },
    writeApplication: async ({ application: submitted }: { application: ApplicationSchemaConfig }) => { server.writes++; server.disk = { ...server.disk, datasource: submitted.datasource }; return { application: server.disk } }
  } } }, fetch: async () => { server.requests++; return response(server.failApply) } })
  try { await run(server) } finally { Object.assign(globalThis, { window: originalWindow, fetch: originalFetch }) }
}

/** 清空一次事件和异步读盘引发的 React 更新，不依赖延时重开抽屉。 */
async function flush(): Promise<void> { await act(async () => { await Promise.resolve() }) }

/** 模拟工作台持有配置及 Provider，保留真实 SettingsPage 的挂载和关闭行为。 */
async function mountWorkbench() {
  const initial = application()
  let latest = initial, mounts = 0, unmounts = 0, updates = 0, closes = 0
  let changeApplication!: (app: ApplicationConfig) => void
  const busy: boolean[][] = [[], []]
  /** 两个入口分别订阅同一个生产提交状态。 */
  function SubmitProbe({ index }: { index: number }): null { busy[index].push(useConfigSubmitting(initial.workspaceRoot)); return null }
  /** 记录抽屉子树的生命周期及运行时对话/预览状态。 */
  function Drawer({ app }: { app: ApplicationConfig }): ReactElement {
    const [open, setOpen] = useState(true)
    const [conversation] = useState('原会话')
    const [layout] = useState('split')
    useEffect(() => { mounts++; return () => { unmounts++ } }, [])
    return <section data-conversation={conversation} data-layout={layout}>
      {open ? <SettingsPage application={app} onClose={() => { closes++; setOpen(false) }} /> : null}
      <SubmitProbe index={0} /><SubmitProbe index={1} />
    </section>
  }
  /** 保持生产 Hook 的 setState 为唯一配置更新入口。 */
  function Workbench(): ReactElement {
    const [app, setApp] = useState(initial)
    latest = app
    changeApplication = setApp
    useEffect(() => { updates++ }, [app])
    useApplicationConfigRefresh(initial.workspaceRoot, setApp)
    return <WorkbenchPhaseProvider key={providerKey(app)} applicationId={app.id} versionId={currentBranch(app)?.name || app.id} planningThreadId={app.planningThreadId} lifecycle={currentBranch(app)?.lifecycle}>
      <Drawer app={app} />
    </WorkbenchPhaseProvider>
  }
  let root!: ReactTestRenderer
  await act(async () => { root = create(<Workbench />) })
  return { root, initial, latest: () => latest, mounts: () => mounts, unmounts: () => unmounts, updates: () => updates, closes: () => closes, changeApplication, busy }
}

test('设置保存只广播一次，由消费者读盘更新设置字段，空磁盘分支不卸载抽屉，且只提示一次', async () => {
  await withEnvironment(async (server) => {
    const harness = await mountWorkbench()
    try {
      const beforeKey = providerKey(harness.latest())
      const save = harness.root.root.findAllByType('button').find((button) => button.children.includes('保存设置'))!
      await act(async () => { await save.props.onClick() })
      await flush()
      assert.equal(server.requests, 1)
      assert.equal(server.events.length, 1)
      assert.deepEqual(server.events[0].detail, { workspaceRoot: harness.initial.workspaceRoot })
      assert.equal(server.writes, 1)
      assert.ok(server.reads > 0)
      assert.equal(harness.updates(), 2, '只有消费者完成一次应用状态更新')
      const after = harness.latest()
      for (const field of ['appName', 'appIcon', 'repoUrl', 'theme', 'auth', 'authorization', 'datasource', 'managedDatabase', 'configRevision'] as const) assert.deepEqual(after[field], server.disk[field])
      assert.equal(after.name, server.disk.appName)
      assert.equal(after.branches, harness.initial.branches)
      assert.equal(after.branchName, harness.initial.branchName)
      assert.equal(after.planningThreadId, harness.initial.planningThreadId)
      assert.equal(after.pages, harness.initial.pages)
      assert.equal(providerKey(after), beforeKey)
      assert.equal(harness.mounts(), 1)
      assert.equal(harness.unmounts(), 0)
      assert.equal(harness.closes(), 0)
      assert.equal(harness.root.root.findAllByType(SettingsPage).length, 1)
      assert.deepEqual(feedback.success, [{ content: '保存成功', duration: 3 }])
      assert.equal(feedback.modal.length, 0)
      assert.equal(feedback.fills.length, 1)
      assert.equal(harness.root.root.findAllByProps({ role: 'alert' }).length, 1)
      assert.ok(harness.busy.every((values) => values.includes(true) && values.at(-1) === false))
    } finally { await act(async () => harness.root.unmount()) }
  })
})

test('失败保留抽屉和表单，不广播、不提示成功，两个入口的提交状态均释放', async () => {
  await withEnvironment(async (server) => {
    server.failApply = true
    const harness = await mountWorkbench()
    try {
      const save = harness.root.root.findAllByType('button').find((button) => button.children.includes('保存设置'))!
      await act(async () => { await save.props.onClick() })
      assert.equal(server.events.length, 0)
      assert.equal(server.reads, 0)
      assert.equal(feedback.success.length, 0)
      assert.match(String(feedback.errors[0]), /工程参数写入失败/)
      assert.equal(feedback.fills.length, 0)
      assert.equal(harness.unmounts(), 0)
      assert.equal(harness.closes(), 0)
      assert.equal(harness.root.root.findAllByType(SettingsPage).length, 1)
      assert.ok(harness.busy.every((values) => values.at(-1) === false))
    } finally { await act(async () => harness.root.unmount()) }
  })
})

test('通知只信任工作区身份并主动读盘，忽略伪造快照和其它工作区，失败提示及卸载保护有效', async () => {
  await withEnvironment(async (server) => {
    const harness = await mountWorkbench()
    try {
      window.dispatchEvent(new CustomEvent(APPLICATION_CONFIG_REFRESHED_EVENT, { detail: { workspaceRoot: '/other', application: { appName: '伪造名称' } } }))
      await flush()
      assert.equal(server.reads, 0)
      window.dispatchEvent(new CustomEvent(APPLICATION_CONFIG_REFRESHED_EVENT, { detail: { workspaceRoot: harness.initial.workspaceRoot, application: { appName: '伪造名称', branches: [] } } }))
      await flush()
      assert.equal(server.reads, 1)
      assert.equal(harness.latest().appName, '磁盘最新名称')
      server.failRead = true
      window.dispatchEvent(new CustomEvent(APPLICATION_CONFIG_REFRESHED_EVENT, { detail: { workspaceRoot: harness.initial.workspaceRoot } }))
      await flush()
      assert.equal(feedback.errors.length, 1)
      server.failRead = false
      let release!: (schema: ApplicationSchemaConfig) => void
      server.holdRead = () => new Promise((resolve) => { release = resolve })
      window.dispatchEvent(new CustomEvent(APPLICATION_CONFIG_REFRESHED_EVENT, { detail: { workspaceRoot: harness.initial.workspaceRoot } }))
      await act(async () => harness.root.unmount())
      release({ ...server.disk, appName: '卸载后迟到' })
      await flush()
      assert.equal(harness.latest().appName, '磁盘最新名称')
      assert.equal(feedback.errors.length, 1)
    } finally { await act(async () => harness.root.unmount()) }
  })
})

test('AI 共用提交服务后消费者继续更新配置；原业务续跑代码保持不变', async () => {
  await withEnvironment(async (server) => {
    const harness = await mountWorkbench()
    try {
      let continued = false
      await act(async () => { await applyConfigChanges(harness.initial.workspaceRoot, { appName: 'AI修改' }); continued = true })
      await flush()
      assert.equal(continued, true)
      assert.equal(server.requests, 1)
      assert.equal(server.events.length, 1)
      assert.equal(harness.latest().name, server.disk.appName)
      assert.equal(harness.unmounts(), 0)
      const source = readFileSync(path.resolve('src/renderer/src/components/AiChatPanel/hooks/useWorkflowConversation.ts'), 'utf8')
      assert.match(source, /await applyConfigChanges\(application.workspaceRoot, configPrerequisite.changes\)/)
      assert.match(source, /conversationConfigDecision: 'applied'/)
    } finally { await act(async () => harness.root.unmount()) }
  })
})

test('真正切换分支或规划线程仍改变 Provider 身份，配置修复不掩盖业务重挂载', async () => {
  await withEnvironment(async () => {
    const harness = await mountWorkbench()
    try {
      await act(async () => harness.changeApplication({ ...harness.latest(), planningThreadId: 'new-iteration' }))
      assert.equal(harness.mounts(), 2)
      await act(async () => harness.changeApplication({ ...harness.latest(), branchName: 'v1_1', branches: [{ ...harness.initial.branches![0], name: 'v1_1' }] }))
      assert.equal(harness.mounts(), 3)
    } finally { await act(async () => harness.root.unmount()) }
  })
})
