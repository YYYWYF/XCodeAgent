import './pageArtifactOverview.test'
import './developmentRetry.test'
import './developmentResultIssues.test'
import './endpointDevelopment.test'
import './assistantTabs.test'
import './developmentEntry.test'
import './modificationConversations.test'
import './pageGenerationDetails.test'
import './taskPlanAutoOpen.test'
import './bulkTaskRetry.test'
import './pageUnitTestDecision.test'
import './pagePrerequisiteBinding.test'
import './pageArtifactDescription.test'
import './pageArtifactFiles.test'
import './frontendDesignPreview.test'
import './developmentProcess.test'
import './unitTestProcess.test'
import './workbenchArtifactBadge.test'
import './startApplicationTesting.test'
import { emptyPageDetails, emptyPageCatalog } from './pageArtifactFixtures'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer, type ReactTestInstance } from 'react-test-renderer'
import { installRendererDom } from './rendererDomHarness'
import PageArtifactOverviewPanel from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactOverview'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import { outlineArtifact } from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/OutlineArtifact'
import PageArtifactTasks from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactTasks'
import {
  pageDevelopmentEntryPhase,
  pageDevelopmentPresentation
} from '../src/renderer/src/components/AiChatPanel/pageDevelopmentPresentation'
import { buildWorkflowForwardedProps } from '../src/renderer/src/service/agUiAgent'
import type {
  PageArtifactOverview,
  PageDevelopmentRequest,
  PageDevelopmentRuntime
} from '../src/renderer/src/service/pageArtifacts'

// 旧版完成事实不替代新版检查，也不能让旧单测报告覆盖当前执行。
test('旧版已完成页的目录和六步流程区分跳过、通过和无记录', () => {
  for (const unitTestStatus of ['skipped', 'completed', undefined] as const) {
    const props = {
      flow: { stage: 'completed', status: 'completed', action: null,
        legacyProgress: { stage: 'completed', status: 'completed', unitTestStatus } },
      progress: { initialDevelopmentStatus: 'completed', prerequisiteStatus: 'pending', unitTestStatus: 'pending' },
      onAction: () => undefined
    } as const
    const outline = outlineArtifact(props)
    assert.equal(outline.progress.label, '已完成')
    assert.match(outline.detail, /旧版已完成开发/)
    const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, props))
    const steps = html.match(/<li .*?<\/li>/g)!
    assert.equal(steps.length, 6)
    assert.match(steps[0], /无记录/)
    assert.match(steps[3], /无有效记录/)
    assert.match(steps[4], unitTestStatus === 'skipped' ? /已跳过/ : unitTestStatus ? /已完成/ : /无记录/)
    assert.match(steps[5], /已完成/)
    assert.doesNotMatch(html, /待检查|待测试|开始验收|跳过功能验收/)
    // 同一份历史状态在接口详情里只有五步，不能出现页面验收或把缺失单测说成通过。
    const api = renderToStaticMarkup(createElement(PageDevelopmentFlow, { ...props, subject: '接口' }))
    const apiSteps = api.match(/<li .*?<\/li>/g)!
    assert.equal(apiSteps.length, 5)
    assert.match(apiSteps[0], /无记录/)
    assert.match(apiSteps[3], unitTestStatus === 'skipped' ? /已跳过/ : unitTestStatus ? /已完成/ : /无记录/)
    assert.match(apiSteps[4], /已完成/)
    assert.doesNotMatch(api, /页面开发|功能验收|待检查|待测试/)
    const live = renderToStaticMarkup(createElement(PageDevelopmentFlow, { ...props, runtime: { stage: 'planning' } }))
    assert.match(live, /正在生成/)
    assert.doesNotMatch(live, /旧版开发进度|已跳过/)
  }
})

// 映射门禁与历史停留位置同时展示，不能为旧草稿提供越过检查的确认按钮。
test('旧版任务待确认或代码开发暂停时保留当前映射待办', () => {
  for (const legacyProgress of [{ stage: 'planning', status: 'awaiting_confirmation' },
    { stage: 'build', status: 'paused' }] as const) {
    const flow = { stage: 'prerequisites', status: 'blocked', action: 'generate', legacyProgress } as const
    const text = legacyProgress.stage === 'planning' ? /旧版已生成任务，尚未确认/ : /旧版代码开发已暂停/
    const outline = outlineArtifact({ flow })
    assert.equal(outline.progress.label, '进行中')
    assert.match(outline.detail, text)
    const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, { flow, onAction: () => undefined }))
    assert.match(html, text)
    assert.match(html, /继续前需先处理当前字段映射/)
    assert.doesNotMatch(html, /确认并执行任务|正在开发|继续开发/)
  }
})

test('确认是生成任务内部状态，页面在单测前新增功能验收，主流程提供调整和确认', () => {
  const html = renderToStaticMarkup(
    createElement(PageDevelopmentFlow, {
      flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' },
      onAction: () => undefined
    })
  )
  assert.equal((html.match(/<li /g) || []).length, 6)
  assert.match(html, /代码开发[\s\S]*功能验收[\s\S]*单元测试/)
  assert.match(html, /生成任务/)
  assert.match(html, /待确认/)
  assert.match(html, /AI调整任务[\s\S]*重新规划[\s\S]*确认并执行任务/)
  assert.doesNotMatch(html, /去确认|在右侧核对任务计划|本次开发目标与范围/)
  assert.doesNotMatch(html, /<strong>确认任务/)
})

test('运行状态来自显式内存，不覆盖已保存的稳定状态', () => {
  const props = {
    flow: {
      stage: 'planning',
      status: 'partial',
      action: 'continue_generation',
      completedUnits: 2
    } as const,
    onAction: () => undefined
  }
  const saved = renderToStaticMarkup(createElement(PageDevelopmentFlow, props))
  assert.match(saved, /继续生成/)
  assert.doesNotMatch(saved, /正在生成/)
  const live = renderToStaticMarkup(
    createElement(PageDevelopmentFlow, { ...props, runtime: { stage: 'planning' } })
  )
  assert.match(live, /正在生成/)
})

test('确认期间生成任务转圈，后端成功后打勾并进入开发，不等待概览刷新', () => {
  const props = {
    flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' } as const,
    onAction: () => undefined
  }
  for (const subject of ['页面', '接口'] as const) {
    const pending = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
      ...props, subject, runtime: { stage: 'planning', planConfirmation: 'pending' }
    }))
    const pendingSteps = pending.match(/<li\b[\s\S]*?<\/li>/g)!
    assert.match(pendingSteps[1], /anticon-loading[\s\S]*生成任务[\s\S]*待确认/)
    assert.doesNotMatch(pendingSteps[2], /anticon-loading|正在开发|已完成/)
    assert.doesNotMatch(pending, /正在确认|正在生成|正在开发/)
    const confirmed = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
      ...props, subject, runtime: { stage: 'build', planConfirmation: 'confirmed' }
    }))
    const confirmedSteps = confirmed.match(/<li\b[\s\S]*?<\/li>/g)!
    assert.match(confirmedSteps[1], /anticon-check[\s\S]*生成任务[\s\S]*已完成/)
    assert.match(confirmedSteps[2], /anticon-loading[\s\S]*代码开发[\s\S]*正在开发/)
    const failed = renderToStaticMarkup(createElement(PageDevelopmentFlow, { ...props, subject }))
    assert.match(failed, /待确认|确认并执行任务/)
    assert.doesNotMatch(failed, /anticon-loading|正在开发/)
  }
})

test('生成在首份候选保存前停止后，页面和接口仍提供继续入口并沿原动作执行', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  let calls = 0
  const props = {
    flow: { stage: 'planning', status: 'pending', action: 'generate' } as const,
    onAction: () => { calls += 1 },
    onStop: async () => true
  }
  try {
    for (const subject of ['页面', '接口'] as const) {
      await act(async () => { mounted = create(createElement(PageDevelopmentFlow, {
        ...props, subject, runtime: { stage: 'planning', runId: 'generating' }
      })) })
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /停止执行/)
      await act(async () => mounted!.update(createElement(PageDevelopmentFlow, { ...props, subject })))
      assert.match(JSON.stringify(mounted!.toJSON()), /待继续生成/)
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /停止执行|正在生成/)
      const button = mounted!.root.findAllByType('button').find((item) =>
        item.findAllByType('span').some((span) => span.children.join('') === '继续生成'))!
      assert.equal(button.props.disabled, false)
      await act(async () => button.props.onClick())
      await act(async () => mounted?.unmount())
    }
    assert.equal(calls, 2)
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})

test('完成页面仍保留单测已跳过，前置检查不能按步骤位置推断完成', () => {
  const html = renderToStaticMarkup(
    createElement(PageDevelopmentFlow, {
      flow: { stage: 'completed', status: 'completed', action: null },
      progress: { prerequisiteStatus: 'pending', unitTestStatus: 'skipped' },
      onAction: () => undefined
    })
  )
  assert.match(html, /前置检查[\s\S]*?待检查/)
  assert.match(html, /单元测试[\s\S]*?已跳过/)
  assert.match(html, /anticon-minus/)
  assert.doesNotMatch(html, /<li[^>]*done[^>]*>[\s\S]*?<strong>前置检查/)
  assert.doesNotMatch(html, /当前步骤|页面开发已完成|page-development-current/)
})

test('单测已完成、已跳过和未通过分别显示，正在测试只覆盖内存展示', () => {
  for (const [unitTestStatus, label] of [
    ['completed', '已完成'],
    ['skipped', '已跳过'],
    ['failed', '未通过']
  ] as const) {
    const props = {
      flow: {
        stage: 'unit_test',
        status: unitTestStatus === 'completed' ? 'passed' : unitTestStatus,
        action: 'unit_test'
      } as const,
      progress: { prerequisiteStatus: 'passed', unitTestStatus } as const,
      onAction: () => undefined
    }
    const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, props))
    assert.match(html, new RegExp(`单元测试[\\s\\S]*?${label}`))
    const live = renderToStaticMarkup(
      createElement(PageDevelopmentFlow, { ...props, runtime: { stage: 'unit_test' } })
    )
    assert.match(live, /正在测试/)
    assert.match(live, /anticon-loading/)
  }
})

test('任务不再适用时在当前生成步骤提供重新生成，真实运行中不保留失效提示', () => {
  const props = {
    flow: { stage: 'planning', status: 'needs_regeneration', action: 'regenerate' } as const,
    onAction: () => undefined
  }
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, props))
  assert.match(html, /需重新生成/)
  assert.match(html, /页面要求已更新，需要重新生成任务/)
  assert.match(html, /原任务依据之前的页面要求生成/)
  assert.match(html, /重新生成后仍需你确认/)
  const running = renderToStaticMarkup(
    createElement(PageDevelopmentFlow, { ...props, runtime: { stage: 'planning' } })
  )
  assert.match(running, /正在生成/)
  assert.doesNotMatch(running, /原任务依据之前|页面要求已更新/)
})

test('默认显示一句提示，完整诊断只放在折叠详情里，新错误不复用旧提示', () => {
  const props = {
    flow: {
      stage: 'planning', status: 'needs_regeneration', action: 'redevelop', failureOrigin: 'task_plan',
      failureSummary: '按计划中的路径找不到 Orders.tsx，请重新生成任务。',
      failureReason: '任务要求修改的文件不存在，change_scope 指向 frontend/src/Orders.tsx'
    } as const,
    onAction: () => undefined
  }
  const [visible, details] = renderToStaticMarkup(createElement(PageDevelopmentFlow, props)).split('<details')
  assert.match(visible, /按计划中的路径找不到 Orders.tsx，请重新生成任务。/)
  assert.doesNotMatch(visible, /change_scope|frontend\/src/)
  assert.doesNotMatch(details.split('>')[0], /\bopen\b/)
  assert.ok(details.includes(props.flow.failureReason))
  assert.match(details, /复制诊断/)
  const retry = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, issue: { stage: 'planning', message: '本次生成请求失败' }
  }))
  assert.match(retry, /本次生成请求失败/)
  assert.doesNotMatch(retry, /Orders.tsx/)
})

test('核实失败来源后只提供对应的重新生成或正式阶段入口，不继续执行旧任务', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const calls: string[] = []
  try {
    for (const [failureOrigin, label, expected] of [
      ['task_plan', '重新生成任务', 'redevelop'],
      ['technical_plan', '返回技术规划', 'planning'],
      ['product_design', '返回产品设计', 'product']
    ] as const) {
      const replan = failureOrigin === 'task_plan'
      await act(async () => {
        mounted = create(createElement(PageDevelopmentFlow, {
          subject: failureOrigin === 'product_design' ? '页面' : '接口',
          flow: { stage: replan ? 'planning' : 'build', status: replan ? 'needs_regeneration' : 'failed',
            action: replan ? 'redevelop' : null, failureOrigin, failureReason: '汇总依赖与任务要求冲突' },
          onAction: () => { calls.push('redevelop') },
          onReturnToStage: (stage) => { calls.push(stage) }
        }))
      })
      const output = JSON.stringify(mounted!.toJSON())
      assert.match(output, /汇总依赖与任务要求冲突/)
      assert.doesNotMatch(output, /继续开发|重试全部失败任务|要求已更新|原任务依据之前/)
      if (replan) assert.match(output, /已写入的代码会保留/)
      const button = mounted!.root.findAllByType('button').find((item) =>
        item.findAllByType('span').some((span) => span.children.join('') === label))!
      assert.ok(button, label)
      assert.equal(calls.length, 0)
      await act(async () => button.props.onClick())
      assert.deepEqual(calls.splice(0), [expected])
      await act(async () => mounted?.unmount())
    }
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})

test('没有真实执行时不读取聊天消息，不恢复旧运行提示', () => {
  const result = pageDevelopmentPresentation([], '/workspace', 'orders', () => {
    throw new Error('不应读取历史消息')
  })
  assert.deepEqual(result, {})
})

test('确认从 Build 显示，去生成保持当前生成步骤，首次开发仍检查前置', () => {
  assert.equal(pageDevelopmentEntryPhase({ pageId: 'orders', action: 'confirm' }), 'build')
  assert.equal(pageDevelopmentEntryPhase({ pageId: 'orders', action: 'continue_build' }), 'build')
  assert.equal(
    pageDevelopmentEntryPhase({ pageId: 'orders', action: 'regenerate' }),
    'inspect_workspace'
  )
  assert.equal(
    pageDevelopmentEntryPhase({ pageId: 'orders', action: 'continue_generation' }),
    'inspect_workspace'
  )
  assert.equal(
    pageDevelopmentEntryPhase({ pageId: 'orders', action: 'generate' }, 'planning'),
    'inspect_workspace'
  )
  assert.equal(
    pageDevelopmentEntryPhase({ pageId: 'orders', action: 'generate' }, 'prerequisites'),
    'api_design_readiness_gate'
  )
  assert.equal(pageDevelopmentEntryPhase(undefined), undefined)
  assert.equal(
    pageDevelopmentEntryPhase({ pageId: 'orders', action: 'restart' }, 'completed'),
    'api_design_readiness_gate'
  )
})

test('生成任务准备源码时仍显示正在生成，不退回前置检查', () => {
  const result = pageDevelopmentPresentation(
    [
      {
        identity: {
          key: 'orders',
          sessionId: 'session',
          threadId: 'thread',
          workflowId: 'workflow',
          workbenchPhase: 'development',
          editorMode: 'frontend',
          workspaceRoot: '/workspace',
          developmentTarget: { type: 'page', pageId: 'orders', label: '订单' }
        },
        status: 'running',
        conversation: false,
        phase: 'inspect_workspace'
      }
    ],
    '/workspace',
    'orders',
    () => []
  )
  assert.equal(result.runtime?.stage, 'planning')
})

test('开发任务只显示名称与状态两列，实时更新不改变任务内容', async () => {
  const overview: PageArtifactOverview = {
    page: {
      id: 'orders',
      name: '订单',
      path: '/orders',
      description: '',
      goal: '',
      ...emptyPageDetails(),
      confirmationStatus: 'confirmed'
    },
    flow: { stage: 'build', status: 'paused', action: 'continue_build' },
    taskPlanAvailable: true,
    tasks: [
      {
        id: 'one',
        title: '页面任务',
        description: '真实说明',
        owner: 'frontend',
        unitId: 'page:orders',
        scope: 'page',
        status: 'pending',
        failureReason: '',
        updatedAt: '',
        dependencies: []
      }
    ],
    files: [],
    endpoints: [], entities: [],
    issues: {}
  }
  const html = renderToStaticMarkup(
    createElement(PageArtifactTasks, {
      overview,
      onReload: () => undefined,
      runtime: { stage: 'build', tasks: [{ id: 'one', status: 'running' }] }
    })
  )
  assert.match(html, /进行中/)
  assert.match(html, /<table/)
  assert.equal((html.match(/<th scope=/g) || []).length, 2)
  assert.match(html, /页面任务/)
  assert.doesNotMatch(html, /真实说明/)
  assert.doesNotMatch(html, /<details|<summary|<select|dropdown|caret-down/)
  const restoreDom = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  try {
    await act(async () => {
      mounted = create(createElement(PageArtifactTasks, {
        overview,
        onReload: () => undefined,
        runtime: { stage: 'build', tasks: [{ id: 'one', status: 'running' }] }
      }))
    })
    assert.equal(mounted!.root.findAllByType('button').length, 0)
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /真实说明|本页任务|frontend/)
    await act(async () => {
      mounted!.update(createElement(PageArtifactTasks, {
        overview,
        onReload: () => undefined,
        runtime: { stage: 'build', tasks: [{ id: 'one', status: 'completed' }] }
      }))
    })
    assert.match(JSON.stringify(mounted!.toJSON()), /已完成/)
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /进行中/)
    assert.equal(overview.tasks[0].status, 'pending')
  } finally {
    await act(async () => mounted?.unmount())
    restoreDom()
  }
})

test('页面开发请求只传动作，不传 checkpoint 或历史会话快照', () => {
  const props = buildWorkflowForwardedProps({
    editorMode: 'frontend',
    pageDevelopment: { pageId: 'orders', action: 'continue_build' }
  })
  assert.deepEqual(props.pageDevelopment, { pageId: 'orders', action: 'continue_build' })
  assert.equal(props.resumeReference, undefined)
  assert.equal(props.resumeState, undefined)
})

test('页面和接口计划失效后不沿用原单测结论，已有任务只作为上次记录展示', () => {
  const flow = { stage: 'planning', status: 'needs_regeneration', action: 'redevelop' } as const
  for (const subject of ['页面', '接口'] as const) {
    const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
      subject, flow, progress: { initialDevelopmentStatus: 'completed', changeStatus: 'changed',
        prerequisiteStatus: 'passed', unitTestStatus: 'skipped' }, onAction: () => undefined
    }))
    assert.match(html, /需重新生成.*代码开发.*未开始.*单元测试.*待测试.*开始修改/s)
    assert.doesNotMatch(html, /待验收|开始验收|已跳过|执行单元测试|继续开发/)
  }
  const tasks = renderToStaticMarkup(createElement(PageArtifactTasks, {
    overview: { flow, issues: {}, tasks: [] }, onReload: () => undefined
  }))
  assert.match(tasks, /上次开发任务/)
})

test('待修改页面展示上次完成结果，缺少依据不编造数量，运行和确认优先', () => {
  const flow = { stage: 'completed', status: 'completed', action: 'redevelop' } as const
  const progress = { initialDevelopmentStatus: 'completed', changeStatus: 'changed',
    changeReason: '页面导航目标已变更', unitTestStatus: 'skipped' } as const
  const props = { flow, progress, onAction: () => undefined }
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, { ...props, disabledReason: '其他页面正在开发' }))
  assert.match(html, /上次开发进度.*已跳过.*当前页面要求已变更.*页面导航目标已变更.*保留已符合要求的部分.*disabled.*开始修改/s)
  assert.doesNotMatch(html, /项变更|重新开发|页面开发已完成/)
  const active = renderToStaticMarkup(createElement(PageDevelopmentFlow, { ...props, runtime: { stage: 'planning' } }))
  assert.doesNotMatch(active, /开始修改|上次开发进度/)
  const confirm = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' }
  }))
  assert.match(confirm, /确认并执行任务/)
  assert.doesNotMatch(confirm, /开始修改|上次开发进度/)
})

test('标题开发按钮常驻，点击从头启动，当前或其他产物运行时禁用', async () => {
  const originalFetch = globalThis.fetch
  const restoreDom = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  let flow: PageArtifactOverview['flow'] = {
    stage: 'planning',
    status: 'awaiting_confirmation',
    action: 'confirm',
    confirmation: { taskPlan: { status: 'ready', reviewTasks: [] },
      draftIdentity: { planningRunId: 'orders-plan', draftDigest: 'orders-v1' } }
  }
  const calls: Array<{ request: PageDevelopmentRequest; stage?: PageDevelopmentRuntime['stage'] }> =
    []
  let modificationsOpened = 0
  const props = {
    workspaceRoot: '/workspace',
    pageId: 'orders',
    changeStatus: 'added' as const,
    onShowDesign: () => undefined,
    onShowFiles: () => undefined,
    catalog: emptyPageCatalog, onEndpointSelect: () => undefined,
    onConfirmPlan: () => undefined,
    onShowGenerationDetails: () => undefined,
    onModifyPage: async () => { modificationsOpened += 1 },
    onDevelopmentAction: async (
      request: PageDevelopmentRequest,
      _label: string,
      stage?: PageDevelopmentRuntime['stage']
    ): Promise<boolean> => {
      calls.push({ request, stage })
      return true
    }
  }
  try {
    globalThis.fetch = async (_url, init) => {
      const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
      const payload = {
        status: 'completed',
        overview: {
          page: {
            id: 'orders',
            name: '订单',
            path: '/orders',
            description: '',
            goal: '',
            ...emptyPageDetails(),
            confirmationStatus: 'confirmed'
          },
          tasks: [],
          files: [],
          endpoints: [], entities: [],
          issues: {},
          taskPlanAvailable: true,
          flow
        }
      }
      const events = [
        { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
        { type: 'STATE_SNAPSHOT', snapshot: { pageArtifact: payload } },
        {
          type: 'RUN_FINISHED',
          threadId: request.threadId,
          runId: request.runId,
          result: { pageArtifact: payload }
        }
      ]
      return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
        headers: { 'Content-Type': 'text/event-stream' }
      })
    }
    await act(async () => {
      mounted = create(createElement(PageArtifactOverviewPanel, props))
    })
    /** 每次取得当前挂载的原生按钮，避免复用刷新前的组件节点。 */
    const button = (): ReactTestInstance =>
      mounted!.root
        .findAllByType('button')
        .find((item) => item.props['aria-label'] === '从头开发当前页面')!
    assert.equal(button().props.disabled, false)
    const modify = mounted!.root.findByProps({ 'aria-label': '修改当前页面' })
    assert.equal(modify.props.disabled, false)
    await act(async () => modify.props.onClick())
    assert.equal(modificationsOpened, 1)
    assert.deepEqual(calls, [], '点击修改只打开原对话，不能从头开发')
    const confirm = mounted!.root.findAllByType('button').find((item) =>
      item.children.some((child) => typeof child === 'object' && child.children.includes('确认并执行任务')))!
    assert.equal(confirm.props.disabled, false)
    await act(async () => confirm.props.onClick())
    assert.deepEqual(calls.shift(), { request: { pageId: 'orders', action: 'confirm',
      planningRunId: 'orders-plan', draftDigest: 'orders-v1' }, stage: 'planning' })
    await act(async () => {
      button().props.onClick()
    })
    assert.deepEqual(calls, [
      { request: { pageId: 'orders', action: 'restart' }, stage: 'prerequisites' }
    ])
    flow = { stage: 'completed', status: 'completed', action: null }
    await act(async () => {
      mounted!.update(
        createElement(PageArtifactOverviewPanel, { ...props, refreshKey: 'completed' })
      )
    })
    assert.equal(button().props.disabled, false)
    // 没有开发完成记录时，标题与左侧都回退到本轮迭代标记。
    for (const [changeStatus, label] of [
      ['added', '新增'], ['modified', '有变更'], ['unchanged', '未变更'], ['deleted', '待删除']
    ] as const) {
      await act(async () => {
        mounted!.update(createElement(PageArtifactOverviewPanel, {
          ...props, changeStatus, refreshKey: 'completed'
        }))
      })
      const badge = mounted!.root.findAllByType('span').find((node) =>
        String(node.props.className || '').includes('workbench-change-badge'))
      // 忽略装饰图标，仍要求唯一可见的标签文字与目录一致。
      assert.deepEqual(badge?.children.filter((child) => typeof child === 'string'), [label])
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /已初次完成|开发状态未登记/)
    }
    await act(async () => {
      mounted!.update(
        createElement(PageArtifactOverviewPanel, {
          ...props,
          refreshKey: 'completed',
          runtime: { stage: 'planning' }
        })
      )
    })
    assert.equal(button().props.disabled, true)
    assert.equal(mounted!.root.findByProps({ 'aria-label': '修改当前页面' }).props.disabled, true)
    await act(async () => {
      mounted!.update(
        createElement(PageArtifactOverviewPanel, {
          ...props,
          refreshKey: 'completed',
          developmentDisabledReason: '其他页面正在开发'
        })
      )
    })
    assert.equal(button().props.disabled, true)
    flow = { stage: 'completed', status: 'completed', action: 'redevelop',
      changes: ['页面路径调整', '页面说明已变更', '新增页面信息', '新增关联接口'].map(label => ({ label })) }
    await act(async () => mounted!.update(createElement(PageArtifactOverviewPanel, { ...props, refreshKey: 'changed' })))
    const changeList = mounted!.root.findAllByType('button').find(item => item.children.includes('展开其余 1 项'))!
    assert.equal(changeList.props['aria-expanded'], false)
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /新增关联接口/)
    await act(async () => { changeList.props.onClick() })
    assert.match(JSON.stringify(mounted!.toJSON()), /新增关联接口/)
    const start = mounted!.root.findAllByType('button').find((item) =>
      item.children.some(child => typeof child === 'object' && child.children.includes('开始修改')))!
    await act(async () => { start.props.onClick() })
    assert.deepEqual(calls.at(-1), { request: { pageId: 'orders', action: 'redevelop' }, stage: 'completed' })
  } finally {
    await act(async () => {
      mounted?.unmount()
    })
    globalThis.fetch = originalFetch
    restoreDom()
  }
})
