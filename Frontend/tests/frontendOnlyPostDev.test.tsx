import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  developmentArtifactTotals,
  developmentPlanningTotals
} from '../src/renderer/src/developmentArtifacts'
import ReviewPhaseConfirmationCard from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/ReviewPhaseConfirmationCard'
import CodeReviewCard from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/CodeReviewCard'
import ProjectLaunchCard from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/ProjectLaunchCard'
import { previewServiceBadge } from '../src/renderer/src/components/BrowserPreviewPanel/serviceStatusPolicy'
import { ServiceStatusDrawerBody } from '../src/renderer/src/components/BrowserPreviewPanel/ServiceStatusDrawer'
import PlanningInventory, {
  sourceStatus
} from '../src/renderer/src/components/AiChatPanel/components/TechnicalPlanningWorkspace/PlanningInventory'
import PlanningResources from '../src/renderer/src/components/AiChatPanel/components/DocPanel/PlanningResources'
import ApplicationOutline from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline'
import PageArtifactEndpoints from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactEndpoints'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import TechnicalPlanDocPanel from '../src/renderer/src/components/AiChatPanel/components/DocPanel/TechnicalPlanDocPanel'
import NextDevelopmentGuide from '../src/renderer/src/components/AiChatPanel/components/NextDevelopmentGuide'
import DevelopmentRequestGuide from '../src/renderer/src/components/AiChatPanel/components/DevelopmentRequestGuide'
import UnitTestConfirmationPanel from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/UnitTestConfirmationPanel'
import type { PlanningInputs } from '../src/renderer/src/service/technicalPlanningConfiguration'
import type {
  DevelopmentArtifacts,
  DevelopmentPlanningApiContract,
  DevelopmentPlanningPageOption,
  WorkflowRunPayload
} from '../src/renderer/src/typings'

/** 校验纯前端模式下开发产物完成数统计仅包含页面，不包含后端接口。 */
function testDevelopmentTotalsForFrontendOnly(): void {
  const artifacts: DevelopmentArtifacts = {
    pages: {
      'page-home': {
        initialDevelopmentStatus: 'completed',
        changeStatus: 'unchanged'
      }
    },
    endpoints: {
      'contract-1': {
        'ep-1': {
          initialDevelopmentStatus: 'pending',
          changeStatus: 'added'
        }
      }
    },
    entities: {}
  }
  const pages: DevelopmentPlanningPageOption[] = [
    { pageId: 'page-home', label: '首页', path: '/page/home' }
  ]
  const contracts: DevelopmentPlanningApiContract[] = [
    {
      id: 'contract-1',
      name: '示例接口组',
      endpoints: [
        {
          id: 'ep-1',
          apiContractId: 'contract-1',
          name: '查询列表',
          method: 'GET',
          path: '/api/list'
        }
      ]
    }
  ]

  // 默认前后端模式：计入页面与接口（1/2）
  assert.deepEqual(developmentArtifactTotals(artifacts), { completed: 1, total: 2 })
  assert.deepEqual(developmentPlanningTotals(pages, contracts, artifacts), {
    completed: 1,
    total: 2
  })

  // 纯前端模式：仅计入页面（1/1）
  assert.deepEqual(developmentArtifactTotals(artifacts, { frontendOnly: true }), {
    completed: 1,
    total: 1
  })
  assert.deepEqual(
    developmentPlanningTotals(pages, contracts, artifacts, { frontendOnly: true }),
    { completed: 1, total: 1 }
  )
}

/** 校验审查确认卡、代码审查卡与项目启动卡在纯前端与默认模式下的展示口径。 */
function testWorkflowCardsForFrontendOnly(): void {
  const reviewHtmlFrontend = renderToStaticMarkup(
    createElement(ReviewPhaseConfirmationCard, {
      frontendOnly: true,
      diffFileCount: 2,
      onSubmit: () => undefined
    })
  )
  assert.match(reviewHtmlFrontend, /前端构建与集成质量门禁已通过/)
  assert.doesNotMatch(reviewHtmlFrontend, /前后端构建与集成质量门禁已通过/)

  const reviewHtmlDefault = renderToStaticMarkup(
    createElement(ReviewPhaseConfirmationCard, {
      diffFileCount: 2,
      onSubmit: () => undefined
    })
  )
  assert.match(reviewHtmlDefault, /前后端构建与集成质量门禁已通过/)

  const codeReviewRunningFrontend = renderToStaticMarkup(
    createElement(CodeReviewCard, {
      running: true,
      frontendOnly: true
    })
  )
  assert.match(codeReviewRunningFrontend, /正在审查前端代码，请稍候/)
  assert.doesNotMatch(codeReviewRunningFrontend, /正在审查前后端代码/)

  const codeReviewCompletedFrontend = renderToStaticMarkup(
    createElement(CodeReviewCard, {
      frontendOnly: true,
      result: {
        reviewMode: 'full',
        issueCount: 1,
        issues: [
          {
            id: 'F1',
            side: 'frontend',
            severity: 'medium',
            title: '示例问题',
            file: 'frontend/src/App.tsx',
            line: 10
          }
        ]
      },
      repair: { status: 'completed' }
    })
  )
  assert.match(codeReviewCompletedFrontend, /修复已执行，前端构建检查通过/)
  assert.doesNotMatch(codeReviewCompletedFrontend, /前后端构建检查通过/)

  const launchWorkflow: WorkflowRunPayload = {
    runId: 'run-launch-1',
    threadId: 'thread-1',
    events: [],
    summary: {
      phase: 'launch_project',
      status: 'completed',
      previewUrl: 'http://127.0.0.1:3000',
      launchResult: {
        passed: true,
        message: '纯前端项目已启动并就绪。',
        backend: { status: 'skipped', reason: 'frontend_only_application' },
        frontend: { status: 'started', url: 'http://127.0.0.1:3000', port: 3000 }
      }
    },
    state: {}
  }

  const launchHtmlFrontend = renderToStaticMarkup(
    createElement(ProjectLaunchCard, { workflow: launchWorkflow, frontendOnly: true })
  )
  assert.match(launchHtmlFrontend, /识别工程结构/)
  assert.match(launchHtmlFrontend, /启动前端服务/)
  assert.match(launchHtmlFrontend, /健康检查就绪/)
  assert.doesNotMatch(launchHtmlFrontend, /启动后端服务/)

  const launchHtmlDefault = renderToStaticMarkup(
    createElement(ProjectLaunchCard, { workflow: launchWorkflow })
  )
  assert.match(launchHtmlDefault, /启动后端服务/)
}

/** 校验预览状态角标提示与服务状态抽屉在纯前端模式下仅展示前端服务与前端日志。 */
function testPreviewServiceStatusForFrontendOnly(): void {
  const badgeFrontend = previewServiceBadge({
    hasServiceControl: true,
    runtimeStatus: 'running',
    frontendOnly: true
  })
  assert.equal(badgeFrontend.tooltip, '查看前端服务状态、重启与诊断日志')

  const badgeDefault = previewServiceBadge({
    hasServiceControl: true,
    runtimeStatus: 'running'
  })
  assert.equal(badgeDefault.tooltip, '查看前后端服务状态、重启与诊断日志')

  const drawerHtmlFrontend = renderToStaticMarkup(
    createElement(ServiceStatusDrawerBody, {
      open: true,
      setOpen: () => undefined,
      busy: false,
      error: '',
      blockedReason: '',
      frontendOnly: true,
      logsExpanded: false,
      onToggleLogsExpanded: () => undefined,
      onRestart: () => undefined,
      onStop: () => undefined,
      onDiagnose: () => undefined,
      snapshot: {
        runtime: {
          attemptId: 'att-1',
          status: 'running',
          previewUrl: 'http://127.0.0.1:3000',
          frontend: { status: 'running', port: 3000, url: 'http://127.0.0.1:3000' },
          backend: { status: 'skipped', message: '纯前端应用无需启动本地后端' },
          logs: { frontend: [], backend: [] }
        }
      }
    })
  )
  assert.match(drawerHtmlFrontend, /前端服务/)
  assert.doesNotMatch(drawerHtmlFrontend, /后端服务/)
  assert.match(drawerHtmlFrontend, /preview-service-grid is-single/)
  assert.doesNotMatch(drawerHtmlFrontend, /等待端口/)

  // 默认模式若后端为 skipped，端口占位也不应误显示“等待端口”
  const drawerHtmlDefaultSkipped = renderToStaticMarkup(
    createElement(ServiceStatusDrawerBody, {
      open: true,
      setOpen: () => undefined,
      busy: false,
      error: '',
      blockedReason: '',
      logsExpanded: false,
      onToggleLogsExpanded: () => undefined,
      onRestart: () => undefined,
      onStop: () => undefined,
      onDiagnose: () => undefined,
      snapshot: {
        runtime: {
          attemptId: 'att-2',
          status: 'running',
          previewUrl: 'http://127.0.0.1:3000',
          frontend: { status: 'running', port: 3000, url: 'http://127.0.0.1:3000' },
          backend: { status: 'skipped', message: '当前应用无需启动后端服务' },
          logs: { frontend: [], backend: [] }
        }
      }
    })
  )
  assert.match(drawerHtmlDefaultSkipped, /后端服务/)
  assert.doesNotMatch(drawerHtmlDefaultSkipped, /等待端口/)
}

/** 校验纯前端模式下技术规划第 3、4 步隐藏数据库入口并默认收敛为外部 API 来源。 */
function testPlanningInventoryStep3ForFrontendOnly(): void {
  const workflow: WorkflowRunPayload = {
    runId: 'run-plan-1',
    threadId: 'thread-plan-1',
    events: [],
    summary: { phase: 'technical_planning', status: 'requires_user_input' },
    state: {}
  }
  const inputs: PlanningInputs = {
    builtin: false,
    runiu: false,
    frontendOnly: true,
    pages: [{ pageId: 'page-time', name: '系统时间页', path: '/page/system-time-page', actions: [] }],
    items: [
      {
        pageId: 'page-time',
        name: '查询当前系统时间',
        purpose: '获取外部服务系统时间',
        initialLoad: true,
        trigger: '页面加载',
        bindings: []
      }
    ],
    sources: [null],
    contracts: {}
  }

  assert.equal(sourceStatus({ kind: 'table', tables: [] }, [], true), '纯前端仅支持外部 API')
  assert.equal(sourceStatus({ kind: 'table', sourceId: 'application-database' }, [], true), '纯前端仅支持外部 API')
  assert.equal(sourceStatus({ kind: 'compose' }, [], true), '纯前端仅支持外部 API')
  assert.equal(sourceStatus({ kind: 'compose', rules: '按单价计算金额' }, []), '')
  assert.equal(sourceStatus({ kind: 'compose', tables: [{ sourceId: 'db', table: 'missing' }] }, []), '编排资源失效')
  assert.equal(
    sourceStatus(
      { kind: 'external', sourceId: 's1', directoryId: 'd1', operationId: 'o1' },
      [
        {
          ref: { kind: 'external', sourceId: 's1', directoryId: 'd1', operationId: 'o1' },
          label: '系统时间 / 默认目录 / 返回随机时间 / GET /randtime'
        }
      ],
      true
    ),
    ''
  )

  const step3FrontendHtml = renderToStaticMarkup(
    createElement(PlanningInventory, {
      applicationId: 'app-1',
      workflow,
      workspaceRoot: '/tmp/demo',
      frontendOnly: true,
      gateId: 'gate-3',
      step: 3,
      inputs,
      disabled: false,
      onConfirmContract: async () => undefined,
      onChange: () => undefined
    })
  )
  assert.match(step3FrontendHtml, /管理与调试外部 API/)
  assert.doesNotMatch(step3FrontendHtml, /AI 匹配数据源/)
  assert.match(step3FrontendHtml, /批量操作/)
  assert.doesNotMatch(step3FrontendHtml, /业务编排|确认所选契约/)
  assert.doesNotMatch(step3FrontendHtml, /管理数据库表/)
  assert.match(step3FrontendHtml, /来源汇总 · 外部 API/)
  assert.doesNotMatch(step3FrontendHtml, /来源汇总 · 自备数据库/)
  assert.match(step3FrontendHtml, /外部 API/)
  assert.match(step3FrontendHtml, /不加 \/api 前缀/)

  const step3DefaultHtml = renderToStaticMarkup(
    createElement(PlanningInventory, {
      applicationId: 'app-1',
      workflow,
      workspaceRoot: '/tmp/demo',
      gateId: 'gate-3',
      step: 3,
      inputs: { ...inputs, frontendOnly: false },
      disabled: false,
      onConfirmContract: async () => undefined,
      onChange: () => undefined
    })
  )
  assert.match(step3DefaultHtml, /管理数据库表/)
  assert.match(step3DefaultHtml, /AI 批量生成契约/)
  assert.match(step3DefaultHtml, /来源汇总/)
  assert.doesNotMatch(step3DefaultHtml, /来源汇总 · 自备数据库|目标数据库/)

  const step4FrontendHtml = renderToStaticMarkup(
    createElement(PlanningInventory, {
      applicationId: 'app-1',
      workflow,
      workspaceRoot: '/tmp/demo',
      frontendOnly: true,
      gateId: 'gate-4',
      step: 4,
      inputs,
      disabled: false,
      onConfirmContract: async () => undefined,
      onChange: () => undefined
    })
  )
  assert.match(step4FrontendHtml, /来源汇总 · 外部 API/)
  assert.match(step4FrontendHtml, /汇总已确认的接口清单、页面绑定和外部 API 契约/)
  assert.doesNotMatch(step4FrontendHtml, /AI 匹配数据源|AI 批量生成契约|确认所选契约/)
  assert.doesNotMatch(step4FrontendHtml, /建表预览/)

  const ddlFrontendHtml = renderToStaticMarkup(
    createElement(PlanningResources, {
      review: { frontendOnly: true, builtin: false, ddl: {}, resources: [] },
      section: 'ddl'
    })
  )
  assert.match(ddlFrontendHtml, /纯前端模式 · 外部 API/)
  assert.doesNotMatch(ddlFrontendHtml, /自备数据库/)
}

/** 校验纯前端模式下开发目录隐藏接口与实体、页面关联接口只读展示以及前端单元测试确认口径。 */
function testDevelopmentStageUiForFrontendOnly(): void {
  const outlineCommonProps = {
    pages: [{ pageId: 'page-time', label: '系统时间页', path: '/page/system-time' }],
    pageTree: [],
    apiContracts: [
      {
        id: 'contract-time',
        label: '系统时间',
        endpoints: [
          {
            id: 'ep-randtime',
            apiContractId: 'contract-time',
            method: 'GET',
            path: '/randtime',
            summary: '获取系统时间'
          }
        ]
      }
    ],
    entities: [{ id: 'ent-time', label: '时间记录', purpose: '示例实体' }],
    onApiEndpointSelect: () => undefined,
    onEntitySelect: () => undefined,
    onPageSelect: () => undefined,
    outlineLocked: false,
    selectedApiEndpointKey: '',
    selectedEntityId: '',
    selectedPageId: 'page-time'
  }

  const outlineFrontendHtml = renderToStaticMarkup(
    createElement(ApplicationOutline, { ...outlineCommonProps, frontendOnly: true })
  )
  assert.match(outlineFrontendHtml, /搜索文档或页面/)
  assert.match(outlineFrontendHtml, /系统时间页/)
  assert.doesNotMatch(outlineFrontendHtml, />接口</)
  assert.doesNotMatch(outlineFrontendHtml, />实体</)
  assert.doesNotMatch(outlineFrontendHtml, /时间记录/)

  const outlineDefaultHtml = renderToStaticMarkup(
    createElement(ApplicationOutline, outlineCommonProps)
  )
  assert.match(outlineDefaultHtml, /搜索文档、页面、接口或实体/)
  assert.match(outlineDefaultHtml, />接口</)
  assert.match(outlineDefaultHtml, />实体</)
  assert.match(outlineDefaultHtml, /时间记录/)

  const endpointProps = {
    endpoints: [
      {
        apiContractId: 'contract-time',
        endpointId: 'ep-randtime',
        name: '获取系统时间',
        method: 'GET',
        path: '/randtime',
        summary: '获取外部随机时间',
        usage: '首屏展示',
        trigger: '页面加载'
      }
    ],
    onSelect: () => undefined,
    onReload: () => undefined
  }
  const readonlyEndpointsHtml = renderToStaticMarkup(
    createElement(PageArtifactEndpoints, { ...endpointProps, readOnly: true })
  )
  assert.match(readonlyEndpointsHtml, /获取系统时间/)
  assert.match(readonlyEndpointsHtml, /GET \/randtime/)
  assert.match(readonlyEndpointsHtml, /page-artifact-endpoint-inline-readonly/)
  assert.doesNotMatch(readonlyEndpointsHtml, /page-artifact-text-link/)

  const interactiveEndpointsHtml = renderToStaticMarkup(
    createElement(PageArtifactEndpoints, endpointProps)
  )
  assert.match(interactiveEndpointsHtml, /page-artifact-text-link/)

  const unitConfirmFrontendHtml = renderToStaticMarkup(
    createElement(UnitTestConfirmationPanel, {
      frontendOnly: true,
      onSubmit: () => undefined
    })
  )
  assert.match(unitConfirmFrontendHtml, /前端单元测试不是必须步骤/)
  assert.match(unitConfirmFrontendHtml, /执行前端单元测试/)
  assert.match(unitConfirmFrontendHtml, /不执行前端单元测试/)

  const unitConfirmDefaultHtml = renderToStaticMarkup(
    createElement(UnitTestConfirmationPanel, {
      onSubmit: () => undefined
    })
  )
  assert.match(unitConfirmDefaultHtml, /执行单元测试/)
  assert.match(unitConfirmDefaultHtml, /不执行单元测试/)
  assert.doesNotMatch(unitConfirmDefaultHtml, /执行前端单元测试/)
}

/** 校验模块 E 全阶段纯前端 UI 对齐：隐藏权限绑定/建表 DDL、NextDevelopmentGuide 仅统计页面、隐藏前置检查及纯前端引导文案。 */
function testModuleEUiAlignmentForFrontendOnly(): void {
  const plan = {
    architecture: { frontend: '纯前端单页应用。' },
    entities: [],
    api_contracts: [],
    pages: [],
    authorization_manifest: {}
  }
  const docPanelFrontendHtml = renderToStaticMarkup(
    createElement(TechnicalPlanDocPanel, {
      plan,
      productPlan: { pages: [] },
      resourceReview: { frontendOnly: true, resources: [] },
      frontendOnly: true
    })
  )
  assert.doesNotMatch(docPanelFrontendHtml, /接口权限绑定|建表 DDL/)

  const docPanelDefaultHtml = renderToStaticMarkup(
    createElement(TechnicalPlanDocPanel, {
      plan,
      productPlan: { pages: [] },
      resourceReview: { frontendOnly: false, resources: [] },
      frontendOnly: false
    })
  )
  assert.match(docPanelDefaultHtml, /接口权限绑定/)
  assert.match(docPanelDefaultHtml, /建表 DDL/)

  const guideFrontendHtml = renderToStaticMarkup(
    createElement(NextDevelopmentGuide, {
      step: { key: 'sel-1', reason: 'selection' },
      tasks: [
        {
          id: 'page:home',
          kind: 'page',
          title: '首页',
          meta: '/page/home',
          pageId: 'home',
          progress: { initialDevelopmentStatus: 'completed' }
        }
      ],
      disabled: false,
      loading: false,
      frontendOnly: true,
      onStart: async () => undefined
    })
  )
  assert.match(guideFrontendHtml, /你想开发哪个页面？/)
  assert.match(guideFrontendHtml, /查看全部页面/)
  assert.doesNotMatch(guideFrontendHtml, /应用 API|查看全部页面 \/ API/)

  const flowFreshFrontendHtml = renderToStaticMarkup(
    createElement(PageDevelopmentFlow, {
      flow: { stage: 'planning', status: 'pending', action: 'generate' },
      frontendOnly: true,
      submitting: false,
      onAction: () => undefined
    })
  )
  assert.doesNotMatch(flowFreshFrontendHtml, /前置检查|待继续生成|任务尚未生成完成，可以继续生成/)
  assert.match(flowFreshFrontendHtml, /生成任务/)

  const requestGuideFrontendHtml = renderToStaticMarkup(
    createElement(DevelopmentRequestGuide, { frontendOnly: true })
  )
  assert.match(requestGuideFrontendHtml, /描述这个页面的需求/)
  assert.doesNotMatch(requestGuideFrontendHtml, /页面或 API/)
}

testDevelopmentTotalsForFrontendOnly()
testWorkflowCardsForFrontendOnly()
testPreviewServiceStatusForFrontendOnly()
testPlanningInventoryStep3ForFrontendOnly()
testDevelopmentStageUiForFrontendOnly()
testModuleEUiAlignmentForFrontendOnly()
console.log('frontendOnlyPostDev.test.tsx: all assertions passed')
