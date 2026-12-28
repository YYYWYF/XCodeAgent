import { useApplicationConfigRefresh } from './useApplicationConfigRefresh'
import { sameApplicationWorkspace } from '../service/applicationWorkspace'
import { notifyTask } from '../service/desktopNotification'
import { emitApplicationVersionCreated, emitCompletedArtifacts, emitVersionPublished } from '../service/telemetry'
import { useWorkbenchEntry } from './useWorkbenchEntry'
import { useWorkbenchPlanningCatalog } from './useWorkbenchPlanningCatalog'
import { useWorkbenchLifecycleRecovery } from './useWorkbenchLifecycleRecovery'
import { planningWorkflowScope } from '../service/applicationPlanningWorkflowState'
import { Layout, message, notification } from 'antd'
import { randomUUID } from '@ag-ui/client'
import { useCallback, useEffect, useRef, useState } from 'react'
import { LeftPanel, WorkbenchTopBar } from '../components'
import DesktopWindowControls from '../components/DesktopWindowControls'
import WorkbenchVersionModals from '../components/WorkbenchVersionModals'
import type {
  HistoricalIterationDirtyChoice,
  IterationBranchChoice
} from '../components/WorkbenchVersionModals'
import { UncommittedChangesProvider, WorkbenchPhaseProvider } from '../context'
import {
  isApplicationCreationComplete,
  loadWorkspaceApplicationConfig,
  saveWorkspaceApplicationConfig
} from '../service/applicationStorage'
import {
  createApplicationLifecycle,
  getApplicationLifecycle
} from '../service/applicationLifecycle'
import {
  branchIterationScope,
  createBranchRecord,
  currentBranch,
  findBranch,
  isBranchPublishable,
  isViewingHistoricalBranch,
  mergeBranches,
  resolveBranchChain,
  restoreMissingBranches,
  suggestNextBranchName
} from '../service/applicationBranches'
import { publishVersion, VersionPublishActionError, type VersionEffortDraft } from '../service/versionPublish'
import {
  discardVersionControl,
  inspectAllVersionControl,
  summarizeVersionControl
} from '../service/versionControl'
import { startIteration } from '../service/iterationService'
import { useBranchNameValidation } from '../hooks/useBranchNameValidation'
import {
  asMessageClause,
  createRepositoryBranch,
  listLocalBranchVersions,
  WORKSPACE_BRANCH_RENAMED_EVENT,
  type WorkspaceBranchRenamedDetail
} from '../service/repositoryBranch'
import { saveApplication } from '../components/Welcome/applicationService'
import type {
  RequirementSpecDraftSaveResult,
  WorkflowRevisionContinuationHandoff
} from '../service/applicationPagePlanning'
import type { ApplicationPlanningCurrentState } from '../service/activeApplicationPlanning'
import type {
  ApplicationBranch,
  ApplicationConfig,
  ApplicationLifecycle,
  ApplicationPlanningDebugStage,
  DevelopmentPlanningApiContract,
  DevelopmentPlanningEntityOption,
  DevelopmentPlanningPageTreeNode,
  DevelopmentPlanningPageOption,
  EditorMode,
  WorkflowDebugOptions,
  WorkflowClarificationAnswers,
  WorkflowDesignStageRevisionStart,
  WorkflowRunPayload
} from '../typings'
import { developmentArtifactTotals, developmentPlanningTotals } from '../developmentArtifacts'
import { deriveWorkbenchPhase } from '../workbenchPhase'
import { cx } from '../utils'
import './WorkbenchPage.less'

const EMPTY_CATALOG = {
  pages: [] as DevelopmentPlanningPageOption[],
  pageTree: [] as DevelopmentPlanningPageTreeNode[],
  apiContracts: [] as DevelopmentPlanningApiContract[],
  entities: [] as DevelopmentPlanningEntityOption[]
}

// 提交推送弹框「提交前缀」的默认值：与后端 git_commit_message.py 的 BOARD_COMMIT_NUMBER
// + #comment + 常用类型保持一致。后端在收到已带编号的提交信息时幂等返回，不会重复补前缀，
// 所以这里把编号显性化给用户编辑是安全的。
const DEFAULT_PUBLISH_PREFIX = 'Z000000-0000 #comment chore:'

type Props = {
  application: ApplicationConfig
  applicationLifecycle?: ApplicationLifecycle
  entryLifecycle?: ApplicationLifecycle
  onApplicationLifecycleChange: (lifecycle: ApplicationLifecycle) => void
  onApplicationLifecycleReset: (lifecycle: ApplicationLifecycle) => void
  onEntryLoadFailure: () => void
  onReturnWelcome: () => void
  returningWelcome?: boolean
  onSubmitPlanningClarification: (
    workflow: WorkflowRunPayload,
    answers: WorkflowClarificationAnswers,
    editedRequirementSpec?: Record<string, unknown>,
    requirementSpecFeedback?: string,
    designChangeRequest?: string,
    technicalPlanningConversation?: boolean,
    stageEntry?: import('../service/planningStageHandoff').PlanningStageEntry,
    conversationTarget?: import('../typings').PlanningConversationTarget
  ) => Promise<void>
  onStartDesignStageRevision: (input: WorkflowDesignStageRevisionStart, target?: import('../service/planningStageHandoff').PlanningStageTarget) => Promise<void>
  onIterationStarted: (
    application: ApplicationConfig,
    threadId: string,
    lifecycle: ApplicationLifecycle
  ) => void
  onStartIterationPlanning: (
    applicationId: string,
    request: string,
    workflowDebug?: WorkflowDebugOptions,
    debugStage?: ApplicationPlanningDebugStage
  ) => Promise<void>
  onRevisionContinuationHandlerChange: (
    handler?: (handoff: WorkflowRevisionContinuationHandoff) => Promise<void>
  ) => void
  onThemeChange: (theme: Theme) => void
  onPlanningStreamReady?: (
    inject: ((chunk: { content?: string; workflow?: WorkflowRunPayload }) => void) | null
  ) => void
  onSavePlanningRequirementSpec: (
    spec: Record<string, unknown>
  ) => Promise<RequirementSpecDraftSaveResult>
  onStopPlanning: () => Promise<void>
  /** 当前应用是否正在生成模板（驱动前端加载态卡片）。 */
  generatingTemplate?: boolean
  /** 从工作台错误卡片重试设计阶段规划任务。 */
  onRetryPlanning?: (retryAdvice?: string) => void | Promise<void>
  /** 底部连接恢复后只读同步规划投影，不派发节点重试。 */
  onReconcilePlanning?: () => void
  /** 保留独立的模板初始化重试动作。 */
  onRetryTemplateGeneration?: () => void
  /** 通过专用动作重试失败的模板能力更新。 */
  onRetryTemplateReconcile?: () => void
  /** 当前应用唯一的 Planning 业务状态。 */
  planningState?: ApplicationPlanningCurrentState
  theme: Theme
}

type Theme = 'light' | 'dark'

// 组织工作台状态，并以正式 ProjectPlan 页面清单驱动首个页面规划选择。
function WorkbenchPage({
  application,
  applicationLifecycle,
  entryLifecycle,
  onApplicationLifecycleChange,
  onApplicationLifecycleReset,
  onEntryLoadFailure,
  onReturnWelcome,
  returningWelcome = false,
  onSubmitPlanningClarification,
  onStartDesignStageRevision,
  onIterationStarted,
  onStartIterationPlanning,
  onRevisionContinuationHandlerChange,
  onThemeChange,
  onPlanningStreamReady,
  onSavePlanningRequirementSpec,
  onStopPlanning,
  generatingTemplate,
  onRetryPlanning,
  onReconcilePlanning,
  onRetryTemplateGeneration,
  onRetryTemplateReconcile,
  planningState,
  theme
}: Props): JSX.Element {
  const editorMode: EditorMode = 'frontend'
  const [workspaceApplication, setWorkspaceApplication] = useState(application)
  // 异步版本恢复落地前重新核对最新应用，避免旧响应覆盖切换后的工作区。
  const workspaceApplicationRef = useRef(workspaceApplication)
  workspaceApplicationRef.current = workspaceApplication
  const lifecycleRef = useRef(applicationLifecycle)
  lifecycleRef.current = applicationLifecycle
  useWorkbenchLifecycleRecovery(application, entryLifecycle, onApplicationLifecycleChange)
  useApplicationConfigRefresh(application.workspaceRoot, setWorkspaceApplication)

  // 监听当前工作区安全重命名分支完成事件：以磁盘权威配置同步当前分支指针、分支表、顶部栏视图与欢迎页索引。
  useEffect(() => {
    let active = true
    const handleRenamed = (event: Event): void => {
      const detail = (event as CustomEvent<WorkspaceBranchRenamedDetail>).detail
      if (!detail || detail.workspaceRoot !== application.workspaceRoot) return
      void loadWorkspaceApplicationConfig(application.workspaceRoot)
        .then(async (disk) => {
          if (!active) return
          const nextBranchName = disk.branchName || detail.branchName
          const currentApp = workspaceApplicationRef.current
          const existingByName = new Map((currentApp.branches || []).map((item) => [item.name, item]))
          const diskBranches = (disk.branches || []).map((item) => {
            const matched =
              existingByName.get(item.name) ||
              (item.name === nextBranchName ? existingByName.get(detail.previousBranchName) : undefined)
            return matched ? { ...matched, ...item, name: item.name } : item
          })
          const nextBranches = diskBranches.length
            ? diskBranches
            : (currentApp.branches || []).map((item) =>
                item.name === detail.previousBranchName ? { ...item, name: nextBranchName } : item
              )
          const nextApp: ApplicationConfig = {
            ...currentApp,
            ...disk,
            branchName: nextBranchName,
            branches: nextBranches
          }
          setWorkspaceApplication(nextApp)
          setViewingBranchName((prev) =>
            !prev || prev === detail.previousBranchName ? nextBranchName : prev
          )
          setPublishBranchConflict(false)
          try {
            await saveApplication(nextApp, { settingsOnly: true })
          } catch {
            // 首页索引同步失败不覆盖已生效的工作区磁盘改名结果。
          }
          try {
            const refreshedLifecycle = await getApplicationLifecycle(nextApp)
            if (active && refreshedLifecycle) onApplicationLifecycleChange(refreshedLifecycle)
          } catch {
            // 生命周期读取失败由现有同步机制兜底。
          }
        })
        .catch(() => {
          if (active) message.error('读取重命名后的应用配置失败，请重新打开应用。')
        })
    }
    window.addEventListener(WORKSPACE_BRANCH_RENAMED_EVENT, handleRenamed)
    return () => {
      active = false
      window.removeEventListener(WORKSPACE_BRANCH_RENAMED_EVENT, handleRenamed)
    }
  }, [application.workspaceRoot, onApplicationLifecycleChange])

  const {
    entryStage,
    configurationLoaded,
    developmentPlanningPagesLoaded,
    failWorkbenchEntry,
    markConfigurationLoaded,
    markPlanningArtifactsLoaded,
    handleSessionHistoryReadyChange
  } = useWorkbenchEntry(onEntryLoadFailure)
  const [planningRefreshRevision, setPlanningRefreshRevision] = useState(0)
  // —— 应用分支（提交并推送/发起新迭代/切换分支）状态 ——
  // 当前查看的分支名；为空时取当前分支（branchName）。
  const [viewingBranchName, setViewingBranchName] = useState<string>('')
  // 仅在发起全新迭代时递增，用于重挂载阶段 Provider；当前分支原地改名不递增，避免整页与弹窗闪烁。
  const [branchScopeEpoch, setBranchScopeEpoch] = useState(0)
  // 提交推送弹框：推送中三步进度（打包/提交/推送分支），null 表示未在提交。
  const [versionGenerating, setVersionGenerating] = useState<{ stepIndex: number } | null>(null)
  // 提交推送弹框：变更说明草稿。
  const [publishDescription, setPublishDescription] = useState('')
  // 提交推送弹框：提交前缀（看板编号 + #comment + 提交类型），跨弹窗保留，
  // 用户改过一次后下次打开不再重置。默认值与后端 git_commit_message.py 的兜底格式一致，
  // 后端 ensure_board_number 检测到已带编号就不会重复添加，所以前端拼好后端不会再加工。
  const [publishPrefix, setPublishPrefix] = useState(DEFAULT_PUBLISH_PREFIX)
  // 提交推送弹框：是否正在根据本次改动生成变更说明（生成期间弹窗照常可用）。
  const [descriptionGenerating, setDescriptionGenerating] = useState(false)
  // 提交推送弹框是否开启。
  const [publishModalOpen, setPublishModalOpen] = useState(false)
  // 仅当后端确认 non-fast-forward 时分叉标记为真，正常同名分支仍可继续推送。
  const [publishBranchConflict, setPublishBranchConflict] = useState(false)
  // 发起新迭代弹框是否开启。
  const [iterationModalOpen, setIterationModalOpen] = useState(false)
  // 发起新迭代：固定新建分支（便于回退），这里仅存用户输入的新版本号。
  const [iterationChoice, setIterationChoice] = useState<IterationBranchChoice>({
    mode: 'new',
    branchName: ''
  })
  // 「基于此版本迭代」弹框：起点历史分支名；为空串表示弹框关闭。
  const [historicalIterationSource, setHistoricalIterationSource] = useState<string>('')
  // 「基于此版本迭代」弹框：新分支名草稿。
  const [historicalIterationBranchName, setHistoricalIterationBranchName] = useState<string>('')
  // 「基于此版本迭代」弹框：未提交改动数；打开弹框时一次性拉取。
  const [historicalIterationUncommittedCount, setHistoricalIterationUncommittedCount] =
    useState<number>(0)
  // 「基于此版本迭代」弹框：未提交改动处理方式（commit = 审阅并提交 / discard = 丢掉）。
  const [historicalIterationDirtyChoice, setHistoricalIterationDirtyChoice] =
    useState<HistoricalIterationDirtyChoice>('discard')
  // 「基于此版本迭代」暂存的起点分支名：当用户在工作区脏的情况下点击「基于此版本迭代」，
  // 平台会先弹「审阅并提交」让用户提交，提交成功后用这个暂存值自动重新打开历史迭代弹框
  // 继续走流程 —— 不能让用户在提交完后还得手动再点一次按钮（那时界面可能已被切回
  // 当前分支，用户以为还在看历史分支，会基于错误的起点建分支，见 v1_2 从 v1_1 派生的
  // 事故）。提交取消 / 历史迭代确认完成后清空。
  const [pendingHistoricalIterationSource, setPendingHistoricalIterationSource] = useState<string>('')
  // 分支切换全屏加载的目标名；为空时不显示。
  const [switchingTargetLabel, setSwitchingTargetLabel] = useState<string | undefined>(undefined)
  const [iterationSubmitting, setIterationSubmitting] = useState(false)
  const iterationSubmittingRef = useRef(false)
  const iterationEdited = useRef(false)
  const historicalIterationEdited = useRef(false)
  const localBranchNames = [...new Set([
    workspaceApplication.branchName || '',
    ...(workspaceApplication.branches || []).map((branch) => branch.name)
  ].filter(Boolean))]
  const iterationValidation = useBranchNameValidation({
    enabled: iterationModalOpen,
    repoUrl: workspaceApplication.repoUrl || '',
    branchName: iterationChoice.branchName,
    localNames: localBranchNames,
    suggestionBase: workspaceApplication.branchName || 'v1_0'
  })
  const historicalIterationValidation = useBranchNameValidation({
    enabled: Boolean(historicalIterationSource),
    repoUrl: workspaceApplication.repoUrl || '',
    branchName: historicalIterationBranchName,
    localNames: [...localBranchNames, historicalIterationSource].filter(Boolean),
    suggestionBase: historicalIterationSource || 'v1_0'
  })
  useEffect(() => {
    // 远端列表到达后只更新未编辑的默认值，手动修改的草稿不被替换。
    if (!iterationEdited.current && !iterationSubmitting && iterationModalOpen && iterationValidation.suggestion) {
      setIterationChoice({ mode: 'new', branchName: iterationValidation.suggestion })
    }
  }, [iterationModalOpen, iterationSubmitting, iterationValidation.suggestion])
  useEffect(() => {
    if (!historicalIterationEdited.current && !iterationSubmitting && historicalIterationSource && historicalIterationValidation.suggestion) {
      setHistoricalIterationBranchName(historicalIterationValidation.suggestion)
    }
  }, [historicalIterationSource, iterationSubmitting, historicalIterationValidation.suggestion])
  // 模板是否就绪（lifecycle=ready_for_workbench），用于校准正式规划产物。
  const lifecycleReadyForWorkbench = isApplicationCreationComplete(planningState?.workflow)

  // 正式技术规划流程不依赖开发目录，允许在尚未生成技术规划前直接打开工作台。
  const catalogEnabled = deriveWorkbenchPhase(applicationLifecycle, planningState?.workflow) !== 'planning'
  const catalog = useWorkbenchPlanningCatalog(application.workspaceRoot, JSON.stringify([
    planningRefreshRevision, lifecycleReadyForWorkbench,
    planningState?.workflow?.runId, planningState?.transportState
  ]), { enabled: catalogEnabled })
  const developmentPlanningPages = catalog.inspection?.pages || EMPTY_CATALOG.pages
  const developmentPlanningPageTree = catalog.inspection?.pageTree || EMPTY_CATALOG.pageTree
  const developmentPlanningApiContracts = catalog.inspection?.apiContracts || EMPTY_CATALOG.apiContracts
  const developmentPlanningEntities = catalog.inspection?.entities || EMPTY_CATALOG.entities

  /** 手动刷新同时校准生命周期和目录，顶部进度及测试入口共用本次回执。 */
  const refreshDevelopmentCatalog = (): void => {
    catalog.reload()
    if (!application.workspaceRoot) return
    void getApplicationLifecycle(application, undefined, { fresh: true })
      .then(onApplicationLifecycleChange)
      .catch((error: unknown) => message.error(error instanceof Error ? error.message : '开发进度刷新失败。'))
  }

  // 仅比较工作台收到的相邻正式记录。首次打开和切换应用时不补报已有产物。
  const previousLifecycle = useRef(applicationLifecycle)
  useEffect(() => {
    const previous = previousLifecycle.current
    previousLifecycle.current = applicationLifecycle
    if (previous === applicationLifecycle) return
    emitCompletedArtifacts(workspaceApplication, previous, applicationLifecycle, catalog.inspection)
  }, [applicationLifecycle, workspaceApplication, catalog.inspection])

  useEffect(() => {
    let active = true
    // 配置与目录分别读取，配置读取的等待或失败不阻止目录发起真实 IPC。
    const syncConfiguration = async (): Promise<void> => {
      if (!application.workspaceRoot) { failWorkbenchEntry('workspace_missing'); return }
      try {
        const applicationConfig = await loadWorkspaceApplicationConfig(application.workspaceRoot)
        if (!active) return
        markConfigurationLoaded()
        setWorkspaceApplication((prev) => {
          const pages = Array.isArray(prev.pages) && prev.pages.length > 0 ? prev.pages : ['页面']
          return {
            ...prev, ...applicationConfig, pages, defaultPage: prev.defaultPage || pages[0],
            ...resolveBranchChain({
              diskBranches: applicationConfig.branches, diskBranchName: applicationConfig.branchName,
              memoryBranches: prev.branches, memoryBranchName: prev.branchName
            })
          }
        })
      } catch (error) {
        if (!active) return
        console.warn('读取工作区 application.json 失败，终止本次工作台加载。', error)
        failWorkbenchEntry('configuration')
      }
    }
    setWorkspaceApplication((prev) => (sameApplicationWorkspace(prev, application) ? prev : application))
    void syncConfiguration()
    return () => { active = false }
  }, [application, failWorkbenchEntry, markConfigurationLoaded])

  useEffect(() => {
    // 完成读取或明确展示读取失败后放行入口，失败不再通过 finally 清空目录并伪装成功。
    if (catalog.settled) markPlanningArtifactsLoaded()
  }, [catalog.settled, markPlanningArtifactsLoaded])

  useEffect(() => {
    const inspection = catalog.inspection
    if (!catalogEnabled || !inspection || inspection.ready || inspection.planningUnconfirmed ||
      inspection.catalogIssues.length || !lifecycleReadyForWorkbench || !application.workspaceRoot) return
    let active = true
    // 目录自身错误由目录重试面板承载；其它正式文件的完整性仍核对当前生命周期后提示。
    const warnIncompleteArtifacts = async (): Promise<void> => {
      let lifecycle: ApplicationLifecycle | undefined = lifecycleRef.current
      try {
        if (!lifecycle) lifecycle = await getApplicationLifecycle({
          workspaceRoot: application.workspaceRoot!, id: application.id, appName: application.appName
        })
      } catch (error) { console.warn('无法同步应用生命周期，继续打开工作台。', error) }
      if (!active) return
      if (lifecycle) {
        onApplicationLifecycleChange(lifecycle)
        if (!isApplicationCreationComplete(planningState?.workflow)) return
      }
      message.warning('规划文件缺失或不完整。执行时会提供对应步骤的重新生成入口。')
    }
    void warnIncompleteArtifacts()
    return () => { active = false }
  }, [catalogEnabled, catalog.inspection, lifecycleReadyForWorkbench, application, onApplicationLifecycleChange])

  const handleThemeChange = (nextTheme: Theme): void => {
    onThemeChange(nextTheme)
  }

  const handleApplicationUpdate = (updatedApplication: ApplicationConfig): void => {
    setWorkspaceApplication(updatedApplication)
  }

  // 页面或接口设计运行结束后重新读取规划目录，以持久化结果更新大纲状态。
  const handlePlanningArtifactsRefresh = (): void => {
    setPlanningRefreshRevision((current) => current + 1)
  }

  // —— 应用分支操作回调 ——
  // 当前查看分支（viewingBranchName 为空时取当前分支）。
  const activeBranchName = workspaceApplication.branchName || ''
  const viewedBranch =
    findBranch(workspaceApplication, viewingBranchName) || currentBranch(workspaceApplication)
  // 是否在回看历史分支（非当前分支）。顶部栏与内容区共用这一个口径。
  const viewingHistoricalVersion = isViewingHistoricalBranch(
    activeBranchName,
    viewedBranch?.name
  )
  // 当前分支尚无分支表记录时仍是当前工作区；仅明确回看其它分支才锁定导航。
  const isViewingActiveVersion = !viewingHistoricalVersion
  const versionLocked = viewingHistoricalVersion
  // 当前分支顶部计数必须跟随当前正式规划目录；新迭代清空目录后应立即显示 0/0，
  // 不能把 lifecycle 内为增量门禁保留的上一轮完成事实展示成当前分支产物。
  const topBarLifecycle = isViewingActiveVersion ? applicationLifecycle : viewedBranch?.lifecycle
  const planningThreadId = planningWorkflowScope(
    planningState?.workflow, planningState?.threadId || workspaceApplication.planningThreadId
  )
  // 阶段 Provider 的重挂载键：仅在切换历史分支回看、发起新迭代（branchScopeEpoch/planningThreadId 变化）时换键；
  // 当前分支原地重命名（v1_0 -> v1_42）属于同一轮迭代，不换键，防止工作台整页与发布弹窗重挂载闪烁及清空耗时草稿。
  const phaseProviderKey = branchIterationScope(
    isViewingActiveVersion
      ? `${workspaceApplication.id}:active:${branchScopeEpoch}`
      : (viewedBranch?.name || workspaceApplication.id),
    planningThreadId
  )
  const isFrontendOnlyWorkspace = workspaceApplication.engineering?.type === 'frontend'
  const topBarDevelopmentTotals = isViewingActiveVersion
    ? developmentPlanningTotals(
      developmentPlanningPages, developmentPlanningApiContracts,
      applicationLifecycle?.developmentArtifacts,
      { frontendOnly: isFrontendOnlyWorkspace }
    )
    : topBarLifecycle?.developmentArtifacts
      ? developmentArtifactTotals(topBarLifecycle.developmentArtifacts, {
        frontendOnly: isFrontendOnlyWorkspace
      })
      : undefined
  // 当前分支是否可提交推送（验收通过等条件齐全）。
  const versionReleasable =
    isViewingActiveVersion &&
    isBranchPublishable(applicationLifecycle || viewedBranch?.lifecycle)
  /**
   * 把内存里的应用配置写回 application.json，**先与磁盘合并分支表**。
   *
   * 直接写内存那份会静默抹掉磁盘上的分支：内存状态可能陈旧于磁盘（发起迭代/提交推送
   * 都是先改内存再写盘，期间若有别的写入或状态未及时同步）。线上出现过新分支已写盘、
   * 随后一次写回把 application.json 退回成只有旧分支，界面顶部只剩一条。
   * 见 mergeBranches 的说明。
   */
  const persistApplicationConfig = useCallback(async (
    next: ApplicationConfig,
    options?: { preserveConfigRevision?: boolean }
  ): Promise<void> => {
    let merged = next
    try {
      const disk = await loadWorkspaceApplicationConfig(next.workspaceRoot)
      const chain = mergeBranches({
        memoryBranches: next.branches,
        diskBranches: disk.branches,
        memoryBranchName: next.branchName,
        diskBranchName: disk.branchName
      })
      merged = { ...next, ...chain }
    } catch (error) {
      // 读不到磁盘配置时按原样写回：不能因为合并失败就阻断用户操作。
      console.warn('读取磁盘 application.json 失败，按内存状态写回。', error)
    }
    await saveWorkspaceApplicationConfig(merged.workspaceRoot, merged, options)
    // 内存也采纳合并结果，避免界面与磁盘再次脱节。
    setWorkspaceApplication((prev) =>
      prev.id === merged.id
        ? { ...merged, branches: merged.branches, branchName: merged.branchName }
        : prev
    )
  }, [])

  const branchRecoveryKeyRef = useRef('')
  /** 空分支表时从本地 Git 恢复真实版本，并持久化修复后的登记表。 */
  useEffect(() => {
    const current = workspaceApplicationRef.current
    const workspaceRoot = current.workspaceRoot
    if (
      !configurationLoaded ||
      !applicationLifecycle ||
      !workspaceRoot ||
      (current.branches?.length ?? 0) > 0
    ) return
    const currentBranchName = current.branchName || 'v1_0'
    const recoveryKey = JSON.stringify([current.id, workspaceRoot, currentBranchName])
    if (branchRecoveryKeyRef.current === recoveryKey) return
    branchRecoveryKeyRef.current = recoveryKey

    const recover = async (): Promise<void> => {
      let versions: ApplicationBranch[] = []
      try {
        versions = await listLocalBranchVersions({
          workspaceRoot,
          applicationId: current.id
        })
      } catch (error) {
        // 查询失败仍用真实当前生命周期恢复当前版本，不能让整个版本入口消失。
        console.warn('从 Git 恢复历史版本失败，先保留当前版本。', error)
      }
      const latest = workspaceApplicationRef.current
      const latestLifecycle = lifecycleRef.current
      const latestKey = JSON.stringify([
        latest.id,
        latest.workspaceRoot,
        latest.branchName || 'v1_0'
      ])
      if (
        latestKey !== recoveryKey ||
        !latestLifecycle ||
        (latest.branches?.length ?? 0) > 0
      ) return
      const restored = restoreMissingBranches({
        versions,
        currentBranchName: latest.branchName || 'v1_0',
        currentLifecycle: latestLifecycle,
        now: Date.now()
      })
      const nextApplication: ApplicationConfig = { ...latest, ...restored }
      setWorkspaceApplication(nextApplication)
      try {
        await persistApplicationConfig(nextApplication, { preserveConfigRevision: true })
      } catch (error) {
        console.warn('恢复后的版本登记表保存失败。', error)
        message.warning('版本列表已恢复，但保存失败，下次打开时会重新尝试恢复。')
      }
    }
    void recover()
  }, [
    applicationLifecycle,
    configurationLoaded,
    persistApplicationConfig,
    workspaceApplication.id,
    workspaceApplication.workspaceRoot,
    workspaceApplication.branchName,
    workspaceApplication.branches?.length
  ])

  const autoPublishShownRef = useRef(false)

  // 生成期间用户是否已经动过输入框。生成是异步的，用户可能在模型返回前就先打字；
  // 那种情况下不能拿模型结果覆盖他写的内容。
  const descriptionEditedRef = useRef(false)
  // 当前说明生成请求的控制器；停止、关闭弹窗和页面卸载都通过它中断模型流。
  const descriptionAbortRef = useRef<AbortController | null>(null)

  // 变更说明的手写入口：标记已编辑，之后模型返回不再覆盖。
  const handleDescriptionChange = useCallback((value: string): void => {
    descriptionEditedRef.current = true
    setPublishDescription(value)
  }, [])

  /** 停止当前说明生成并保留草稿，旧请求即使晚返回也不能再覆盖用户输入。 */
  const stopDescriptionGeneration = useCallback((): void => {
    descriptionEditedRef.current = true
    descriptionAbortRef.current?.abort()
    descriptionAbortRef.current = null
    setDescriptionGenerating(false)
  }, [])

  /** 页面卸载时只中断请求，不再更新已卸载页面的状态。 */
  useEffect(() => () => {
    descriptionAbortRef.current?.abort()
    descriptionAbortRef.current = null
  }, [])

  /** 弹窗打开后按本次改动生成变更说明，预填进输入框。
   *
   * 不阻塞弹窗：先照旧打开，生成结果回来了再填。生成不出来（空串）或请求失败都保持
   * 空框让用户自己写 —— 生成只是便利，不能把用户挡在提交之外。每次新请求都会中断旧请求，
   * 并通过控制器身份检查保证旧请求的完成回调不会误结束新请求的加载状态。
   */
  const requestDescriptionDraft = useCallback((workspaceRoot: string): void => {
    descriptionAbortRef.current?.abort()
    descriptionAbortRef.current = null
    if (!workspaceRoot) {
      setDescriptionGenerating(false)
      return
    }
    const abortController = new AbortController()
    descriptionAbortRef.current = abortController
    setDescriptionGenerating(true)
    void summarizeVersionControl(workspaceRoot, abortController)
      .then((generated) => {
        if (
          descriptionAbortRef.current === abortController &&
          !abortController.signal.aborted &&
          generated &&
          !descriptionEditedRef.current
        ) {
          setPublishDescription(generated)
        }
      })
      .catch(() => {
        // 生成失败或主动停止都静默降级：保留当前草稿，不额外弹提示打扰提交流程。
      })
      .finally(() => {
        if (descriptionAbortRef.current !== abortController) return
        descriptionAbortRef.current = null
        setDescriptionGenerating(false)
      })
  }, [])

  // 打开提交并推送弹框。
  const handleOpenPublish = useCallback((): void => {
    setPublishDescription('')
    setVersionGenerating(null)
    setPublishBranchConflict(false)
    setPublishModalOpen(true)
    descriptionEditedRef.current = false
    requestDescriptionDraft(workspaceApplication.workspaceRoot || '')
  }, [requestDescriptionDraft, workspaceApplication.workspaceRoot])

  // 进入工作台时若当前迭代已可发布，视为自动弹框已消费（避免一进来就打断阶段回看）；
  // 仅本会话内旅程推进到可发布时才自动弹出发布弹框。
  useEffect(() => {
    if (versionReleasable) {
      autoPublishShownRef.current = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 审查通过后自动弹出发布弹框（仅首次）。
  useEffect(() => {
    if (versionReleasable && !autoPublishShownRef.current) {
      autoPublishShownRef.current = true
      setPublishDescription('')
      setPublishModalOpen(true)
      descriptionEditedRef.current = false
      requestDescriptionDraft(workspaceApplication.workspaceRoot || '')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [versionReleasable])

  // 关闭「基于此版本迭代」弹框：清掉所有相关草稿。
  const handleCancelHistoricalIteration = useCallback((): void => {
    setHistoricalIterationSource('')
    setHistoricalIterationBranchName('')
    setHistoricalIterationUncommittedCount(0)
    setHistoricalIterationDirtyChoice('discard')
  }, [])

  // 「审阅并提交」分支：关闭历史迭代弹框，切回当前可编辑分支，再打开提交推送弹框。
  // 用户提交完后由 handleGenerateVersion 用 pendingHistoricalIterationSource 自动
  // 重新打开历史迭代弹框，避免用户在界面被切回当前分支后还得手动再点一次按钮。
  //
  // 提取到 handleOpenHistoricalIteration 之前：后者在脏检查不通过时直接调用本函数，
  // 函数声明顺序必须先于引用点，否则 useCallback 的依赖列表会拿到 undefined。
  const handleGoToCommitHistoricalIteration = useCallback((): void => {
    // 当前可编辑分支名：弹框打开时是基于历史分支查看，所以需要主动切回去。
    const activeName = workspaceApplication.branchName || ''
    // 如果历史迭代弹框已经打开（用户在弹框里选了「审阅并提交」），起点已在
    // historicalIterationSource 里 —— 先暂存到 pendingHistoricalIterationSource 再清空，
    // 让提交成功后能自动回到这个起点。
    // 如果是从 handleOpenHistoricalIteration 的脏检查分支进来（弹框未打开），
    // pendingHistoricalIterationSource 已被前置设置好，这里不动它。
    if (historicalIterationSource) {
      setPendingHistoricalIterationSource(historicalIterationSource)
    }
    handleCancelHistoricalIteration()
    if (activeName) {
      setViewingBranchName(activeName)
    }
    // 与 handleOpenPublish 同一入口：重置描述并触发模型预填。
    setPublishDescription('')
    setVersionGenerating(null)
    setPublishBranchConflict(false)
    setPublishModalOpen(true)
    descriptionEditedRef.current = false
    requestDescriptionDraft(workspaceApplication.workspaceRoot || '')
    message.info('请先提交当前版本的改动，提交完成后会自动回到「基于此版本迭代」。')
  }, [
    handleCancelHistoricalIteration,
    historicalIterationSource,
    requestDescriptionDraft,
    workspaceApplication.branchName,
    workspaceApplication.workspaceRoot
  ])

  // 打开「基于此版本迭代」入口：先做全量脏检查（含 .devagentstudio 平台产物）。
  // 只看 codePaths（业务代码）会漏掉平台产物脏 —— 那是平台自动生成的规划文件，
  // 用户感知不到，但会让后端 `git checkout -b` 失败；前端再只用 status !== 'pushed'
  // 判断是否失败，就会静默走到 startIteration，在错误的磁盘状态上登记 carryover。
  // 一旦有未提交改动，**先把起点分支名暂存到 pendingHistoricalIterationSource**，
  // 再复用「审阅并提交」流程（handleGoToCommitHistoricalIteration）；用户提交成功后
  // 由 handleGenerateVersion 用这个暂存值自动重新打开历史迭代弹框，避免用户
  // 在界面被切回当前分支后还得手动再点一次按钮（且会基于错误的起点）。
  //
  // 函数声明顺序：本函数被 handleGenerateVersion 依赖（提交成功后自动接续），
  // 必须先于 handleGenerateVersion 声明。
  const handleOpenHistoricalIteration = useCallback(
    (sourceBranchName: string): void => {
      const workspaceRoot = workspaceApplication.workspaceRoot
      if (!workspaceRoot) return
      void inspectAllVersionControl(workspaceRoot)
        .then((snapshot) => {
          // eligiblePaths 覆盖业务代码 + .devagentstudio 平台产物（含 spec/plan）。
          // codePaths 把平台产物过滤掉了，不能用作"工作区是否干净"的判据。
          const totalDirty = snapshot.eligiblePaths.length
          if (totalDirty > 0) {
            // 工作区脏：先暂存起点，再走提交流程。提交成功后由 handleGenerateVersion
            // 自动重新打开历史迭代弹框。
            setPendingHistoricalIterationSource(sourceBranchName)
            handleGoToCommitHistoricalIteration()
            return
          }
          // 工作区真的干净：进入历史迭代弹框。
          historicalIterationEdited.current = false
          setHistoricalIterationSource(sourceBranchName)
          // 预填基于起点版本自增的建议版本号（跳过已有分支重名），用户可直接采用或修改。
          const existingNames = (workspaceApplication.branches || [])
            .map((branch) => branch?.name || '')
            .filter(Boolean)
          setHistoricalIterationBranchName(suggestNextBranchName(sourceBranchName, existingNames))
          setHistoricalIterationDirtyChoice('discard')
          setHistoricalIterationUncommittedCount(0)
        })
        .catch((error) => {
          console.warn('读取未提交改动数失败。', error)
          message.error('无法检查工作区状态，请稍后再试。')
        })
    },
    [
      workspaceApplication.workspaceRoot,
      workspaceApplication.branches,
      handleGoToCommitHistoricalIteration
    ]
  )

  // 确认提交并推送：调后端真实 git 提交并推送到当前分支，三步进度实时推进。
  // 分支不锁定；提交时冻结当前 lifecycle、资产快照与提交事实，并持久化到 application.json。
  const handleGenerateVersion = useCallback(async (effort?: VersionEffortDraft): Promise<Error | undefined> => {
    if (!viewedBranch) return undefined
    const branchName = viewedBranch.name
    // 前缀 + 空格 + 描述拼成完整提交说明：前缀含看板编号（如 Z000000-0000 #comment chore:），
    // 后端 ensure_board_number 检测到已带编号时幂等返回，不会重复补，所以这里直接拼好。
    // 描述本身可能为空（用户只填前缀就提交），用 filter 防空白再 join，避免出现双空格。
    const description = [publishPrefix.trim(), publishDescription.trim()]
      .filter(Boolean)
      .join(' ')
    setVersionGenerating({ stepIndex: 0 })
    setPublishBranchConflict(false)
    const publishTask = { application: workspaceApplication, phase: 'release' as const, runId: randomUUID() }
    try {
      const result = await publishVersion(
        {
          workspaceRoot: workspaceApplication.workspaceRoot,
          repoUrl: workspaceApplication.repoUrl,
          branchName,
          description,
          effort
        },
        {
          onUpdate: (value) => {
            if (value.status === 'in_progress' && value.progress) {
              const stage = value.progress.stage
              const stepIndex = stage === 'package' ? 0 : stage === 'commit' ? 1 : 2
              setVersionGenerating({ stepIndex })
            }
          }
        }
      )
      notifyTask(publishTask, 'published', '版本提交成功', branchName + ' 已提交并推送。')
      const now = Date.now()
      const frozenLifecycle = applicationLifecycle
      const target = findBranch(workspaceApplication, branchName)
      if (!target) {
        setVersionGenerating(null)
        return undefined
      }
      // 冻结提交时刻的 lifecycle、资产快照与提交事实，回看该分支时停在那一刻。
      // 分支不锁定：它仍是当前分支，可以继续改、继续提交。
      const frozen: ApplicationBranch = {
        ...target,
        description,
        ...(frozenLifecycle ? { lifecycle: frozenLifecycle } : {}),
        artifactSummary: {
          pageIds: workspaceApplication.pages,
          deployableScript: `deploy-${branchName}.sh`
        },
        snapshot: { pageIds: workspaceApplication.pages },
        gitRef: { commitSha: result.commitSha || '', committedAt: now }
      }
      const nextApplication: ApplicationConfig = {
        ...workspaceApplication,
        branches: (workspaceApplication.branches || []).map((branch) =>
          branch.name === frozen.name ? frozen : branch
        )
      }
      setWorkspaceApplication(nextApplication)
      // 提交成功仅记录首次发布耗时，版本和产物数量已在各自的业务节点上报。
      emitVersionPublished(workspaceApplication, target, now)
      // 持久化到 application.json，刷新后分支状态不丢失。
      try {
        await persistApplicationConfig(nextApplication)
      } catch (saveError) {
        console.warn('保存 application.json 失败，分支状态仅保留在内存。', saveError)
      }
      setVersionGenerating(null)
      setPublishModalOpen(false)
      const repoUrl = String(workspaceApplication.repoUrl || '').trim()
      const publishMessage = repoUrl
        ? `本次改动已提交至 ${repoUrl} 的版本 ${branchName}，可以继续在该版本上开发。`
        : `本次改动已提交到版本 ${branchName}，可以继续在该版本上开发。`
      notification.success({
        message: '已提交并推送',
        description: result.effortSyncState === 'pending'
          ? `${publishMessage} 耗时记录待同步，Studio 会自动上报。`
          : publishMessage,
        placement: 'bottomRight',
        duration: 4
      })
      // 若本次提交来自「基于此版本迭代」的脏检查拦截：起点分支已暂存，
      // 现在工作区干净了，自动重新打开历史迭代弹框，把暂存的起点交还给用户继续操作。
      // 这样用户不需要在界面被切回当前分支后还得手动再点一次按钮（且会基于错误的起点）。
      if (pendingHistoricalIterationSource) {
        const sourceToResume = pendingHistoricalIterationSource
        setPendingHistoricalIterationSource('')
        handleOpenHistoricalIteration(sourceToResume)
      }
      return undefined
    } catch (error) {
      setVersionGenerating(null)
      setPublishBranchConflict(
        error instanceof VersionPublishActionError && error.branchConflict
      )
      if (error instanceof VersionPublishActionError) {
        notifyTask(publishTask, 'publish-failed', '版本提交失败', branchName + ' 未完成推送，点击查看。')
      }
      return error instanceof Error ? error : new Error('提交并推送失败')
    }
  }, [
    applicationLifecycle,
    handleOpenHistoricalIteration,
    pendingHistoricalIterationSource,
    persistApplicationConfig,
    publishDescription,
    publishPrefix,
    viewedBranch,
    workspaceApplication
  ])

  // 确认发起新迭代：回到需求分析阶段。固定新建一条分支（便于回退）。
  // 调后端清空 .devagentstudio 规划产物（保留 AGENTS.md），重置 lifecycle 为 collecting_requirement。
  const handleConfirmIteration = useCallback(async (): Promise<void> => {
    if (!viewedBranch || !applicationLifecycle || iterationSubmittingRef.current) return
    const targetBranchName = iterationChoice.branchName.trim()
    iterationSubmittingRef.current = true
    setIterationSubmitting(true)
    try {
      // 复检未通过时保持弹窗与草稿，不切分支、不清理产物。
      if (!(await iterationValidation.validate())) return
      setIterationModalOpen(false)
      setSwitchingTargetLabel(targetBranchName)
      // 1. 新建分支时必须**先**建分支再清空产物 —— 新分支要指向当前这次已提交的代码，
      //    晚于清空就会把新分支建在残缺的树上。后端会切到新分支并推送到远端。
      let branchCreationFailed = false
      const created = await createRepositoryBranch({
        workspaceRoot: workspaceApplication.workspaceRoot,
        branchName: targetBranchName
      })
      // status === 'failed'：分支根本没建出来（如工作区有未提交改动导致 checkout -b
      // 被拒绝）。继续走 startIteration 会基于错误的磁盘状态清空/登记产物，必须阻断。
      if (created.status === 'failed') {
        setSwitchingTargetLabel(undefined)
        message.error(
          `无法创建版本 ${targetBranchName}：${asMessageClause(created.message, '原因未知')}请先提交或丢掉当前未保存的改动，再重试。`
        )
        return
      }
      if (created.status !== 'pushed') {
        branchCreationFailed = true
        // 后端消息是完整句子（自带句号），嵌进本句前先去掉句末标点，否则会出现「。。」。
        message.warning(
          `版本 ${targetBranchName} 未提交到远端：${asMessageClause(created.message, '原因未知')}。已切换到该版本，稍后可重试提交。`
        )
      }
      // 2. 调后端清空 .devagentstudio 规划产物（保留 AGENTS.md + application.json）。
      await startIteration({
        workspaceRoot: workspaceApplication.workspaceRoot,
        branchName: targetBranchName,
        sourceBranchName: viewedBranch.name,
        description: viewedBranch.description || ''
      })
      // 2.5 清空环境数据目录中该工作区的全部会话历史，
      // 避免上一轮的对话卡片串入新迭代。
      await window.devAgentStudio?.sessions?.clearWorkspace({
        workspaceRoot: workspaceApplication.workspaceRoot
      })
      // 3. 创建全新的 lifecycle（collecting_requirement），revision 从 1 重新开始。
      //    继承上一轮**已完成**的产物进度：新迭代保留已有工程代码，那些产物仍然存在，
      //    不该重新变回"未开发"——否则"全部产物完成"的测试门禁在增量迭代里永远满足不了
      //    （本轮构建范围只覆盖改动的产物，不会再去开发其余已完成的产物）。
      const inheritedArtifacts =
        viewedBranch.lifecycle?.developmentArtifacts ?? applicationLifecycle.developmentArtifacts
      const newThreadId = randomUUID()
      const newLifecycle = await createApplicationLifecycle(
        workspaceApplication, newThreadId, inheritedArtifacts
      )
      const awaitingLifecycle = newLifecycle
      onApplicationLifecycleReset(newLifecycle)
      onIterationStarted({ ...workspaceApplication, planningThreadId: newThreadId }, newThreadId, newLifecycle)
      // 4. 更新分支表：固定新建分支，追加一条记录并把当前分支指针移过去。
      //    不再支持「在当前分支继续」，因此无需清该分支的 gitRef。
      //    baseBranch 记录基线分支（即发起新迭代时所在的分支），用于在版本
      //    切换下拉里显示迭代链路（"v1_1 基线 v1_0"）。
      const existingBranches = workspaceApplication.branches || []
      const nextBranches = [
        ...existingBranches,
        createBranchRecord(targetBranchName, awaitingLifecycle, Date.now(), viewedBranch.name)
      ]
      const nextApp: ApplicationConfig = {
        ...workspaceApplication,
        branches: nextBranches,
        branchName: targetBranchName
      }
      setWorkspaceApplication(nextApp)
      // 5. 持久化 application.json（分支表更新，写回前与磁盘合并）。
      await persistApplicationConfig(nextApp)
      emitApplicationVersionCreated(nextApp)
      // 6. 阶段覆盖与浏览进度按「分支 + 迭代令牌」作用域持久化，本轮是新的作用域，
      //    旧的覆盖读不到。**但光靠作用域不够**：阶段 Provider 必须真的重挂载才会
      //    重新读取，所以它的 key 带上了迭代令牌（见 phaseProviderKey）。
      //    少了这一步，界面会沿用上一轮的手动阶段覆盖，发起新迭代后仍停在上一轮阶段。
      // 7. 重置前端规划状态，新迭代从空白开始。
      catalog.reset()
      setViewingBranchName('')
      setBranchScopeEpoch((epoch) => epoch + 1)
      autoPublishShownRef.current = false
      setSwitchingTargetLabel(undefined)
      setIterationChoice({ mode: 'new', branchName: '' })
      message.success(
        branchCreationFailed
          ? `已发起新迭代（版本 ${targetBranchName}），但未提交到远端。`
          : `已发起新迭代（版本 ${targetBranchName}），开启新的旅程。`
      )
    } catch (error) {
      setSwitchingTargetLabel(undefined)
      message.error(error instanceof Error ? error.message : '发起新迭代失败')
    } finally {
      iterationSubmittingRef.current = false
      setIterationSubmitting(false)
    }
  }, [
    applicationLifecycle,
    iterationValidation.validate,
    iterationChoice,
    persistApplicationConfig,
    viewedBranch,
    workspaceApplication,
    onApplicationLifecycleReset,
    onIterationStarted
  ])

  // 切换查看分支：展示切换加载层后切到目标分支（只读回看）。
  const handleBranchSelect = useCallback(
    (branchName: string): void => {
      const target = findBranch(workspaceApplication, branchName)
      if (!target) return
      setSwitchingTargetLabel(target.name)
      window.setTimeout(() => {
        setViewingBranchName(branchName)
        setSwitchingTargetLabel(undefined)
      }, 600)
    },
    [workspaceApplication]
  )

  // 确认「基于此版本迭代」：在工作区干净（无未提交改动，或用户选了 discard）时
  // 以历史分支为起点创建新分支，清空规划产物，重置 lifecycle，把新分支写盘。
  // 与 handleConfirmIteration 的关键差异：起点不是当前 HEAD，而是历史分支的 HEAD。
  // 选 commit 的情况不进入这里 —— 弹框已经把那种选择路由到 handleGoToCommitHistoricalIteration。
  const handleConfirmHistoricalIteration = useCallback(async (): Promise<void> => {
    if (!historicalIterationSource || !applicationLifecycle || iterationSubmittingRef.current) return
    const sourceBranchName = historicalIterationSource
    const targetBranchName = historicalIterationBranchName.trim()
    const workspaceRoot = workspaceApplication.workspaceRoot
    if (!workspaceRoot || !targetBranchName) return
    // 起点分支记录：新分支的"上一代"分支（保留它的描述用于分支表新增记录的描述兜底）。
    const sourceBranch = findBranch(workspaceApplication, sourceBranchName)
    const shouldDiscard =
      historicalIterationUncommittedCount > 0 &&
      historicalIterationDirtyChoice === 'discard'
    iterationSubmittingRef.current = true
    setIterationSubmitting(true)
    try {
      // 必须先复检，再丢弃改动；查询失败或重名不产生破坏性操作。
      if (!(await historicalIterationValidation.validate())) return
      handleCancelHistoricalIteration()
      setSwitchingTargetLabel(targetBranchName)
      // 1. 用户选 discard 时调后端重置工作区（git reset --hard HEAD + git clean -fd）。
      //    这是「丢掉」的语义：未提交改动被永久丢弃，不可恢复。
      if (shouldDiscard) {
        await discardVersionControl({ workspaceRoot })
      }
      // 2. 以历史分支为起点创建新分支并推送到远端。后端 create_local_branch 在
      //    startPoint 不为空时执行 `git checkout -b <branch> <startPoint>`。
      const created = await createRepositoryBranch({
        workspaceRoot,
        branchName: targetBranchName,
        startPoint: sourceBranchName
      })
      // status === 'failed'：分支根本没建出来（最常见的原因是工作区有未提交改动，
      // git checkout -b 拒绝执行）。此时磁盘状态没切到起点分支，继续走 startIteration
      // 会在错误的磁盘上登记 carryover、清空错误的目录 —— 必须阻断，让用户看到错误。
      if (created.status === 'failed') {
        setSwitchingTargetLabel(undefined)
        message.error(
          `无法创建版本 ${targetBranchName}：${asMessageClause(created.message, '原因未知')}请先提交或丢掉当前未保存的改动，再重试。`
        )
        return
      }
      const branchCreationFailed = created.status !== 'pushed'
      if (branchCreationFailed) {
        // 后端消息是完整句子（自带句号），嵌进本句前先去掉句末标点，否则会出现「。。」。
        message.warning(
          `版本 ${targetBranchName} 未提交到远端：${asMessageClause(created.message, '原因未知')}。已切换到该版本，稍后可重试提交。`
        )
      }
      // 3. 调后端清空 .devagentstudio 规划产物（保留 AGENTS.md + application.json），
      //    回到设计阶段。语义与 handleConfirmIteration 一致。
      await startIteration({
        workspaceRoot,
        branchName: targetBranchName,
        sourceBranchName,
        description: sourceBranch?.description || ''
      })
      // 3.5 清空该工作区的会话历史，避免上一轮对话串入新迭代。
      await window.devAgentStudio?.sessions?.clearWorkspace({ workspaceRoot })
      // 4. 创建全新的 lifecycle（collecting_requirement），继承上一轮**已完成**的产物
      //    进度（与 handleConfirmIteration 同一口径）。
      const inheritedArtifacts =
        sourceBranch?.lifecycle?.developmentArtifacts ??
        applicationLifecycle.developmentArtifacts
      const newThreadId = randomUUID()
      const newLifecycle = await createApplicationLifecycle(
        workspaceApplication, newThreadId, inheritedArtifacts
      )
      const awaitingLifecycle = newLifecycle
      onApplicationLifecycleReset(newLifecycle)
      onIterationStarted({ ...workspaceApplication, planningThreadId: newThreadId }, newThreadId, newLifecycle)
      // 5. 更新分支表：追加新分支记录，并把当前分支指针移过去。
      //    baseBranch 记录基线分支（用户选择的"基于此版本迭代"的起点），
      //    用于在版本切换下拉里显示迭代链路（"v1_2 基线 v1_0"）。
      const existingBranches = workspaceApplication.branches || []
      const nextBranches = [
        ...existingBranches,
        createBranchRecord(targetBranchName, awaitingLifecycle, Date.now(), sourceBranchName)
      ]
      const nextApp: ApplicationConfig = {
        ...workspaceApplication,
        branches: nextBranches,
        branchName: targetBranchName
      }
      setWorkspaceApplication(nextApp)
      await persistApplicationConfig(nextApp)
      emitApplicationVersionCreated(nextApp)
      // 6. 重置前端规划状态，新迭代从空白开始；viewingBranchName 清空让界面落在
      //    新的当前分支上。
      catalog.reset()
      setViewingBranchName('')
      setBranchScopeEpoch((epoch) => epoch + 1)
      autoPublishShownRef.current = false
      setSwitchingTargetLabel(undefined)
      // 历史迭代已完成：清掉「基于此版本迭代」的暂存起点（防御性兜底，
      // 正常路径下暂存已在 handleGenerateVersion 提交成功时被消费）。
      setPendingHistoricalIterationSource('')
      message.success(
        branchCreationFailed
          ? `已基于版本 ${sourceBranchName} 创建新版本 ${targetBranchName}，但未提交到远端。`
          : `已基于版本 ${sourceBranchName} 创建新版本 ${targetBranchName}，开启新的旅程。`
      )
    } catch (error) {
      setSwitchingTargetLabel(undefined)
      message.error(error instanceof Error ? error.message : '基于此版本迭代失败')
    } finally {
      iterationSubmittingRef.current = false
      setIterationSubmitting(false)
    }
  }, [
    applicationLifecycle,
    historicalIterationValidation.validate,
    handleCancelHistoricalIteration,
    historicalIterationBranchName,
    historicalIterationDirtyChoice,
    historicalIterationSource,
    historicalIterationUncommittedCount,
    onApplicationLifecycleReset,
    onIterationStarted,
    persistApplicationConfig,
    workspaceApplication
  ])

  // 「审阅并提交」分支已上移到 handleOpenHistoricalIteration 之前（见上方注释）。

  return (
    <Layout className={cx('workbench-shell')} data-theme={theme}>
      {developmentPlanningPagesLoaded ? (
        <WorkbenchPhaseProvider
          key={phaseProviderKey}
          applicationId={workspaceApplication.id}
          versionId={viewedBranch?.name || workspaceApplication.id}
          planningThreadId={planningThreadId}
          lifecycle={topBarLifecycle}
          planningWorkflow={planningState?.workflow}
          planningPending={Boolean(planningState && !planningState.workflow)}
          locked={versionLocked}
        >
          <UncommittedChangesProvider
            workspaceRoot={
              workspaceApplication.workspaceRoot || workspaceApplication.projectParentPath || ''
            }
            // 构建推进时 lifecycle revision 会变（执行状态流转、任务完成），
            // 用它驱动未提交快照重读 —— 否则构建期间窗口不失焦，角标会停在构建前的 0。
            refreshKey={String(applicationLifecycle?.revision ?? '')}
          >
            <div className={cx('workbench-shell-column')}>
              <WorkbenchTopBar
                application={workspaceApplication}
                workspaceRoot={
                  workspaceApplication.workspaceRoot || workspaceApplication.projectParentPath || ''
                }
                onReturnWelcome={onReturnWelcome}
                returningWelcome={returningWelcome}
                lifecycle={topBarLifecycle}
                planningWorkflow={planningState?.workflow}
                developmentTotals={topBarDevelopmentTotals}
                theme={theme}
                onThemeChange={handleThemeChange}
                onPublishBranch={handleOpenPublish}
                onStartIteration={() => {
                  // 固定新建一个版本（便于回退）：打开时基于当前分支给出递增的建议版本号，
                  // 跳过与已有分支的重名。用户可直接采用或自行修改。
                  const existingNames = (workspaceApplication.branches || [])
                    .map((branch) => branch?.name || '')
                    .filter(Boolean)
                  iterationEdited.current = false
                  setIterationChoice({
                    mode: 'new',
                    branchName: suggestNextBranchName(viewedBranch?.name || activeBranchName, existingNames)
                  })
                  setIterationModalOpen(true)
                }}
                onBranchSelect={handleBranchSelect}
                onStartHistoricalIteration={handleOpenHistoricalIteration}
                viewingBranchName={viewingBranchName}
              />
              <div className={cx('workbench-shell-body')}>
                <LeftPanel
                  application={workspaceApplication}
                  applicationLifecycle={applicationLifecycle}
                  developmentTotals={topBarDevelopmentTotals}
                  developmentPlanningReady={catalog.settled || Boolean(catalog.inspection)}
                  planningCatalogStatus={catalog.status}
                  onPlanningCatalogRetry={refreshDevelopmentCatalog}
                  developmentPlanningPages={developmentPlanningPages}
                  developmentPlanningPageTree={developmentPlanningPageTree}
                  developmentPlanningApiContracts={developmentPlanningApiContracts}
                  developmentPlanningEntities={developmentPlanningEntities}
                  editorMode={editorMode}
                  onApplicationUpdate={handleApplicationUpdate}
                  onPersistApplication={persistApplicationConfig}
                  onPlanningArtifactsRefresh={handlePlanningArtifactsRefresh}
                  previewBaseUrl=""
                  previewLaunchError=""
                  previewLaunchLoading={false}
                  onApplicationLifecycleChange={onApplicationLifecycleChange}
                  onReturnWelcome={onReturnWelcome}
                  onSubmitPlanningClarification={onSubmitPlanningClarification}
                  onStartDesignStageRevision={onStartDesignStageRevision}
                  onStartIterationPlanning={(request, workflowDebug, debugStage) =>
                    onStartIterationPlanning(
                      workspaceApplication.id,
                      request,
                      workflowDebug,
                      debugStage
                    )
                  }
                  onRevisionContinuationHandlerChange={onRevisionContinuationHandlerChange}
                  onPlanningStreamReady={onPlanningStreamReady}
                  onSavePlanningRequirementSpec={onSavePlanningRequirementSpec}
                  onStopPlanning={onStopPlanning}
                  onSessionHistoryReadyChange={handleSessionHistoryReadyChange}
                  generatingTemplate={generatingTemplate}
                  onRetryPlanning={onRetryPlanning}
                  onReconcilePlanning={onReconcilePlanning}
                  onRetryTemplateGeneration={onRetryTemplateGeneration}
                  onRetryTemplateReconcile={onRetryTemplateReconcile}
                  planningState={planningState}
                  theme={theme}
                  // 只读双 tab 只针对回看历史分支（非当前分支）。
                  versionReadOnly={viewingHistoricalVersion}
                  // 该分支名：历史分支的应用文件与预览都按它读取当时的内容。
                  viewedBranchName={viewedBranch?.name}
                />
              </div>
            </div>
            <WorkbenchVersionModals
              application={workspaceApplication}
              publishBranchName={
                publishModalOpen && viewedBranch ? viewedBranch.name : undefined
              }
              publishRepoUrl={
                publishModalOpen
                  ? String(workspaceApplication.repoUrl || '').trim() || undefined
                  : undefined
              }
              publishBranchConflict={publishBranchConflict}
              onPublishBranchConflictResolved={() => setPublishBranchConflict(false)}
              publishDescription={publishDescription}
              descriptionGenerating={descriptionGenerating}
              onStopDescriptionGeneration={stopDescriptionGeneration}
              onDescriptionChange={handleDescriptionChange}
              publishPrefix={publishPrefix}
              onPrefixChange={setPublishPrefix}
              generating={versionGenerating}
              onCancelPublish={() => {
                if (versionGenerating) return
                // 关闭弹窗同时中断说明生成，避免后台继续消耗模型 token。
                stopDescriptionGeneration()
                setPublishModalOpen(false)
                setPublishBranchConflict(false)
                // 用户主动取消提交：清掉「基于此版本迭代」的暂存起点，
                // 否则后续其他提交动作完成后会错误地自动打开历史迭代弹框。
                setPendingHistoricalIterationSource('')
              }}
              onGenerate={handleGenerateVersion}
              iterationModalOpen={iterationModalOpen}
              iterationChoice={iterationChoice}
              iterationValidation={iterationValidation}
              historicalIterationValidation={historicalIterationValidation}
              iterationSubmitting={iterationSubmitting}
              onIterationChoiceChange={(choice) => { iterationEdited.current = true; setIterationChoice(choice) }}
              onCancelIteration={() => { if (!iterationSubmittingRef.current) setIterationModalOpen(false) }}
              onConfirmIteration={handleConfirmIteration}
              historicalIterationSourceBranch={historicalIterationSource || undefined}
              historicalIterationBranchName={historicalIterationBranchName}
              onHistoricalIterationBranchNameChange={(name) => { historicalIterationEdited.current = true; setHistoricalIterationBranchName(name) }}
              historicalIterationUncommittedCount={historicalIterationUncommittedCount}
              historicalIterationDirtyChoice={historicalIterationDirtyChoice}
              onHistoricalIterationDirtyChoiceChange={setHistoricalIterationDirtyChoice}
              onCancelHistoricalIteration={() => { if (!iterationSubmittingRef.current) handleCancelHistoricalIteration() }}
              onConfirmHistoricalIteration={handleConfirmHistoricalIteration}
              onGoToCommitHistoricalIteration={handleGoToCommitHistoricalIteration}
              switchingTargetLabel={switchingTargetLabel}
            />
          </UncommittedChangesProvider>
        </WorkbenchPhaseProvider>
      ) : null}

      {entryStage !== 'ready' ? (
        <div className={cx('workbench-entry', entryStage === 'leaving' && 'is-leaving')}>
          {entryStage === 'loading' ? (
            <div className={cx('workbench-entry-titlebar', 'desktop-titlebar')}>
              <DesktopWindowControls />
            </div>
          ) : null}
          <div className={cx('workbench-entry-glow', 'glow-one')} />
          <div className={cx('workbench-entry-glow', 'glow-two')} />
          <div className={cx('workbench-entry-content')} role="status">
            <div className={cx('workbench-entry-mark')} aria-hidden="true">
              <span />
              <span />
            </div>
            <div className={cx('workbench-entry-kicker')}>DevAgent Studio WORKSPACE</div>
            <h1>正在进入工作台</h1>
            <p>正在同步项目配置、页面设计、历史会话与当前任务状态</p>
            <div className={cx('workbench-entry-progress')} aria-hidden="true">
              <span />
              <span />
              <span />
            </div>
          </div>
        </div>
      ) : null}
    </Layout>
  )
}

export default WorkbenchPage
