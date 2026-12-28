import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { macNotificationExecutable } from '../scripts/macNotificationIcon'
import { setupDesktopNotificationIpc } from '../src/main/desktopNotification'
import {
  TASK_NOTIFICATION,
  type NotificationDestination,
  type TaskNotification
} from '../src/shared/desktopNotification'
import {
  workflowNotifications,
  notifyTask,
  notifyWorkflow
} from '../src/renderer/src/service/desktopNotification'
import { UiReadVisibility } from '../src/renderer/src/hooks/uiReadVisibility'
import {
  designBatchIds,
  designBatchResult
} from '../src/renderer/src/service/designGenerationNotification'
import { readWorkflowPayload } from '../src/renderer/src/service/agUiAgent'
import {
  NotificationNavigation,
  useNotificationDestination,
  useNotificationNavigation,
  useNotificationView
} from '../src/renderer/src/hooks/useNotificationNavigation'
import type { ApplicationConfig, WorkflowEvent } from '../src/renderer/src/typings'
import { installRendererDom } from './rendererDomHarness'

const application = {
  id: 'app',
  workspaceRoot: 'F:/测试 项目',
  appName: '订单管理'
} as ApplicationConfig
type Phase = NotificationDestination['phase']

/** 使用真实公开投影的 summary/state 分离形状，复用 AG-UI 客户端解析。 */
function results(
  phase: Phase,
  node: string,
  mode?: string,
  status = 'requires_user_input',
  state = {},
  events: WorkflowEvent[] = [],
  unitTestDecision?: 'run' | 'skip'
): TaskNotification[] {
  const workflow = readWorkflowPayload({
    runId: 'current',
    threadId: 'execution',
    events,
    summary: { status, phase: node },
    state: { clarification: { mode }, ...state }
  })!
  return workflowNotifications(
    { application, phase, sessionId: 'session', threadId: 'visible', unitTestDecision },
    workflow
  )
}

test('各阶段只在正确的确认节点和正式终态通知，定位可见会话', () => {
  for (const [phase, node, mode, event] of [
    ['product', 'requirement_document_review', 'requirement_document_confirmation', 'requirements'],
    ['planning', 'technical_planning_review', 'technical_plan_confirmation', 'plan-ready'],
    ['test', 'integration_test', 'frontend_performance_confirmation', 'performance-choice'],
    ['review', 'acceptance_phase_confirmation', 'acceptance_phase_confirmation', 'review'],
    ['acceptance', 'acceptance', 'page_acceptance', 'preview']
  ] as const) {
    const [item] = results(phase, node, mode)
    assert.equal(item.event, event)
    assert.equal(item.destination.phase, phase)
    assert.equal(item.destination.threadId, 'visible')
    assert.equal(item.destination.sessionId, 'session')
    assert.ok(item.body.includes('订单管理'))
    assert.deepEqual(results(phase, node, mode, 'running'), [])
    assert.deepEqual(results(phase, node, 'ask_user_question'), [])
  }
  assert.equal(results('acceptance', 'completed', undefined, 'completed')[0].event, 'accepted')
  assert.deepEqual(
    results('planning', 'technical_planning', undefined, 'completed', {
      technicalPlanConfirmed: true,
      application_planning_confirmation: {
        confirmedAt: 'now',
        artifacts: { technicalPlan: { markdown: { sha256: 'x' }, json: { sha256: 'y' } } }
      }
    }),
    []
  )
  assert.deepEqual(results('planning', 'template_reconcile', undefined, 'completed'), [])
  assert.deepEqual(results('planning', 'template_preparation', undefined, 'completed'), [])
  assert.deepEqual(results('product', 'ui_confirmation', 'ui_design_confirmation'), [])
  assert.deepEqual(
    results('product', 'planning_stage_entry', 'planning_stage_entry_confirmation'),
    []
  )
  assert.deepEqual(results('test', 'review_phase_confirmation', 'review_phase_confirmation'), [])
  assert.deepEqual(results('test', 'launch_project', 'frontend_performance_confirmation'), [])
  assert.deepEqual(results('review', 'code_review', 'code_review_repair_confirmation'), [])
  assert.deepEqual(results('development', 'conversation', undefined, 'failed'), [])
})

test('阶段终态失败与计划生成异常会提醒，停止和暂停不会误报', () => {
  for (const phase of ['product', 'planning', 'test', 'review', 'acceptance'] as const) {
    assert.equal(results(phase, 'failed', undefined, 'failed')[0].event, 'failed')
    for (const status of ['stopped', 'cancelled', 'running'])
      assert.deepEqual(results(phase, 'failed', undefined, status), [])
  }
  assert.equal(
    results('planning', 'technical_planning', 'technical_plan_generation_error')[0].event,
    'failed'
  )
  assert.deepEqual(
    results('development', 'build', undefined, 'failed', { buildSummary: { status: 'paused' } }),
    []
  )
})

/** 按后端的单次执行事件记录构造节点结果。 */
function completed(nodeName: string, status = 'completed'): WorkflowEvent {
  return { type: 'workflow.node.completed', nodeName, runId: 'current', status }
}

test('生成任务仅在新任务计划待确认时提醒，确认后继续开发只报代码开发结果', () => {
  const scope = { buildExecutionScope: { type: 'page', targetId: 'detail' } }
  const [plan] = results(
    'development',
    'prepare_build_tasks',
    'build_task_plan_confirmation',
    'requires_user_input',
    scope
  )
  assert.equal(plan.title, '生成任务已完成')
  assert.deepEqual(plan.destination.artifact, { type: 'page', pageId: 'detail' })
  assert.deepEqual(results('development', 'prepare_build_tasks', 'ask_user_question'), [])
  const blocked = results(
    'development',
    'prepare_build_tasks',
    'build_task_plan_confirmation',
    'requires_user_input',
    {
      clarification: {
        mode: 'build_task_plan_confirmation',
        actionValues: ['regenerate', 'abandon'],
        errors: ['任务来源缺失']
      }
    }
  )
  assert.equal(blocked[0].title, '生成任务失败')
  assert.deepEqual(
    results(
      'development',
      'prepare_build_tasks',
      'build_task_plan_confirmation',
      'requires_user_input',
      { clarification: { mode: 'build_task_plan_confirmation', errors: ['旧计划已过期'] } }
    ),
    []
  )
  const items = results(
    'development',
    'feature_verification',
    'feature_verification_confirmation',
    'requires_user_input',
    scope,
    [
      completed('prepare_build_tasks'),
      completed('build'),
      completed('feature_verification', 'requires_user_input')
    ]
  )
  assert.deepEqual(
    items.map((item) => item.title),
    ['代码开发已完成']
  )
  assert.deepEqual(
    results(
      'development',
      'unit_test',
      'unit_test_confirmation',
      'requires_user_input',
      { buildSummary: { status: 'completed' } },
      [completed('unit_test', 'requires_user_input')]
    ),
    []
  )
})

test('开发失败按本轮业务节点归属，保留接口定位，忽略开发完成、生命周期快照和用户停止', () => {
  const scope = {
    buildExecutionScope: { type: 'endpoint', apiContractId: 'contract', targetId: 'api' }
  }
  for (const [node, title] of Object.entries({
    prepare_build_tasks: '生成任务失败',
    inspect_workspace: '生成任务失败',
    build: '代码开发失败',
    unit_test: '单元测试失败',
    unit_test_repair: '单元测试失败'
  })) {
    const events = [completed(node, 'failed'), completed('handle_failure', 'failed')]
    const items = results('development', 'failed', undefined, 'failed', scope, events)
    assert.deepEqual(
      items.map((item) => item.title),
      [title]
    )
    assert.deepEqual(items[0].destination.artifact, {
      type: 'endpoint',
      apiContractId: 'contract',
      endpointId: 'api'
    })
    assert.deepEqual(results('development', node, undefined, 'stopped', scope, events), [])
    assert.deepEqual(results('development', node, undefined, 'cancelled', scope, events), [])
  }
  const state = {
    lifecycle: {
      testEntryGate: { allowed: true },
      developmentArtifacts: {
        pages: { detail: { initialDevelopmentStatus: 'completed', lastCompletedRunId: 'current' } }
      }
    },
    unitTestGatePassed: true,
    buildSummary: { status: 'completed' }
  }
  assert.deepEqual(
    results(
      'development',
      'test_phase_confirmation',
      'test_phase_confirmation',
      'requires_user_input',
      state,
      [
        { ...completed('build'), runId: 'old' },
        completed('test_phase_confirmation', 'requires_user_input')
      ]
    ),
    []
  )
  assert.deepEqual(results('development', 'finalize_project', undefined, 'completed', state), [])
  assert.deepEqual(results('development', 'feature_verification', undefined, 'failed'), [])
})

test('单测只报最终结果，跳过与修复过程不提醒，同一轮代码开发和单测可分别提醒', () => {
  const events = [
    completed('unit_test', 'failed'),
    completed('unit_test_repair'),
    completed('unit_test'),
    completed('test_phase_confirmation', 'requires_user_input')
  ]
  const gate = 'test_phase_confirmation'
  const status = 'requires_user_input'
  assert.deepEqual(
    results('development', gate, gate, status, {}, events, 'run').map((item) => item.title),
    ['单元测试已完成']
  )
  assert.deepEqual(results('development', gate, gate, status, {}, events, 'skip'), [])
  assert.deepEqual(
    results('development', gate, gate, status, { unitTestResults: [{ skipped: true }] }, events),
    []
  )
  assert.deepEqual(
    results('development', 'unit_test_repair', undefined, 'in_progress', {}, events.slice(0, 2)),
    []
  )
  assert.deepEqual(
    results('development', gate, gate, status, {}, [completed('build'), ...events], 'run').map(
      (item) => item.event
    ),
    ['build', 'unit-test']
  )
})

test('UI 生成按提交的目标跟踪，快速完成、多页调整可提醒，刷新和首次空骨架不提醒', () => {
  const pages = [
    { pageId: 'a', status: 'confirmed' },
    { pageId: 'b', status: 'pending' }
  ]
  assert.deepEqual([...designBatchIds(pages)], [])
  const progress = {
    type: 'workflow.node.progress',
    nodeName: 'ui_confirmation',
    data: { detail: { pageId: 'a' } }
  }
  assert.deepEqual(
    [
      ...designBatchIds(
        pages,
        { action: 'adjust_pages', pageIds: [] },
        {
          runId: 'current',
          events: [
            { ...progress, runId: 'old', data: { detail: { pageId: 'b' } } },
            progress,
            progress
          ]
        }
      )
    ],
    ['a']
  )
  assert.deepEqual([...designBatchIds(pages, { action: 'select_template', pageId: 'a' })], ['a'])
  assert.deepEqual(
    [...designBatchIds(pages, { action: 'adjust_pages', pageIds: ['a', 'b'] })],
    ['a', 'b']
  )
  assert.deepEqual(
    [
      ...designBatchIds(pages, {
        action: 'multi',
        actions: [
          { action: 'regenerate', pageId: 'a' },
          { action: 'select_template', pageId: 'b' }
        ]
      })
    ],
    ['a', 'b']
  )
  assert.deepEqual(
    [...designBatchIds([{ pageId: 'a', status: 'queued' }], { action: 'refresh' })],
    []
  )
})

test('UI 只跟进已提交批次，部分页面在途或停止不会误报成功', () => {
  const ids = new Set(['a', 'b'])
  const initial = [
    { pageId: 'old', status: 'generation_failed' },
    { pageId: 'a', status: 'confirmed' }
  ]
  for (const [status, result] of Object.entries({
    queued: 'waiting',
    generating: 'waiting',
    cancelled: 'cancelled',
    confirmed: 'done',
    generation_failed: 'failed'
  })) {
    assert.equal(designBatchResult(ids, [...initial, { pageId: 'b', status }]), result)
  }
})

test('发送时读取用户当前阶段，跨阶段、跨应用、同 ID 不同目录和首页不屏蔽', async () => {
  const restore = installRendererDom()
  const matches: boolean[] = []
  let mounted: ReactTestRenderer | undefined
  window.devAgentStudio = {
    desktopNotification: {
      /** 同时覆盖任务直发与工作流事件的 IPC 参数。 */
      show: (_task: TaskNotification, same: boolean) => matches.push(same)
    }
  } as unknown as typeof window.devAgentStudio
  /** 模拟工作台手动切换阶段，首页保留挂载但不可见。 */
  function View({ app, phase }: { app: ApplicationConfig; phase: Phase }): null {
    useNotificationView(app, phase)
    return null
  }
  /** 每次切换界面后，同一任务仍归属原应用的计划阶段。 */
  async function visit(app: ApplicationConfig, phase: Phase, visible = true): Promise<void> {
    const view = (
      <UiReadVisibility.Provider value={visible}>
        <View app={app} phase={phase} />
      </UiReadVisibility.Provider>
    )
    await act(async () => {
      if (mounted) mounted.update(view)
      else mounted = create(view)
    })
    notifyWorkflow(
      { application, phase: 'planning' },
      readWorkflowPayload({
        runId: 'plan',
        threadId: 'thread',
        events: [],
        summary: { status: 'requires_user_input', phase: 'technical_planning_review' },
        state: { clarification: { mode: 'technical_plan_confirmation' } }
      })
    )
  }
  try {
    await visit({ ...application, workspaceRoot: 'f:\\测试 项目\\' }, 'planning')
    notifyTask({ application, phase: 'planning', runId: 'manual' }, 'failed', '失败', '详情')
    await visit(application, 'development')
    await visit({ ...application, id: 'other' }, 'planning')
    await visit({ ...application, workspaceRoot: 'F:/另一份' }, 'planning')
    await visit(application, 'planning')
    await visit(application, 'planning', false)
    await visit(application, 'planning')
    await act(async () => {
      mounted?.unmount()
    })
    notifyTask({ application, phase: 'planning', runId: 'left' }, 'failed', '失败', '详情')
    assert.deepEqual(matches, [true, true, false, false, false, true, false, true, false])
  } finally {
    await act(async () => {
      mounted?.unmount()
    })
    restore()
  }
})

test('Windows 启动和 macOS 正式构建不切换 Electron', () => {
  assert.equal(macNotificationExecutable('serve', 'win32', ''), undefined)
  assert.equal(macNotificationExecutable('build', 'darwin', ''), undefined)
})

test('Mac 源码通知使用 Studio 图标，保留原始 Electron，图标更新时刷新副本', (t) => {
  const root = mkdtempSync(join(tmpdir(), 'Studio 通知 '))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const source = join(root, 'node_modules/electron/dist/Electron.app/Contents')
  const icon = join(root, 'build/icon.icns')
  mkdirSync(join(source, 'MacOS'), { recursive: true })
  mkdirSync(join(source, 'Resources'))
  mkdirSync(join(root, 'build'))
  writeFileSync(join(source, 'MacOS/Electron'), 'binary')
  writeFileSync(join(source, 'Info.plist'), 'plist')
  writeFileSync(join(source, 'Resources/electron.icns'), 'original')
  writeFileSync(icon, 'studio')

  const calls: string[][] = []
  /** 仅模拟 macOS 系统命令，实际执行复制和缓存逻辑。 */
  function prepare(): string {
    const path = macNotificationExecutable('serve', 'darwin', root, (file, args) => {
      calls.push([file, ...args])
    })
    assert.ok(path)
    return path
  }
  const first = prepare()
  assert.ok(first.endsWith(join('Electron.app', 'Contents', 'MacOS', 'Electron')))
  assert.equal(readFileSync(join(first, '../../Resources/electron.icns'), 'utf8'), 'studio')
  assert.equal(readFileSync(join(source, 'Resources/electron.icns'), 'utf8'), 'original')
  assert.equal(prepare(), first)
  assert.deepEqual(
    calls.map((call) => call.slice(0, -1)),
    [
      [
        '/usr/bin/plutil',
        '-replace',
        'CFBundleIdentifier',
        '-string',
        'com.devagentstudio.app.dev'
      ],
      ['/usr/bin/codesign', '--force', '--sign', '-'],
      ['/usr/bin/codesign', '--verify']
    ]
  )
  writeFileSync(icon, 'changed')
  const updated = prepare()
  assert.notEqual(updated, first)
  assert.equal(readFileSync(join(updated, '../../Resources/electron.icns'), 'utf8'), 'changed')
})

test('其他平台不注册任务通知', () => {
  const ipc = new EventEmitter()
  setupDesktopNotificationIpc(
    ipc as never,
    class {} as never,
    () => null,
    async () => {},
    {
      platform: 'linux',
      icon: '',
      app: { isHidden: () => false, show: () => {} }
    }
  )
  assert.equal(ipc.listenerCount(TASK_NOTIFICATION.show), 0)
})

for (const platform of ['win32', 'darwin'] as const) {
  test(`${platform} 仅在前台且正在查看目标应用的目标阶段时静默`, () => {
    const ipc = new EventEmitter()
    const sender = {}
    let visible = true
    let focused = true
    let minimized = false
    let shown = 0
    const owner = {
      webContents: sender,
      isDestroyed: () => false,
      isVisible: () => visible,
      isFocused: () => focused,
      isMinimized: () => minimized
    }
    class Toast extends EventEmitter {
      /** Windows 使用显式图标，macOS 由系统展示应用图标。 */
      constructor(options: { icon?: string }) {
        super()
        assert.equal(options.icon, platform === 'win32' ? 'studio.png' : undefined)
      }
      /** 模拟系统支持本机通知。 */
      static isSupported(): boolean {
        return true
      }
      /** 记录主进程实际展示次数。 */
      show(): void {
        shown++
      }
    }
    setupDesktopNotificationIpc(
      ipc as never,
      Toast as never,
      () => owner as never,
      async () => {},
      {
        platform,
        icon: 'studio.png',
        app: {
          /** Windows 上不可调用 macOS 专用接口。 */
          isHidden: () => {
            assert.equal(platform, 'darwin')
            return false
          },
          show: () => {}
        }
      }
    )
    const [task] = results('planning', 'technical_planning_review', 'technical_plan_confirmation')
    /** 每次使用独立执行身份，排除既有去重逻辑的影响。 */
    function send(runId: string, same: boolean): void {
      ipc.emit(TASK_NOTIFICATION.show, { sender }, { ...task, runId }, same)
    }
    send('same', true)
    assert.equal(shown, 0)
    send('different', false)
    focused = false
    send('background', true)
    focused = true
    minimized = true
    send('minimized', true)
    minimized = false
    visible = false
    send('tray', true)
    assert.equal(shown, 4)
  })

  test(`${platform} 去重并唤醒所属窗口，不接受其他窗口请求或向销毁的窗口投递`, async () => {
    const ipc = new EventEmitter()
    const shown: EventEmitter[] = []
    const received: unknown[] = []
    let hidden = platform === 'darwin'
    let visible = hidden
    let loggedIn = true
    let destroyed = false
    const sender = { send: (...args: unknown[]) => received.push(args) }
    const owner = {
      webContents: sender,
      isDestroyed: () => destroyed,
      isVisible: () => visible,
      isFocused: () => true,
      isMinimized: () => false
    }
    class Toast extends EventEmitter {
      /** 模拟系统原生接口可用。 */
      static isSupported(): boolean {
        return true
      }
      /** 记录真正展示的通知。 */
      show(): void {
        shown.push(this)
      }
    }
    setupDesktopNotificationIpc(
      ipc as never,
      Toast as never,
      () => owner as never,
      async () => {
        visible = loggedIn
      },
      {
        platform,
        icon: 'studio.png',
        app: {
          isHidden: () => hidden,
          /** 模拟用户点击通知解除 ⌘H 隐藏。 */
          show: () => {
            hidden = false
          }
        }
      }
    )
    const [task] = results('acceptance', 'completed', undefined, 'completed')
    if (platform === 'darwin') task.destination.workspaceRoot = '/Users/dev/测试 项目'
    ipc.emit(TASK_NOTIFICATION.show, { sender: {} }, task)
    assert.equal(shown.length, 0)
    // Mac 隐藏整个应用时即使窗口仍报告可见且聚焦，也应提醒。
    for (const runId of ['current', 'current', 'new', 'expired'])
      ipc.emit(TASK_NOTIFICATION.show, { sender }, { ...task, runId }, true)
    assert.equal(shown.length, 3)
    assert.equal(hidden, platform === 'darwin')
    shown[0].emit('click')
    await Promise.resolve()
    assert.equal(hidden, false)
    assert.deepEqual(received, [[TASK_NOTIFICATION.open, task.destination]])
    loggedIn = false
    shown[2].emit('click')
    await Promise.resolve()
    assert.equal(received.length, 1)
    loggedIn = true
    destroyed = true
    shown[1].emit('click')
    await Promise.resolve()
    assert.equal(received.length, 1)
  })
}

test('从另一应用点击通知，先通过离开检查，再定位正确的项目目录及阶段', async () => {
  const restore = installRendererDom()
  let click: ((target: NotificationDestination) => void) | undefined
  const other = { ...application, id: 'other', workspaceRoot: 'F:/other' }
  let active = other
  let mounted: ReactTestRenderer | undefined
  const opened: NotificationDestination[] = []
  let leaveChecks = 0
  Object.defineProperty(window, 'localStorage', { value: { setItem: () => {} } })
  window.devAgentStudio = {
    applications: {
      /** 同 ID 的复制目录排在第一项，不得误选。 */
      load: async () => ({
        applications: ['F:/copy', application.workspaceRoot].map((workspaceRoot) => ({
          id: application.id,
          name: '订单管理',
          workspaceRoot,
          lastOpenedAt: 1
        }))
      })
    },
    workspace: { readApplication: async () => ({ application: { appName: '订单管理' } }) },
    desktopNotification: {
      /** 接收主进程发回的点击目标。 */
      onOpen: (listener: typeof click) => {
        click = listener
        return () => {
          click = undefined
        }
      }
    }
  } as unknown as typeof window.devAgentStudio
  /** 工作台只在目标应用切换完成后接收导航。 */
  function Workbench(): null {
    useNotificationDestination(true, (target) => opened.push(target))
    return null
  }
  /** 模拟应用入口的工作区切换与离开确认。 */
  function Entry(): JSX.Element {
    const pending = useNotificationNavigation(
      active,
      true,
      () => {},
      async (app) => {
        active = app
      },
      async (proceed) => {
        leaveChecks++
        proceed()
      }
    )
    return (
      <NotificationNavigation.Provider value={pending}>
        <Workbench />
      </NotificationNavigation.Provider>
    )
  }
  try {
    await act(async () => {
      mounted = create(<Entry />)
    })
    const [task] = results('planning', 'technical_planning_review', 'technical_plan_confirmation')
    await act(async () => {
      click!(task.destination)
    })
    assert.equal(leaveChecks, 1)
    assert.equal(active.workspaceRoot, application.workspaceRoot)
    await act(async () => {
      mounted!.update(<Entry />)
    })
    assert.deepEqual(opened, [task.destination])
  } finally {
    await act(async () => {
      mounted?.unmount()
    })
    restore()
  }
})

test('点击仅在会话就绪后消费一次，版本回执只打开工作台，卸载后退订', async () => {
  const restore = installRendererDom()
  let click: ((target: NotificationDestination) => void) | undefined
  const opened: NotificationDestination[] = []
  const sent: TaskNotification[] = []
  let mounted: ReactTestRenderer | undefined
  window.devAgentStudio = {
    desktopNotification: {
      show: (item: TaskNotification) => sent.push(item),
      onOpen: (listener: typeof click) => {
        click = listener
        return () => {
          click = undefined
        }
      }
    }
  } as typeof window.devAgentStudio
  /** 模拟工作台延迟读入会话目录。 */
  function Workbench({ ready }: { ready: boolean }): null {
    useNotificationDestination(ready, (target) => opened.push(target))
    return null
  }
  /** 通过真实导航 Hook 校验窗口订阅和点击后的一次性投递。 */
  function Entry({ ready }: { ready: boolean }): JSX.Element {
    const pending = useNotificationNavigation(
      application,
      true,
      () => {},
      async () => {},
      async () => {}
    )
    return (
      <NotificationNavigation.Provider value={pending}>
        <Workbench ready={ready} />
      </NotificationNavigation.Provider>
    )
  }
  try {
    await act(async () => {
      mounted = create(<Entry ready={false} />)
    })
    const [task] = results('test', 'integration_test', 'frontend_performance_confirmation')
    await act(async () => {
      click!(task.destination)
    })
    assert.equal(opened.length, 0)
    await act(async () => {
      mounted!.update(<Entry ready />)
    })
    await act(async () => {
      mounted!.update(<Entry ready />)
    })
    assert.deepEqual(opened, [task.destination])
    for (const event of ['published', 'publish-failed']) {
      notifyTask({ application, phase: 'release', runId: event }, event, '提交结果', '版本')
      await act(async () => {
        click!(sent.at(-1)!.destination)
      })
    }
    assert.equal(sent.length, 2)
    assert.equal(opened.length, 1)
  } finally {
    await act(async () => {
      mounted?.unmount()
    })
    restore()
  }
  assert.equal(click, undefined)
})
