import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  Children,
  createElement,
  isValidElement,
  type ComponentProps,
  type ReactNode
} from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import BrowserPreviewPanel from '../src/renderer/src/components/BrowserPreviewPanel/BrowserPreviewPanel'
import FreeChatHistory from '../src/renderer/src/components/AiChatPanel/components/SessionSidebar/FreeChatHistory'
import SessionSidebar from '../src/renderer/src/components/AiChatPanel/components/SessionSidebar'
import {
  beginOptimisticSkillSend,
  normalizeChatSkills,
  rollbackSkillSelection,
  selectedSkillNames,
  skillsAfterEmptyBackspace
} from '../src/renderer/src/components/AiChatPanel/skillSelection'
import {
  AgUiChatSession,
  appendElementContextToConversationPrompt,
  buildWorkflowForwardedProps,
  readDagGenerationSnapshot,
  readIntegrationTestChecks,
  readProjectPlanUpdate,
  readWorkspaceInspectionSnapshot
} from '../src/renderer/src/service/agUiAgent'
import type {
  DagGenerationSnapshot,
  DagGenerationUnitRecord
} from '../src/renderer/src/service/agUiAgent'
import { revisionContinuationFromWorkflow } from '../src/renderer/src/service/applicationPagePlanning'
import { technicalPlanConfirmationSubmission } from '../src/renderer/src/components/AiChatPanel/hooks/useWorkflowConversation'
import ProcessSteps, {
  ProcessStep
} from '../src/renderer/src/components/AiChatPanel/components/ProcessSteps'
import { buildProcessDisplayItems } from '../src/renderer/src/components/AiChatPanel/components/ProcessSteps/processDisplayItems'
import type { ProcessStepRecord } from '../src/renderer/src/service/agUiAgent'
import ApplicationPlanningQuestionPanel from '../src/renderer/src/components/Welcome/ApplicationPlanningQuestionPanel'
import { ToolCallChain } from '../src/renderer/src/components/AiChatPanel/components/ToolCallCard'
import {
  codingClarificationOptions,
  isConversationWaitingForInput,
  isConversationWorkflow,
  shouldUseConversation
} from '../src/renderer/src/components/AiChatPanel/conversationMode'
import { workflowDebugBuildScope } from '../src/renderer/src/components/AiChatPanel/debugExecutionScope'
import UnitTestConfirmationPanel from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/UnitTestConfirmationPanel'
import FrontendPerformanceConfirmationPanel from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/FrontendPerformanceConfirmationPanel'
import WorkflowRunCard, {
  buildClarificationContinuationMessage,
  buildToolActivityPlacement,
  PlanConfirmationCard,
  workflowOriginalRequest
} from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard'
import { ContractSection } from '../src/renderer/src/components/AiChatPanel/components/DocPanel/TechnicalPlanDocSections'
import { WorkbenchPhaseProvider } from '../src/renderer/src/context'
import { workflowInteractionAvailability } from '../src/renderer/src/components/AiChatPanel/planExecutionMode'
import {
  isStructuredPlanningWorkflow,
  processStepsForDisplay,
  processStepsForMessageDisplay,
  workflowMessageContentForDisplay
} from '../src/renderer/src/service/processStepHistory'
import { normalizePersistentSessionMessage } from '../src/main/sessionMessageNormalization'
import {
  chatSessionToSummary,
  getPersistedActiveSessionId,
  setPersistedActiveSessionId,
  normalizeMessageSkills,
  normalizeDevelopmentTarget,
  normalizeRevisionSessionContext
} from '../src/renderer/src/service/chatSessions'
import {
  createSessionIdentity,
  developmentTargetWorkflowFields,
  sameDevelopmentTarget
} from '../src/renderer/src/components/AiChatPanel/hooks/sessionRuntime'
import {
  chatCopy,
  DEFAULT_ASSISTANT_PANEL_RATIO
} from '../src/renderer/src/components/AiChatPanel/constants'
import {
  splitWorkspacePath,
  workspaceCodeChangeDisplayPath,
  workflowCodeChangesBeforeConfirmation,
  workflowShouldShowCodeChanges
} from '../src/renderer/src/components/AiChatPanel/utils'
import {
  selectedSessionIdForPhase,
  withSelectedSessionForPhase
} from '../src/renderer/src/components/AiChatPanel/hooks/phaseSessionSelection'
import {
  DEFAULT_SKILL_CATEGORY,
  enabledUserSkills,
  filterCatalogSkills,
  reconcileEnabledChatSkills
} from '../src/renderer/src/components/SkillsPage/skillCatalog'
import type {
  ApplicationLifecycle,
  UserSkillCatalog,
  WorkflowRunPayload
} from '../src/renderer/src/typings'

test('仅开发阶段隐藏对话管理，其它阶段保留原入口和工作台快捷操作', () => {
  /** 仅校验入口渲染，不触发导航。 */
  const noop = (): void => undefined
  for (const workbenchPhase of ['product', 'planning', 'development', 'test', 'review', 'acceptance', 'release'] as const) {
    const dataSourcesEnabled = workbenchPhase !== 'product' && workbenchPhase !== 'planning'
    const markup = renderToStaticMarkup(createElement(SessionSidebar, {
      workbenchPhase, loadingSessions: false, sessions: [], sessionRunStates: {}, theme: 'light',
      temporaryChats: { sessions: [], createSession: () => 'temporary', deleteSession: noop, sendMessage: async () => undefined },
      sessionCreationDisabled: false, onDeleteSession: async () => undefined, onOpenSession: async () => undefined,
      forceCollapsed: true, apiContracts: [], pages: [], pageTree: [], entities: [],
      dataSourcesEnabled, dataSourcesActive: false, externalApisActive: false,
      runiuApisActive: false, runiuEnabled: true, workspaceRoot: 'workspace', settingsActive: false, skillsActive: false,
      outlineLocked: false, selectedApiEndpointKey: '', selectedEntityId: '', selectedPageId: '',
      onApiEndpointSelect: noop, onEntitySelect: noop, onPageSelect: noop, onReturnWelcome: noop,
      onShowDataSources: noop, onShowExternalApis: noop, onShowRuniuApis: noop,
      onShowSettings: noop, onShowSkills: noop
    }))
    if (workbenchPhase === 'development') {
      assert.doesNotMatch(markup, /对话管理|新建对话|临时对话|data-history-toggle/)
    } else {
      assert.match(markup, /aria-label="打开对话管理"/)
    }
    assert.match(markup, /title="设置"/)
    assert.equal(markup.includes('title="数据源"'), dataSourcesEnabled)
    assert.equal(markup.includes('title="外部 API"'), dataSourcesEnabled)
    assert.equal(markup.includes('title="孺牛 API 开发"'), dataSourcesEnabled)
  }
})

test('计划阶段常规对话仍保护当前会话并允许删除历史会话', () => {
  for (const theme of ['light', 'dark'] as const) {
    for (const activeSessionId of ['viewed', 'history']) {
      const sessions: ComponentProps<typeof FreeChatHistory>['sessions'] = [
        'viewed', 'advancing', 'history'
      ].map((id) => ({
        id,
        title: id,
        editorMode: 'frontend',
        workbenchPhase: 'planning',
        workflowId: 'application',
        threadId: `thread-${id}`,
        createdAt: 1,
        updatedAt: 1,
        messageCount: 1
      }))
      const markup = renderToStaticMarkup(createElement(FreeChatHistory, {
        open: true,
        historyEnabled: true,
        activeSessionId,
        advancingSessionId: 'advancing',
        loadingSessions: false,
        onClose: () => undefined,
        onCreateTemporaryChat: () => undefined,
        onDeleteTemporaryChat: () => undefined,
        onOpenTemporaryChat: () => undefined,
        onDeleteSession: async () => { throw new Error('渲染列表不能执行删除') },
        onOpenSession: async () => undefined,
        sessionCreationDisabled: false,
        sessionRunStates: { advancing: 'running' },
        sessions,
        temporaryChats: [],
        temporaryChatEnabled: true,
        theme
      }))
      assert.doesNotMatch(markup, /新建对话/)
      assert.match(markup, /临时对话/)
      for (const session of sessions) {
        const button = markup.match(new RegExp(`<button[^>]*aria-label="删除会话 ${session.id}"[^>]*>`))?.[0]
        assert.ok(button, `应保留 ${session.id} 的删除按钮`)
        const protectedSession = session.id === activeSessionId || session.id === 'advancing'
        assert.equal(button.includes('disabled=""'), protectedSession)
        assert.equal(button.includes('title="当前会话不能删除"'), protectedSession)
      }
    }
  }
})

const testLocalStorage = new Map<string, string>()

test('验收预览禁用元素审查，移除设备切换并保留页面导航和浏览器入口', () => {
  const application = {
    name: '验收预览',
    menus: { items: [] },
    pages: []
  } as ComponentProps<typeof BrowserPreviewPanel>['application']
  for (const theme of ['light', 'dark']) {
    const markup = renderToStaticMarkup(
      createElement('div', { 'data-theme': theme }, createElement(BrowserPreviewPanel, {
        application,
        inspectionDisabled: true,
        requestedUrl: 'http://localhost:3000/page/orders'
      }))
    )
    const inspectorButton = markup.match(/<button[^>]*aria-label="审查元素"[^>]*>/)?.[0]
    assert.ok(inspectorButton)
    assert.ok(inspectorButton.includes('disabled=""'))
    assert.doesNotMatch(markup, /browser-viewport-switcher|aria-label="视口"/)
    assert.match(markup, /aria-label="页面"/)
    assert.match(markup, /aria-label="在系统浏览器打开"/)
    assert.match(markup, /src="http:\/\/localhost:3000\/page\/orders"/)
  }
})

// 服务端渲染测试只需提供工作台阶段 Provider 读取的最小本地存储接口。
Object.defineProperty(globalThis, 'window', {
  configurable: true,
  value: {
    matchMedia: () => ({ matches: false }),
    localStorage: {
      getItem: (key: string): string | null => testLocalStorage.get(key) ?? null,
      removeItem: (key: string): void => {
        testLocalStorage.delete(key)
      },
      setItem: (key: string, value: string): void => {
        testLocalStorage.set(key, value)
      }
    }
  }
})

/** 在与正式工作台一致的阶段上下文中渲染工作流卡片。 */
function renderWorkflowRunCard(props: ComponentProps<typeof WorkflowRunCard>): string {
  const lifecycle = {
    initialization: { stage: 'ready_for_workbench' },
    testEntryGate: { allowed: true },
    activeExecutions: {
      test: {
        phase: props.workflow.summary.phase,
        status: 'running',
        updatedAt: '2026-09-04T00:00:00.000Z'
      }
    }
  } as unknown as ApplicationLifecycle
  return renderToStaticMarkup(
    createElement(
      WorkbenchPhaseProvider,
      { applicationId: `chat-skills-${props.workflow.runId}`, lifecycle },
      createElement(WorkflowRunCard, props)
    )
  )
}

test('Workflow Card Header 不渲染取消运行入口', () => {
  const dagMarkup = renderWorkflowRunCard({
    interactionAvailability: 'active',
    onCancel: () => undefined,
    workflow: {
      runId: 'run-dag-generation-header',
      threadId: 'thread-dag-generation-header',
      summary: { status: 'running', phase: 'prepare_build_tasks' },
      events: []
    }
  })
  assert.doesNotMatch(dagMarkup, /取消运行/)

  const buildMarkup = renderWorkflowRunCard({
    interactionAvailability: 'active',
    onCancel: () => undefined,
    workflow: {
      runId: 'run-build-header',
      threadId: 'thread-build-header',
      summary: { status: 'running', phase: 'build' },
      events: []
    }
  })
  assert.doesNotMatch(buildMarkup, /取消运行/)
})

/** 构造当前 DAG 进度协议的完整 Unit，测试只覆写关心的离散事实。 */
function dagGenerationUnit(
  overrides: Partial<DagGenerationUnitRecord> = {}
): DagGenerationUnitRecord {
  return {
    id: 'page:home',
    kind: 'page',
    participation: 'generate_only',
    generationStrategy: 'model',
    status: 'pending',
    generationRound: 1,
    attemptInRound: 0,
    localAttemptLimit: 3,
    totalAttempts: 0,
    retainedTaskCount: 0,
    reusableCapabilityCount: 0,
    candidateTaskCount: 0,
    issues: [],
    ...overrides
  }
}

/** 构造当前 dag-generation.v1 完整快照，避免历史测试继续伪造旧 stages 协议。 */
function dagGenerationSnapshot(
  overrides: Partial<DagGenerationSnapshot> = {},
  units: DagGenerationUnitRecord[] = [dagGenerationUnit()]
): DagGenerationSnapshot {
  return {
    schemaVersion: 'dag-generation.v1',
    planningRunId: 'planning-run-chat-test',
    revision: 1,
    status: 'active',
    phase: 'generating_units',
    globalRepairRound: 0,
    globalRepairLimit: 2,
    units,
    globalIssues: [],
    summary: {
      unitCount: units.length,
      readyUnitCount: units.filter((unit) =>
        ['not_required', 'candidate_ready'].includes(unit.status)
      ).length,
      pendingUnitCount: units.filter((unit) => unit.status === 'pending').length,
      activeUnitCount: units.filter((unit) => ['generating', 'validating'].includes(unit.status))
        .length,
      roundExhaustedUnitCount: units.filter((unit) => unit.status === 'round_exhausted').length,
      abortedUnitCount: units.filter((unit) => unit.status === 'aborted').length,
      retainedTaskCount: units.reduce((count, unit) => count + unit.retainedTaskCount, 0),
      candidateTaskCount: units.reduce((count, unit) => count + unit.candidateTaskCount, 0),
      unitIssueCount: units.reduce((count, unit) => count + unit.issues.length, 0),
      globalIssueCount: 0,
      failureIssueCount: 0
    },
    ...overrides
  }
}

test('prepare_build_tasks 调试默认继承当前页面范围', () => {
  const scope = workflowDebugBuildScope({
    runId: 'run-page',
    threadId: 'thread-page',
    summary: {},
    events: [],
    state: {
      buildExecutionScope: {
        type: 'page',
        targetId: 'pet_list_page'
      }
    }
  })

  assert.deepEqual(scope, { type: 'page', targetId: 'pet_list_page' })
})

test('二次修改主动继续把来源 Run 送入独立 AG-UI 协议', () => {
  const props = buildWorkflowForwardedProps({
    editorMode: 'frontend', workspaceRoot: '/workspace', conversation: true,
    resumeExecutionRunId: 'paused-conversation'
  })
  assert.equal(props.conversation?.resumeExecutionRunId, 'paused-conversation')
  assert.equal(props.conversation?.workspaceRoot, '/workspace')
})

test('页面和 Endpoint 开发目标严格规范化并投影到 Workflow scope', () => {
  const page = normalizeDevelopmentTarget({
    type: 'page',
    pageId: 'products',
    label: '商品列表页'
  })
  const endpoint = normalizeDevelopmentTarget({
    type: 'endpoint',
    apiContractId: 'products-api',
    endpointId: 'products.list',
    label: 'GET /api/products'
  })

  assert.deepEqual(page, { type: 'page', pageId: 'products', label: '商品列表页' })
  assert.deepEqual(endpoint, {
    type: 'endpoint',
    apiContractId: 'products-api',
    endpointId: 'products.list',
    label: 'GET /api/products'
  })
  assert.equal(normalizeDevelopmentTarget({ type: 'endpoint', endpointId: 'products.list' }), undefined)
  assert.deepEqual(developmentTargetWorkflowFields(endpoint), {
    selectedApiContractId: 'products-api',
    selectedEndpointId: 'products.list',
    detailTargetType: 'endpoint',
    buildExecutionScope: {
      type: 'endpoint',
      targetId: 'products.list',
      apiContractId: 'products-api'
    }
  })
  // 自由会话未声明目标时，因此不会投影出正式开发 scope。
  assert.equal(normalizeDevelopmentTarget(undefined), undefined)
  assert.deepEqual(developmentTargetWorkflowFields(undefined), {})
})

test('开发会话不写入跨重启选择，规划会话仍保留', () => {
  setPersistedActiveSessionId('app', 'frontend', 'planning', 'plan')
  setPersistedActiveSessionId('app', 'frontend', 'development', 'dev')
  assert.equal(getPersistedActiveSessionId('app', 'frontend', 'planning'), 'plan')
  assert.equal(getPersistedActiveSessionId('app', 'frontend', 'development'), undefined)
  assert.equal(testLocalStorage.has('devagentstudio:active-session:app:frontend:development'), false)
  setPersistedActiveSessionId('app', 'frontend', 'planning', undefined)
})

test('会话摘要和运行时身份保留不可变开发目标', () => {
  const target = {
    type: 'endpoint' as const,
    apiContractId: 'products-api',
    endpointId: 'products.list',
    label: 'GET /api/products'
  }
  const summary = chatSessionToSummary({
    id: 'session-1',
    title: '开发接口：GET /api/products',
    editorMode: 'frontend',
    workbenchPhase: 'development',
    workflowId: 'app-1',
    stage: 'DEVELOPMENT',
    sequence: 1,
    entryKey: 'session:1',
    threadId: 'thread-1',
    developmentTarget: target,
    workspaceRoot: 'E:/goods',
    messages: [],
    createdAt: 1,
    updatedAt: 1
  })
  const identity = createSessionIdentity({
    workspaceRoot: 'E:/goods',
    editorMode: 'frontend',
    sessionId: summary.id,
    threadId: summary.threadId,
    workflowId: summary.workflowId,
    workbenchPhase: summary.workbenchPhase,
    stage: summary.stage,
    sequence: summary.sequence,
    entryKey: summary.entryKey,
    developmentTarget: summary.developmentTarget
  })

  assert.deepEqual(summary.developmentTarget, target)
  assert.deepEqual(identity.developmentTarget, target)
  assert.equal(sameDevelopmentTarget(target, { ...target, label: '商品列表接口' }), true)
  assert.equal(
    sameDevelopmentTarget(target, {
      type: 'endpoint',
      apiContractId: 'products-api',
      endpointId: 'products.detail',
      label: 'GET /api/products/{id}'
    }),
    false
  )
})

test('design TechnicalPlan 完成后只读取完整的一次性 continuation 合同', () => {
  const continuation = revisionContinuationFromWorkflow({
    runId: 'planning-run',
    threadId: 'planning-thread',
    summary: {
      revisionContinuation: {
        changeId: 'chg-1',
        formalBranch: 'design_stage_revision',
        action: 'continue_revision_build',
        planningThreadId: 'planning-thread'
      }
    },
    events: []
  })
  const invalid = revisionContinuationFromWorkflow({
    runId: 'planning-run',
    threadId: 'planning-thread',
    summary: {
      revisionContinuation: {
        changeId: 'chg-1',
        formalBranch: 'design_stage_revision',
        action: 'continue_revision_build',
        planningThreadId: ''
      }
    },
    events: []
  })

  assert.equal(continuation?.changeId, 'chg-1')
  assert.equal(invalid, undefined)
})

const skillCatalog: UserSkillCatalog = {
  root: '~/.devagentstudio_dev/skills',
  builtinRoot: '/.devagentstudio/builtin-skills',
  skills: [
    {
      name: 'alpha',
      description: 'First user skill',
      directoryName: 'alpha',
      relativePath: 'alpha/SKILL.md',
      updatedAt: '2026-07-19T00:00:00Z',
      enabled: true
    },
    {
      name: 'beta',
      description: 'Disabled user skill',
      directoryName: 'beta',
      relativePath: 'beta/SKILL.md',
      updatedAt: '2026-07-19T00:00:00Z',
      enabled: false
    }
  ],
  builtinSkills: [
    {
      name: 'builtin-react',
      description: 'Built-in React skill',
      directoryName: 'builtin-react',
      relativePath: 'builtin-react/SKILL.md'
    }
  ],
  skippedCount: 0,
  issues: []
}

test('简单模式输入框引导用户进行页面或 API 微调', () => {
  const expected = '描述你想微调的页面或 API，例如修改文案、样式或接口逻辑…'

  assert.equal(chatCopy.frontend.placeholder, expected)
  assert.equal(chatCopy.backend.placeholder, expected)
})

test('简单模式等待补充时直接展示问题并隐藏步骤标题和图标', () => {
  const workflow = {
    runId: 'direct-wait-run',
    threadId: 'direct-thread',
    summary: {
      status: 'requires_user_input',
      phase: 'conversation',
      intent: 'clarification',
      owner: 'unknown',
      message: '请说明要修改哪个页面或接口，以及期望结果。'
    },
    events: []
  }
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      loading: false,
      waitingForInput: isConversationWaitingForInput(workflow),
      waitingPrompt: workflow.summary.message,
      steps: [
        {
          id: 'direct:classify_intent',
          kind: 'workflow',
          status: 'requires_user_input',
          title: '等待输入 识别修改意图',
          detail: '',
          sequence: 10
        }
      ]
    })
  )

  assert.equal(isConversationWaitingForInput(workflow), true)
  assert.equal((markup.match(/ open=""/g) || []).length, 1)
  assert.match(markup, /Agent 等待补充/)
  assert.match(markup, /请根据下方提示补充修改需求/)
  assert.match(markup, /请补充输入/)
  assert.match(markup, /请说明要修改哪个页面或接口，以及期望结果。/)
  assert.doesNotMatch(markup, /等待输入 识别修改意图/)
  assert.doesNotMatch(markup, /process-step-icon/)
})

test('简单模式 formal revision 只让确认卡等待，分类步骤显示为完成', () => {
  const workflow = {
    runId: 'direct-planning-run',
    threadId: 'direct-thread',
    summary: {
      status: 'requires_user_input',
      phase: 'conversation',
      intent: 'formal_revision',
      owner: 'unknown'
    },
    events: []
  }
  const waitingForInput = isConversationWaitingForInput(workflow)
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      conversation: true,
      loading: false,
      waitingForInput,
      steps: [
        {
          id: 'direct:classify_intent',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 判断修改类型',
          detail: '该需求需要正式设计工作流。',
          sequence: 10,
          nodeName: 'classify_intent'
        }
      ]
    })
  )

  assert.equal(waitingForInput, true)
  assert.match(markup, /等待你的确认/)
  assert.match(markup, /已完成判断修改类型/)
  assert.doesNotMatch(markup, /等待确认 · 判断修改类型/)
  assert.doesNotMatch(markup, /整理结果/)
})

test('简单模式等待补充后仍复用独立端点', () => {
  const workflow = {
    runId: 'direct-wait-run',
    threadId: 'direct-thread',
    summary: {
      status: 'requires_user_input',
      phase: 'conversation',
      intent: 'clarification',
      owner: 'unknown'
    },
    events: []
  }

  assert.equal(shouldUseConversation(false, workflow, undefined), true)
  assert.equal(
    shouldUseConversation(
      true,
      {
        ...workflow,
        summary: { status: 'requires_user_input', phase: 'requirement_clarification' }
      },
      undefined
    ),
    false
  )
  assert.equal(shouldUseConversation(true, workflow, { enabled: true }), false)
})

test('无目标自由对话默认使用独立快速修改端点', () => {
  assert.equal(shouldUseConversation(true, undefined, undefined), true)
})

test('页面或 API 设计模式显式控制新消息的 Graph 路由', () => {
  assert.equal(shouldUseConversation(true, undefined, undefined, 'design'), false)
  assert.equal(shouldUseConversation(true, undefined, undefined, 'conversation'), true)
  assert.equal(
    shouldUseConversation(
      true,
      {
        runId: 'conversation-pending',
        threadId: 'conversation-thread',
        summary: { status: 'requires_user_input', phase: 'conversation' },
        events: []
      },
      undefined,
      'design'
    ),
    true
  )
})

test('技能选择按名称去空白去重并保留首次顺序', () => {
  assert.deepEqual(
    normalizeChatSkills([
      { name: ' alpha ', description: ' first ' },
      { name: 'alpha', description: 'duplicate' },
      { name: 'beta', description: 'second' }
    ]),
    [
      { name: 'alpha', description: 'first' },
      { name: 'beta', description: 'second' }
    ]
  )
})

test('AG-UI forwardedProps 在约定字段发送技能名称', () => {
  const forwardedProps = buildWorkflowForwardedProps({
    editorMode: 'frontend',
    selectedSkillNames: ['alpha', 'beta']
  })

  assert.deepEqual(forwardedProps.selectedSkillNames, ['alpha', 'beta'])
})

test('快速修改只在独立字段发送工作区和技能且不包含 target', () => {
  const forwardedProps = buildWorkflowForwardedProps({
    editorMode: 'frontend',
    workspaceRoot: '/workspace',
    selectedSkillNames: ['alpha'],
    conversation: true
  })

  assert.deepEqual(forwardedProps.conversation, {
    workspaceRoot: '/workspace',
    selectedSkillNames: ['alpha']
  })
  assert.equal(
    Object.hasOwn(forwardedProps.conversation as Record<string, unknown>, 'target'),
    false
  )
})

test('快速修改通过独立结构发送 DOM 源码上下文', () => {
  const elementContext = {
    tagName: 'button',
    sourcePath: '/src/pages/PageAgeEntry/index.tsx',
    line: 24,
    column: 7
  }
  const forwardedProps = buildWorkflowForwardedProps({
    editorMode: 'frontend',
    workspaceRoot: '/workspace',
    conversation: true,
    conversationElementContext: elementContext
  })

  assert.deepEqual(forwardedProps.conversation, {
    workspaceRoot: '/workspace',
    selectedSkillNames: undefined,
    elementContext
  })
})

test('快速修改将 DOM 文件和行号直接追加到用户需求', () => {
  const message = '把这个区域的标题改成红色'
  const elementContext = {
    tagName: 'div',
    sourcePath: '/src/pages/PageAgeEntry/index.tsx',
    line: 24,
    column: 7
  }

  assert.equal(
    appendElementContextToConversationPrompt(message, elementContext),
    `${message}\n\n代码实现位于frontend/src/pages/PageAgeEntry/index.tsx文件 的24行附近处，请参考frontend/src/pages/PageAgeEntry/index.tsx文件 的24行附近处的相关代码实现进行修改。`
  )
  assert.equal(appendElementContextToConversationPrompt(message), message)
})

test('执行中澄清展示文字提问，回答只携带来源和原文，不提交文件授权', () => {
  const workflow = {
    runId: 'coding-question',
    threadId: 'coding-thread',
    events: [],
    summary: {
      status: 'requires_user_input',
      phase: 'conversation',
      intent: 'implementation_fix',
      request: '按照上次的图改一下',
      clarification: {
        mode: 'coding_clarification',
        status: 'requires_user_input',
        questions: [{ id: 'coding_clarification', question: '具体要修改哪个列表？', type: 'text' as const }]
      }
    }
  }
  const markup = renderWorkflowRunCard({ interactionAvailability: 'active', workflow })
  assert.match(markup, /具体要修改哪个列表？/)
  assert.match(markup, /textarea/)
  assert.match(markup, /回答并继续/)
  assert.equal(shouldUseConversation(false, workflow, undefined), true)
  const { conversationTarget, ...options } = codingClarificationOptions(workflow, ' 家庭成员列表 ')
  assert.equal(conversationTarget, null)
  const props = buildWorkflowForwardedProps({ ...options, editorMode: 'frontend', workspaceRoot: '/app' })
  assert.deepEqual(props.resumeReference, { runId: 'coding-question', threadId: 'coding-thread' })
  assert.deepEqual(props.clarificationAnswers, { coding_clarification: '家庭成员列表' })
  assert.deepEqual(props.conversation, { workspaceRoot: '/app', selectedSkillNames: undefined })
})

test('SmallTask handoff 只在确认续跑时携带原请求、路径和决定', () => {
  const forwardedProps = buildWorkflowForwardedProps({
    editorMode: 'frontend',
    conversation: true,
    originalRequest: '修复订单页筛选按钮',
    conversationApprovedPaths: ['Frontend/src/pages/Orders.tsx'],
    conversationHandoffDecision: 'approved'
  })

  assert.deepEqual(forwardedProps.conversation, {
    workspaceRoot: undefined,
    selectedSkillNames: undefined,
    originalRequest: '修复订单页筛选按钮',
    approvedPaths: ['Frontend/src/pages/Orders.tsx'],
    handoffDecision: 'approved'
  })
})

test('快速修改自定义事件复用 Workflow 展示和流程步骤回调', async () => {
  const originalFetch = globalThis.fetch
  let workflowStatus = ''
  let processStepCount = 0
  const processStepStatuses: string[] = []
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body)) as Record<string, unknown>
    const threadId = String(request.threadId)
    const runId = String(request.runId)
    const messageId = 'assistant-direct'
    const value = {
      runId,
      threadId,
      status: 'completed',
      summary: {
        status: 'completed',
        phase: 'conversation',
        intent: 'implementation_fix',
        message: '快速修改完成',
        owner: 'frontend'
      },
      events: [],
      state: { ...({ status: 'completed' }), ...({ status: 'completed' }) },

      processStep: {
        id: 'direct:execute_coding',
        kind: 'workflow',
        status: 'completed',
        title: '已完成 修改代码',
        detail: '完成页面修改',
        sequence: 60
      }
    }
    const runningValue = {
      ...value,
      status: 'in_progress',
      summary: { ...value.summary, status: 'in_progress' },
      state: { status: 'in_progress' },
      processStep: {
        ...value.processStep,
        status: 'running',
        title: '正在执行 修改代码',
        detail: '正在执行：修改代码'
      }
    }
    const events = [
      { type: 'RUN_STARTED', threadId, runId },
      { type: 'TEXT_MESSAGE_START', messageId, role: 'assistant' },
      { type: 'CUSTOM', name: 'conversation', value: runningValue },
      { type: 'CUSTOM', name: 'conversation', value },
      { type: 'TEXT_MESSAGE_CONTENT', messageId, delta: '快速修改完成' },
      { type: 'TEXT_MESSAGE_END', messageId },
      { type: 'RUN_FINISHED', threadId, runId, result: { conversation: value } }
    ]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'content-type': 'text/event-stream' },
      status: 200
    })
  }

  try {
    const session = new AgUiChatSession('thread-direct', 'http://agent.test/conversation/run')
    const result = await session.sendMessage('修改页面样式', {
      editorMode: 'frontend',
      workspaceRoot: '/workspace',
      conversation: true,
      onWorkflow: (workflow) => {
        workflowStatus = String(workflow.summary.status)
      },
      onProcessSteps: (steps) => {
        processStepCount = steps.length
        processStepStatuses.push(String(steps[0]?.status))
      }
    })
    assert.equal(result.workflow?.summary.phase, 'conversation')
  } finally {
    globalThis.fetch = originalFetch
  }

  assert.equal(workflowStatus, 'completed')
  assert.equal(processStepCount, 1)
  assert.deepEqual(processStepStatuses, ['running', 'completed'])
})

test('自由对话运行时展示实时步骤与工具活动', () => {
  const workflow = {
    runId: 'direct-run',
    threadId: 'direct-thread',
    summary: { status: 'in_progress', phase: 'conversation', intent: 'implementation_fix' },
    events: []
  }
  const steps = [
    {
      id: 'direct:execute_coding',
      kind: 'workflow' as const,
      status: 'running' as const,
      title: '正在执行 修改代码',
      detail: '正在执行：修改代码',
      sequence: 65,
      nodeName: 'execute_coding'
    },
    {
      id: 'direct-tool:read-old',
      kind: 'tool' as const,
      status: 'completed' as const,
      title: 'grep',
      detail: '已完成搜索代码：旧调用',
      sequence: 65,
      nodeName: 'execute_coding'
    },
    {
      id: 'direct-tool:read-current',
      kind: 'tool' as const,
      status: 'running' as const,
      title: 'read_file',
      detail: '正在读取文件：/src/App.tsx',
      sequence: 65,
      nodeName: 'execute_coding'
    }
  ]

  const runningSteps = processStepsForMessageDisplay(steps, workflow)
  const completedSteps = processStepsForMessageDisplay(steps, workflow)
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      conversation: true,
      loading: true,
      steps: runningSteps || []
    })
  )

  assert.deepEqual(
    runningSteps?.map((step) => step.id),
    ['direct:execute_coding', 'direct-tool:read-old', 'direct-tool:read-current']
  )
  assert.deepEqual(
    completedSteps?.map((step) => step.id),
    ['direct:execute_coding', 'direct-tool:read-old', 'direct-tool:read-current']
  )
  assert.match(markup, /正在处理请求/)
  assert.match(markup, /正在调用 read_file 工具/)
  assert.match(markup, /展开调用链/)
  assert.doesNotMatch(markup, /tool-activity-chain-copy[^]*?已记录 2 次调用/)
  assert.doesNotMatch(markup, /已调用 grep 工具/)
})

test('自由对话把工具调用链放入所属节点并保留失败与等待状态', () => {
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      conversation: true,
      loading: false,
      steps: [
        {
          id: 'direct:execute_coding',
          kind: 'workflow' as const,
          status: 'completed' as const,
          title: '已完成 修改代码',
          detail: '前端修改完成。',
          sequence: 65,
          nodeName: 'execute_coding'
        },
        {
          id: 'direct-tool:read-app',
          kind: 'tool' as const,
          status: 'completed' as const,
          title: 'read_file',
          detail: '已完成读取文件：/frontend/src/App.tsx',
          sequence: 65,
          nodeName: 'execute_coding'
        },
        {
          id: 'direct:validate_direct_fix',
          kind: 'workflow' as const,
          status: 'failed' as const,
          title: '执行失败 验证本次修改',
          detail: '构建失败。',
          sequence: 80,
          nodeName: 'validate_direct_fix'
        },
        {
          id: 'direct:direct_modification_repair',
          kind: 'workflow' as const,
          status: 'requires_user_input' as const,
          title: '等待输入 自动修复局部代码',
          detail: '需要确认影响范围。',
          sequence: 90,
          nodeName: 'direct_modification_repair'
        }
      ]
    })
  )

  const executionStart = markup.indexOf('已完成修改代码')
  const toolChain = markup.indexOf('aria-label="工具调用链"')
  const executionEnd = markup.indexOf('</details>', executionStart)
  const validation = markup.indexOf('验证本次修改失败')
  assert.ok(executionStart >= 0)
  assert.ok(toolChain > executionStart && toolChain < executionEnd)
  assert.ok(validation > executionEnd)
  assert.match(markup, /等待确认 · 自动修复局部代码/)
  assert.doesNotMatch(markup, /已完成验证修改/)
})

test('标准 AG-UI 工具事件默认只展示最新调用', () => {
  const markup = renderToStaticMarkup(
    createElement(ToolCallChain, {
      toolCalls: [
        { id: 'tool-1', name: 'read_file', args: '{}', status: 'completed' },
        { id: 'tool-2', name: 'write_file', args: '{}', status: 'running' }
      ]
    })
  )

  assert.match(markup, /调用 write_file 工具中/)
  assert.match(markup, /展开调用链/)
  assert.match(markup, /已记录 2 次工具调用/)
  assert.doesNotMatch(markup, /已调用 read_file 工具/)
})

test('自由对话保留全部过程步骤，正式 Workflow 仍保留稳定步骤', () => {
  const steps = [
    {
      id: 'direct:launch_project',
      kind: 'workflow' as const,
      status: 'completed' as const,
      title: '已完成 启动本地预览',
      detail: '',
      sequence: 95,
      nodeName: 'launch_project'
    },
    {
      id: 'direct:finalize_direct_modification',
      kind: 'workflow' as const,
      status: 'completed' as const,
      title: '已完成 整理修改结果',
      detail: '',
      sequence: 100,
      nodeName: 'finalize_direct_modification'
    }
  ]
  const directWorkflow = {
    runId: 'direct-run',
    threadId: 'direct-thread',
    summary: { status: 'completed', phase: 'conversation', intent: 'implementation_fix' },
    events: []
  }
  const mainWorkflow = {
    runId: 'main-run',
    threadId: 'main-thread',
    summary: { status: 'completed' },
    events: []
  }

  assert.deepEqual(
    processStepsForMessageDisplay(steps, directWorkflow)?.map((step) => step.id),
    ['direct:launch_project', 'direct:finalize_direct_modification']
  )
  assert.deepEqual(
    processStepsForMessageDisplay(steps, directWorkflow)?.map((step) => step.id),
    ['direct:launch_project', 'direct:finalize_direct_modification']
  )
  assert.deepEqual(
    processStepsForMessageDisplay(steps, mainWorkflow)?.map((step) => step.id),
    ['direct:launch_project', 'direct:finalize_direct_modification']
  )
})

test('简单模式正式升级使用统一影响确认并保留原始问题', () => {
  const workflow = {
    runId: 'direct-handoff-run',
    threadId: 'direct-thread',
    summary: {
      status: 'requires_user_input',
      phase: 'conversation',
      intent: 'formal_revision',
      request: '创建一个订单管理系统',
      clarification: {
        mode: 'revision_impact_confirmation',
        status: 'requires_user_input'
      }
    },
    events: []
  }

  assert.equal(workflowInteractionAvailability(workflow, undefined), 'active')
  assert.equal(workflowOriginalRequest(workflow), '创建一个订单管理系统')
})

test('AG-UI 继续执行只发送旧 runId 作为资源锁转移令牌', () => {
  const forwardedProps = buildWorkflowForwardedProps({
    editorMode: 'frontend',
    resumeExecutionRunId: 'run-stopped'
  })

  assert.equal(forwardedProps.resumeExecutionRunId, 'run-stopped')
})

test('AG-UI 代码审查重试发送显式工作流动作', () => {
  const forwardedProps = buildWorkflowForwardedProps({
    editorMode: 'frontend',
    workflowAction: 'retry_code_review'
  })

  assert.equal(forwardedProps.workflowAction, 'retry_code_review')
})

test('AG-UI 审查模型重试发送独立工作流动作', () => {
  const forwardedProps = buildWorkflowForwardedProps({
    editorMode: 'frontend',
    workflowAction: 'retry_code_review'
  })

  assert.equal(forwardedProps.workflowAction, 'retry_code_review')
})

test('AG-UI 连续请求只发送当前用户消息', async () => {
  const originalFetch = globalThis.fetch
  const requestBodies: Array<Record<string, unknown>> = []
  globalThis.fetch = async (_input, init) => {
    requestBodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>)
    const request = requestBodies.at(-1)!
    const threadId = String(request.threadId)
    const runId = String(request.runId)
    const messageId = `assistant-${requestBodies.length}`
    const events = [
      { type: 'RUN_STARTED', threadId, runId },
      { type: 'TEXT_MESSAGE_START', messageId, role: 'assistant' },
      { type: 'TEXT_MESSAGE_CONTENT', messageId, delta: 'ok' },
      { type: 'TEXT_MESSAGE_END', messageId },
      { type: 'RUN_FINISHED', threadId, runId, result: {} }
    ]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'content-type': 'text/event-stream' },
      status: 200
    })
  }

  try {
    const session = new AgUiChatSession('thread-1', 'http://agent.test/workflow/run')
    await session.sendMessage('第一条', { editorMode: 'frontend' })
    await session.sendMessage('第二条', { editorMode: 'frontend' })
  } finally {
    globalThis.fetch = originalFetch
  }

  assert.equal(requestBodies.length, 2)
  assert.deepEqual(
    requestBodies.map((body) => body.threadId),
    ['thread-1', 'thread-1']
  )
  assert.notEqual(requestBodies[0].runId, requestBodies[1].runId)
  assert.deepEqual(
    requestBodies.map((body) =>
      (body.messages as Array<{ role: string; content: string }>).map(({ role, content }) => ({
        role,
        content
      }))
    ),
    [[{ role: 'user', content: '第一条' }], [{ role: 'user', content: '第二条' }]]
  )
})

test('AG-UI 暂停在自然收口窗口内完成时不发送取消请求', async () => {
  const originalFetch = globalThis.fetch
  let resolveActiveResponse: ((response: Response) => void) | undefined
  let cancellationRequests = 0
  let activeThreadId = ''
  let activeRunId = ''
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body)) as {
      forwardedProps?: { cancelRunId?: string }
      runId?: string
      threadId?: string
    }
    if (request.forwardedProps?.cancelRunId) {
      cancellationRequests += 1
    }
    activeThreadId = String(request.threadId)
    activeRunId = String(request.runId)
    return new Promise<Response>((resolve) => {
      resolveActiveResponse = resolve
    })
  }

  try {
    const session = new AgUiChatSession('thread-natural-stop', 'http://agent.test/workflow/run')
    const activeRequest = session.sendMessage('执行计划', { editorMode: 'frontend' })
    // 等待请求真正进入 fetch，确保这里验证的是自然收口而不是初始化竞态。
    await new Promise<void>((resolve, reject) => {
      const deadline = Date.now() + 1000
      const waitForActiveRequest = (): void => {
        if (resolveActiveResponse) {
          resolve()
          return
        }
        if (Date.now() >= deadline) {
          reject(new Error('测试请求未能在限定时间内启动。'))
          return
        }
        setTimeout(waitForActiveRequest, 0)
      }
      waitForActiveRequest()
    })
    const stopPromise = session.stop()
    const events = [
      { type: 'RUN_STARTED', threadId: activeThreadId, runId: activeRunId },
      { type: 'TEXT_MESSAGE_START', messageId: 'natural-stop', role: 'assistant' },
      { type: 'TEXT_MESSAGE_END', messageId: 'natural-stop' },
      {
        type: 'RUN_FINISHED',
        threadId: activeThreadId,
        runId: activeRunId,
        result: {}
      }
    ]
    resolveActiveResponse?.(
      new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
        headers: { 'content-type': 'text/event-stream' },
        status: 200
      })
    )

    await Promise.all([activeRequest, stopPromise])
    assert.equal(cancellationRequests, 0)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('二次修改首个扫描节点尚未分类也保持统一恢复入口归属', () => {
  assert.equal(isConversationWorkflow({ runId: 'source', threadId: 'thread', events: [],
    summary: { status: 'in_progress', phase: 'scan_workspace_code' },
    state: { workflow_scope: 'conversation' } }), true)
})

test('二次修改流提前结束必须报连接中断，不能把 EOF 当作运行完成', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body))
    const events = [
      { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
      { type: 'CUSTOM', name: 'conversation', value: { runId: request.runId,
        threadId: request.threadId, events: [], summary: { status: 'in_progress', phase: 'conversation' } } }
    ]
    return new Response(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'content-type': 'text/event-stream' }
    })
  }
  try {
    const session = new AgUiChatSession('conversation-thread', 'http://agent.test/conversation/run')
    await assert.rejects(session.sendMessage('修改按钮', { conversation: true }), /未收到运行结束回执/)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('正式续接响应提前结束时必须进入状态同步，不能当作成功或重发凭据', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body))
    const started = { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId }
    return new Response(`data: ${JSON.stringify(started)}\n\n`, {
      headers: { 'content-type': 'text/event-stream' }
    })
  }
  try {
    const session = new AgUiChatSession('continuation-thread', 'http://agent.test/workflow/run')
    await assert.rejects(session.sendMessage('继续开发', { workflowAction: 'continue_revision_build',
      revisionContinuation: { changeId: 'change', planningThreadId: 'planning-thread' } }), /未收到运行结束回执/)
  } finally { globalThis.fetch = originalFetch }
})

test('AG-UI 暂停等待服务端 cancelled 后主动收口旧 transport', async () => {
  const originalFetch = globalThis.fetch
  let activeSignal: AbortSignal | undefined
  let cancellationRequested = false
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body)) as {
      forwardedProps?: { cancelRunId?: string }
      runId?: string
      threadId?: string
    }
    if (request.forwardedProps?.cancelRunId) {
      cancellationRequested = true
      const events = [
        { type: 'RUN_STARTED', threadId: String(request.threadId), runId: String(request.runId) },
        {
          type: 'RUN_FINISHED',
          threadId: String(request.threadId),
          runId: String(request.runId),
          result: {
            workflowRunControl: {
              status: 'cancelled',
              targetRunId: request.forwardedProps.cancelRunId
            }
          }
        }
      ]
      return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
        headers: { 'content-type': 'text/event-stream' },
        status: 200
      })
    }
    activeSignal = init?.signal || undefined
    return new Promise<Response>((_resolve, reject) => {
      activeSignal?.addEventListener('abort', () => reject(new Error('transport aborted')), {
        once: true
      })
    })
  }

  try {
    const session = new AgUiChatSession('thread-stop', 'http://agent.test/workflow/run')
    const activeRequest = session
      .sendMessage('执行计划', { editorMode: 'frontend' })
      .then(() => undefined, (reason) => reason)
    await Promise.resolve()
    await session.stop()

    assert.equal(cancellationRequested, true)
    assert.equal(activeSignal?.aborted, true)
    assert.match(String(await activeRequest), /transport aborted/)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('AG-UI 旧运行确认停止后才发送且只发送一次 TechnicalPlan 确认', async () => {
  const originalFetch = globalThis.fetch
  const requestOrder: string[] = []
  let normalRequestCount = 0
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body)) as {
      forwardedProps?: { cancelRunId?: string }
      messages?: Array<{ content?: string }>
      runId?: string
      threadId?: string
    }
    if (request.forwardedProps?.cancelRunId) {
      requestOrder.push('cancel')
      const events = [
        { type: 'RUN_STARTED', threadId: String(request.threadId), runId: String(request.runId) },
        {
          type: 'RUN_FINISHED',
          threadId: String(request.threadId),
          runId: String(request.runId),
          result: { workflowRunControl: { status: 'cancelled' } }
        }
      ]
      return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
        headers: { 'content-type': 'text/event-stream' },
        status: 200
      })
    }

    normalRequestCount += 1
    const content = String(request.messages?.[0]?.content || '')
    requestOrder.push(content)
    if (normalRequestCount === 1) {
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(new Error('old transport aborted')), {
          once: true
        })
      })
    }
    const events = [
      { type: 'RUN_STARTED', threadId: String(request.threadId), runId: String(request.runId) },
      { type: 'TEXT_MESSAGE_START', messageId: 'technical-confirmed', role: 'assistant' },
      { type: 'TEXT_MESSAGE_END', messageId: 'technical-confirmed' },
      {
        type: 'RUN_FINISHED',
        threadId: String(request.threadId),
        runId: String(request.runId),
        result: {}
      }
    ]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'content-type': 'text/event-stream' },
      status: 200
    })
  }

  try {
    const session = new AgUiChatSession('thread-confirm-order', 'http://agent.test/workflow/run')
    void session.sendMessage('旧规划运行', { editorMode: 'frontend' }).catch(() => undefined)
    await Promise.resolve()
    await session.stop()
    await session.sendMessage('技术规划确认', { editorMode: 'frontend' })

    assert.deepEqual(requestOrder, ['旧规划运行', 'cancel', '技术规划确认'])
    assert.equal(normalRequestCount, 2)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('AG-UI 旧 SSE 永不结束时 stop 和原执行请求都在限定时间内收口', async () => {
  const originalFetch = globalThis.fetch
  let resolveOldResponse: ((response: Response) => void) | undefined
  let resolveNextResponse: ((response: Response) => void) | undefined
  let oldRequest: { runId?: string; threadId?: string } | undefined
  let nextRequest: { runId?: string; threadId?: string } | undefined
  const lateContent: string[] = []
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body)) as {
      forwardedProps?: { cancelRunId?: string }
      runId?: string
      threadId?: string
    }
    if (request.forwardedProps?.cancelRunId) {
      const events = [
        { type: 'RUN_STARTED', threadId: String(request.threadId), runId: String(request.runId) },
        {
          type: 'RUN_FINISHED',
          threadId: String(request.threadId),
          runId: String(request.runId),
          result: { workflowRunControl: { status: 'cancelled' } }
        }
      ]
      return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
        headers: { 'content-type': 'text/event-stream' },
        status: 200
      })
    }
    if (!oldRequest) {
      oldRequest = request
      return new Promise<Response>((resolve) => { resolveOldResponse = resolve })
    }
    nextRequest = request
    return new Promise<Response>((resolve) => { resolveNextResponse = resolve })
  }

  try {
    const session = new AgUiChatSession('thread-stuck-sse', 'http://agent.test/workflow/run')
    const execution = assert.rejects(
      session.sendMessage('执行计划', { editorMode: 'frontend', onContent: (content) => lateContent.push(content) }),
      { name: 'AbortError' }
    )
    await Promise.resolve()
    await Promise.race([
      Promise.all([session.stop(), execution]),
      new Promise<never>((_resolve, reject) =>
        setTimeout(() => reject(new Error('stop 未在限定时间内完成')), 2_000)
      )
    ])
    assert.equal(session.hasActiveRun(), false)
    const nextExecution = session.sendMessage('下一轮执行', { editorMode: 'frontend' })
    await Promise.resolve()
    const events = [
      { type: 'RUN_STARTED', threadId: oldRequest!.threadId, runId: oldRequest!.runId },
      { type: 'TEXT_MESSAGE_START', messageId: 'late-old-message', role: 'assistant' },
      { type: 'TEXT_MESSAGE_CONTENT', messageId: 'late-old-message', delta: '旧运行迟到内容' },
      { type: 'TEXT_MESSAGE_END', messageId: 'late-old-message' },
      { type: 'RUN_FINISHED', threadId: oldRequest!.threadId, runId: oldRequest!.runId, result: {} }
    ]
    resolveOldResponse!(new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'content-type': 'text/event-stream' }
    }))
    // 等待旧 SDK 消费迟到终帧，确认其既不发布内容也不释放新 Run 的锁。
    await new Promise((resolve) => setTimeout(resolve, 20))
    assert.deepEqual(lateContent, [])
    assert.equal(session.hasActiveRun(), true)
    resolveNextResponse!(new Response([
      { type: 'RUN_STARTED', threadId: nextRequest!.threadId, runId: nextRequest!.runId },
      { type: 'RUN_FINISHED', threadId: nextRequest!.threadId, runId: nextRequest!.runId, result: {} }
    ].map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'content-type': 'text/event-stream' }
    }))
    await nextExecution
    assert.equal(session.hasActiveRun(), false)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('AG-UI 取消超时阻止新请求，再次确认停止后才允许继续', async () => {
  const originalFetch = globalThis.fetch
  let normalRequestCount = 0
  let cancellationCount = 0
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body)) as {
      forwardedProps?: { cancelRunId?: string }
      runId?: string
      threadId?: string
    }
    if (request.forwardedProps?.cancelRunId) {
      cancellationCount += 1
      const events = [
        { type: 'RUN_STARTED', threadId: String(request.threadId), runId: String(request.runId) },
        {
          type: 'RUN_FINISHED',
          threadId: String(request.threadId),
          runId: String(request.runId),
          result: {
            workflowRunControl: {
              status: cancellationCount === 1 ? 'cancel_timeout' : 'cancelled',
              message: 'Workflow 未能在限定时间内停止，请稍后重试。'
            }
          }
        }
      ]
      return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
        headers: { 'content-type': 'text/event-stream' },
        status: 200
      })
    }
    normalRequestCount += 1
    if (normalRequestCount > 1) {
      return new Response([
        { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
        { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId, result: {} }
      ].map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
        headers: { 'content-type': 'text/event-stream' }
      })
    }
    return new Promise<Response>(() => undefined)
  }

  try {
    const session = new AgUiChatSession('thread-cancel-timeout', 'http://agent.test/workflow/run')
    const oldExecution = assert.rejects(
      session.sendMessage('旧规划运行', { editorMode: 'frontend' }),
      { name: 'AbortError' }
    )
    await Promise.resolve()
    await assert.rejects(
      async () => {
        await session.stop()
        await session.sendMessage('技术规划确认', { editorMode: 'frontend' })
      },
      /限定时间内停止/
    )

    assert.equal(normalRequestCount, 1)
    assert.equal(session.hasActiveRun(), true)
    await assert.rejects(session.sendMessage('不能提前发送', { editorMode: 'frontend' }), /尚未确认停止/)
    await Promise.all([session.stop(), oldExecution])
    assert.equal(cancellationCount, 2)
    assert.equal(session.hasActiveRun(), false)
    await session.sendMessage('确认停止后的新请求', { editorMode: 'frontend' })
    assert.equal(normalRequestCount, 2)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('AG-UI 集成测试步骤会合并并保留实时检查清单', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body)) as Record<string, unknown>
    const threadId = String(request.threadId)
    const runId = String(request.runId)
    const messageId = 'assistant-integration-checks'
    const events = [
      { type: 'RUN_STARTED', threadId, runId },
      { type: 'TEXT_MESSAGE_START', messageId, role: 'assistant' },
      {
        type: 'CUSTOM',
        name: 'agent-process',
        value: {
          id: 'workflow:integration_test',
          kind: 'workflow',
          status: 'running',
          title: '正在执行 集成测试与质量门禁',
          detail: '正在执行检查。',
          sequence: 1,
          checks: [
            {
              id: 'frontend_build',
              name: '前端构建检查',
              status: 'running',
              required: true
            }
          ]
        }
      },
      {
        type: 'CUSTOM',
        name: 'agent-process',
        value: {
          id: 'workflow:integration_test',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 集成测试与质量门禁',
          detail: '通过=True，检查=1/1',
          sequence: 1
        }
      },
      { type: 'TEXT_MESSAGE_END', messageId },
      { type: 'RUN_FINISHED', threadId, runId, result: {} }
    ]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'content-type': 'text/event-stream' },
      status: 200
    })
  }

  try {
    const session = new AgUiChatSession('thread-integration', 'http://agent.test/workflow/run')
    const result = await session.sendMessage('执行集成测试', { editorMode: 'frontend' })
    assert.deepEqual(result.processSteps[0]?.checks, [
      {
        id: 'frontend_build',
        name: '前端构建检查',
        status: 'running',
        required: true
      }
    ])
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('AG-UI DAG 生成步骤按稳定 ID 合并最新完整快照', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body)) as Record<string, unknown>
    const threadId = String(request.threadId)
    const runId = String(request.runId)
    const messageId = 'assistant-dag-generation'
    const baseStep = {
      id: 'workflow:prepare_build_tasks',
      kind: 'workflow',
      status: 'running',
      title: '正在执行 构建任务 DAG 生成',
      detail: '生成中',
      sequence: 3
    }
    const events = [
      { type: 'RUN_STARTED', threadId, runId },
      { type: 'TEXT_MESSAGE_START', messageId, role: 'assistant' },
      {
        type: 'CUSTOM',
        name: 'agent-process',
        value: {
          ...baseStep,
          dagGeneration: dagGenerationSnapshot({ revision: 1 }, [
            dagGenerationUnit({ id: 'api', kind: 'backend' })
          ])
        }
      },
      {
        type: 'CUSTOM',
        name: 'agent-process',
        value: {
          ...baseStep,
          status: 'completed',
          dagGeneration: dagGenerationSnapshot({ revision: 2, phase: 'global_check' }, [
            dagGenerationUnit({ id: 'api', kind: 'backend', status: 'candidate_ready' }),
            dagGenerationUnit({ id: 'page', status: 'candidate_ready' })
          ])
        }
      },
      { type: 'TEXT_MESSAGE_END', messageId },
      { type: 'RUN_FINISHED', threadId, runId, result: {} }
    ]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'content-type': 'text/event-stream' },
      status: 200
    })
  }

  try {
    const session = new AgUiChatSession('thread-dag', 'http://agent.test/workflow/run')
    const result = await session.sendMessage('生成 DAG', { editorMode: 'frontend' })

    assert.equal(result.processSteps.length, 1)
    assert.equal(result.processSteps[0]?.sequence, 3)
    assert.equal(result.processSteps[0]?.status, 'completed')
    assert.deepEqual(
      result.processSteps[0]?.dagGeneration?.units.map((unit) => unit.id),
      ['api', 'page']
    )
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('DAG 前置工作区扫描过滤绝对路径并默认收起完成结果', () => {
  const snapshot = readWorkspaceInspectionSnapshot({
    schemaVersion: '1.0.0',
    revision: 'revision-1234567890',
    cacheHit: true,
    fileManifest: { totalFiles: 128, sourceFiles: 96, truncated: false },
    techStack: ['FastAPI', 'React', 'Vite'],
    projectRoots: [
      { path: 'Backend/app', kind: 'backend' },
      { path: '/private/workspace', kind: 'unsafe' }
    ],
    entrypoints: [{ path: 'Frontend/src/renderer/src/main.tsx', kind: 'frontend_renderer' }],
    codeGraph: { provider: 'none', available: false },
    workspaceSnapshotPath: '/private/workspace/cache/snapshot.json'
  })
  assert.ok(snapshot)

  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      loading: false,
      steps: [
        {
          id: 'workflow:inspect_workspace',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 工作区快照检查',
          detail: '已索引 128 个文件',
          sequence: 1,
          workspaceInspection: snapshot
        }
      ]
    })
  )

  assert.equal(snapshot.projectRoots.length, 1)
  assert.match(markup, /WORKSPACE SCAN/)
  assert.match(markup, /CACHE HIT/)
  assert.match(markup, /FastAPI/)
  assert.match(markup, /Backend\/app/)
  assert.match(markup, /代码图暂不可用/)
  assert.equal((markup.match(/ open=""/g) || []).length, 1)
  assert.doesNotMatch(markup, /private\/workspace|snapshot\.json/)
})

test('二次修改的工作区扫描完成后默认收起大图', () => {
  const snapshot = readWorkspaceInspectionSnapshot({
    schemaVersion: '1.0.0',
    revision: 'revision-direct-scan',
    cacheHit: true,
    fileManifest: { totalFiles: 128, sourceFiles: 96, truncated: false },
    techStack: ['FastAPI', 'React'],
    projectRoots: [{ path: 'Backend/app', kind: 'backend' }],
    entrypoints: [{ path: 'Frontend/src/renderer/src/main.tsx', kind: 'frontend_renderer' }],
    codeGraph: { provider: 'none', available: false }
  })
  assert.ok(snapshot)

  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      conversation: true,
      loading: false,
      steps: [
        {
          id: 'direct:scan_workspace_code',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 扫描工作区代码',
          detail: '已索引 128 个文件',
          sequence: 1,
          nodeName: 'scan_workspace_code',
          workspaceInspection: snapshot
        }
      ]
    })
  )

  assert.match(markup, /扫描工作区代码/)
  assert.match(markup, /WORKSPACE SCAN/)
  assert.equal((markup.match(/ open=""/g) || []).length, 1)
})

test('AG-UI 工作区完成帧解析并保留结构化扫描结果', async () => {
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body)) as Record<string, unknown>
    const threadId = String(request.threadId)
    const runId = String(request.runId)
    const events = [
      { type: 'RUN_STARTED', threadId, runId },
      {
        type: 'CUSTOM',
        name: 'agent-process',
        value: {
          id: 'workflow:inspect_workspace',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 工作区快照检查',
          detail: '已索引 64 个文件',
          sequence: 2,
          workspaceInspection: {
            schemaVersion: '1.0.0',
            revision: 'live-revision',
            cacheHit: false,
            fileManifest: { totalFiles: 64, sourceFiles: 48, truncated: false },
            techStack: ['React'],
            projectRoots: [{ path: 'frontend/src', kind: 'frontend' }],
            entrypoints: [],
            codeGraph: { provider: 'none', available: false }
          }
        }
      },
      { type: 'RUN_FINISHED', threadId, runId, result: {} }
    ]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'content-type': 'text/event-stream' },
      status: 200
    })
  }

  try {
    const session = new AgUiChatSession('thread-workspace', 'http://agent.test/workflow/run')
    const result = await session.sendMessage('检查工作区', { editorMode: 'frontend' })
    assert.equal(result.processSteps[0]?.workspaceInspection?.revision, 'live-revision')
    assert.equal(result.processSteps[0]?.workspaceInspection?.fileManifest.sourceFiles, 48)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('工作区检查详情优先从完成事件恢复并兼容旧状态字段', () => {
  const eventSteps = processStepsForDisplay(undefined, {
    runId: 'run-workspace-event',
    threadId: 'thread-workspace-event',
    summary: { status: 'completed' },
    events: [
      {
        type: 'workflow.node.completed',
        nodeName: 'inspect_workspace',
        node: { label: '工作区快照检查' },
        status: 'completed',
        data: {
          detail: {
            workspaceInspection: {
              schemaVersion: '1.0.0',
              revision: 'event-revision',
              cacheHit: false,
              fileManifest: { totalFiles: 20, sourceFiles: 12, truncated: false },
              techStack: ['React'],
              projectRoots: [{ path: 'frontend/src', kind: 'frontend' }],
              entrypoints: [],
              codeGraph: { provider: 'none', available: false }
            }
          }
        }
      }
    ],
    state: {
      workspace_snapshot_summary: {
        schema_version: 'legacy',
        workspace_revision: 'state-should-not-win',
        file_manifest: { total_files_indexed: 1, source_files_indexed: 1 }
      }
    }
  })
  assert.equal(eventSteps?.[0].workspaceInspection?.revision, 'event-revision')
  assert.equal(eventSteps?.[0].workspaceInspection?.fileManifest.totalFiles, 20)

  const legacySteps = processStepsForDisplay(undefined, {
    runId: 'run-workspace-legacy',
    threadId: 'thread-workspace-legacy',
    summary: { status: 'completed' },
    events: [
      {
        type: 'workflow.node.completed',
        nodeName: 'inspect_workspace',
        node: { label: '工作区快照检查' },
        status: 'completed',
        message: '完成：工作区快照检查',
        data: { stateDelta: { timeline: ['inspect_workspace:cache_hit'] } }
      }
    ],
    state: {
      workspace_snapshot_summary: {
        schema_version: '1.0.0',
        workspace_revision: 'legacy-revision',
        tech_stack: ['React'],
        project_roots: [{ path: 'frontend/src', kind: 'frontend' }],
        entrypoints: [],
        file_manifest: {
          total_files_indexed: 42,
          source_files_indexed: 30,
          truncated: true
        },
        code_graph: { provider: 'none', available: false }
      }
    }
  })

  assert.equal(legacySteps?.[0].workspaceInspection?.revision, 'legacy-revision')
  assert.equal(legacySteps?.[0].workspaceInspection?.fileManifest.sourceFiles, 30)
  assert.equal(legacySteps?.[0].workspaceInspection?.cacheHit, true)
})

test('DAG 快照解析和展示不暴露模型原文或内部 JSON', () => {
  const snapshot = readDagGenerationSnapshot({
    ...dagGenerationSnapshot({ phase: 'persisting_pending' }, [
      dagGenerationUnit({
        id: 'page:home',
        status: 'candidate_ready',
        candidateTaskCount: 1,
        issues: [
          {
            code: 'unit.contract',
            level: 'unit',
            category: 'generation',
            unitIds: ['page:home'],
            retryUnitIds: ['page:home'],
            retryable: true,
            message: '候选任务已通过修复'
          }
        ]
      })
    ]),
    agent_note: 'raw-model-output',
    buildTaskPlanPath: '/workspace/build-task-plan.json',
    candidateTaskId: 'candidate:secret'
  })
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      loading: false,
      steps: [
        {
          id: 'workflow:prepare_build_tasks',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 构建任务 DAG 生成',
          detail: '任务数=1',
          sequence: 1,
          dagGeneration: snapshot
        }
      ]
    })
  )

  assert.ok(snapshot)
  assert.match(markup, /任务生成进度/)
  assert.equal(snapshot.units[0].id, 'page:home')
  assert.match(markup, /未命名页面/)
  assert.match(markup, /新增 1 项任务/)
  assert.doesNotMatch(markup, /page:home|retained 0 \/ candidate 1/)
  assert.doesNotMatch(
    JSON.stringify(snapshot),
    /raw-model-output|\/workspace\/build-task-plan\.json|candidate:secret/
  )
})

test('历史会话从节点完成事件恢复当前 DAG 生成详情', () => {
  const steps = processStepsForDisplay(undefined, {
    runId: 'run-dag-history',
    threadId: 'thread-dag-history',
    summary: { status: 'completed' },
    events: [
      {
        type: 'workflow.node.completed',
        nodeName: 'prepare_build_tasks',
        node: { label: '构建任务 DAG 生成' },
        status: 'completed',
        data: {
          detail: {
            dagGeneration: dagGenerationSnapshot({ phase: 'persisting_pending' }, [
              dagGenerationUnit({ id: 'page:home', status: 'candidate_ready' })
            ])
          }
        }
      }
    ]
  })

  assert.equal(steps?.[0].dagGeneration?.units[0]?.id, 'page:home')
})

test('实体数据源绑定把只读计划更新挂到正确执行轮次并默认展开', () => {
  const projectPlanUpdate = readProjectPlanUpdate({
    format: 'markdown',
    readOnly: true,
    documentName: 'project-plan.md',
    status: 'confirmed',
    targetType: 'page',
    targetId: 'inventory-page',
    summary: { pageCount: 1, endpointCount: 1 },
    sections: [
      {
        id: 'page:inventory-page',
        kind: 'page',
        title: '库存列表',
        subtitle: '/inventory',
        content: '### 库存列表 `/inventory`\n\n#### 页面基本信息\n\n- 页面目标：查看库存'
      },
      {
        id: 'endpoint:inventory-api:list-inventory',
        kind: 'endpoint',
        title: 'GET /api/inventory',
        subtitle: 'API 契约 · inventory-api',
        content: '# 实体数据源绑定：GET /api/inventory\n\n## 一、数据用途\n\n- 用途：查询库存'
      }
    ]
  })
  assert.ok(projectPlanUpdate)

  const steps = processStepsForDisplay(
    [
      {
        id: 'workflow:entity_source_binding',
        kind: 'workflow',
        status: 'completed',
        title: '已完成 实体数据源绑定',
        detail: '项目计划书已更新',
        sequence: 1,
        nodeName: 'entity_source_binding',
        attempt: 1
      },
      {
        id: 'workflow:entity_source_binding:2',
        kind: 'workflow',
        status: 'completed',
        title: '已完成 实体数据源绑定',
        detail: '项目计划书已更新',
        sequence: 2,
        nodeName: 'entity_source_binding',
        attempt: 2
      }
    ],
    {
      runId: 'run-plan-update',
      threadId: 'thread-plan-update',
      summary: { status: 'completed' },
      events: [
        {
          type: 'workflow.node.completed',
          nodeName: 'entity_source_binding',
          status: 'completed',
          attempt: 2,
          data: { detail: { projectPlanUpdate } }
        }
      ]
    }
  )

  assert.equal(steps?.[0].projectPlanUpdate, undefined)
  assert.equal(steps?.[1].projectPlanUpdate?.targetId, 'inventory-page')
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, { loading: false, steps: steps?.slice(1) || [] })
  )
  assert.match(markup, /PROJECT PLAN UPDATE/)
  assert.match(markup, /项目计划书本次更新/)
  assert.match(markup, /只读/)
  assert.match(markup, /库存列表/)
  assert.match(markup, /GET \/api\/inventory/)
  assert.match(markup, /<details[^>]*open=""/)
  assert.doesNotMatch(markup, /动作详情/)
})

test('损坏或缺失的计划更新快照继续使用旧动作摘要', () => {
  assert.equal(
    readProjectPlanUpdate({
      format: 'markdown',
      readOnly: true,
      status: 'confirmed',
      targetType: 'page',
      targetId: 'inventory-page',
      documentName: 'project-plan.md',
      sections: []
    }),
    undefined
  )

  const steps = processStepsForDisplay(undefined, {
    runId: 'run-plan-update-legacy',
    threadId: 'thread-plan-update-legacy',
    summary: { status: 'completed' },
    events: [
      {
        type: 'workflow.node.completed',
        nodeName: 'entity_source_binding',
        node: { label: '实体数据源绑定' },
        status: 'completed',
        message: '项目计划书已更新'
      }
    ]
  })
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, { loading: false, steps: steps || [] })
  )
  assert.match(markup, /项目计划书已更新/)
  assert.doesNotMatch(markup, /PROJECT PLAN UPDATE/)
})

test('集成测试步骤渲染具体检查项而不是数字详情', () => {
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      loading: false,
      steps: [
        {
          id: 'workflow:integration_test',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 集成测试与质量门禁',
          detail: '已完成 2/2 项，通过 1 项，跳过 1 项',
          sequence: 1,
          checks: [
            {
              id: 'frontend_build',
              name: '前端构建检查',
              status: 'passed',
              required: true
            },
            {
              id: 'frontend_lint',
              name: '前端 lint 通过',
              status: 'skipped',
              required: false
            },
            {
              id: 'frontend_unit_tests',
              name: '前端单元测试',
              status: 'passed',
              required: true,
              passedTests: 3,
              totalTests: 3
            }
          ]
        }
      ]
    })
  )

  assert.match(markup, /前端构建检查/)
  assert.match(markup, /前端 lint 通过/)
  assert.match(markup, /测试检查步骤/)
  assert.doesNotMatch(markup, /QUALITY GATE|REQUIRED|OPTIONAL/)
  assert.match(markup, /已通过/)
  assert.match(markup, /已跳过/)
  assert.match(markup, /通过 3\/3 个测试/)
  assert.doesNotMatch(markup, /<pre>[^<]*已完成 2\/2 项，通过 1 项，跳过 1 项/)
})

test('测试修复保留读取、编辑和验证调用，默认收起且仅在调用链展示当前文件', () => {
  for (const nodeName of ['small_task_repair', 'unit_test_repair']) {
    const steps: ProcessStepRecord[] = [
      {
        id: 'repair',
        kind: 'workflow',
        status: 'running',
        title: '正在执行 局部修复任务',
        detail: '正在执行修复',
        sequence: 1,
        nodeName,
        attempt: 1
      },
      {
        id: 'read',
        kind: 'tool',
        status: 'completed',
        title: 'read_file',
        detail: '已完成读取文件：/backend/src/App.java',
        sequence: 2,
        nodeName,
        attempt: 1
      },
      {
        id: 'edit',
        kind: 'tool',
        status: 'running',
        title: 'edit_file',
        detail: '正在编辑文件：/backend/src/App.java',
        sequence: 3,
        nodeName,
        attempt: 1
      },
      {
        id: 'verify',
        kind: 'command',
        status: 'completed',
        title: 'execute',
        detail: '已完成执行项目验证命令',
        sequence: 4,
        nodeName,
        attempt: 1
      },
      {
        id: 'build-tool',
        kind: 'tool',
        status: 'completed',
        title: 'read_file',
        detail: '不重复展示 Build 工具',
        sequence: 5,
        nodeName: 'build'
      }
    ]
    const displayed = processStepsForMessageDisplay(steps, undefined) || []
    assert.deepEqual(
      displayed.map((step) => step.id),
      ['repair', 'read', 'edit', 'verify']
    )
    const markup = renderToStaticMarkup(
      createElement(ProcessSteps, { loading: true, steps: displayed })
    )
    assert.match(markup, /正在执行局部修复任务/)
    assert.match(markup, /正在编辑文件：\/backend\/src\/App.java/)
    assert.doesNotMatch(markup, /已记录 3 次调用/)
    assert.match(markup, /aria-expanded="false"/)
    assert.match(markup, /展开调用链/)
    assert.doesNotMatch(markup, /tool-activity-chain-body/)
    assert.doesNotMatch(markup.split('aria-label="工具调用链"')[0], /App\.java|正在编辑文件/)
    assert.match(markup, /edit_file/)
  }
})

test('单次修复工具直接展示主题文件活动，不提供子步骤展开交互', () => {
  for (const nodeName of ['small_task_repair', 'unit_test_repair']) {
    for (const kind of ['tool', 'command'] as const) {
      for (const status of ['running', 'completed', 'failed'] as const) {
        const markup = renderToStaticMarkup(
          createElement(ProcessStep, {
            conversation: false,
            isLast: true,
            settled: status !== 'running',
            waitingForInput: false,
            waitingPrompt: '',
            step: {
              id: 'call',
              kind,
              status,
              title: kind === 'tool' ? 'read_file' : 'execute',
              detail: '正在读取文件：/frontend/src/pages/中文 页面.tsx',
              sequence: 2,
              nodeName,
              attempt: 1
            }
          })
        )
        assert.match(markup, /正在读取文件：\/frontend\/src\/pages\/中文 页面\.tsx/)
        assert.match(markup, /repair-tool-row-file/)
        assert.doesNotMatch(markup, /<details|<summary|<button|动作详情/)
        assert.doesNotMatch(markup, /AUTO REPAIR|局部修复任务已完成|repair-in-progress/)
      }
    }
  }
})

test('重启后继续测试修复，不从 checkpoint timeline 补入开发阶段步骤', () => {
  const checkpointTimeline = [
    'inspect_workspace',
    'prepare_build_tasks',
    'build',
    'unit_test',
    'test_phase_confirmation',
    'integration_test'
  ]
  const repairStep: ProcessStepRecord = {
    id: 'workflow:small_task_repair',
    kind: 'workflow',
    status: 'running',
    title: '正在执行 局部修复任务',
    detail: '正在分析失败原因并准备局部修复。',
    sequence: 1,
    nodeName: 'small_task_repair',
    attempt: 1
  }
  const toolStep: ProcessStepRecord = {
    id: 'repair-read',
    kind: 'tool',
    status: 'running',
    title: 'read_file',
    detail: '正在读取文件：/frontend/src/App.tsx',
    sequence: 2,
    nodeName: 'small_task_repair',
    attempt: 1
  }
  const workflow: WorkflowRunPayload = {
    runId: 'recovery-child',
    threadId: 'test-thread',
    summary: { status: 'running', phase: 'small_task_repair' },
    events: [
      {
        type: 'workflow.run.started',
        status: 'running',
        data: { resumeFrom: 'small_task_repair' }
      },
      {
        type: 'workflow.node.started',
        status: 'running',
        nodeName: 'small_task_repair',
        attempt: 1
      }
    ],
    state: { ...({ timeline: checkpointTimeline }), ...({ timeline: checkpointTimeline }) }}
  // 持久化再加载仍使用当前 Run 的边界，不能把来源 checkpoint 的完成记录带进新消息。
  const restoredWorkflow: WorkflowRunPayload = JSON.parse(JSON.stringify(workflow))
  for (const currentWorkflow of [workflow, restoredWorkflow]) {
    assert.equal(processStepsForDisplay(undefined, currentWorkflow), undefined)
    const displayed = processStepsForMessageDisplay([repairStep, toolStep], currentWorkflow) || []
    assert.deepEqual(
      displayed.map((step) => step.id),
      [repairStep.id, toolStep.id]
    )
    const markup = renderToStaticMarkup(
      createElement(ProcessSteps, { loading: true, steps: displayed })
    )
    assert.match(markup, /局部修复任务/)
    assert.doesNotMatch(
      markup,
      /扫描工作区代码|构建任务 DAG|代码生成与构建协调|开发阶段单元测试|开发完成与测试阶段确认/
    )
  }
  const completedWorkflow: WorkflowRunPayload = {
    ...workflow,
    events: [
      ...workflow.events,
      {
        type: 'workflow.node.completed',
        nodeName: 'integration_test',
        status: 'failed',
        attempt: 1,
        node: { id: 'integration_test', label: '集成测试与质量门禁' }
      }
    ]
  }
  const steps = processStepsForDisplay([repairStep, toolStep], completedWorkflow) || []
  assert.deepEqual(steps.map((step) => step.nodeName).sort(), [
    'integration_test',
    'small_task_repair',
    'small_task_repair'
  ])
})

test('只有节点开始事件的恢复快照也不使用来源 timeline 伪造完成步骤', () => {
  const workflow: WorkflowRunPayload = {
    runId: 'repair-run',
    threadId: 'test-thread',
    summary: { status: 'running', phase: 'integration_test' },
    events: [{ type: 'workflow.node.started', nodeName: 'integration_test', status: 'running' }],
    state: { timeline: ['inspect_workspace', 'prepare_build_tasks', 'build', 'unit_test'] }
  }
  assert.equal(processStepsForMessageDisplay(undefined, workflow), undefined)
})

test('多轮局部修复工具只属于对应轮次，未归属工具仍可查看', () => {
  const steps: ProcessStepRecord[] = [
    {
      id: 'round1',
      kind: 'workflow',
      status: 'completed',
      title: '修复完成',
      detail: '',
      sequence: 1,
      nodeName: 'small_task_repair',
      attempt: 1
    },
    {
      id: 'read1',
      kind: 'tool',
      status: 'completed',
      title: 'read_file',
      detail: '',
      sequence: 2,
      nodeName: 'small_task_repair',
      attempt: 1
    },
    {
      id: 'round2',
      kind: 'workflow',
      status: 'running',
      title: '修复中',
      detail: '',
      sequence: 3,
      nodeName: 'small_task_repair',
      attempt: 2
    },
    {
      id: 'read2',
      kind: 'tool',
      status: 'running',
      title: 'read_file',
      detail: '',
      sequence: 4,
      nodeName: 'small_task_repair',
      attempt: 2
    },
    {
      id: 'orphan',
      kind: 'tool',
      status: 'failed',
      title: 'read_file',
      detail: '',
      sequence: 5,
      nodeName: 'unit_test_repair',
      attempt: 1
    }
  ]
  const items = buildProcessDisplayItems(steps, false)
  assert.deepEqual(
    items.map((item) =>
      item.kind === 'step'
        ? [item.step.id, item.toolSteps?.map((tool) => tool.id)]
        : ['orphan', item.steps.map((tool) => tool.id)]
    ),
    [
      ['round1', ['read1']],
      ['round2', ['read2']],
      ['orphan', ['orphan']]
    ]
  )
})

test('局部修复完成态展示紫色结果卡并隐藏普通动作详情', () => {
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      loading: false,
      steps: [
        {
          id: 'workflow:small_task_repair',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 局部修复任务',
          detail: 'SmallTask Agent 已处理 9 个结果，剩余任务=1',
          sequence: 1,
          nodeName: 'small_task_repair',
          attempt: 1
        }
      ]
    })
  )

  assert.doesNotMatch(markup, /AUTO REPAIR|COMPLETE/)
  assert.match(markup, /局部修复任务已完成/)
  assert.match(markup, /repair-completed/)
  assert.match(markup, /aria-busy="false"/)
  assert.match(markup, /SmallTask Agent 已处理 9 个结果/)
  assert.doesNotMatch(markup, /动作详情/)
})

test('单元测试生成期间展示运行中的测试检查步骤', () => {
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      loading: true,
      steps: [
        {
          id: 'workflow:integration_test',
          kind: 'workflow',
          status: 'running',
          title: '正在执行 集成测试与质量门禁',
          detail: '正在生成单元测试。',
          sequence: 1,
          checks: [
            {
              id: 'frontend_test_generation',
              name: '前端单元测试生成检查',
              status: 'running',
              required: true,
              evidence: '正在调用 TestGeneration Agent 生成或更新受影响的单元测试文件。'
            }
          ]
        }
      ]
    })
  )

  assert.match(markup, /测试检查步骤/)
  assert.match(markup, /前端单元测试生成检查/)
  assert.match(markup, /正在调用 TestGeneration Agent/)
  assert.match(markup, /检查中/)
  assert.match(markup, /aria-busy="true"/)
  assert.match(markup, /anticon-spin/)
})

test('单测生成检查在说明下方复用开发任务的工具活动与状态图标', () => {
  for (const layer of ['frontend', 'backend']) {
    for (const [status, icon] of [
      ['running', 'loading'],
      ['completed', 'check-circle'],
      ['failed', 'close-circle']
    ] as const) {
      const evidence = '正在调用 TestGeneration Agent 生成或更新受影响的单元测试文件。'
      const activity = {
        callId: 'read-source',
        tool: 'read_file',
        category: 'read',
        status,
        message: `正在读取文件：/${layer}/src/Orders.tsx`
      }
      const checks = readIntegrationTestChecks([
        {
          id: `${layer}_test_generation`,
          name: `${layer === 'frontend' ? '前端' : '后端'}单元测试生成检查`,
          status: 'running',
          required: true,
          evidence,
          activeToolActivity: { ...activity, args: { content: 'PRIVATE CONTENT' } }
        }
      ])
      assert.deepEqual(checks?.[0].activeToolActivity, activity)
      const markup = renderToStaticMarkup(
        createElement(ProcessSteps, {
          loading: true,
          steps: [
            {
              id: 'workflow:unit_test',
              kind: 'workflow',
              status: 'running',
              title: '正在执行 开发阶段单元测试',
              detail: '',
              sequence: 1,
              nodeName: 'unit_test',
              checks
            }
          ]
        })
      )
      const evidenceIndex = markup.indexOf(evidence)
      const activityIndex = markup.indexOf('workflow-build-tool-activity')
      assert.ok(evidenceIndex >= 0 && activityIndex > evidenceIndex)
      assert.match(markup, new RegExp(activity.message))
      const toolIcon = markup.match(
        /workflow-build-tool-activity-icon[^>]*>([\s\S]*?)<\/span>/
      )?.[1]
      assert.ok(toolIcon)
      assert.match(toolIcon, new RegExp(`data-icon="${icon}"`))
      assert.doesNotMatch(markup, /PRIVATE CONTENT|工具调用链/)
    }
  }
})

test('单测工具活动不进入完成检查、其他检查和持久化历史', () => {
  const activity = { callId: 'read', tool: 'read_file', status: 'running', message: '读取文件' }
  for (const [id, status, tool] of [
    ['frontend_test_generation', 'passed', 'read_file'],
    ['backend_test_generation', 'failed', 'read_file'],
    ['frontend_test_generation', 'skipped', 'read_file'],
    ['frontend_build', 'running', 'read_file'],
    ['frontend_test_generation', 'running', 'execute'],
    ['frontend_test_generation', 'running', 'toString']
  ]) {
    const checks = readIntegrationTestChecks([
      {
        id,
        name: '测试检查',
        status,
        required: true,
        activeToolActivity: { ...activity, tool }
      }
    ])
    assert.equal(checks?.[0].activeToolActivity, undefined)
  }
  const persisted = normalizePersistentSessionMessage({
    id: 1,
    role: 'assistant',
    content: '',
    createdAt: 1,
    processSteps: [
      {
        id: 'workflow:unit_test',
        kind: 'workflow',
        status: 'running',
        title: '单元测试',
        detail: '',
        sequence: 1,
        checks: [
          {
            id: 'frontend_test_generation',
            name: '测试生成',
            status: 'running',
            required: true,
            activeToolActivity: activity
          }
        ]
      }
    ]
  })
  assert.doesNotMatch(JSON.stringify(persisted), /activeToolActivity|读取文件/)
})

test('各阶段跳过和执行的对话使用中文选项标签，协议答案保持不变', () => {
  for (const [mode, header, skipLabel, runLabel] of [
    ['unit_test_confirmation', '单元测试', '不执行单元测试', '执行单元测试'],
    ['frontend_performance_confirmation', '前端性能测试', '跳过性能测试', '执行性能测试']
  ] as const) {
    const workflow: WorkflowRunPayload = {
      runId: 'run-test-choice',
      threadId: 'thread-test-choice',
      events: [],
      summary: {
        request: '开发年龄录入页面',
        status: 'requires_user_input',
        clarification: {
          mode,
          status: 'requires_user_input',
          questions: [
            {
              id: mode,
              header,
              question: `是否执行${header}？`,
              type: 'choice',
              options: [
                { label: runLabel, value: 'run' },
                { label: skipLabel, value: 'skip' }
              ]
            }
          ]
        }
      }
    }
    for (const decision of ['skip', 'run'] as const) {
      const answers = { [mode]: decision }
      const message = buildClarificationContinuationMessage(workflow, answers)
      assert.match(message, new RegExp(`回答：${decision === 'skip' ? skipLabel : runLabel}`))
      assert.doesNotMatch(message, /回答：(skip|run)/)
      assert.deepEqual(answers, { [mode]: decision })
    }
    assert.match(
      buildClarificationContinuationMessage(workflow, {
        [mode]: { selected: ['skip'], other: '下次再执行' }
      }),
      new RegExp(`已选：${skipLabel}；其他补充：下次再执行`)
    )
    assert.match(
      buildClarificationContinuationMessage(workflow, { [mode]: ['run'] }),
      new RegExp(`回答：${runLabel}`)
    )
    workflow.summary.clarification!.questions![0].type = 'text'
    assert.match(buildClarificationContinuationMessage(workflow, { [mode]: 'run' }), /回答：run/)
  }
})

test('构建完成后按执行和不执行顺序展示单元测试确认按钮', () => {
  const markup = renderWorkflowRunCard({
    interactionAvailability: 'active',
    workflow: {
      runId: 'run-unit-test-confirmation',
      threadId: 'thread-unit-test-confirmation',
      summary: {
        status: 'requires_user_input',
        phase: 'integration_test',
        message: '项目预览已就绪，请确认是否符合预期。 预览地址：http://127.0.0.1:3000。',
        clarification: {}
      },
      state: {
        clarification: {
          mode: 'unit_test_confirmation',
          status: 'requires_user_input',
          message:
            '构建检查已完成，单元测试不是必须步骤，可以选择跳过。跳过单元测试不会对代码质量产生较大影响。',
          questions: [
            {
              id: 'unit_test_confirmation',
              header: '单元测试',
              question: '是否执行单元测试？',
              type: 'choice',
              options: [
                { label: '执行单元测试', value: 'run' },
                { label: '不执行单元测试', value: 'skip' }
              ]
            }
          ]
        }
      },
      events: []
    }
  })

  assert.match(
    markup,
    /构建检查已完成，单元测试不是必须步骤，可以选择跳过。跳过单元测试不会对代码质量产生较大影响。/
  )
  assert.match(markup, />执行单元测试<.*>不执行单元测试</)
  assert.doesNotMatch(markup, /是，跳过单元测试|否，继续执行/)
  assert.match(markup, /待确认事项/)
  assert.doesNotMatch(markup, /项目预览已就绪/)
  assert.doesNotMatch(markup, /127\.0\.0\.1:3000/)
})

test('单元测试左右按钮提交对应决策，并保留禁用状态与默认文案', () => {
  for (const disabled of [false, true]) {
    const decisions: Array<'skip' | 'run'> = []
    const panel = UnitTestConfirmationPanel({
      disabled,
      onSubmit: (decision) => decisions.push(decision)
    })
    assert.match(renderToStaticMarkup(panel), /跳过单元测试不会对代码质量产生较大影响。/)
    const actions = Children.toArray(panel.props.children).find(
      (child) => isValidElement(child) && child.type === 'div'
    )
    assert.ok(isValidElement<{ children: ReactNode }>(actions))
    const buttons = Children.toArray(actions.props.children)
    for (const [index, label] of ['执行单元测试', '不执行单元测试'].entries()) {
      const button = buttons[index]
      assert.ok(
        isValidElement<{ children: string; disabled: boolean; onClick: () => void }>(button)
      )
      assert.equal(button.props.children, label)
      assert.equal(button.props.disabled, disabled)
      if (!disabled) button.props.onClick()
    }
    assert.deepEqual(decisions, disabled ? [] : ['run', 'skip'])
  }
})

test('性能测试确认按执行和跳过顺序展示，并提交对应动作', () => {
  for (const disabled of [false, true]) {
    const decisions: Array<'skip' | 'run'> = []
    const panel = FrontendPerformanceConfirmationPanel({
      disabled,
      onSubmit: (decision) => decisions.push(decision)
    })
    const markup = renderToStaticMarkup(panel)
    assert.match(markup, /构建检查已完成。.*是否执行前端性能测试？/)
    assert.match(markup, />执行性能测试<.*>跳过性能测试</)
    assert.doesNotMatch(markup, /是否跳过|是，|否，|单元测试已完成/)
    const actions = Children.toArray(panel.props.children).find(
      (child) => isValidElement(child) && child.type === 'div'
    )
    assert.ok(isValidElement<{ children: ReactNode }>(actions))
    const buttons = Children.toArray(actions.props.children)
    for (const [index, label] of ['执行性能测试', '跳过性能测试'].entries()) {
      const button = buttons[index]
      assert.ok(
        isValidElement<{ children: string; disabled: boolean; onClick: () => void }>(button)
      )
      assert.equal(button.props.children, label)
      assert.equal(button.props.disabled, disabled)
      if (!disabled) button.props.onClick()
    }
    assert.deepEqual(decisions, disabled ? [] : ['run', 'skip'])
  }
})

test('工作流确认卡展示性能测试执行和跳过动作', () => {
  const markup = renderWorkflowRunCard({
    interactionAvailability: 'active',
    workflow: {
      runId: 'run-performance-confirmation',
      threadId: 'thread-performance-confirmation',
      summary: {
        status: 'requires_user_input',
        phase: 'integration_test',
        clarification: {
          mode: 'frontend_performance_confirmation',
          status: 'requires_user_input',
          questions: [
            {
              id: 'frontend_performance_confirmation',
              header: '前端性能测试',
              question: '是否执行前端性能测试？',
              type: 'choice',
              allowOther: false,
              options: [
                { label: '执行性能测试', value: 'run' },
                { label: '跳过性能测试', value: 'skip' }
              ]
            }
          ]
        }
      },
      events: []
    }
  })
  assert.match(markup, />执行性能测试<.*>跳过性能测试</)
  assert.doesNotMatch(markup, /是，跳过性能测试|否，继续执行/)
})

test('项目启动节点不展示已过期的前端性能测试确认', () => {
  const markup = renderWorkflowRunCard({
      interactionAvailability: 'stale',
      workflow: {
        runId: 'run-launch-with-stale-performance-confirmation',
        threadId: 'thread-launch-with-stale-performance-confirmation',
        summary: {
          status: 'running',
          phase: 'launch_project',
          clarification: {
            mode: 'frontend_performance_confirmation',
            status: 'requires_user_input',
            message: '构建检查已完成。是否执行前端性能测试？',
            questions: [
              {
                id: 'frontend_performance_confirmation',
                header: '前端性能测试',
                question: '是否执行前端性能测试？',
                type: 'choice',
                options: [
                  { label: '执行性能测试', value: 'run' },
                  { label: '跳过性能测试', value: 'skip' }
                ]
              }
            ]
          }
        },
        events: []
      }
  })

  assert.match(markup, /正在启动项目预览/)
  assert.doesNotMatch(markup, /是否执行前端性能测试/)
  assert.doesNotMatch(markup, /执行性能测试|跳过性能测试/)
  assert.doesNotMatch(markup, /待确认事项/)
  assert.doesNotMatch(markup, /该确认已提交或已失效/)
})

test('UI 确认过渡帧缺少 clarification 时仍可正常渲染', () => {
  assert.doesNotThrow(() =>
    renderWorkflowRunCard({
        interactionAvailability: 'active',
        workflow: {
          runId: 'run-ui-confirmation-transition',
          threadId: 'thread-ui-confirmation-transition',
          summary: {
            status: 'running',
            phase: 'ui_confirmation',
            message: '正在跳过 UI 设计并进入技术规划。'
          },
          events: [],
          state: { ...({}), ...({}) }}
    })
  )
})

test('正式工作流仅在开发交接展示代码差异', () => {
  const workflow = (phase: string): WorkflowRunPayload => ({
    runId: `run-${phase}`,
    threadId: 'thread-code-changes',
    summary: { status: 'completed', phase },
    events: []
  })

  assert.equal(workflowShouldShowCodeChanges(workflow('integration_test')), false)
  assert.equal(workflowShouldShowCodeChanges(workflow('test_phase_confirmation')), true)
  assert.equal(workflowShouldShowCodeChanges(workflow('review_phase_confirmation')), false)
  assert.equal(workflowShouldShowCodeChanges(workflow('code_review')), false)
  assert.equal(workflowShouldShowCodeChanges(workflow('acceptance_phase_confirmation')), false)
  assert.equal(workflowShouldShowCodeChanges(workflow('launch_project')), false)
  assert.equal(workflowShouldShowCodeChanges(workflow('acceptance_review')), false)
  assert.equal(workflowShouldShowCodeChanges(workflow('acceptance')), false)
  assert.equal(workflowShouldShowCodeChanges(workflow('finalize_project')), false)
  assert.equal(workflowShouldShowCodeChanges(workflow('completed')), false)
  assert.equal(workflowShouldShowCodeChanges(workflow('conversation')), true)
  assert.equal(workflowCodeChangesBeforeConfirmation(workflow('test_phase_confirmation')), true)
  assert.equal(workflowCodeChangesBeforeConfirmation(workflow('launch_project')), false)
})

test('开发与测试阶段分别保留当前会话', () => {
  const developmentSelected = withSelectedSessionForPhase(
    {},
    'frontend',
    'development',
    'development-session'
  )
  const bothSelected = withSelectedSessionForPhase(
    developmentSelected,
    'frontend',
    'test',
    'test-session'
  )

  assert.equal(
    selectedSessionIdForPhase(bothSelected, 'frontend', 'development'),
    'development-session'
  )
  assert.equal(selectedSessionIdForPhase(bothSelected, 'frontend', 'test'), 'test-session')
})

test('没有详情的步骤保持静态且只有验证步骤可以展开', () => {
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      loading: false,
      steps: [
        {
          id: 'direct:classify_intent',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 识别修改意图',
          detail: '',
          sequence: 10
        },
        {
          id: 'direct:validate_direct_fix',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 验证本次修改',
          detail: '',
          sequence: 80,
          nodeName: 'validate_direct_fix',
          checks: [
            {
              id: 'frontend_build',
              name: '前端构建检查',
              status: 'passed',
              required: true
            }
          ]
        }
      ]
    })
  )

  assert.equal(markup.match(/<details/g)?.length, 2)
  assert.equal(markup.match(/<summary/g)?.length, 2)
  assert.match(markup, /class="[^"]*process-step[^"]*static"/)
  assert.match(markup, /已完成 识别修改意图/)
  assert.match(markup, /前端构建检查/)
})

test('验收阶段步骤只展示标题且等待确认时也不展开动作详情', () => {
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      loading: false,
      waitingForInput: true,
      waitingPrompt: '不应展示的等待提示',
      steps: [
        {
          id: 'workflow:acceptance_phase_confirmation',
          kind: 'workflow',
          status: 'completed',
          title: '已完成 验收阶段确认',
          detail: '不应展示的确认详情',
          nodeName: 'acceptance_phase_confirmation',
          sequence: 1
        },
        {
          id: 'workflow:acceptance_review',
          kind: 'workflow',
          status: 'requires_user_input',
          title: '等待确认 用户验收',
          detail: '验收=False',
          nodeName: 'acceptance_review',
          sequence: 2
        },
        {
          id: 'workflow:launch_project',
          kind: 'workflow',
          status: 'completed',
          title: '已执行 启动本地预览',
          detail: '前后端服务均已就绪，可以开始预览。',
          nodeName: 'launch_project',
          sequence: 3
        },
        {
          id: 'workflow:finalize_project',
          kind: 'workflow',
          status: 'completed',
          title: '已执行 完成项目',
          detail: '正在执行：完成项目',
          nodeName: 'finalize_project',
          sequence: 4
        }
      ]
    })
  )

  assert.equal(markup.match(/<details/g)?.length, 1)
  assert.equal(markup.match(/<summary/g)?.length, 1)
  assert.match(markup, /已完成 验收阶段确认/)
  assert.match(markup, /等待确认 用户验收/)
  assert.match(markup, /已执行 启动本地预览/)
  assert.match(markup, /已执行 完成项目/)
  assert.doesNotMatch(markup, /动作详情|验收=False|前后端服务均已就绪|正在执行：完成项目/)
})

test('结构化步骤存在时隐藏重复 Workflow 摘要并保留真实回复', () => {
  const workflow = {
    runId: 'run-summary',
    threadId: 'thread-summary',
    summary: {
      status: 'requires_user_input',
      message: '项目预览已就绪，请确认是否符合预期。 预览地址：http://127.0.0.1:3000。',
      completedNodeCount: 2,
      failedEventCount: 0,
      timeline: []
    },
    events: [],
    state: { ...({}), ...({}) }}

  assert.equal(
    workflowMessageContentForDisplay(`${workflow.summary.message}\n`, workflow, true),
    ''
  )
  assert.equal(
    workflowMessageContentForDisplay('这是 Agent 生成的最终说明。', workflow, true),
    '这是 Agent 生成的最终说明。'
  )
  assert.equal(
    workflowMessageContentForDisplay(
      'Workflow 等待用户确认/补充：完成 2 个节点，待确认问题 0 个。 预览地址：http://127.0.0.1:3000。',
      undefined,
      true
    ),
    ''
  )
})

test('自由对话完成后仍保留与摘要相同的助手正文', () => {
  const workflow = {
    runId: 'conversation-summary',
    threadId: 'conversation-thread',
    summary: {
      status: 'completed',
      phase: 'conversation',
      intent: 'casual_chat',
      message: '我是 DevAgent Studio。'
    },
    events: [],
    state: { ...({}), ...({}) }}

  assert.equal(
    workflowMessageContentForDisplay('我是 DevAgent Studio。', workflow, true),
    '我是 DevAgent Studio。'
  )
})

test('失败的技术规划隐藏模型 JSON，错误交给底栏且不重复创建卡片', () => {
  const workflow = {
    runId: 'technical-plan-error',
    threadId: 'technical-plan-error-thread',
    summary: {
      status: 'requires_user_input',
      phase: 'technical_planning'
    },
    events: [],
    state: {
      clarification: {
        mode: 'technical_plan_generation_error',
        status: 'requires_user_input',
        message: '技术规划自动修复后仍未通过校验。',
        errors: ['entities[0].fields[0] 缺少 label'],
        questions: []
      }
    }
  }

  assert.equal(isStructuredPlanningWorkflow(workflow), true)
  assert.equal(
    workflowMessageContentForDisplay('{"architecture":{"frontend":"React"}}', workflow, false),
    ''
  )
  const markup = renderWorkflowRunCard({ interactionAvailability: 'active', workflow })
  // 当前错误展示归底栏所有，WorkflowRunCard 明确返回空而不是再造一份错误卡。
  assert.equal(markup, '')
})

test('失败终态仍可根据技术规划节点识别并隐藏历史 JSON', () => {
  const workflow = {
    runId: 'legacy-technical-plan-error',
    threadId: 'legacy-technical-plan-error-thread',
    summary: { status: 'failed', phase: 'failed' },
    events: [{ type: 'workflow.node.failed', nodeName: 'technical_planning' }],
    state: { ...({}), ...({}) }}

  assert.equal(isStructuredPlanningWorkflow(workflow), true)
  assert.equal(workflowMessageContentForDisplay('{"entities":[]}', workflow, true), '')
})

test('技术规划确认不依赖 Markdown confirmationArtifact 也能展示结构化摘要', () => {
  const workflow = {
    runId: 'technical-plan-confirmation',
    threadId: 'technical-plan-confirmation-thread',
    summary: {
      status: 'requires_user_input',
      phase: 'technical_planning',
      clarification: {
        mode: 'technical_plan_confirmation',
        status: 'requires_user_input',
        questions: []
      }
    },
    events: [],
    state: { ...({}), ...({
      technical_plan: {
        artifact_type: 'technical-plan',
        architecture: { frontend: 'React', backend: 'Spring Boot', data: 'MySQL' },
        entities: [],
        api_contracts: [],
        pages: []
      }
    }) }}
  const markup = renderToStaticMarkup(
    createElement(ApplicationPlanningQuestionPanel, {
      onReturnHome: () => undefined,
      onSaveRequirementSpec: async () => undefined,
      onSubmit: () => undefined,
      workflow
    })
  )

  assert.match(markup, /开发技术规划/)
  assert.match(markup, /React/)
  assert.doesNotMatch(markup, /结构化数据暂不可用/)
})

test('技术规划 API 契约面板展示 Contract 与 Endpoint 名称并保留接口说明', () => {
  const endpoint = {
    id: 'orders.list',
    name: '查询订单列表',
    method: 'GET',
    path: '/api/orders',
    summary: '分页查询订单并返回列表展示所需字段。'
  }
  const contract = {
    id: 'orders-api',
    name: '订单管理',
    base_path: '/api/orders',
    entity_ids: ['Order'],
    authentication: 'none',
    endpoints: [endpoint],
    schemas: {}
  }
  const markup = renderToStaticMarkup(
    createElement(ContractSection, {
      contracts: [contract],
      onContractChange: () => undefined,
      onEndpointChange: () => undefined,
      sectionKey: 'api-contracts',
      selectedContract: contract,
      selectedContractId: 'orders-api',
      selectedEndpoint: endpoint,
      selectedEndpointId: 'orders.list'
    })
  )

  assert.match(markup, /订单管理/)
  assert.match(markup, /查询订单列表/)
  assert.match(markup, /\/api\/orders/)
  assert.match(markup, /分页查询订单并返回列表展示所需字段/)

  const missingNameMarkup = renderToStaticMarkup(
    createElement(ContractSection, {
      contracts: [{ ...contract, name: undefined }],
      onContractChange: () => undefined,
      onEndpointChange: () => undefined,
      sectionKey: 'api-contracts',
      selectedContract: { ...contract, name: undefined },
      selectedContractId: 'orders-api',
      selectedEndpoint: { ...endpoint, name: undefined },
      selectedEndpointId: 'orders.list'
    })
  )

  assert.match(missingNameMarkup, /未命名接口分组/)
  assert.match(missingNameMarkup, /未命名接口/)
})

test('技术规划确认卡展示修改入口，其他计划确认保持原有放弃入口', () => {
  const technicalMarkup = renderToStaticMarkup(
    createElement(PlanConfirmationCard, {
      disabled: false,
      onAbandon: () => undefined,
      onConfirm: () => undefined,
      onRevise: () => undefined,
      plan: {
        artifact_type: 'technical-plan',
        architecture: {},
        entities: [],
        api_contracts: [],
        pages: []
      },
      planType: 'technical',
      requiresConfirmation: true,
      title: '技术规划'
    })
  )
  const projectMarkup = renderToStaticMarkup(
    createElement(PlanConfirmationCard, {
      disabled: false,
      onAbandon: () => undefined,
      onConfirm: () => undefined,
      onRevise: () => undefined,
      plan: { app: { name: '测试应用' } },
      planType: 'project',
      requiresConfirmation: true,
      title: '项目计划'
    })
  )

  assert.match(technicalMarkup, /修\s*改/)
  assert.doesNotMatch(technicalMarkup, /放\s*弃/)
  assert.match(projectMarkup, /放\s*弃/)
})

test('技术规划修改意见映射为 revise 并保留原始请求', () => {
  const workflow = {
    runId: 'technical-plan-revision-submission',
    threadId: 'technical-plan-revision-submission-thread',
    summary: { status: 'requires_user_input' },
    events: [],
    state: { ...({}), ...({
      application_planning_interrupt: {
        gateId: 'technical_plan:current-revision',
        artifactRevision: 'current-revision',
        clarification: { mode: 'technical_plan_confirmation' }
      }
    }) }}

  const submission = technicalPlanConfirmationSubmission(
    workflow,
    { technical_plan_confirmation: '为订单列表补充分页 API。' },
    '为订单列表补充分页 API。'
  )

  assert.deepEqual(submission, {
    gateId: 'technical_plan:current-revision',
    artifact: 'technical_plan',
    artifactRevision: 'current-revision',
    action: 'revise',
    request: '为订单列表补充分页 API。'
  })
})

test('Electron 会话持久化保留 Agent 步骤、检查清单和工具调用', () => {
  const message = normalizePersistentSessionMessage({
    id: 1,
    role: 'assistant',
    content: 'done',
    createdAt: 2,
    processSteps: [
      {
        id: 'workflow:integration_test',
        kind: 'workflow',
        status: 'completed',
        title: '已完成 集成测试与质量门禁',
        detail: '检查完成',
        sequence: 1,
        checks: [
          {
            id: 'frontend_build',
            name: '前端构建检查',
            status: 'passed',
            required: true,
            evidence: '命令执行通过。'
          }
        ],
        dagGeneration: {
          stages: [
            { id: 'unit_skeleton', name: '生成 Unit DAG 骨架', status: 'completed', detail: '完成' }
          ],
          tasks: [
            {
              id: 'page-home',
              title: '实现首页',
              owner: 'frontend',
              status: 'pending',
              dependencies: [],
              changePaths: ['frontend/Home.tsx'],
              acceptanceCriteria: ['首页可渲染']
            }
          ],
          summary: { unitCount: 1, taskCount: 1 },
          artifacts: []
        },
        workspaceInspection: {
          schemaVersion: '1.0.0',
          revision: 'persisted-revision',
          cacheHit: true,
          fileManifest: { totalFiles: 42, sourceFiles: 30, truncated: false },
          techStack: ['React'],
          projectRoots: [
            { path: 'frontend/src', kind: 'frontend' },
            { path: '/private/workspace', kind: 'unsafe' }
          ],
          entrypoints: [{ path: 'frontend/src/main.tsx', kind: 'frontend_renderer' }],
          codeGraph: { provider: 'none', available: false }
        }
      }
    ],
    toolCalls: [
      {
        id: 'tool-1',
        name: 'read_file',
        args: '{"path":"README.md"}',
        result: 'ok',
        status: 'completed'
      }
    ]
  })

  assert.equal((message.processSteps as Array<Record<string, unknown>>).length, 1)
  assert.equal(
    ((message.processSteps as Array<Record<string, unknown>>)[0].checks as unknown[]).length,
    1
  )
  assert.equal(
    (
      (
        (message.processSteps as Array<Record<string, unknown>>)[0].dagGeneration as Record<
          string,
          unknown
        >
      ).tasks as unknown[]
    ).length,
    1
  )
  const persistedWorkspaceInspection = (message.processSteps as Array<Record<string, unknown>>)[0]
    .workspaceInspection as Record<string, unknown>
  assert.equal(persistedWorkspaceInspection.revision, 'persisted-revision')
  assert.equal((persistedWorkspaceInspection.projectRoots as unknown[]).length, 1)
  assert.doesNotMatch(JSON.stringify(persistedWorkspaceInspection), /private\/workspace/)
  assert.equal((message.toolCalls as Array<Record<string, unknown>>)[0].status, 'completed')
})

test('旧 session 可从 Workflow 完成事件重建 Agent 步骤和检查清单', () => {
  const steps = processStepsForDisplay(undefined, {
    runId: 'run-history',
    threadId: 'thread-history',
    summary: { status: 'requires_user_input' },
    events: [
      {
        type: 'workflow.node.completed',
        nodeName: 'integration_test',
        node: { id: 'integration_test', label: '集成测试与质量门禁' },
        status: 'completed',
        message: '通过=True，检查=2/2',
        data: {
          detail: {
            testReport: {
              checks: [
                {
                  id: 'frontend_build',
                  name: '前端构建检查',
                  passed: true,
                  skipped: false,
                  required: true
                },
                {
                  id: 'frontend_lint',
                  name: '前端 lint 通过',
                  passed: true,
                  skipped: true,
                  required: false
                }
              ]
            }
          }
        }
      },
      {
        type: 'workflow.node.completed',
        nodeName: 'launch_project',
        node: { id: 'launch_project', label: '启动本地预览' },
        status: 'completed',
        message: '预览地址=http://127.0.0.1:3000'
      }
    ]
  })

  assert.deepEqual(
    steps?.map((step) => step.id),
    ['workflow:integration_test', 'workflow:launch_project']
  )
  assert.deepEqual(
    steps?.[0].checks?.map((check) => [check.name, check.status]),
    [
      ['前端构建检查', 'passed'],
      ['前端 lint 通过', 'skipped']
    ]
  )
})

test('多轮构建测试历史按 attempt 展开并把构建卡挂在对应步骤', () => {
  const buildSlice = {
    scope: { type: 'page' as const, targetId: 'orders' },
    tasks: [{ id: 'orders-page', title: '实现订单页', status: 'completed' }],
    summary: { total: 1, completed: 1, failed: 0, pending: 0 }
  }
  const steps = processStepsForDisplay(undefined, {
    runId: 'run-repair-history',
    threadId: 'thread-repair-history',
    summary: { status: 'completed' },
    events: [
      {
        type: 'workflow.node.completed',
        nodeName: 'build',
        node: { label: '代码生成与构建协调' },
        status: 'completed',
        attempt: 1,
        iterationKind: 'initial_build',
        data: { detail: { buildExecutionSlice: buildSlice } }
      },
      {
        type: 'workflow.node.completed',
        nodeName: 'integration_test',
        node: { label: '集成测试与质量门禁' },
        status: 'failed',
        attempt: 1,
        iterationKind: 'initial_test'
      },
      {
        type: 'workflow.node.completed',
        nodeName: 'build',
        node: { label: '代码生成与构建协调' },
        status: 'completed',
        attempt: 2,
        iterationKind: 'repair_build',
        data: { detail: { buildExecutionSlice: buildSlice } }
      },
      {
        type: 'workflow.node.completed',
        nodeName: 'integration_test',
        node: { label: '集成测试与质量门禁' },
        status: 'completed',
        attempt: 2,
        iterationKind: 'retest'
      }
    ]
  })

  assert.deepEqual(
    steps?.map((step) => [step.id, step.status, step.iterationKind]),
    [
      ['workflow:build', 'completed', 'initial_build'],
      ['workflow:integration_test', 'failed', 'initial_test'],
      ['workflow:build:2', 'completed', 'repair_build'],
      ['workflow:integration_test:2', 'completed', 'retest']
    ]
  )
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, { loading: false, steps: steps || [] })
  )
  assert.equal((markup.match(/构建执行/g) || []).length, 2)
  assert.ok(markup.indexOf('构建执行') < markup.indexOf('集成测试与质量门禁'))
})

test('集成测试重试轮次不继承上一轮失败的检查快照', () => {
  const oldChecks = [
    {
      id: 'frontend_build',
      name: '前端构建检查',
      passed: false,
      required: true
    }
  ]
  const steps = processStepsForDisplay(
    [
      {
        id: 'workflow:integration_test',
        kind: 'workflow',
        status: 'failed',
        title: '执行失败 集成测试与质量门禁',
        detail: '上一轮失败',
        sequence: 1,
        nodeName: 'integration_test',
        attempt: 1,
        checks: oldChecks
      },
      {
        id: 'workflow:small_task_repair',
        kind: 'workflow',
        status: 'completed',
        title: '已完成 局部修复任务',
        detail: '修复完成',
        sequence: 2,
        nodeName: 'small_task_repair',
        attempt: 1
      },
      {
        id: 'workflow:integration_test:2',
        kind: 'workflow',
        status: 'running',
        title: '正在执行 集成测试与质量门禁',
        detail: '正在重新执行检查',
        sequence: 3,
        nodeName: 'integration_test',
        attempt: 2,
        checks: [
          {
            id: 'frontend_install',
            name: '前端依赖安装检查',
            status: 'running',
            required: true
          }
        ]
      }
    ],
    {
      runId: 'run-retest-check-reset',
      threadId: 'thread-retest-check-reset',
      summary: { status: 'running', phase: 'integration_test' },
      events: [
        {
          type: 'workflow.node.completed',
          nodeName: 'integration_test',
          status: 'failed',
          attempt: 1,
          data: { detail: { testReport: { checks: oldChecks } } }
        }
      ],
      state: { testReport: { checks: oldChecks } }
    }
  )

  const retestStep = steps?.find((step) => step.id === 'workflow:integration_test:2')
  assert.deepEqual(
    retestStep?.checks?.map((check) => [check.id, check.status]),
    [['frontend_install', 'running']]
  )
})

test('运行中任务默认折叠并只显示最新工具活动', () => {
  const task = {
    id: 'home-page',
    title: '实现概览页',
    description: '生成页面主体',
    status: 'running' as const,
    activeToolActivity: {
      callId: 'edit-home',
      tool: 'edit_file' as const,
      category: 'write' as const,
      status: 'running' as const,
      message: '正在编辑文件：/apps/demo/frontend/src/pages/Home/index.tsx',
      path: '/apps/demo/frontend/src/pages/Home/index.tsx'
    }
  }
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      loading: true,
      steps: [
        {
          id: 'workflow:build',
          kind: 'workflow',
          status: 'running',
          title: '正在执行 代码生成与构建协调',
          detail: '正在执行构建任务：home-page',
          sequence: 1,
          nodeName: 'build',
          buildExecutionSlice: {
            scope: { type: 'page', targetId: 'home' },
            tasks: [task],
            summary: { total: 1, running: 1, completed: 0, failed: 0, pending: 0 }
          }
        }
      ]
    })
  )

  assert.equal((markup.match(/aria-live="polite"/g) || []).length, 1)
  assert.ok(markup.includes('正在编辑文件'))
  assert.ok(markup.includes('workflow-build-tool-activity'))
  assert.equal(buildToolActivityPlacement(task, false), 'header')
  assert.equal(buildToolActivityPlacement(task, true), 'details')
  assert.equal(buildToolActivityPlacement({ ...task, status: 'completed' }, false), undefined)
})

test('构建工具成功显示勾，失败显示叉，运行中显示加载图标', () => {
  for (const [status, icon] of [
    ['completed', 'check-circle'],
    ['failed', 'close-circle'],
    ['running', 'loading']
  ] as const) {
    const markup = renderToStaticMarkup(
      createElement(ProcessSteps, {
        loading: true,
        steps: [
          {
            id: 'workflow:build',
            kind: 'workflow',
            status: 'running',
            title: '正在执行 代码生成与构建协调',
            detail: '正在执行构建任务：home',
            sequence: 1,
            nodeName: 'build',
            buildExecutionSlice: {
              scope: { type: 'page', targetId: 'home' },
              tasks: [
                {
                  id: 'home',
                  title: '实现页面',
                  status: 'running',
                  activeToolActivity: {
                    callId: 'write-home',
                    tool: 'write_file',
                    category: 'write',
                    status,
                    message:
                      status === 'completed'
                        ? '已完成写入文件：/frontend/src/Home.tsx'
                        : '写入文件',
                    path: '/frontend/src/Home.tsx'
                  }
                }
              ]
            }
          }
        ]
      })
    )
    const toolIcon = markup.match(
      /<span class="[^"<>]*workflow-build-tool-activity-icon[^"<>]*"[^>]*>([\s\S]*?)<\/span>/
    )?.[1]
    assert.ok(toolIcon, '构建卡片必须显示当前工具调用图标')
    assert.match(toolIcon, new RegExp(`data-icon="${icon}"`))
  }
})

test('更早的 session 可从 timeline 和 snake_case 测试报告恢复步骤', () => {
  const steps = processStepsForDisplay(undefined, {
    runId: 'run-legacy',
    threadId: 'thread-legacy',
    summary: { status: 'requires_user_input' },
    events: [],
    state: {
      timeline: ['integration_test', 'launch_project', 'integration_test'],
      test_report: {
        checks: [
          {
            id: 'api_contract',
            name: 'API 契约有效',
            passed: true,
            skipped: false,
            required: true
          }
        ]
      }
    }
  })

  assert.deepEqual(
    steps?.map((step) => step.id),
    ['workflow:integration_test', 'workflow:launch_project']
  )
  assert.deepEqual(
    steps?.[0].checks?.map((check) => [check.name, check.status]),
    [['API 契约有效', 'passed']]
  )
})

test('发送清空草稿标签，认证失败可恢复独立快照', () => {
  const selected = [{ name: 'alpha', description: 'instructions' }]
  const optimistic = beginOptimisticSkillSend(selected)

  assert.deepEqual(optimistic.messageSkills, selected)
  assert.deepEqual(optimistic.nextDraftSkills, [])
  assert.deepEqual(rollbackSkillSelection(optimistic.messageSkills), selected)
  assert.notEqual(rollbackSkillSelection(optimistic.messageSkills), optimistic.messageSkills)
  assert.deepEqual(selectedSkillNames(optimistic.messageSkills), ['alpha'])
})

test('会话恢复只保留有效技能名称与描述字段', () => {
  assert.deepEqual(
    normalizeMessageSkills([
      { name: 'alpha', description: 'first', unsafe: true },
      { name: 'alpha', description: 'duplicate' },
      { name: '', description: 'invalid' }
    ]),
    [{ name: 'alpha', description: 'first' }]
  )
})

test('会话恢复保留有效的二次修改交接回执并拒绝残缺回执', () => {
  const normalized = normalizePersistentSessionMessage({
    id: 1,
    role: 'assistant',
    content: '',
    createdAt: 1,
    revisionHandoff: {
      kind: 'formal_revision',
      formalBranch: 'workbench_plan_revision',
      targetSessionId: 'revision-session',
      targetConversationThreadId: 'revision-thread',
      impactInteractionId: 'impact-1',
      request: '把订单页改成双列布局',
      unsafe: 'ignored'
    }
  })
  const malformed = normalizePersistentSessionMessage({
    id: 2,
    role: 'assistant',
    content: '',
    createdAt: 2,
    revisionHandoff: {
      kind: 'formal_revision',
      formalBranch: 'workbench_plan_revision',
      targetSessionId: 'revision-session'
    }
  })

  assert.deepEqual(normalized.revisionHandoff, {
    kind: 'formal_revision',
    formalBranch: 'workbench_plan_revision',
    targetSessionId: 'revision-session',
    targetConversationThreadId: 'revision-thread',
    impactInteractionId: 'impact-1',
    request: '把订单页改成双列布局'
  })
  assert.equal('revisionHandoff' in malformed, false)

  const development = normalizePersistentSessionMessage({
    id: 3,
    role: 'assistant',
    content: '',
    createdAt: 3,
    revisionHandoff: {
      kind: 'revision_development',
      formalBranch: 'design_stage_revision',
      targetSessionId: 'development-session',
      targetConversationThreadId: 'development-thread',
      impactInteractionId: 'impact-1',
      changeId: 'change-1',
      request: '新增报表页'
    }
  })
  assert.equal((development.revisionHandoff as Record<string, unknown>).changeId, 'change-1')

  const developmentEntry = normalizePersistentSessionMessage({
    id: 31,
    role: 'assistant',
    content: '',
    createdAt: 31,
    revisionHandoff: {
      kind: 'revision_development_entry',
      formalBranch: 'design_stage_revision',
      targetSessionId: 'development-session',
      targetConversationThreadId: 'development-thread',
      impactInteractionId: 'impact-1',
      changeId: 'change-1',
      request: '新增报表页'
    }
  })
  assert.equal(
    (developmentEntry.revisionHandoff as Record<string, unknown>).kind,
    'revision_development_entry'
  )

  const planning = normalizePersistentSessionMessage({
    id: 4,
    role: 'assistant',
    content: '',
    createdAt: 4,
    revisionHandoff: {
      kind: 'revision_planning',
      formalBranch: 'design_stage_revision',
      targetSessionId: 'planning-session',
      targetConversationThreadId: 'planning-thread',
      impactInteractionId: 'impact-1',
      changeId: 'change-1',
      request: '需求设计已确认，进入技术计划阶段'
    }
  })
  assert.deepEqual(planning.revisionHandoff, {
    kind: 'revision_planning',
    formalBranch: 'design_stage_revision',
    targetSessionId: 'planning-session',
    targetConversationThreadId: 'planning-thread',
    impactInteractionId: 'impact-1',
    changeId: 'change-1',
    request: '需求设计已确认，进入技术计划阶段'
  })
})

test('二次修改会话身份必须完整绑定来源、原规划线程和可选 changeId', () => {
  assert.deepEqual(
    normalizeRevisionSessionContext({
      kind: 'formal_revision',
      sessionRole: 'design',
      formalBranch: 'workbench_plan_revision',
      impactInteractionId: 'impact-1',
      sourceSessionId: 'source-session',
      sourceConversationThreadId: 'source-thread',
      sourceRunId: 'source-run',
      planningThreadId: 'planning-thread',
      changeId: 'change-1',
      unsafe: 'ignored'
    }),
    {
      kind: 'formal_revision',
      sessionRole: 'design',
      formalBranch: 'workbench_plan_revision',
      impactInteractionId: 'impact-1',
      sourceSessionId: 'source-session',
      sourceConversationThreadId: 'source-thread',
      sourceRunId: 'source-run',
      planningThreadId: 'planning-thread',
      changeId: 'change-1'
    }
  )
  assert.equal(
    normalizeRevisionSessionContext({
      kind: 'formal_revision',
      sessionRole: 'design',
      formalBranch: 'workbench_plan_revision',
      impactInteractionId: 'impact-1',
      sourceSessionId: 'source-session',
      sourceConversationThreadId: 'source-thread',
      planningThreadId: 'planning-thread'
    }),
    undefined
  )
})

test('输入文本为空时 Backspace 依次删除最后一个技能标签', () => {
  const skills = [
    { name: 'alpha', description: 'first' },
    { name: 'beta', description: 'second' }
  ]

  assert.deepEqual(skillsAfterEmptyBackspace('Backspace', '', skills), [skills[0]])
  assert.equal(skillsAfterEmptyBackspace('Backspace', 'hello', skills), undefined)
  assert.equal(skillsAfterEmptyBackspace('Enter', '', skills), undefined)
  assert.equal(skillsAfterEmptyBackspace('Backspace', '', []), undefined)
})

test('技能页面默认展示用户分类并按当前分类搜索', () => {
  assert.equal(DEFAULT_SKILL_CATEGORY, 'user')
  assert.deepEqual(
    filterCatalogSkills(skillCatalog, 'user', 'disabled').map((skill) => skill.name),
    ['beta']
  )
  assert.deepEqual(
    filterCatalogSkills(skillCatalog, 'builtin', 'react').map((skill) => skill.name),
    ['builtin-react']
  )
})

test('聊天技能目录隐藏关闭项并清理陈旧选择', () => {
  assert.deepEqual(
    enabledUserSkills(skillCatalog.skills).map((skill) => skill.name),
    ['alpha']
  )
  assert.deepEqual(
    reconcileEnabledChatSkills(
      [
        { name: 'alpha', description: 'old description' },
        { name: 'beta', description: 'disabled' },
        { name: 'missing', description: 'missing' }
      ],
      skillCatalog.skills
    ),
    [{ name: 'alpha', description: 'First user skill' }]
  )
})

test('工作区文件路径拆分后保留完整目录和最终文件名', () => {
  assert.deepEqual(
    splitWorkspacePath(
      'Frontend/src/renderer/src/components/AiChatPanel/components/CodeDiffDetailPanel/index.tsx'
    ),
    {
      directory: 'Frontend/src/renderer/src/components/AiChatPanel/components/CodeDiffDetailPanel',
      fileName: 'index.tsx'
    }
  )
  assert.deepEqual(splitWorkspacePath('Backend\\app\\main.py'), {
    directory: 'Backend/app',
    fileName: 'main.py'
  })
})

test('历史变更路径包含工作区根目录且左右面板默认均分', () => {
  assert.equal(workspaceCodeChangeDisplayPath('aa/b.js', '/Users/example/c', 'c'), 'c/aa/b.js')
  assert.equal(workspaceCodeChangeDisplayPath('aa\\b.js', 'C:\\workspace\\c'), 'c/aa/b.js')
  assert.equal(DEFAULT_ASSISTANT_PANEL_RATIO, 0.5)
})
