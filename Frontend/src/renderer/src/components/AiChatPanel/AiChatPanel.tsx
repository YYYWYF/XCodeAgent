import { buildFailureMessageForDisplay } from '../../service/buildFailureMessage'
import { useDevelopmentRetry } from './hooks/useDevelopmentRetry'
import WorkflowRunCard from './components/WorkflowRunCard'
import DesignArtifactWorkspace from './components/DesignArtifactWorkspace/DesignArtifactWorkspace'
import { designArtifactKey, designClarificationRequiresDrawer, designConfirmationArtifact, designConfirmationVisibleForSelection, designConversationArtifactKey, designConversationMessages,
  designConversationRunningHere, designStageAdvanceBlocked, useDesignArtifactSelection,
  type DesignArtifactSelection } from './components/DesignArtifactWorkspace/designArtifactSelection'
import { useUiDesignReviewWorkflow } from './components/MessageList/planningMessageWorkflow'
import { BuiltinAuthorizationActionsContext, AuthorizationBootstrapRecoveryContext, AuthorizationBootstrapRetryNotice, authorizationBootstrapRecoveryOwner } from './authorizationBootstrapRecovery'
import { Alert, Button, message } from 'antd'
import PlanningStopNotice, { planningStopInProgress } from './components/PlanningStopNotice'
import { planningWorkflowScope } from '../../service/applicationPlanningWorkflowState'
import type { ComponentProps, ReactElement } from 'react'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useWorkbench, useWorkbenchPhase } from '../../context'
import { useUiDesignPagesWithCode } from '../../hooks/useUiDesignPagesWithCode'
import { useNotificationDestination, useNotificationView } from '../../hooks/useNotificationNavigation'
import { apiEndpointSelectionKey } from './components/ApplicationOutline/outlineUtils'
import {
  hasApplicationEnteredDevelopment,
  isApplicationTemplatePreparationEligible,
  markApplicationEnteredDevelopment,
  subscribeApplicationDevelopmentEntry,
  WORKBENCH_PHASE_AGENTS
} from '../../workbenchPhase'
import type { WorkbenchPhase } from '../../workbenchPhase'
import type {
  ApplicationPlanningDebugStage,
  ApplicationConfig,
  ApplicationLifecycle,
  DevelopmentPlanningApiContract,
  DevelopmentPlanningEntityOption,
  DevelopmentPlanningPageTreeNode,
  DevelopmentPlanningPageOption,
  ApplicationDevelopmentTask,
  ApplicationMenuItem,
  EditorMode,
  InspectedElementContext,
  WorkflowDebugOptions,
  WorkflowBuildTaskPlanConfirmation,
  WorkflowClarificationAnswers,
  WorkflowDesignStageRevisionStart,
  WorkflowWorkbenchPlanRevisionStart,
  WorkflowRunPayload,
  WorkflowTemplatePreparation,
  WorkspaceCodeChangeSet
} from '../../typings'
import { composePreviewUrl, cx, openPreviewWindow, previewOrigin } from '../../utils'
import { OPEN_SETTINGS_EVENT } from '../../utils/openSettingsEvent'
import { readWorkspaceFile } from '../../service/workspaceTools'
import type {
  ChatSessionDevelopmentTarget
} from '../../service/chatSessions'
import { type ApplicationPlanningCurrentState } from '../../service/activeApplicationPlanning'
import {
  isTemplateGenerationOrphaned,
  isTemplateReconcileRetryable
} from '../../service/templateApi'
import type {
  RequirementSpecDraftSaveResult,
  WorkflowRevisionContinuationHandoff
} from '../../service/applicationPagePlanning'
import { readPrd, readTechnicalDocument } from '../../service/applicationPagePlanning'
import { isAuthenticationFailure } from '../../service/authentication'
import { ApplicationPlanningSubmissionNotCommittedError } from '../../service/applicationPlanningRuntime'
import { appendPlanningEndMessage } from './components/MessageList/planningEndMessage'
import { workflowEndedPlanControl } from './planExecutionMode'
import { revisionContinuationRecoveryVisible } from '../../service/revisionContinuationGuard'
import { isWorkflowCompletionStatusMessage } from '../../service/processStepHistory'
import { formatError } from '../Welcome/utils'
import {
  planningWorkflowActivity,
  planningWorkflowClarification,
  planningWorkflowIsActivelyRunning,
  planningWorkflowPhase,
  planningWorkflowStage,
  planningRequirementsConfirmed,
  ensureApplicationPlanningAction,
  planningWorkflowRequiresUserInput,
  workflowCardRequiresUserInput,
  planningWorkflowSettlesLoading,
  retainApplicationPlanningInterrupt,
  shouldSuppressConfirmedTechnicalPlanTransitionChunk
} from '../Welcome/planningWorkflowState'
import BrowserPreviewPanel from '../BrowserPreviewPanel/BrowserPreviewPanel'
import ServiceStatusDrawer from '../BrowserPreviewPanel/ServiceStatusDrawer'
import DevelopmentServiceButton from './components/DevelopmentServiceButton'
import { useDevelopmentPreview } from './hooks/useDevelopmentPreview'
import PreviewRepairControls from '../BrowserPreviewPanel/PreviewRepairControls'
import { previewRepairExecutionBlocks } from '../BrowserPreviewPanel/serviceStatusPolicy'
import { usePreviewRuntime } from './hooks/usePreviewRuntime'
import { usePlanningSessionPersistence } from './hooks/usePlanningSessionPersistence'
import {
  acceptancePreviewRequestForWorkflow,
  acceptancePreviewWhenReady,
  ownedAcceptanceExecution
} from './acceptancePreview'
import ChatComposer from './components/ChatComposer'
import {
  PRODUCT_CONVERSATION_PLACEHOLDER,
  PRODUCT_CONVERSATION_RUNNING_HINT,
  productConversationRoute,
  productConversationSendBlocked,
  planningConversationText,
  type PlanningConversationInput
} from './components/ChatComposer/productConversation'
import AcceptanceCommitDock from './components/AcceptanceCommitDock'
import AcceptanceDecisionDock from './components/AcceptanceDecisionDock'
import CodeDiffDetailPanel from './components/CodeDiffDetailPanel'
import SessionExecutionLockDock from './components/SessionExecutionLockDock'
import PlanningHistoryNotice from './components/PlanningHistoryNotice'
import PlanningTaskNotice from './components/PlanningTaskNotice'
import { planningTaskBlock } from './planningTaskAdmission'
import { planningStageAccess, planningStageEntryTransferred, planningSessionOwnsThread, planningHistoryNoticeVisible, runningDevelopmentSession } from './planningStageAccess'
import { shouldPreserveTechnicalPlanningReply } from '../../service/technicalPlanningConversation'
import DocPanel from './components/DocPanel'
import SourcePanel from './components/SourcePanel'
import StageOutputPanel from './components/StageOutputPanel'
import DevelopmentArtifactsPanel from './components/DevelopmentArtifactsPanel'
import { usePageDesign } from './components/DevelopmentArtifactsPanel/usePageDesign'
import CodeReviewRetryAdvice from './components/CodeReviewRetryAdvice'
import TechnicalPlanningWorkspace from './components/TechnicalPlanningWorkspace'
import type { InventoryBaseline } from './components/TechnicalPlanningWorkspace/InventoryChanges'
import { technicalPlanningGate } from '../../service/technicalPlanningConfiguration'
import PageTaskPlanPanel from './components/DevelopmentArtifactsPanel/PageTaskPlanPanel'
import { useTemporaryChats } from './components/SessionSidebar/useTemporaryChats'
import { assistantConversationLabel, useAssistantTabs } from './hooks/useAssistantTabs'
import type { AssistantTab, ConversationTab } from './hooks/useAssistantTabs'
import { developmentTargetKey } from '../../service/pageArtifacts'
import { liveBuildTasks, pageDevelopmentPresentation, pageDevelopmentSession, pageUnitTestConfirmationWorkflow } from './pageDevelopmentPresentation'
import InternalApiDebugPanel from './components/InternalApiDebug'
import UiDesignPreviewPanel from './components/UiDesignPreviewPanel'
import {
  RequirementMaterialReferencesContext,
  useRequirementMaterialReferences
} from '../../service/requirementMaterials'
import { hasSubstantiveArtifactReference } from '../../service/workflowArtifacts'
import MessageList from './components/MessageList'
import DevelopmentRequestGuide from './components/DevelopmentRequestGuide'
import AgentErrorCard from '../AgentErrorCard'
import RetryEntryNotice from '../RetryEntryNotice'
import MilestoneCommitReminder from './components/MilestoneCommitReminder'
import FieldMappingWorkspace from './components/FieldMapping'
import DevelopmentToolPanels from './components/DevelopmentToolPanels'
import CommitBeforeSendModal from './components/MilestoneCommitReminder/CommitBeforeSendModal'
import MilestoneCommitModal from './components/MilestoneCommitReminder/MilestoneCommitModal'
import {
  isStageAdvanceDecision,
  useCommitBeforeSend
} from './components/MilestoneCommitReminder/useCommitBeforeSend'
import type { ApiDesignConfigTarget } from './components/WorkflowRunCard/ApiDesignConfigModal'
import { workflowClarification } from './components/WorkflowRunCard/workflowClarification'
import {
  rollbackPlanningSubmissionMessages,
  rollbackUnansweredPlanningSubmission,
  type PlanningSubmissionTransaction
} from './components/MessageList/uiDesignPreviewHistory'
import PageContextHeader from './components/PageContextHeader'
import type { PageContextStatus } from './components/PageContextHeader'
import PlanExecutionDock from './components/PlanExecutionDock'
import StartTestingButton from './components/StartTestingButton'
import RightPanelTabs, {
  type WorkspaceTab,
  type WorkspaceTabKey
} from './components/RightPanelTabs'
import RightPanelLayoutControl, { RightPanelContent } from './components/RightPanelLayoutControl'
import WorkbenchDrawer from './components/WorkbenchDrawer'
import ReleasedVersionPanel from './components/ReleasedVersionPanel'
import SessionSidebar from './components/SessionSidebar'
import type { QuickTaskItem } from './components/QuickTaskGuide/quickTasks'
import { buildQuickTasks, quickTaskBlocked } from './components/QuickTaskGuide/quickTasks'
import NextDevelopmentGuide from './components/NextDevelopmentGuide'
import { developmentCompletionShortcut, developmentNextStep, latestDevelopmentTarget } from './developmentNextStep'
import WorkspaceDebugDock from './components/WorkspaceDebugDock'
import BuiltinPatchCard, { useBuiltinPatchCard } from './components/WorkspaceDebugDock/BuiltinPatchCard'
import { BUILTIN_AUTHORIZATION_PATCH_NODE } from '../../service/workflowDebugNodes'
import type { ClarificationAnswers } from './components/WorkflowRunCard'
import DataSourcesDrawer from '../DataSourcesPage/DataSourcesDrawer'
import RuniuApiManager from '../DataSourcesPage/RuniuApiManager'
import SettingsPage from '../SettingsPage/SettingsPage'
import SkillsPage from '../SkillsPage/SkillsPage'
import {
  phaseEntryRightPanelLayout,
  useAssistantPreviewLayout
} from './hooks/useAssistantPreviewLayout'
import { useChatSessions } from './hooks/useChatSessions'
import { useModificationConversations } from './hooks/useModificationConversations'
import { useElementModification } from './hooks/useElementModification'
import { isModificationSession, modificationArtifact, modificationTitle } from '../../../../shared/modificationSession'
import { confirmWorkspaceAction } from '../workspaceDialogs'
import { useDevelopmentArtifactDetail } from './hooks/useDevelopmentArtifactDetail'
import { useEndpointDesignDetail } from './hooks/useEndpointDesignDetail'
import { useCodeReviewReportPanel } from './hooks/useCodeReviewReportPanel'
import { useTestReportPanel } from './hooks/useTestReportPanel'
import TestReportDocument from './components/TestReportDocument'
import { useWorkflowConversation } from './hooks/useWorkflowConversation'
import { useSessionRuntimeStore } from './hooks/useSessionRuntimeStore'
import { useWorkbenchRunRefresh } from './hooks/useWorkbenchRunRefresh'
import {
  generationControlOwner,
  planningGenerationRunning,
  restoreWorkbenchPresentation,
  resolveCurrentWorkbenchWorkflow,
  workbenchWorkflowRunning
} from './workbenchRunPresentation'
import {
  bindRevisionSessionChangeId,
  createFormalRevisionSessionContext,
  formalRevisionPlanningSourceSession,
  initialFormalRevisionPhase,
  planningStageTransitionKey,
  retainFormalRevisionSessionAfterStart
} from './hooks/revisionSession'
import { sessionIdentityFromSummary, sessionRuntimeKey } from './hooks/sessionRuntime'
import { sessionToRestoreForPhase } from './hooks/phaseSessionSelection'
import { formalRevisionRetryThread, pendingFormalRevisionStart, retryFormalRevisionStart, technicalRevisionStageEntryReady } from './formalRevisionStartRetry'
import { readApplicationPlanningAuthoritativeSnapshot } from '../../service/applicationPlanningRecovery'
import type { SessionIdentity } from './hooks/sessionRuntime'
import {
  applicationMutationReadonlyForSession,
  hasActiveSessionExecution,
  resolveApplicationMutationOwnership
} from './applicationOwnership'
import { chatCopy } from './constants'
import type { AgentChatMessage, RightPanelLayout, RightPanelState, WorkspaceDocKey } from './types'
import type { EndpointDesignSaveResult } from '../../typings'
import {
  bindDagConfirmationDraftIdentity,
  currentDagConfirmationDraftIdentity,
  currentDagConfirmationErrors,
  currentDagConfirmationPlan,
  currentDagConfirmationTargetReview,
  latestDagGenerationSnapshot,
  pendingDagConfirmationExecution,
  pendingDagConfirmationWorkflow,
  pendingDagOwnerSessionId
} from './stageOutputState'
import {
  browserPendingDagGuidanceStorage,
  dagGenerationCompletionSummary,
  pendingDagManualNavigationDecision,
  pendingDagGuidanceStorageKey,
  pendingDagPlanIdentityKey,
  recordPendingDagPlanAutoGuided,
  shouldRenderPendingDagConfirmationTab,
  shouldAutoGuidePendingDagPlan,
  wasPendingDagPlanAutoGuided
} from './dagPendingPlanPresentation'
import type { DagPendingPlanCompletion } from './dagPendingPlanPresentation'
import { executionRecoveryForSession, executionRecoveryReadError, executionRecoveryReadDiagnostic } from './executionRecoveryState'
import {
  acceptancePreviewCanFocus,
  conversationUsesWorkflowRecovery,
  globalFallbackState,
  isTechnicalPlanGenerationFailure,
  technicalPlanGenerationFailureMessage,
  connectionErrorNoticeId,
  recoveryNoticeIsInline,
  prioritizedConnection,
  latestConversationFailure,
  planningConversationFallbackFailure,
  workbenchRecoveryCoveredByExecution
} from './globalFallbackState'
import { planningConnectionForSession, planningFailureStateForSession, planningSnapshotForStage } from './planningFailureScope'
import { initialConnectionState } from '../../service/connectionState'
import ConnectionStatusBanner from '../ConnectionStatusBanner'
import WorkbenchRecoveryNotice from './components/WorkbenchRecoveryNotice'
import RecoverySurface from './recoverySurface'
import {
  applicationPlanningRecoveryIncident,
  isDirectModificationScopeDenied,
  workbenchRecoveryIncident
} from '../../service/recoveryIncident'
import { runPlanningStageEntryTransaction } from './planningStageEntry'
import {
  codeDiffPanelForSession,
  endpointDetailTargetKey,
  pageDetailTargetKey,
  shouldShowAcceptanceDecisionDock,
  currentRoundAcceptancePassed,
  shouldShowRightWorkspace,
  workflowDetailTargetKey,
  type WorkflowPreviewTarget
} from './utils'
import { isConversationWorkflow } from './conversationMode'
import { LOCAL_DESIGN_ARTIFACTS } from './designArtifacts'
import { usePlanningDocumentView } from './hooks/usePlanningDocumentView'
import { planningDocumentPanel } from './planningDocumentPanel'
import {
  planningArtifactRecoveryKeys,
  technicalPlanBaselineStatus,
  technicalPlanFromWorkflow,
  type PlanningArtifactRecoveryKey
} from './planningArtifactRecovery'
import {
  deriveDisplayedPlanExecutionMode,
  planExecutionShowsDebugResume,
  planExecutionContextForEndpoint,
  planExecutionContextForPage,
  planExecutionContextForRun,
  resolveWorkflowForDisplay,
  shouldRenderPlanExecutionDock,
  workflowInteractionAvailability,
  workflowCodeReviewRetry,
  workflowResumeNode,
  type PlanExecutionMode
} from './planExecutionMode'
import './AiChatPanel.less'
import './DevelopmentWorkspaceLayout.less'

// 把规划确认答案转成可读的用户操作文案，用于对话区留痕。
// 不同 mode 对应不同的操作语义：确认全部设计稿/确认保存需求文档/进入项目规划等。
function planningUserMessageText(answers: WorkflowClarificationAnswers): string {
  const entries = Object.entries(answers)
  if (entries.length === 0) return ''
  // UI 设计稿单页动作（换一换/选模板/调整）：不作为用户消息留痕（卡片内已体现操作）。
  if ('ui_design_action' in answers) {
    return ''
  }
  // 入口卡片本身就是用户操作记录，不再追加同文案的 user 消息。
  if (answers.__applicationPlanningAction === 'enter_planning') return ''
  const lines: string[] = []
  for (const [key, value] of entries) {
    if (key === '__applicationPlanningAction') continue
    const text = planningAnswerToText(value)
    if (!text) continue
    const label = PLANNING_ANSWER_LABELS[key] || key
    lines.push(`${label}：${text}`)
  }
  return lines.join('\n')
}

/** 把规划卡的结构化动作映射为可持久化的完成状态。 */
function planningWorkflowCardResult(
  answers: WorkflowClarificationAnswers
): 'confirmed' | 'cancelled' | 'submitted' | undefined {
  const revisionInteraction = answers.revision_draft_interaction
  if (revisionInteraction && typeof revisionInteraction === 'object') {
    if (revisionInteraction.action === 'confirm') return 'confirmed'
    if (revisionInteraction.action === 'discard') return 'cancelled'
    if (revisionInteraction.action === 'revise') {
      return 'submitted'
    }
  }

  switch (answers.__applicationPlanningAction) {
    case 'confirm':
    case 'enter_planning':
      return 'confirmed'
    case 'answer':
    case 'revise':
    case 'ui_action':
    case 'design_change':
      return 'submitted'
    default:
      return undefined
  }
}

const PLANNING_ANSWER_LABELS: Record<string, string> = {
  ui_design_confirmation: 'UI 设计稿确认',
  requirement_document_confirmation: '需求文档确认',
  requirement_spec_feedback: '需求文档意见',
  design_change_request: '设计变更',
  technical_plan_confirmation: '技术规划确认',
  planning_recovery: '技术规划重试',
  planning_stage_entry: '计划阶段入口',
  project_plan_confirmation: '项目计划确认',
  entity_source_binding: '实体数据源绑定'
}

// 将设计阶段节点映射到右侧对应的规划文档标签。
// 需求与产品规划合并为同一个「需求文档」tab，两个阶段都映射到它。
const PHASE_DOC_KEY: Record<string, WorkspaceDocKey> = {
  requirements: 'requirement-spec',
  product_planning: 'requirement-spec',
  ui_confirmation: 'ui-design',
  technical_planning: 'technical-plan'
}

// 创建规划确认卡的稳定 mode 集合，用于把同一门禁的多次流式快照合并到原卡片。
const PLANNING_CONFIRMATION_MODES = new Set([
  'requirement_document_confirmation',
  'technical_plan_confirmation',
  'ui_design_confirmation',
  'planning_stage_entry_confirmation'
])

function planningAnswerToText(value: unknown): string {
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map((v) => planningAnswerToText(v)).join('、')
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>
    // 结构化答案取常见字段
    if (typeof record.message === 'string') return record.message
    if (typeof record.text === 'string') return record.text
    if (typeof record.instruction === 'string') return record.instruction
    // 选择题答案：selected + other
    if (record.selected !== undefined) {
      const selected = planningAnswerToText(record.selected)
      const other =
        typeof record.other === 'string' && record.other.trim() ? `（${record.other}）` : ''
      return `${selected}${other}`
    }
    return JSON.stringify(value)
  }
  return String(value || '')
}

type Props = {
  application: ApplicationConfig
  applicationLifecycle?: ApplicationLifecycle
  developmentTotals?: { completed: number; total: number }
  developmentPlanningReady: boolean
  planningCatalogStatus: import('../../typings').PlanningCatalogStatus
  onPlanningCatalogRetry: () => void
  developmentPlanningPages: DevelopmentPlanningPageOption[]
  developmentPlanningPageTree: DevelopmentPlanningPageTreeNode[]
  developmentPlanningApiContracts: DevelopmentPlanningApiContract[]
  developmentPlanningEntities: DevelopmentPlanningEntityOption[]
  editorMode: EditorMode
  onApplicationUpdate: (application: ApplicationConfig) => void
  /**
   * 把应用配置写回 application.json。
   *
   * 与 onApplicationUpdate（只改内存）分开：重试提交后要把新的结果落盘，
   * 否则刷新后卡片又会显示成"已自动提交到版本 X"。
   */
  onPersistApplication?: (application: ApplicationConfig) => Promise<void> | void
  onApplicationLifecycleChange: (lifecycle: ApplicationLifecycle) => void
  onPlanningArtifactsRefresh: () => void
  previewBaseUrl: string
  previewLaunchError: string
  previewLaunchLoading: boolean
  onReturnWelcome: () => void
  onSubmitPlanningClarification: (
    workflow: WorkflowRunPayload,
    answers: WorkflowClarificationAnswers,
    editedRequirementSpec?: Record<string, unknown>,
    requirementSpecFeedback?: string,
    designChangeRequest?: string,
    technicalPlanningConversation?: boolean,
    stageEntry?: import('../../service/planningStageHandoff').PlanningStageEntry,
    conversationTarget?: import('../../typings').PlanningConversationTarget
  ) => Promise<void>
  onStartDesignStageRevision: (input: WorkflowDesignStageRevisionStart, target?: import('../../service/planningStageHandoff').PlanningStageTarget) => Promise<void>
  onStartIterationPlanning: (
    request: string,
    workflowDebug?: WorkflowDebugOptions,
    debugStage?: ApplicationPlanningDebugStage
  ) => Promise<void>
  onRevisionContinuationHandlerChange: (
    handler?: (handoff: WorkflowRevisionContinuationHandoff) => Promise<void>
  ) => void
  onPlanningStreamReady?: (
    inject: ((chunk: { content?: string; workflow?: WorkflowRunPayload }) => void) | null
  ) => void
  onSavePlanningRequirementSpec: (
    spec: Record<string, unknown>
  ) => Promise<RequirementSpecDraftSaveResult>
  onStopPlanning: () => Promise<void>
  onSessionHistoryReadyChange: (ready: boolean, error?: string) => void
  /** 当前应用是否正在生成模板（驱动前端加载态卡片）。 */
  generatingTemplate?: boolean
  /** 从工作台错误卡片重试规划 Graph。 */
  onRetryPlanning?: (retryAdvice?: string) => void | Promise<void>
  /** 底部连接恢复后读取当前规划中断事实，不启动生成或恢复动作。 */
  onReconcilePlanning?: () => void
  /** 仅重试应用模板初始化，独立于规划 Graph 的恢复。 */
  onRetryTemplateGeneration?: () => void
  /** 通过独立 AG-UI 动作重试 Template Reconcile。 */
  onRetryTemplateReconcile?: () => void
  /** 当前应用唯一的 Planning 业务状态。 */
  planningState?: ApplicationPlanningCurrentState
  theme: 'light' | 'dark'
  /** 正在查看历史分支：对话区替换为只读的应用文件/应用预览双 tab。 */
  versionReadOnly?: boolean
  /** 所查看历史分支的分支名：应用文件与预览按它读取该分支当时的内容。 */
  viewedBranchName?: string
}

type ActiveView = 'chat' | 'skills' | 'settings' | 'dataSources' | 'externalApis' | 'runiuApis'

type ActiveApiEndpointTarget = {
  apiContractId: string
  endpointId: string
  endpointKey: string
  label: string
}

type ActiveDetailTarget =
  | { type: 'none' }
  | { type: 'page'; pageId: string }
  | ({ type: 'endpoint' } & ActiveApiEndpointTarget)
  | { type: 'entity'; entityId: string; label: string }

/** 将持久化页面/API 会话目标转换为工作台当前详情目标。 */
function activeDetailTargetFromSession(
  target: ChatSessionDevelopmentTarget | undefined
): ActiveDetailTarget {
  if (!target) return { type: 'none' }
  if (target.type === 'page') return { type: 'page', pageId: target.pageId }
  return {
    type: 'endpoint',
    apiContractId: target.apiContractId,
    endpointId: target.endpointId,
    endpointKey: `${target.apiContractId}:${target.endpointId}`,
    label: target.label
  }
}

type DesignDocArtifactKey = PlanningArtifactRecoveryKey

type DesignWorkspaceDoc = {
  key: WorkspaceDocKey
  title: string
  path: string
  content: string
  available: boolean
}

type LocalDesignMarkdown = {
  content: string
  path: string
}

type LocalDesignArtifactSnapshot = {
  document?: LocalDesignMarkdown
  key: DesignDocArtifactKey
  structured?: Record<string, unknown>
}

type LocalDesignWorkspaceSnapshot = {
  artifacts: LocalDesignArtifactSnapshot[]
}

// 同一 renderer 内每个应用只执行一次冷恢复；缓存 Promise 同时合并 React StrictMode 重放。
const localDesignRecoveryCache = new Map<string, Promise<LocalDesignWorkspaceSnapshot>>()

const DESIGN_ARTIFACT_PATH_FIELDS: Record<DesignDocArtifactKey, readonly string[]> = {
  'requirement-spec': ['requirement_spec_path'],
  'product-plan': ['product_plan_path'],
  'ui-design': [],
  'technical-plan': ['technical_plan_path']
}

/** 把 Workflow 快照中的未知值安全收窄为普通对象。 */
function asWorkflowRecord(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined
}

/** 从单个 Workflow 投影对象中提取指定设计产物的 Markdown 路径。 */
function artifactPathFromRecord(value: unknown, key: DesignDocArtifactKey): string | undefined {
  const record = asWorkflowRecord(value)
  if (!record) return undefined
  for (const field of DESIGN_ARTIFACT_PATH_FIELDS[key]) {
    const path = record[field]
    if (typeof path === 'string' && path.trim()) return path
  }
  return undefined
}

/** 从节点完成事件中提取设计产物路径，作为写入成功后的刷新依据。 */
function artifactPathFromWorkflowEvent(
  event: WorkflowRunPayload['events'][number],
  key: DesignDocArtifactKey
): string | undefined {
  const data = asWorkflowRecord(event.data)
  if (!data) return undefined
  return (
    artifactPathFromRecord(data.artifacts, key) ||
    artifactPathFromRecord(data.stateDelta, key) ||
    artifactPathFromRecord(data.detail, key)
  )
}

/** 返回当前 Workflow 已知的设计产物路径，不再通过探测磁盘判断产物是否存在。 */
function workflowArtifactPath(
  workflow: WorkflowRunPayload | undefined,
  key: DesignDocArtifactKey
): string | undefined {
  if (!workflow) return undefined
  const currentSources: unknown[] = [
    workflow.summary?.artifacts,
    workflow.summary,
    workflow.state,
    workflow.state
  ]
  for (const source of currentSources) {
    const path = artifactPathFromRecord(source, key)
    if (path) return path
  }
  if (key !== 'ui-design' && workflow.confirmationArtifact?.id === key.replace('-', '_')) {
    return workflow.confirmationArtifact.path
  }
  for (let index = workflow.events.length - 1; index >= 0; index -= 1) {
    const path = artifactPathFromWorkflowEvent(workflow.events[index], key)
    if (path) return path
  }
  return undefined
}

/** 从工作区读取指定设计产物的可展示内容；未指定草稿状态时按候选路径取第一份非空内容。 */
async function readLocalDesignMarkdown(
  workspaceRoot: string,
  artifact: (typeof LOCAL_DESIGN_ARTIFACTS)[number],
  draftOnly?: boolean
): Promise<LocalDesignMarkdown> {
  const markdownPaths =
    artifact.contentPaths ||
    (draftOnly === undefined
      ? artifact.markdownPaths
      : draftOnly
        ? artifact.markdownPaths.filter((path) => path.includes('/drafts/'))
        : artifact.markdownPaths.filter((path) => !path.includes('/drafts/')))
  let lastError: unknown
  let foundFile = false
  let foundPath = ''
  for (const path of markdownPaths) {
    try {
      const result = await readWorkspaceFile({
        workspace_root: workspaceRoot,
        path,
        max_lines: 5000,
        max_chars: 200000
      })
      foundFile = true
      foundPath = path
      if (result.content.trim()) return { content: result.content, path }
    } catch (error) {
      lastError = error
    }
  }
  if (foundFile) return { content: '', path: foundPath }
  throw lastError || new Error('设计文档 Markdown 不存在')
}

/** 冷恢复也通过后端从同一份原文投影，不能把精简索引直接传给面板。 */
async function readLocalProductPlanJson(workspaceRoot: string): Promise<Record<string, unknown> | undefined> {
  return (await readPrd(workspaceRoot).catch(() => undefined))?.productPlan
}

/** 读取单个规划产物及其结构化快照，仅供应用冷恢复使用。 */
async function readLocalDesignArtifactSnapshot(
  workspaceRoot: string,
  artifact: (typeof LOCAL_DESIGN_ARTIFACTS)[number],
  prd: Promise<RequirementSpecDraftSaveResult | undefined> | undefined
): Promise<LocalDesignArtifactSnapshot> {
  if (artifact.key === 'requirement-spec' || artifact.key === 'product-plan') {
    const data = await prd
    return {
      key: artifact.key,
      document: data && artifact.key === 'requirement-spec' ? data.artifact : undefined,
      structured: artifact.key === 'requirement-spec' ? data?.requirementSpec : data?.productPlan
    }
  }
  if (artifact.key === 'technical-plan') {
    const data = await readTechnicalDocument(workspaceRoot).catch(() => undefined)
    return {
      key: artifact.key, structured: data?.technicalPlan
    }
  }
  const document = await readLocalDesignMarkdown(workspaceRoot, artifact)
    .then((value) => (value.content.trim() ? value : undefined))
    .catch(() => undefined)
  let structured: Record<string, unknown> | undefined
  if (artifact.key === 'ui-design' && document) {
    try {
      structured = asWorkflowRecord(JSON.parse(document.content))
    } catch {
      structured = undefined
    }
  }
  return { document, key: artifact.key, structured }
}

/** 冷恢复时只并行读取当前阶段声明的本地产物。 */
async function readLocalDesignWorkspaceSnapshot(
  workspaceRoot: string,
  keys: readonly PlanningArtifactRecoveryKey[]
): Promise<LocalDesignWorkspaceSnapshot> {
  const artifacts = LOCAL_DESIGN_ARTIFACTS.filter((artifact) => keys.includes(artifact.key))
  const prd = keys.some((key) => key === 'requirement-spec' || key === 'product-plan')
    ? readPrd(workspaceRoot).catch(() => undefined) : undefined
  return {
    artifacts: await Promise.all(
      artifacts.map((artifact) => readLocalDesignArtifactSnapshot(workspaceRoot, artifact, prd))
    )
  }
}

/** 从本次审阅或工作区读取唯一的合并原稿。 */
function mergedRequirementDocContentFor(
  localContents: Record<string, string>,
  workflow: WorkflowRunPayload | undefined
): string {
  // 当前确认产物是实时内存权威；ProductPlan 已包含合并文档，RequirementSpec 则直接展示本轮草稿。
  const artifact = workflow?.confirmationArtifact
  if (
    (artifact?.id === 'product_plan' || artifact?.id === 'requirement_spec') &&
    artifact.content.trim()
  ) {
    return artifact.content
  }
  return localContents['requirement-spec'] || ''
}

/** 从当前规划 Workflow 读取 ProductPlan 结构化快照，优先使用本轮最新页面名称。 */
function productPlanFromWorkflow(
  workflow: WorkflowRunPayload | undefined
): Record<string, unknown> | undefined {
  if (!workflow) return undefined
  for (const source of [workflow.state]) {
    const value = source?.product_plan
    if (value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length) {
      return value as Record<string, unknown>
    }
  }
  return undefined
}

/** 从当前规划 Workflow 读取 RequirementSpec 结构化快照，忽略空对象占位，供需求文档视图使用。 */
function requirementSpecFromWorkflow(
  workflow: WorkflowRunPayload | undefined
): Record<string, unknown> | undefined {
  if (!workflow) return undefined
  for (const source of [workflow.state]) {
    const value = source?.requirement_spec
    if (value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length) {
      return value as Record<string, unknown>
    }
  }
  return undefined
}

/**
 * 跨迭代增量合并产物：带 `_change_status` 标记的"展示版"RequirementSpec。
 * 后端 requirements 节点在 LLM 输出后与基线合并（`requirement_spec_merger.merge_requirement_spec`），
 * 把合并结果同时写入 `requirement_spec`（剥离标记的干净版）和 `requirement_spec_diff`（带标记的展示版）。
 * 前端用它做"本次变更 vs 未变更内容"的分区显示，让用户在右侧需求文档里清楚看到
 * 哪些是本轮新增/修改、哪些是从基线继承未动的内容。
 */
function requirementSpecDiffFromWorkflow(
  workflow: WorkflowRunPayload | undefined
): Record<string, unknown> | undefined {
  if (!workflow) return undefined
  for (const source of [workflow.state]) {
    const value = source?.requirement_spec_diff
    if (value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length) {
      return value as Record<string, unknown>
    }
  }
  return undefined
}

/** 为页面或接口生成稳定的前端目标键，隔离各目标的临时交互状态。 */
function detailTargetKey(target: ActiveDetailTarget): string {
  if (target.type === 'page') return pageDetailTargetKey(target.pageId)
  if (target.type === 'endpoint') {
    return endpointDetailTargetKey(target.apiContractId, target.endpointId)
  }
  if (target.type === 'entity') return `entity:${target.entityId}`
  return ''
}

/** 按页面名称递归查找对应的菜单配置。 */
function findPageMenuItem(
  items: ApplicationMenuItem[],
  label: string
): ApplicationMenuItem | undefined {
  for (const item of items) {
    if (item.label === label) return item
    const matchedChild = findPageMenuItem(item.children || [], label)
    if (matchedChild) return matchedChild
  }
  return undefined
}

/** 根据页面设计、开发任务和当前执行态生成顶部上下文栏的可信状态。 */
function pageContextStatus(
  designed: boolean,
  tasks: ApplicationDevelopmentTask[],
  mode: PlanExecutionMode,
  targetType: 'page' | 'api' | 'entity',
  taskSummary?: DevelopmentPlanningPageOption['taskSummary'],
  mappingAwaitingCheck = false
): PageContextStatus {
  const targetLabel =
    targetType === 'entity' ? '实体设计' : targetType === 'api' ? 'API 设计' : '页面设计'
  const totalTasks = taskSummary?.total || tasks.length
  const completedTasks =
    taskSummary?.completed ?? tasks.filter((task) => task.status === 'completed').length
  const runningTasks =
    taskSummary?.running ?? tasks.filter((task) => task.status === 'in_progress').length
  const details = [
    mappingAwaitingCheck ? '开发前将按当前接口检测字段映射' : `${targetLabel}${designed ? '已完成' : '尚未完成'}`,
    totalTasks > 0 ? `开发任务 ${completedTasks} / ${totalTasks}` : '开发计划暂未拆分'
  ]

  if (mode === 'running' || mode === 'stopping') {
    return { details, label: mode === 'stopping' ? '停止中' : '执行中', tone: 'active' }
  }
  if (
    mode === 'awaiting_authorization' ||
    mode === 'awaiting_repair_confirmation' ||
    mode === 'awaiting_unit_test_confirmation' ||
    mode === 'awaiting_test_phase_confirmation' ||
    mode === 'awaiting_review_phase_confirmation' ||
    mode === 'awaiting_acceptance_phase_confirmation' ||
    mode === 'awaiting_code_review_repair_confirmation' ||
    mode === 'awaiting_acceptance' ||
    mode === 'awaiting_plan_adjustment'
  ) {
    return { details, label: '待确认', tone: 'warning' }
  }
  if (mode === 'failed') return { details, label: '失败', tone: 'error' }
  if (mode === 'awaiting_build_task_retry') return { details, label: '等待处理', tone: 'warning' }
  if (mode === 'stopped') return { details, label: '已停止', tone: 'neutral' }
  if (mappingAwaitingCheck) return { details, label: '映射待检测', tone: 'neutral' }
  if (!designed) return { details, label: '待设计', tone: 'neutral' }
  if (totalTasks > 0 && completedTasks === totalTasks) {
    return { details, label: '已完成', tone: 'success' }
  }
  if (runningTasks > 0 || completedTasks > 0) {
    return { details, label: '开发中', tone: 'active' }
  }
  return { details, label: '已设计', tone: 'success' }
}

/** 组织应用侧栏、对话区、页面信息与预览面板的主工作台。 */
export default function AiChatPanel({
  application,
  applicationLifecycle,
  developmentTotals,
  developmentPlanningReady,
  planningCatalogStatus,
  onPlanningCatalogRetry,
  developmentPlanningPages,
  developmentPlanningPageTree,
  developmentPlanningApiContracts,
  developmentPlanningEntities,
  editorMode,
  onApplicationLifecycleChange,
  onPlanningArtifactsRefresh,
  previewBaseUrl,
  previewLaunchError,
  onReturnWelcome,
  onSubmitPlanningClarification,
  onStartDesignStageRevision,
  onStartIterationPlanning,
  onRevisionContinuationHandlerChange,
  onPlanningStreamReady,
  onSavePlanningRequirementSpec,
  onStopPlanning,
  onSessionHistoryReadyChange,
  generatingTemplate,
  onRetryPlanning,
  onReconcilePlanning,
  onRetryTemplateGeneration,
  onRetryTemplateReconcile,
  planningState,
  theme,
  versionReadOnly = false,
  viewedBranchName
}: Props): ReactElement {
  const planningThreadId = planningState?.threadId
  const currentPlanningWorkflow = planningState?.workflow
  const restorePlanningArtifactsFromDisk = planningState?.restoreArtifactsFromDisk === true
  const [activeView, setActiveView] = useState<ActiveView>('chat')
  const sourceNavigationGuard = useRef<(action: () => void) => void>()
  /** 登记数据来源详情的未保存保护，供左栏导航复用。 */
  const registerSourceNavigationGuard = useCallback((guard?: (action: () => void) => void): void => { sourceNavigationGuard.current = guard }, [])
  /** 离开数据来源前保护输入，并确保辅助抽屉互斥。
   *
   * 关键边界：如果本次导航目标是"toggle 当前已打开的抽屉"（例如已开数据源时再点数据源按钮），
   * 不能先 setActiveView('chat') 再调 action()——action 里的 toggle 逻辑会把 'chat' 又设回
   * 'dataSources'，导致点击不生效（看起来"重复点击无法收起"）。
   *
   * 解决：activeView 与目标相同时，直接走 dirty-guard 后设为 'chat'（收起），不调 action
   * （action 的 toggle 会再打开）。不同时才先关当前抽屉再走 action。
   */
  const handleSidebarNavigation = (action: () => void, targetView?: 'dataSources' | 'externalApis' | 'runiuApis'): void => {
    const isToggleCurrent =
      targetView !== undefined && activeView === targetView
    const navigate = (): void => {
      if (activeView === 'dataSources' || activeView === 'externalApis' || activeView === 'runiuApis') setActiveView('chat')
      action()
    }
    const toggleCurrent = (): void => {
      // 相同菜单 toggle：直接收起，不调 action（action 里的 toggle 会重新打开）。
      setActiveView('chat')
    }
    if (
      (activeView === 'dataSources' || activeView === 'externalApis') &&
      sourceNavigationGuard.current
    )
      sourceNavigationGuard.current(isToggleCurrent ? toggleCurrent : navigate)
    else if (isToggleCurrent) toggleCurrent()
    else navigate()
  }
  const [activeDetailTarget, setActiveDetailTarget] = useState<ActiveDetailTarget>({ type: 'none' })
  const [apiDesignConfigTarget, setApiDesignConfigTarget] = useState<ApiDesignConfigTarget>()
  const [apiDesignConfigGateWorkflow, setApiDesignConfigGateWorkflow] =
    useState<WorkflowRunPayload>()
  const [apiDesignSavedMappingKeys, setApiDesignSavedMappingKeys] = useState<Set<string>>(
    () => new Set()
  )
  const [apiDesignRefreshKey, setApiDesignRefreshKey] = useState(0)
  const [mappingJourney, setMappingJourney] = useState<{ workspaceRoot: string; target: ApiDesignConfigTarget; destination: 'sources' }>()
  const [mappingSourceRefreshKey, setMappingSourceRefreshKey] = useState(0)
  const currentMappingJourney = mappingJourney?.workspaceRoot === application.workspaceRoot
    && mappingJourney.target.apiContractId === apiDesignConfigTarget?.apiContractId
    && mappingJourney.target.endpointId === apiDesignConfigTarget?.endpointId ? mappingJourney : undefined
  // 工作区或 Endpoint 改变即撤销旧返回意图，避免跨应用恢复错误目标。
  useEffect(() => { setMappingJourney(undefined) }, [application.workspaceRoot, apiDesignConfigTarget?.apiContractId, apiDesignConfigTarget?.endpointId])
  // 工作区切换只清理当前界面目标；磁盘草稿仍按工作区和接口独立保存。
  useEffect(() => {
    setApiDesignConfigTarget(undefined)
    setApiDesignConfigGateWorkflow(undefined)
    setApiDesignSavedMappingKeys(new Set())
  }, [application.workspaceRoot])
  // 设计阶段自由变更是主规划 Workflow 的显式中断模式，默认保持锁定。
  const [, setInteractingDetailTargetKey] = useState('')
  const [, setGeneratingDetailTargetKey] = useState('')
  const [acceptanceRejecting, setAcceptanceRejecting] = useState(false)
  const acceptanceRejectingRef = useRef(false)
  const [acceptanceSubmitting, setAcceptanceSubmitting] = useState(false)
  const acceptanceSubmittingRef = useRef(false)
  // 元素审查：是否激活 + 当前审查的元素上下文。两者语义相关，合并减少 state 数量。
  const [inspection, setInspection] = useState<{
    active: boolean
    context: InspectedElementContext | undefined
  }>({ active: false, context: undefined })
  // 兼容别名：保持下游调用点不变。
  const elementInspectionActive = inspection.active
  const inspectedElementContext = inspection.context
  const setElementInspectionActive = useCallback(
    (active: boolean) => setInspection((s) => ({ ...s, active })),
    []
  )
  const setInspectedElementContext = useCallback(
    (
      context:
        | InspectedElementContext
        | undefined
        | ((prev: InspectedElementContext | undefined) => InspectedElementContext | undefined)
    ) =>
      setInspection((s) => ({
        ...s,
        context: typeof context === 'function' ? context(s.context) : context
      })),
    []
  )
  // UI 设计稿预览：当前选中页面 id + 正在执行动作的 pageId 集合。两者语义相关，合并减少 state 数量。
  const [uiDesignPreview, setUiDesignPreview] = useState<{
    activePageId: string
    actingPageIds: string[]
  }>({ activePageId: '', actingPageIds: [] })
  // 兼容别名：保持下游调用点不变。
  const uiDesignActivePageId = uiDesignPreview.activePageId
  const uiDesignActingPageIds = uiDesignPreview.actingPageIds
  const setUiDesignActivePageId = useCallback(
    (activePageId: string) => setUiDesignPreview((s) => ({ ...s, activePageId })),
    []
  )
  const setUiDesignActingPageIds = useCallback(
    (actingPageIds: string[]) => setUiDesignPreview((s) => ({ ...s, actingPageIds })),
    []
  )
  // 设计阶段右侧文档：文件内容/路径缓存 + 各产物 JSON + 加载态。
  // 这 7 个 state 在磁盘恢复时一起 set（行 ~1161-1176），合并减少渲染批次。
  // 注意：不能叫 designDocs，因为行 ~1092 已有派生变量 designDocs。
  const [designDocState, setDesignDocState] = useState<{
    fileContent: Record<string, string>
    filePath: Record<string, string>
    technicalPlan: Record<string, unknown> | undefined
    productPlan: Record<string, unknown> | undefined
    requirementSpec: Record<string, unknown> | undefined
    uiDesign: Record<string, unknown> | undefined
    loading: boolean
  }>({
    fileContent: {},
    filePath: {},
    technicalPlan: undefined,
    productPlan: undefined,
    requirementSpec: undefined,
    uiDesign: undefined,
    loading: false
  })
  // 兼容别名：保持下游调用点不变。
  const designDocFileContent = designDocState.fileContent
  const designDocFilePath = designDocState.filePath
  const technicalPlanFile = designDocState.technicalPlan
  const productPlanFile = designDocState.productPlan
  const requirementSpecFile = designDocState.requirementSpec
  const uiDesignFile = designDocState.uiDesign
  const technicalPlanFileLoading = designDocState.loading
  const setDesignDocFileContent = useCallback(
    (
      fileContent:
        | Record<string, string>
        | ((prev: Record<string, string>) => Record<string, string>)
    ) =>
      setDesignDocState((s) => ({
        ...s,
        fileContent: typeof fileContent === 'function' ? fileContent(s.fileContent) : fileContent
      })),
    []
  )
  const setDesignDocFilePath = useCallback(
    (filePath: Record<string, string>) => setDesignDocState((s) => ({ ...s, filePath })),
    []
  )
  const setTechnicalPlanFile = useCallback(
    (technicalPlan: Record<string, unknown> | undefined) =>
      setDesignDocState((s) => ({ ...s, technicalPlan })),
    []
  )
  const setProductPlanFile = useCallback(
    (productPlan: Record<string, unknown> | undefined) =>
      setDesignDocState((s) => ({ ...s, productPlan })),
    []
  )
  const setRequirementSpecFile = useCallback(
    (requirementSpec: Record<string, unknown> | undefined) =>
      setDesignDocState((s) => ({ ...s, requirementSpec })),
    []
  )
  const setUiDesignFile = useCallback(
    (uiDesign: Record<string, unknown> | undefined) =>
      setDesignDocState((s) => ({ ...s, uiDesign })),
    []
  )
  const setTechnicalPlanFileLoading = useCallback(
    (loading: boolean) => setDesignDocState((s) => ({ ...s, loading })),
    []
  )
  // 当前工作台进入计划阶段时创建独立聊天线程；后端 Graph 继续复用原 planningThreadId。
  // 同一 impact 只允许创建一个前端二次修改会话，失败后才放开重试。
  // 仅在本次工作台会话内保留修订前清单供对照，不作为新需求或契约的事实来源。
  const contractInventoryRef = useRef<{ root: string; scope: string; from: string; baseline: InventoryBaseline }>()
  const designRevisionStartInteractionRef = useRef('')
  const formalRevisionSessionIdentitiesRef = useRef<Record<string, SessionIdentity>>({})
  const formalRevisionSourcePhasesRef = useRef<Record<string, WorkbenchPhase>>({})
  const [pendingTechnicalRevisionEntry, setPendingTechnicalRevisionEntry] = useState<SessionIdentity>()
  const contractRevisionEntry = useRef<{ thread: string; gate: string; name: string; feedback: string }>()
  // 应用或工作区变化后，不再替上一处工作区执行延迟跳转。
  useEffect(() => {
    setPendingTechnicalRevisionEntry(undefined)
    contractRevisionEntry.current = undefined
  }, [application.id, application.workspaceRoot])
  // 同一修订完成通知只刷新界面一次，不关联原开发会话。
  const completedRevisionsRef = useRef(new Set<string>())
  const [revisionHandoffFailure, setRevisionHandoffFailure] = useState<{
    handoff: WorkflowRevisionContinuationHandoff
    error: string
  }>()
  // 预览：错误信息 + 运行时 baseUrl + 启动错误。三者强联动（一起 set），合并减少 state 数量。
  const [preview, setPreview] = useState<{
    error: string
    baseUrl: string
    launchError: string | undefined
  }>(() => ({
    error: '',
    baseUrl: previewOrigin(previewBaseUrl),
    launchError: previewLaunchError
  }))
  // 兼容别名：保持下游调用点不变。
  const previewError = preview.error
  const runtimePreviewBaseUrl = preview.baseUrl
  const runtimePreviewLaunchError = preview.launchError
  const setPreviewError = useCallback((error: string) => setPreview((s) => ({ ...s, error })), [])
  const setRuntimePreviewBaseUrl = useCallback(
    (baseUrl: string) => setPreview((s) => ({ ...s, baseUrl })),
    []
  )
  const setRuntimePreviewLaunchError = useCallback(
    (launchError: string | undefined) => setPreview((s) => ({ ...s, launchError })),
    []
  )
  const handledPreviewTargetRef = useRef('')
  const [handledAcceptancePreviewKey, setHandledAcceptancePreviewKey] = useState('')
  // 已处理过完成跳转的实体设计运行，避免打开历史会话时再次跳回信息面板。
  const handledEntityDesignRunRef = useRef<Set<string>>(new Set())
  // 标记当前实体会话是否在本应用会话内真实运行过（经历过 loading）。
  // 历史会话恢复的最后一条消息也是已完成快照，不能据其触发跳回信息面板。
  const entityRunWasLiveRef = useRef(false)
  const { publishAiMessage } = useWorkbench()
  const {
    phase: activeWorkbenchPhase,
    derivedPhase: derivedWorkbenchPhase,
    switchPhase
  } = useWorkbenchPhase()
  useNotificationView(application, activeWorkbenchPhase)
  const isDesignPhase = activeWorkbenchPhase === 'product'
  const designArtifactView = useDesignArtifactSelection(
    JSON.stringify([application.id, application.workspaceRoot, application.branchName]), isDesignPhase, currentPlanningWorkflow
  )
  const designMessageContextRef = useRef<{ enabled: boolean; key?: string }>({ enabled: isDesignPhase })
  designMessageContextRef.current = { enabled: isDesignPhase, key: designArtifactView.selection.type === 'material'
    ? undefined : designArtifactKey(designArtifactView.selection) }
  const designReviewWorkflow = useUiDesignReviewWorkflow(currentPlanningWorkflow, application.workspaceRoot)
  const isTechnicalPlanningPhase = activeWorkbenchPhase === 'planning'
  const acceptanceInputDisabled = activeWorkbenchPhase === 'acceptance'
  const isApplicationPlanningPhase = isDesignPhase || isTechnicalPlanningPhase
  // 需求设计阶段隐藏资源入口，进入技术规划即可管理数据库与外部 API。
  const dataSourcesEnabled = !isDesignPhase && Boolean(application.workspaceRoot)
  const externalBrowserPreview =
    application.auth?.enable === true &&
    (activeWorkbenchPhase === 'development' || activeWorkbenchPhase === 'acceptance')
  const {
    acquireSessionExecution,
    releaseSessionExecution,
    sessionExecutions,
    updateSessionExecutionPhase,
    updateSessionExecutionStatus
  } = useSessionRuntimeStore()

  // 切换应用或规划线程时清空二次修改去重 ref。
  useEffect(() => {
    designRevisionStartInteractionRef.current = ''
    formalRevisionSessionIdentitiesRef.current = {}
  }, [application.id, isApplicationPlanningPhase, planningThreadId, application.workspaceRoot])

  // 左侧快捷入口（历史对话/文件/技能/设置等）在各阶段保持一致，不再随阶段收回，
  // 因此这里也不再强制把工具页面切回 chat。
  // 模板完成仍停在计划阶段；明确进入开发后由当前 Thread checkpoint 恢复该决定。
  // 旧的本地进入标记不参与阶段或卡片恢复。
  const lifecycleReadyForWorkbench =
    planningWorkflowStage(currentPlanningWorkflow) === 'ready_for_workbench'
  // 进入开发门禁按「应用 + 当前分支」隔离：每次迭代都要重新走一遍设计/计划并进入开发，
  // 若按应用存，上一轮迭代进入过开发就会永久压制本轮的就绪卡与"进入开发阶段"入口。
  const iterationScopeId = application.branchName || application.id
  // 本机 Runtime 或历史定位的 Thread 隔离界面偏好，协作者只从自己的现场或文档恢复。
  const iterationToken = planningWorkflowScope(currentPlanningWorkflow, planningThreadId || application.planningThreadId)
  const isFrontendOnly = application.engineering?.type === 'frontend'
  const developmentWorkbenchReady = Boolean(application.workspaceRoot && !versionReadOnly &&
    !isApplicationPlanningPhase && lifecycleReadyForWorkbench)
  const internalDebugAllowed = developmentWorkbenchReady && !isFrontendOnly
  const [enterDevConfirmed, setEnterDevConfirmed] = useState(() =>
    hasApplicationEnteredDevelopment(currentPlanningWorkflow)
  )
  const reconcileDevelopmentEntryRef = useRef(onReconcilePlanning)
  reconcileDevelopmentEntryRef.current = onReconcilePlanning
  // “进入开发”可能来自模板卡或顶部阶段切换；本轮迭代确认后即关闭本轮的模板卡。
  useEffect(() => {
    setEnterDevConfirmed(hasApplicationEnteredDevelopment(currentPlanningWorkflow))
    return subscribeApplicationDevelopmentEntry(application.id, application.workspaceRoot, planningThreadId, () => {
      setEnterDevConfirmed(true)
      reconcileDevelopmentEntryRef.current?.()
    })
  }, [application.id, application.workspaceRoot, application.branchName, planningThreadId,
    currentPlanningWorkflow?.state?.planning_development_entered])
  const applicationTemplatePreparationEligible = isApplicationTemplatePreparationEligible(
    application.source,
    enterDevConfirmed
  )
  // 已有多条分支即处于迭代：模板请求只由 application.json 派生，各迭代一致，
  // 因此本轮沿用已有工程、不重新拉取模板，就绪卡文案需要说明这一点。
  const reusingExistingTemplate = (application.branches?.length ?? 0) > 1
  const [recoveryProjectionSyncing, setRecoveryProjectionSyncing] = useState(false)
  const templateGenerationFailed =
    planningWorkflowStage(currentPlanningWorkflow) === 'application_template_generation_failed'
  const templateGenerationOrphaned = isTemplateGenerationOrphaned(
    currentPlanningWorkflow,
    generatingTemplate
  )
  const templateGenerationRecoverable = templateGenerationFailed || templateGenerationOrphaned
  // 只在规划现场首次到达 ready_for_workbench 时锁一次，避免覆盖用户手动切换。
  const planningConfirmedSeenRef = useRef(false)
  useEffect(() => {
    if (!lifecycleReadyForWorkbench || derivedWorkbenchPhase !== 'planning') return
    if (planningConfirmedSeenRef.current) return
    planningConfirmedSeenRef.current = true
    if (enterDevConfirmed) return
    // 当前规划事实已完成模板生成：锁住计划阶段，等用户手动进入开发。
    switchPhase('planning', 'auto')
  }, [lifecycleReadyForWorkbench, derivedWorkbenchPhase, enterDevConfirmed, switchPhase])

  // —— 里程碑代码提交提醒 ——
  // 验收通过时展示 MilestoneCommitReminder；模板初始化场景的提交已合并进 TemplatePreparingCard。
  const acceptancePassed = currentRoundAcceptancePassed(applicationLifecycle)
  const milestoneCommitReminderProps = useMemo<
    | { workspaceRoot: string; title: string; defaultCommitMessage: string; milestoneId: string }
    | undefined
  >(() => {
    if (!application.workspaceRoot) return undefined
    // 验收通过后。
    if (acceptancePassed) {
      return {
        workspaceRoot: application.workspaceRoot,
        title: '验收已通过，建议提交本次模块代码',
        defaultCommitMessage: 'feat: 完成验收模块代码',
        milestoneId: `${application.id}:acceptance-${applicationLifecycle?.revision ?? 0}`
      }
    }
    return undefined
  }, [application.id, application.workspaceRoot, acceptancePassed, applicationLifecycle?.revision])

  const workspaceOnLeft = activeWorkbenchPhase === 'development' && !versionReadOnly
  const {
    assistantPanelRatio,
    handlePanelSplitKeyDown,
    handlePanelSplitDragStart,
    panelRef,
    panelStyle,
    rightPanelLayout,
    rightPanel: selectedRightPanel,
    setRightPanelLayout,
    setRightPanel,
    splitDragging
  } = useAssistantPreviewLayout(workspaceOnLeft)
  const pendingPlanningStageEntry = planningStageEntryTransferred(currentPlanningWorkflow)
  const rightPanel = useMemo<RightPanelState | undefined>(
    // 测试与审查阶段只展示各自报告，未生成时也不带入其他阶段的产物或工具面板。
    () => activeWorkbenchPhase === 'test'
      ? { type: 'test-report' }
      : activeWorkbenchPhase === 'review'
        ? { type: 'review-report' }
        : planningDocumentPanel(activeWorkbenchPhase, selectedRightPanel),
    [activeWorkbenchPhase, selectedRightPanel]
  )
  const [assistantDebugVisible, setAssistantDebugVisible] = useState(false)
  const internalDebugVisible = internalDebugAllowed && rightPanel?.type === 'internal-api-debug' &&
    rightPanelLayout !== 'hidden'
  const internalDebugScope = JSON.stringify([application.workspaceRoot, iterationToken])
  const [internalDebugLogsScope, setInternalDebugLogsScope] = useState<string>()
  const internalDebugLogsOpen = internalDebugLogsScope === internalDebugScope
  useEffect(() => {
    if (!internalDebugAllowed && rightPanel?.type === 'internal-api-debug') setRightPanel({ type: 'outline' })
  }, [internalDebugAllowed, rightPanel?.type, setRightPanel])
  const internalDebugSelectionScope = JSON.stringify([application.workspaceRoot, iterationScopeId, iterationToken])
  const internalDebugSelectionRequest =
    rightPanel?.type === 'internal-api-debug' &&
    rightPanel.selectionRequest?.scope === internalDebugSelectionScope
      ? rightPanel.selectionRequest : undefined
  /**
   * 需要展示右侧内容时确保它可见：隐藏态切回分栏；已是分栏/全宽则保持用户当前布局，
   * 不把用户特意选的「全宽」降级回分栏。
   */
  const ensureRightPanelVisible = useCallback((): void => {
    setRightPanelLayout((current) => (current === 'hidden' ? 'split' : current))
  }, [setRightPanelLayout])
  /**
   * 三档按钮始终控制屏幕右侧面板；开发阶段将右侧对话布局反向映射到左侧工作区尺寸。
   * 保留当前 tab，重新展示工作区时没有内容才补上默认文档。
   */
  const handleRightPanelLayoutChange = useCallback(
    (layout: RightPanelLayout): void => {
      const workspaceLayout = workspaceOnLeft && layout !== 'split'
        ? layout === 'hidden' ? 'full' : 'hidden'
        : layout
      if (workspaceLayout !== 'hidden' && !rightPanel) setRightPanel({ type: 'doc' })
      setRightPanelLayout(workspaceLayout)
    },
    [rightPanel, setRightPanel, setRightPanelLayout, workspaceOnLeft]
  )
  /** 切换阶段时按目标阶段恢复对应布局（计划阶段全屏产物；设计/测试/审查/验收恢复对话分栏）。 */
  const previousPhaseForLayoutRef = useRef<string | undefined>(undefined)
  useLayoutEffect(() => {
    const previous = previousPhaseForLayoutRef.current
    previousPhaseForLayoutRef.current = activeWorkbenchPhase
    if (previous === activeWorkbenchPhase) return
    // 在绘制前解除上阶段全宽，避免切回设计阶段或进入新会话时首帧仍被旧布局隐藏。
    setRightPanelLayout((current) => phaseEntryRightPanelLayout(activeWorkbenchPhase, current))
    if (activeWorkbenchPhase === 'acceptance' && rightPanel?.type === 'preview') {
      setRightPanel(undefined)
    }
  }, [activeWorkbenchPhase, rightPanel?.type, setRightPanel, setRightPanelLayout])
  const { artifactDetailLabel, artifactOutlineProps, apiTarget } = useDevelopmentArtifactDetail({
    applicationId: application.id,
    defaultDocumentKey: isTechnicalPlanningPhase ? 'technical-plan' : undefined,
    pages: developmentPlanningPages,
    apiContracts: developmentPlanningApiContracts,
    setRightPanel,
    setRightPanelLayout
  })
  const planningArtifactScope = isTechnicalPlanningPhase ? application.workspaceRoot : undefined
  const initializedPlanningArtifact = useRef<string>()
  useLayoutEffect(() => {
    if (initializedPlanningArtifact.current === planningArtifactScope) return
    initializedPlanningArtifact.current = planningArtifactScope
    if (planningArtifactScope) {
      artifactOutlineProps.onDocumentSelect?.('technical-plan')
      setRightPanelLayout('full')
    }
  }, [planningArtifactScope, artifactOutlineProps.onDocumentSelect, setRightPanelLayout])
  /** 记录原接口后进入既有抽屉，连接与选表仍由抽屉的原按钮负责。 */
  const handleMappingDatabaseSources = (): void => {
    if (!workspaceRoot || !apiDesignConfigTarget) return
    handleSidebarNavigation(() => {
      setMappingJourney({ workspaceRoot, target: apiDesignConfigTarget, destination: 'sources' })
      setActiveView('dataSources')
    })
  }
  /** 返回同一常驻映射实例，只刷新来源和真实列，不替换或保存草稿。 */
  const handleBackToFieldMapping = (): void => {
    if (!currentMappingJourney) return
    setApiDesignConfigTarget(currentMappingJourney.target)
    if (workspaceOnLeft) openFieldMappingTab(currentMappingJourney.target, apiDesignConfigGateWorkflow)
    else setRightPanel({ type: 'field-mapping' })
    setRightPanelLayout((current) => current === 'hidden' ? 'split' : current)
    setMappingSourceRefreshKey((value) => value + 1)
    setMappingJourney(undefined)
    setActiveView('chat')
  }
  /** 关闭孺牛目录后刷新当前映射编辑器的真实来源，同时保留未提交草稿。 */
  const handleCloseRuniuApis = (): void => {
    setActiveView('chat')
    if (!isApplicationPlanningPhase) setMappingSourceRefreshKey((value) => value + 1)
  }
  // 中间区卡片点"查看设计稿"时：切到右侧"UI设计稿"tab 并选中该页。
  const handleUiDesignActivePageChange = useCallback(
    (pageId: string) => {
      setUiDesignActivePageId(pageId)
      if (isDesignPhase) {
        designArtifactView.select({ type: 'ui-design', pageId })
        return
      }
      if (rightPanel?.type !== 'doc' || rightPanel.docKey !== 'ui-design') {
        setRightPanel({ type: 'doc', docKey: 'ui-design' })
      }
    },
    [rightPanel, setRightPanel, isDesignPhase, designArtifactView.select]
  )
  // 右侧面板实际展示：三档布局 + 面板有内容。布局由分隔线上的三档控件控制，
  // 面板内容（preview/doc/diff）由本组件按目标类型设置。
  // 历史分支下整块不展示，理由见 shouldShowRightWorkspace。
  const showRightPanel = !isDesignPhase && shouldShowRightWorkspace({
    versionReadOnly,
    rightPanelOpen: rightPanelLayout !== 'hidden',
    hasRightPanel: Boolean(rightPanel)
  })

  // 已交接但未消费的入口仍展示已确认上游，避免断网或冷启动后出现空技术文档。
  const showRequirementDocuments = isDesignPhase
  const planningClarification = currentPlanningWorkflow
    ? planningWorkflowClarification(currentPlanningWorkflow)
    : undefined
  // 当前确认卡与右侧需求文档共用一次读取。收起面板也不能绕过待确认资料的加载和错误检查。
  const reviewingRequirements = isDesignPhase && planningClarification?.mode === 'requirement_document_confirmation'
  // 设计阶段右侧展示需求文档时按引用读取（例如从计划阶段切回回看已确认需求）。
  const viewingRequirementDoc =
    showRightPanel && showRequirementDocuments &&
    rightPanel?.type === 'doc' && rightPanel.docKey === 'requirement-spec'
  // ---- 技术生成实际开始前展示已确认上游，开始后展示 TechnicalPlan。 ----
  const viewingTechnicalArtifact = isTechnicalPlanningPhase && rightPanel?.type === 'outline' &&
    artifactOutlineProps.selectedDocumentKey === 'technical-plan'
  const inPlanningStageEntry = planningWorkflowPhase(currentPlanningWorkflow) === 'planning_stage_entry'
  const technicalPlanDocumentRequested =
    viewingTechnicalArtifact && !technicalPlanningGate(currentPlanningWorkflow) && !inPlanningStageEntry
  const planningDocumentView = usePlanningDocumentView(
    currentPlanningWorkflow,
    application.workspaceRoot,
    reviewingRequirements || viewingRequirementDoc || (isDesignPhase && designArtifactView.selection.type === 'document')
      ? 'requirement-doc'
      : technicalPlanDocumentRequested
        ? 'technical-plan'
        : undefined
  )
  const planningDocumentWorkflow = planningDocumentView.workflow
  const requirementReviewLocked = reviewingRequirements && Boolean(planningDocumentView.loading || planningDocumentView.error)
  // 需求文档在模型生成后即可展示；确认状态只决定它是草稿还是正式文档。
  // UI 设计稿：从规划 workflow 的 clarification（ui_design_confirmation 模式）或
  // state/result 的 ui_designs 读取页面列表。设计稿生成中或已就绪都算可用。
  const planningPhaseRunning = planningWorkflowIsActivelyRunning(currentPlanningWorkflow)
  const planningPhase = planningWorkflowPhase(currentPlanningWorkflow)
  const requirementSpecPath =
    workflowArtifactPath(currentPlanningWorkflow, 'requirement-spec') ||
    designDocFilePath['requirement-spec']
  const requirementsConfirmed = planningRequirementsConfirmed(
    currentPlanningWorkflow,
    requirementSpecPath
  )
  const localUiDesigns = asWorkflowRecord(uiDesignFile?.ui_designs)
  const localUiDesignPages: unknown[] | undefined = Array.isArray(uiDesignFile?.pages)
    ? uiDesignFile.pages
    : Array.isArray(localUiDesigns?.pages)
      ? localUiDesigns.pages
      : undefined
  const planningUiDesignPagesSource: unknown[] | undefined =
    Array.isArray(planningClarification?.pages) && planningClarification.pages.length > 0
      ? planningClarification.pages
      : ((currentPlanningWorkflow?.state?.ui_designs as { pages?: unknown[] } | undefined)?.pages ??
        (
          currentPlanningWorkflow?.state?.ui_designs as
          | { pages?: unknown[] | undefined }
          | undefined
        )?.pages ??
        localUiDesignPages)
  // UI 设计稿页面列表（右侧"UI设计稿"tab 预览用）。
  // workflow running 期间流式快照可能丢失 page.code，用 ref 缓存上一次有 code 的 pages，
  // running 期间回退到缓存，避免右侧设计稿闪烁消失、tab 被误禁用。
  const uiDesignPagesCacheRef = useRef<
    Array<{ pageId?: string; name?: string; code?: string; status?: string; template_id?: string }>
  >([])
  const uiDesignPagesSource = useMemo(
    () =>
      (
        Array.isArray(planningUiDesignPagesSource)
          ? planningUiDesignPagesSource.filter((p) => p && typeof p === 'object')
          : []
      ) as Array<{
        pageId?: string
        name?: string
        code?: string
        status?: string
        template_id?: string
      }>,
    [planningUiDesignPagesSource]
  )
  // 快照里的页面没有 code（正式 manifest 只存 code_path），从磁盘补回来，
  // 否则右侧预览永远停在「本页尚未生成设计稿」。
  const uiDesignRead = useUiDesignPagesWithCode(
    application.workspaceRoot,
    uiDesignPagesSource
  )
  const uiDesignPagesWithCode = uiDesignRead.pages
  const uiDesignPages = useMemo(() => {
    if (uiDesignPagesWithCode.some((p) => Boolean(p.code))) {
      uiDesignPagesCacheRef.current = uiDesignPagesWithCode
      return uiDesignPagesWithCode
    }
    if (planningPhaseRunning && uiDesignPagesCacheRef.current.length > 0) {
      return uiDesignPagesCacheRef.current
    }
    return uiDesignPagesWithCode
  }, [uiDesignPagesWithCode, planningPhaseRunning])
  const requirementDocContent = mergedRequirementDocContentFor(
    designDocFileContent,
    planningDocumentWorkflow
  )
  const uiDesignDocContent = designDocFileContent['ui-design'] || ''
  const requirementSpecMemory = requirementSpecFromWorkflow(planningDocumentWorkflow)
  const productPlanMemory = productPlanFromWorkflow(planningDocumentWorkflow)
  const technicalPlanMemory = technicalPlanFromWorkflow(planningDocumentWorkflow)
  // 未打开面板前凭非空引用开放入口，忽略仅 2 字节的 `{}` 初始占位，避免重试生成时吞掉加载态。
  const planningDocumentRefs = asWorkflowRecord(currentPlanningWorkflow?.state?.artifactRefs)
  const requirementDocAvailable = Boolean(
    requirementDocContent.trim() || requirementSpecMemory || productPlanMemory ||
    hasSubstantiveArtifactReference(planningDocumentRefs?.requirement_spec) ||
    hasSubstantiveArtifactReference(planningDocumentRefs?.product_plan) ||
    planningDocumentView.loading || planningDocumentView.error
  )
  const uiDesignAvailable = Boolean(uiDesignDocContent.trim()) || uiDesignPages.length > 0
  const technicalPlanDocAvailable = Boolean(
    technicalPlanMemory || technicalPlanFile ||
    hasSubstantiveArtifactReference(planningDocumentRefs?.technical_plan) ||
    planningDocumentView.loading || planningDocumentView.error
  )
  // 按当前设计/计划阶段稳定生成右侧文档集合，避免阶段切换之外反复创建依赖对象。
  const designDocs = useMemo<DesignWorkspaceDoc[] | undefined>(() => {
    if (!isApplicationPlanningPhase) return undefined
    if (showRequirementDocuments) {
      const documents: DesignWorkspaceDoc[] = [
        {
          key: 'requirement-spec' as WorkspaceDocKey,
          title: requirementsConfirmed ? '需求文档' : '需求文档（草稿）',
          path: 'specs/product.md',
          content: requirementDocContent,
          available: requirementDocAvailable
        }
      ]
      if (isDesignPhase) documents.push({
        key: 'ui-design' as WorkspaceDocKey,
        title: 'UI设计稿',
        path: 'specs/ui-designs',
        content: uiDesignDocContent,
        available: uiDesignAvailable
      })
      return documents
    }
    return [
      {
        key: 'technical-plan' as WorkspaceDocKey,
        title: '技术规划',
        path: 'plans/technical-plan.json',
        content: '',
        available: technicalPlanDocAvailable
      }
    ]
  }, [
    isApplicationPlanningPhase,
    isDesignPhase,
    showRequirementDocuments,
    requirementDocAvailable,
    requirementDocContent,
    requirementsConfirmed,
    technicalPlanDocAvailable,
    uiDesignAvailable,
    uiDesignDocContent
  ])
  const activeDesignDocKey: WorkspaceDocKey | undefined = isDesignPhase
    ? designArtifactView.selection.type === 'ui-design' ? 'ui-design' : 'requirement-spec'
    : rightPanel?.type === 'doc' && designDocs?.some((doc) => doc.key === rightPanel.docKey)
      ? rightPanel.docKey
      : undefined
  const activeDesignDoc = designDocs?.find((doc) => doc.key === activeDesignDocKey)
  const technicalPlanViewActive = technicalPlanDocumentRequested
  const requirementDocViewActive = showRequirementDocuments && activeDesignDocKey === 'requirement-spec'
  // 右侧技术规划优先使用完整 Workflow；空快照不能遮住正式文件。
  const technicalPlanForDoc = technicalPlanViewActive
    ? technicalPlanMemory || technicalPlanFile
    : undefined
  const productPlanForDoc = technicalPlanViewActive
    ? productPlanMemory || productPlanFile
    : undefined
  const technicalPlanViewLoading =
    technicalPlanViewActive &&
    (!technicalPlanForDoc || !productPlanForDoc) &&
    (technicalPlanFileLoading || planningDocumentView.loading)
  // 需求文档 tab 优先使用结构化可视化；结构化数据不可读时回退 Markdown。
  const requirementSpecForDoc = requirementDocViewActive
    ? requirementSpecMemory || requirementSpecFile
    : undefined
  // 跨迭代增量合并产物：带 `_change_status` 标记的"展示版"RequirementSpec。
  // 与 requirementSpecForDoc 同来源（planning workflow state），后端在 LLM 输出
  // 后与基线合并时同时写入。仅在"基于历史迭代"场景有值；首轮创建时为 undefined，
  // 前端按"全部是本轮新增"展示即可。
  const requirementSpecDiffForDoc = requirementDocViewActive
    ? requirementSpecDiffFromWorkflow(planningDocumentWorkflow)
    : undefined
  const requirementSpecBaselineForDoc = requirementDocViewActive
    ? asWorkflowRecord(planningDocumentWorkflow?.state?.requirement_spec_baseline)
    : undefined
  const requirementProductPlanForDoc = requirementDocViewActive
    ? productPlanMemory || productPlanFile
    : undefined
  // 需求文档视图下仍向 DocPanel 传入 TechnicalPlan，供技术规划面板分支复用；
  // 需求文档概览本身不再展示接口请求/响应等后续产物模块。
  const requirementTechnicalPlanForDoc = requirementDocViewActive
    ? technicalPlanMemory || technicalPlanFile
    : undefined

  // 查看已有产物不依赖冷恢复标记；历史会话缺少结构化快照时读取当前正式文件。
  useEffect(() => {
    const workspaceRoot = application.workspaceRoot
    if (
      !technicalPlanViewActive || !workspaceRoot || technicalPlanMemory ||
      currentPlanningWorkflow?.state?.artifactRefs
    ) return
    let cancelled = false
    setTechnicalPlanFileLoading(true)
    void Promise.all([
      readTechnicalDocument(workspaceRoot).catch(() => undefined),
      readLocalProductPlanJson(workspaceRoot)
    ]).then(([plan, product]) => {
      if (cancelled) return
      setTechnicalPlanFile(plan?.technicalPlan)
      setProductPlanFile(product)
      setTechnicalPlanFileLoading(false)
    })
    return () => {
      cancelled = true
    }
  }, [technicalPlanViewActive, application.workspaceRoot, technicalPlanMemory, currentPlanningWorkflow?.state?.artifactRefs])

  // 从计划或后续阶段切回设计阶段时，若当前 Workflow 未携带需求引用，则读取已确认需求原文。
  useEffect(() => {
    const workspaceRoot = application.workspaceRoot
    if (
      !viewingRequirementDoc || !workspaceRoot || requirementSpecMemory || requirementSpecFile ||
      planningDocumentRefs?.requirement_spec || derivedWorkbenchPhase === 'product'
    ) return
    let cancelled = false
    void readPrd(workspaceRoot, true).then((data) => {
      if (cancelled) return
      setRequirementSpecFile(data.requirementSpec)
      setProductPlanFile(data.productPlan)
      setDesignDocFileContent((current) => ({ ...current, 'requirement-spec': data.artifact.content }))
    }).catch(() => undefined)
    return () => { cancelled = true }
  }, [
    viewingRequirementDoc, application.workspaceRoot, requirementSpecMemory, requirementSpecFile,
    planningDocumentRefs?.requirement_spec, derivedWorkbenchPhase,
    setRequirementSpecFile, setProductPlanFile, setDesignDocFileContent
  ])

  // 只有明确的冷恢复入口才读本地产物；同一 renderer 内缓存 Promise，阶段、事件和 tab 均不会重读。
  useEffect(() => {
    const workspaceRoot = application.workspaceRoot
    const recoveryKeys = planningArtifactRecoveryKeys(
      restorePlanningArtifactsFromDisk === true,
      activeWorkbenchPhase
    )
    if (!workspaceRoot || recoveryKeys.length === 0) {
      setTechnicalPlanFileLoading(false)
      return
    }

    let cancelled = false
    // 缓存键纳入当前阶段请求的产物列表，避免从计划阶段切回设计阶段时复用缺少需求文档的缓存。
    const recoveryKey = `${application.id}:${workspaceRoot}:${recoveryKeys.join(',')}`
    let recovery = localDesignRecoveryCache.get(recoveryKey)
    if (!recovery) {
      recovery = readLocalDesignWorkspaceSnapshot(workspaceRoot, recoveryKeys)
      localDesignRecoveryCache.set(recoveryKey, recovery)
    }
    setTechnicalPlanFileLoading(recoveryKeys.includes('technical-plan'))

    void recovery
      .then(({ artifacts }) => {
        if (cancelled) return
        const documents = artifacts.filter(
          (artifact): artifact is LocalDesignArtifactSnapshot & { document: LocalDesignMarkdown } =>
            Boolean(artifact.document)
        )
        setDesignDocFileContent(
          Object.fromEntries(documents.map((artifact) => [artifact.key, artifact.document.content]))
        )
        setDesignDocFilePath(
          Object.fromEntries(documents.map((artifact) => [artifact.key, artifact.document.path]))
        )
        setTechnicalPlanFile(
          artifacts.find((artifact) => artifact.key === 'technical-plan')?.structured
        )
        setProductPlanFile(
          artifacts.find((artifact) => artifact.key === 'product-plan')?.structured
        )
        setRequirementSpecFile(
          artifacts.find((artifact) => artifact.key === 'requirement-spec')?.structured
        )
        setUiDesignFile(artifacts.find((artifact) => artifact.key === 'ui-design')?.structured)
      })
      .finally(() => {
        if (!cancelled) setTechnicalPlanFileLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [
    activeWorkbenchPhase,
    application.id,
    application.workspaceRoot,
    restorePlanningArtifactsFromDisk
  ])
  // 开发阶段：右侧文档区无设计阶段产物，显示引导文案（选中页面/端点后由后续逻辑填充）。
  const designDocContent = isApplicationPlanningPhase
    ? activeDesignDoc?.content || ''
    : '当前暂无设计文档。'
  const designDocName = isApplicationPlanningPhase ? activeDesignDoc?.title : undefined
  const designDocTitle = isApplicationPlanningPhase
    ? activeDesignDoc?.key === 'requirement-spec' && !requirementsConfirmed
      ? `${activeDesignDoc?.path || ''} · 草稿`
      : activeDesignDoc?.path
    : undefined
  const uiDesignActivePage =
    uiDesignPages.find((p) => (p.pageId || '') === uiDesignActivePageId) || uiDesignPages[0]
  const uiDesignActivePageCode = uiDesignActivePage?.code || ''
  // 设计阶段文档生成中：规划 workflow 正在 running 且对应阶段。
  // 文档加载态按当前 tab 区分：合并后的需求文档 tab 在需求分析与产品规划两个
  // 阶段都显示生成中，技术规划 tab 只在对应阶段生成中，避免其他文档误显示加载态。
  const designDocGenerating =
    isApplicationPlanningPhase &&
    planningPhaseRunning &&
    !activeDesignDoc?.available &&
    ((activeDesignDocKey === 'requirement-spec' &&
      (planningPhase === 'requirements' || planningPhase === 'product_planning')) ||
      (activeDesignDocKey === 'technical-plan' && planningPhase === 'technical_planning'))
  // 提交修改后新一轮可能已经启动，文档快照仍停留在上一轮待确认状态。
  const designDocUpdating =
    (technicalPlanViewActive || (requirementDocViewActive && planningPhase !== 'ui_confirmation')) &&
    (planningPhaseRunning || planningGenerationRunning(planningState))
  // UI 设计稿生成中：UI 确认阶段 workflow running（换一换/选模板/首次生成）。
  const uiDesignGenerating =
    isDesignPhase && planningPhaseRunning && planningPhase === 'ui_confirmation'
  // UI 设计稿是否还有页在后台生成池里跑（queued/generating）。
  //
  // 判据取**磁盘上的页面状态**而不是本地 acting：生成解耦到进程级 worker pool 后，
  // 池只写磁盘、不写 checkpoint，本地 acting 也不一定覆盖（例如重新打开工作区时
  // 池仍在跑，但没有任何人点过按钮）。用 workflow running 也不够 —— 池是后台任务，
  // run 早已返回。
  //
  // 用途：生成期间禁用「保存为设计版本」这类提交入口 —— 此刻 `.devagentstudio` 下的
  // 设计稿文件正随输出变动，提交会捞到一个中间态快照。
  const uiDesignPoolBusy = useMemo(
    () =>
      uiDesignPages.some((page) =>
        ['queued', 'generating', 'stopping'].includes(String(page.status || ''))
      ),
    [uiDesignPages]
  )
  // 设计稿还在生成：提交入口一律禁用。
  const designArtifactsSettling = uiDesignGenerating || uiDesignPoolBusy

  // 推进前提交门禁：把用户推向下一个阶段之前，若还有未提交变更就先拦一下。
  // 取代了原来常驻在对话区底部的「设计文档已确认，可保存为设计版本」提醒框 ——
  // 那条提醒挂在面板上、与"往前推进"这个动作无关，用户点了就走。
  // 两条推进路径都要过它：输入框发送（下面 onSend）与卡片上的跳阶段确认
  // （下面 onSubmitClarification，见 isStageAdvanceDecision）。
  const commitBeforeSend = useCommitBeforeSend(
    application.workspaceRoot || '',
    `${application.id}:commit-before-send`,
    'Z000000-0000 #comment chore: 保存当前改动',
    designArtifactsSettling
  )

  // acting 态的清理由 UiDesignConfirmationPanel 的 cleanup-effect（带 observedRunningRef
  // 防提前重置）全权管理；这里不再重复清理，避免与 panel 抢着清空导致下一批 acting 态
  // 在 flush 瞬间被清掉（按钮提前解禁、右侧 loading 消失）。
  const {
    activeSession,
    activeSessionId,
    agUiSessionsRef,
    createDevelopmentConversation,
    createTestSession,
    createReviewSession,
    createAcceptanceSession,
    discardPreparedSession,
    clearActiveSession,
    deletingSessionId,
    draft: sessionDraft,
    draftKey,
    ensureActiveSession,
    ensureDevelopmentSession,
    ensurePlanningSession,
    ensureModificationSession,
    prepareElementModificationSession,
    getSessionMessages,
    handleCreateSessionFromList,
    handleDeleteSession,
    handleOpenSession,
    handleOpenSessionById,
    openSessionForPhase,
    loadSessionIdentity,
    loadingSessions,
    history, loadingHistory, historyError, loadOlderMessages,
    messages,
    persistSession,
    selectedSkills,
    sessionError,
    sessions,
    allSessions,
    setDraftByKey,
    setSelectedSkillsByKey,
    setSessionMessages
  } = useChatSessions({
    application,
    editorMode,
    workbenchPhase: activeWorkbenchPhase,
    onApplicationLifecycleChange
  })

  const draft = isDesignPhase ? designArtifactView.draft : sessionDraft
  /** 设计产物的草稿不写入其他产物或历史会话，其他阶段保持原会话草稿。 */
  const setComposerDraft = (value: string): void => {
    if (isDesignPhase) designArtifactView.setDraft(value)
    else setDraftByKey(draftKey, value)
  }
  const planningComposerDraftRef = useRef({ key: draftKey, value: draft })
  planningComposerDraftRef.current = { key: draftKey, value: draft }
  const [planningEntry, setPlanningEntry] = useState<{ workspace?: string; key: string }>()
  const enteringPlanningStage = Boolean(planningEntry && planningEntry.workspace === application.workspaceRoot)
  const runningDevelopmentExecution = runningDevelopmentSession(sessionExecutions, application)
  const planningAccess = planningStageAccess({
    phase: activeWorkbenchPhase,
    executionPhase: derivedWorkbenchPhase,
    lifecycle: applicationLifecycle,
    workflow: currentPlanningWorkflow,
    awaitingInitialRequest: planningState?.awaitingInitialRequest,
    enteredDevelopment: enterDevConfirmed,
    developmentRunning: Boolean(runningDevelopmentExecution),
    sessionThreadId: activeSession?.threadId,
    sessionEntryKey: activeSession?.entryKey,
    pendingStageEntryTransferred: pendingPlanningStageEntry,
    enteringStage: enteringPlanningStage
  })
  const planningHistoryOnly = planningAccess.historyOnly
  const developmentPlanningBlock = activeWorkbenchPhase === 'development'
    ? planningTaskBlock(planningState, derivedWorkbenchPhase) : undefined

  const previewRuntime = usePreviewRuntime({
    workspace: application.workspaceRoot || '',
    activeSession,
    watchForAcceptance: activeWorkbenchPhase === 'acceptance' && !versionReadOnly,
    watchForInternalDebug: internalDebugVisible || assistantDebugVisible,
    includeInternalDebugLogs: (internalDebugVisible || assistantDebugVisible) && internalDebugLogsOpen,
    localBlocked:
      Object.values(sessionExecutions).some(
        (entry) => entry.identity.workspaceRoot === application.workspaceRoot
      ) ||
      Object.values(applicationLifecycle?.activeExecutions || {}).some((entry) =>
        previewRepairExecutionBlocks(entry.status)
      ),
    createSession: async () => {
      const identity = await createDevelopmentConversation(
        '诊断并修复',
        `preview-repair:${crypto.randomUUID()}`
      )
      switchPhase('development')
      return identity
    },
    discardSession: discardPreparedSession,
    persistSession,
    setMessages: setSessionMessages,
    getMessages: getSessionMessages,
    onReady: (url) => {
      setRuntimePreviewBaseUrl(url)
      setRuntimePreviewLaunchError('')
      if (rightPanel?.type === 'preview')
        setRightPanel({ ...rightPanel, requestKey: crypto.randomUUID() })
    }
  })

  // DAG Planning owner 只由 DAG-specific lifecycle/local execution 和有效 Pending 投影；
  // resourceLocks 及其它 Workbench execution 只用于资源/阶段说明，不能形成 DAG lock。
  const applicationOwnership = useMemo(
    () =>
      resolveApplicationMutationOwnership(applicationLifecycle, allSessions, sessionExecutions, {
        applicationId: application.id,
        workspaceRoot: application.workspaceRoot
      }),
    [
      application.id,
      application.workspaceRoot,
      allSessions,
      applicationLifecycle,
      sessionExecutions
    ]
  )
  const applicationMutationReadonly = applicationMutationReadonlyForSession(
    applicationOwnership,
    activeSession
  )

  // DOM 源码定位仅绑定当前会话，切换页面、接口或自由会话后要求用户重新选择。
  useEffect(() => {
    setInspectedElementContext(undefined)
  }, [draftKey])

  // 当前选中页面的规划配置。必须提前到 workspaceTabs / 读取源码的 useEffect 之前，
  // 否则这些位置（尤其 useEffect 依赖数组）会在 const 暂时性死区里访问未初始化的
  // activePageOption，抛 ReferenceError: Cannot access 'activePageOption' before initialization。
  const displayedPlanningPages = developmentPlanningPages
  const displayedPlanningPageTree = developmentPlanningPageTree
  const activePageId = activeDetailTarget.type === 'page' ? activeDetailTarget.pageId : ''
  const activePageOption = useMemo(
    () => displayedPlanningPages.find((page) => page.pageId === activePageId),
    [activePageId, displayedPlanningPages]
  )
  const generatingDesignDocKey = planningPhaseRunning
    ? PHASE_DOC_KEY[String(planningPhase || '')]
    : undefined
  // 进入开发阶段时将设计文档面板切换为应用产物。
  useEffect(() => {
    if (isApplicationPlanningPhase) return
    if (rightPanelLayout === 'hidden') return
    // 设计阶段遗留的 rightPanel（带 docKey）在开发阶段无效，重置为开发产物。
    if (rightPanel?.type === 'doc' && 'docKey' in rightPanel && rightPanel.docKey) {
      setRightPanel({ type: 'outline' })
      return
    }
    // 开发阶段首次进入且右侧面板未设置：默认打开开发产物 tab。
    if (!rightPanel) {
      setRightPanel({ type: 'outline' })
    }
  }, [isApplicationPlanningPhase, rightPanelLayout, rightPanel, setRightPanel])
  // 切换应用时清理本地文档缓存；计划阶段的应用产物由阶段入口选中。
  useEffect(() => {
    if (isDesignPhase) {
      setRightPanel(undefined)
    }
    setDesignDocState({
      fileContent: {},
      filePath: {},
      technicalPlan: undefined,
      productPlan: undefined,
      requirementSpec: undefined,
      uiDesign: undefined,
      loading: false
    })
  }, [application.id, isDesignPhase, application.workspaceRoot, setRightPanel])

  const activeApiEndpoint = activeDetailTarget.type === 'endpoint' ? activeDetailTarget : undefined
  const activeTargetKey = detailTargetKey(activeDetailTarget)
  useEffect(() => {
    // 多目标开发会话恢复最近一次正式运行的显式目标；普通自由会话不借用其他会话上下文。
    const target = activeSession ? latestDevelopmentTarget(getSessionMessages(activeSession.key)) : undefined
    setActiveDetailTarget(activeDetailTargetFromSession(target || activeSession?.developmentTarget))
    setInteractingDetailTargetKey('')
    setGeneratingDetailTargetKey('')
  }, [activeSession?.developmentTarget, activeSession?.key])
  const planningWorkflowStatus = String(currentPlanningWorkflow?.summary?.status || '')
  const activeProductConversationRoute = productConversationRoute(
    isDesignPhase,
    lifecycleReadyForWorkbench && !planningAccess.stageActive
  )
  // 当前业务会话保持阶段 Agent 边界；历史视图由只读底栏替代 Composer。
  const productConversationAvailable = isTechnicalPlanningPhase || activeProductConversationRoute !== 'development_conversation'
  // 应用完成态只改变正式修订入口，不再复用初始 planning 的旧审阅门。
  const initialProductPlanningAvailable = isTechnicalPlanningPhase || activeProductConversationRoute === 'initial_planning'
  const planningReturnedToDesign = isTechnicalPlanningPhase && (
    (currentPlanningWorkflow?.state?.planning_stage_handoff as { targetPhase?: string } | undefined)?.targetPhase === 'product' ||
    ['requirements', 'product_planning', 'ui_confirmation'].includes(planningPhase)
  )
  const productConversationSendDisabled = planningHistoryOnly || planningReturnedToDesign || productConversationSendBlocked(
    productConversationAvailable,
    initialProductPlanningAvailable &&
      // 没有 checkpoint/Workflow 是可手动重新发起的空态，不代表旧执行还在生成。
      (planningPhaseRunning ||
        planningWorkflowStatus === 'stopping' ||
        planningState?.transportState === 'running')
  )
  const activePreviewPath = activePageOption?.path || '/'

  /** 打开已解析的目标地址，每个实时预览请求只处理一次。 */
  const openWorkflowPreview = useCallback(
    (target: WorkflowPreviewTarget, acceptanceLoadKey?: string): void => {
      if (handledPreviewTargetRef.current === target.key) return
      const nextBaseUrl = previewOrigin(target.url)
      if (!nextBaseUrl) return
      handledPreviewTargetRef.current = target.key
      setPreviewError('')
      setRuntimePreviewBaseUrl(nextBaseUrl)
      setRuntimePreviewLaunchError('')
      ensureRightPanelVisible()
      setRightPanel({ type: 'preview', requestKey: target.key, url: target.url, acceptanceLoadKey })
    },
    [
      ensureRightPanelVisible,
      setPreviewError,
      setRightPanel,
      setRuntimePreviewBaseUrl,
      setRuntimePreviewLaunchError
    ]
  )

  /** 自由修改完成后直接打开当前页面的预览。 */
  const handlePreviewReady = useCallback(
    (target: WorkflowPreviewTarget): void => {
      const url = composePreviewUrl(target.url, activePreviewPath)
      if (url) openWorkflowPreview({ ...target, url })
    },
    [activePreviewPath, openWorkflowPreview]
  )

  /** 测试会话启动时立即高亮测试阶段，避免生命周期回传延迟造成步骤条仍显示开发中。 */
  const handleEnterTestPhase = useCallback((): void => {
    switchPhase('test')
  }, [switchPhase])

  /** 审查会话创建成功后立即高亮审查阶段，避免等待代码扫描首帧才更新顶部步骤条。 */
  const handleEnterReviewPhase = useCallback((): void => {
    switchPhase('review')
  }, [switchPhase])

  /** 验收会话创建成功后立即高亮验收阶段，避免等待项目启动首帧才更新顶部步骤条。 */
  const handleEnterAcceptancePhase = useCallback((): void => {
    switchPhase('acceptance')
  }, [switchPhase])

  // 同步外部运行状态返回的最新前端端口和错误，不进行任何浏览器持久化。
  // useState 合并后用一次 setPreview 替代 2 次独立 setter 调用。
  useEffect(() => {
    setPreview((s) => ({
      ...s,
      baseUrl: previewOrigin(previewBaseUrl),
      launchError: previewLaunchError
    }))
  }, [previewBaseUrl, previewLaunchError])

  /** 修订确认及模板更新完成后只返回开发界面，不找回会话或启动任何开发请求。 */
  const handleRevisionContinuation = useCallback(async (handoff: WorkflowRevisionContinuationHandoff): Promise<void> => {
    const threadId = handoff.continuation.planningThreadId
    const key = JSON.stringify([application.workspaceRoot, threadId, handoff.continuation.changeId])
    if (completedRevisionsRef.current.has(key)) return
    setRevisionHandoffFailure(undefined)
    try {
      await markApplicationEnteredDevelopment(application, threadId)
      completedRevisionsRef.current.add(key)
      onPlanningArtifactsRefresh()
      switchPhase('development')
    } catch (error) {
      setRevisionHandoffFailure({ handoff, error: formatError(error, '返回开发阶段失败，请重新同步。') })
      throw error
    }
  }, [application, onPlanningArtifactsRefresh, switchPhase])

  /** 创建独立修订会话，只绑定本次来源和新的目标 Thread，不借用旧规划现场。 */
  const prepareFormalRevisionSession = useCallback(
    async (input: WorkflowDesignStageRevisionStart): Promise<SessionIdentity> => {
      const cached = formalRevisionSessionIdentitiesRef.current[input.impact.interactionId]
      if (cached) return cached
      const workspaceRoot = String(application.workspaceRoot || '').trim()
      setGeneratingDetailTargetKey('')
      const stageEntryKey = `revision:${input.impact.formalBranch}:${input.impact.interactionId}`
      const sessionPhase = initialFormalRevisionPhase(input.impact.formalBranch)
      formalRevisionSourcePhasesRef.current[input.impact.interactionId] = activeWorkbenchPhase
      const sourceIdentity =
        activeSession?.sessionId === input.sourceSessionId &&
          activeSession.threadId === input.sourceConversationThreadId
          ? activeSession
          : sessionIdentityFromSummary(
            allSessions.find(
              (session) =>
                session.workflowId === application.id &&
                session.id === input.sourceSessionId &&
                session.threadId === input.sourceConversationThreadId
            ),
            editorMode,
            workspaceRoot
          )
      if (!sourceIdentity) {
        throw new Error('找不到正式修改的来源会话，无法继承页面、接口或实体归属。')
      }
      let revisionIdentity = await ensurePlanningSession(
        stageEntryKey,
        sessionPhase,
        undefined,
        sourceIdentity
      )
      const revisionContext = createFormalRevisionSessionContext(input, revisionIdentity.threadId)
      revisionIdentity = { ...revisionIdentity, revisionContext }
      const messageBaseId = Date.now() * 1000
      // TechnicalPlan 回退的下一条 AG-UI action 会真实携带原始请求；不要先把同一请求
      // 预写成可见用户消息，否则规划会话会出现一条“模拟输入”和一条真实输入的重复卡片。
      const revisionMessages: AgentChatMessage[] =
        input.impact.formalBranch === 'workbench_plan_revision'
          ? []
          : [
            {
              id: messageBaseId,
              role: 'user',
              content: input.request,
              createdAt: messageBaseId
            }
          ]
      const sourceSessionKey = sessionRuntimeKey(workspaceRoot, editorMode, input.sourceSessionId)
      const sourceMessages = getSessionMessages(sourceSessionKey)
      const sourceReceiptExists = sourceMessages.some(
        (item) => item.revisionHandoff?.impactInteractionId === input.impact.interactionId
      )
      const nextSourceMessages = sourceReceiptExists
        ? sourceMessages
        : [
          ...sourceMessages,
          {
            id: messageBaseId + 1,
            role: 'assistant' as const,
            content: '',
            revisionHandoff: {
              kind: 'formal_revision' as const,
              formalBranch: input.impact.formalBranch,
              targetSessionId: revisionIdentity.sessionId,
              targetConversationThreadId: revisionIdentity.threadId,
              impactInteractionId: input.impact.interactionId,
              request: input.request
            },
            createdAt: messageBaseId + 1
          }
        ]
      setSessionMessages(revisionIdentity.key, revisionMessages)
      if (!sourceReceiptExists) setSessionMessages(sourceSessionKey, nextSourceMessages)
      try {
        // 先持久化目标会话，再写来源回执；回执失败时可以安全删除尚未进入的目标，
        // 避免并行写入只成功一半后无法判断哪一侧才是权威状态。
        await persistSession({
          editorMode: revisionIdentity.editorMode,
          messages: revisionMessages,
          sessionId: revisionIdentity.sessionId,
          threadId: revisionIdentity.threadId,
          revisionContext,
          titleFrom:
            input.impact.formalBranch === 'workbench_plan_revision'
              ? 'TechnicalPlan 二次修改'
              : '设计阶段二次修改'
        })
        if (!sourceReceiptExists) {
          await persistSession({
            editorMode,
            messages: nextSourceMessages,
            sessionId: input.sourceSessionId,
            threadId: input.sourceConversationThreadId
          })
        }
      } catch (error) {
        if (!sourceReceiptExists) setSessionMessages(sourceSessionKey, sourceMessages)
        // 已有来源回执时保留其目标，避免一次重复准备失败制造悬空跳转。
        if (!sourceReceiptExists) {
          try {
            await discardPreparedSession(revisionIdentity)
          } catch (rollbackError) {
            message.warning(formatError(rollbackError, '正式修改会话准备失败，预创建会话清理失败'))
          }
        }
        throw error
      }
      formalRevisionSessionIdentitiesRef.current[input.impact.interactionId] = revisionIdentity
      // 技术专项修订先保留原界面，等本轮 begin 提交成功再显示目标规划会话。
      if (input.impact.formalBranch !== 'workbench_plan_revision') switchPhase(sessionPhase)
      return revisionIdentity
    },
    [
      application.workspaceRoot,
      application.id,
      applicationLifecycle,
      activeWorkbenchPhase,
      activeSession,
      allSessions,
      discardPreparedSession,
      editorMode,
      ensurePlanningSession,
      getSessionMessages,
      persistSession,
      setSessionMessages,
      switchPhase
    ]
  )

  /** 阶段启动失败时撤销来源回执、删除预创建会话并恢复发起阶段。 */
  const rollbackFormalRevisionSession = useCallback(
    async (
      input: WorkflowDesignStageRevisionStart | WorkflowWorkbenchPlanRevisionStart,
      identity: SessionIdentity
    ): Promise<void> => {
      // 传输断线不等于后端未入场；必须先只读确认，不能删除已接纳修订的计划会话。
      if (retainFormalRevisionSessionAfterStart(input, currentPlanningWorkflow, identity.threadId)) return
      const sourceSessionKey = sessionRuntimeKey(
        String(application.workspaceRoot || ''),
        editorMode,
        input.sourceSessionId
      )
      const sourceMessages = getSessionMessages(sourceSessionKey)
      const nextSourceMessages = sourceMessages.filter(
        (item) =>
          item.revisionHandoff?.impactInteractionId !== input.impact.interactionId ||
          item.revisionHandoff.targetSessionId !== identity.sessionId
      )
      try {
        if (nextSourceMessages.length !== sourceMessages.length) {
          setSessionMessages(sourceSessionKey, nextSourceMessages)
          try {
            await persistSession({
              editorMode,
              messages: nextSourceMessages,
              sessionId: input.sourceSessionId,
              threadId: input.sourceConversationThreadId
            })
          } catch (error) {
            // 回执没有成功撤销时必须保留目标会话，避免磁盘回执指向已删除会话。
            setSessionMessages(sourceSessionKey, sourceMessages)
            throw error
          }
        }
        await discardPreparedSession(identity)
      } finally {
        const sourcePhase =
          formalRevisionSourcePhasesRef.current[input.impact.interactionId] || 'development'
        delete formalRevisionSessionIdentitiesRef.current[input.impact.interactionId]
        delete formalRevisionSourcePhasesRef.current[input.impact.interactionId]
        switchPhase(sourcePhase)
      }
    },
    [
      application,
      application.workspaceRoot,
      discardPreparedSession,
      editorMode,
      getSessionMessages,
      persistSession,
      setSessionMessages,
      switchPhase
    ]
  )

  /** 设计层 formal revision 创建会话后，再让原 planning Graph 恢复到权威节点。 */
  const handleStartDesignStageRevision = useCallback(
    async (input: WorkflowDesignStageRevisionStart): Promise<void> => {
      if (designRevisionStartInteractionRef.current === input.impact.interactionId) return
      designRevisionStartInteractionRef.current = input.impact.interactionId
      let revisionIdentity: SessionIdentity | undefined
      try {
        revisionIdentity = await prepareFormalRevisionSession(input)
        // 新会话从本次请求开始接收消息，不回放上一轮尚未绑定的规划片段。
        pendingPlanningChunksRef.current = []
        planningSessionKeyRef.current = ''
        planningNewRoundRef.current = true
        if (input.impact.formalBranch === 'workbench_plan_revision') {
          setPendingTechnicalRevisionEntry(revisionIdentity)
          switchPhase(activeWorkbenchPhase, 'auto')
        }
        await onStartDesignStageRevision(input, { threadId: revisionIdentity.threadId,
          phase: initialFormalRevisionPhase(input.impact.formalBranch) })
      } catch (error) {
        setPendingTechnicalRevisionEntry((pending) =>
          pending?.threadId === revisionIdentity?.threadId ? undefined : pending)
        designRevisionStartInteractionRef.current = ''
        if (revisionIdentity) await rollbackFormalRevisionSession(input, revisionIdentity)
        throw error
      }
    },
    [onStartDesignStageRevision, prepareFormalRevisionSession, rollbackFormalRevisionSession,
      activeWorkbenchPhase, switchPhase]
  )

  // 入场前的流式片段沿既有缓存保存；切换后由规划会话绑定逻辑回放到目标线程。
  useEffect(() => {
    if (!pendingTechnicalRevisionEntry || !technicalRevisionStageEntryReady(
      pendingTechnicalRevisionEntry, planningState?.workflow
    )) return
    // 只授权当前交接自动发送一次；恢复历史确认门时不能重新请求模型。
    const gate = technicalPlanningGate(planningState?.workflow)
    contractRevisionEntry.current = gate?.contractRevision ? {
      thread: pendingTechnicalRevisionEntry.threadId, gate: gate.gateId,
      name: gate.contractRevision.name, feedback: gate.contractRevision.feedback
    } : undefined
    setPendingTechnicalRevisionEntry(undefined)
    switchPhase('planning', 'auto')
  }, [pendingTechnicalRevisionEntry, planningState?.workflow, switchPhase])

  /** 技术专项修订复用同一会话准备、Runtime 执行及失败回滚，不另建聊天发送路径。 */
  const handleStartWorkbenchPlanRevision = useCallback(
    (input: WorkflowWorkbenchPlanRevisionStart): Promise<void> =>
      handleStartDesignStageRevision(input),
    [handleStartDesignStageRevision]
  )

  const revisionStartRetryLock = useRef(false)
  const [revisionStartRetrying, setRevisionStartRetrying] = useState(false)

  /** 目标会话已准备但确认尚未入场时，重试必须补交原请求，不能恢复上一轮完成规划。 */
  const handleRetryPlanning = (retryAdvice?: string): void => {
    if (!activeSession?.revisionContext) { onRetryPlanning?.(retryAdvice); return }
    if (revisionStartRetryLock.current) return
    revisionStartRetryLock.current = true
    setRevisionStartRetrying(true)
    void retryFormalRevisionStart({
      session: activeSession,
      read: async () => {
        const snapshot = await readApplicationPlanningAuthoritativeSnapshot(
          application, formalRevisionRetryThread(activeSession)
        )
        return { snapshot }
      },
      start: async (input) => {
        designRevisionStartInteractionRef.current = ''
        await handleStartDesignStageRevision(input)
      },
      recover: () => onRetryPlanning?.(retryAdvice)
    }).catch((reason) => message.error(formatError(reason, '重新提交正式修改失败'))).finally(() => {
      revisionStartRetryLock.current = false
      setRevisionStartRetrying(false)
    })
  }

  const {
    activeWorkflow: localActiveWorkflow,
    runtimeWorkflow,
    conversationRunning,
    connectionState,
    lifecycleSyncError,
    sessionStatusReady,
    sessionStatusError,
    error,
    handleAcceptPreview,
    handleExecuteRecoveryAction,
    handleRetryCodeReview,
    endingPlan,
    handleEndPlan,
    handleResumePlan,
    handleSend,
    handleStartEndpointDevelopment,
    handleStartDetailConfirmation,
    handleStartApplicationTesting,
    handleSubmitClarification,
    loading: localWorkflowLoading,
    planEnded,
    phaseExecution,
    sessionExecutionLocked,
    sessionRunStates,
    stopping: localWorkflowStopping,
    workspaceBusy,
    recoveryError,
    recoveryRunning,
    retryCurrentRecovery,
    handleRetryBuildTask,
    handleRepairBuildTask,
    refreshExecutionRecoveryLifecycle
  } = useWorkflowConversation({
    acquireSessionExecution,
    activeSession,
    agUiSessionsRef,
    application,
    applicationLifecycle,
    applicationMutationReadonly,
    mutationReadonlyForSession: (identity) => applicationMutationReadonlyForSession(applicationOwnership, identity),
    recoveryMutationReadonlyForLifecycle: (lifecycle) =>
      applicationMutationReadonlyForSession(
        resolveApplicationMutationOwnership(lifecycle, allSessions, sessionExecutions, {
          applicationId: application.id,
          workspaceRoot: application.workspaceRoot
        }),
        activeSession
      ),
    draft,
    draftKey,
    editorMode,
    createTestSession,
    createReviewSession,
    createAcceptanceSession,
    /** 将动作直接返回的会话显示在点击时的产物视图，不额外查找会话归属。 */
    ensureActiveSession: async () => {
      const identity = await ensureActiveSession()
      if (workspaceOnLeft) assistantTabs.openTab({ type: 'conversation',
        key: `conversation:${identity.sessionId}`, sessionId: identity.sessionId, label: '新会话' })
      return identity
    },
    /** 开发动作的闭包保留原显示范围，切到其他产物后到达的会话仍留在原处。 */
    ensureDevelopmentSession: async (target) => {
      const identity = await ensureDevelopmentSession(target)
      if (workspaceOnLeft) assistantTabs.openTab({ type: 'conversation',
        key: `conversation:${identity.sessionId}`, sessionId: identity.sessionId, label: `开发：${target.label}` })
      return identity
    },
    getSessionMessages,
    persistSession,
    onApplicationLifecycleChange,
    onStartDesignStageRevision: handleStartDesignStageRevision,
    onStartWorkbenchPlanRevision: handleStartWorkbenchPlanRevision,
    onRevisionContinuation: handleRevisionContinuation,
    onEnterTestPhase: handleEnterTestPhase,
    onRollbackTestSession: async (identity, source) => {
      // 后端未接纳测试运行时删除预创建会话，并回到发起测试的原阶段和会话。
      await discardPreparedSession(identity)
      switchPhase(source?.workbenchPhase || 'development')
      if (source) await handleOpenSession(source.sessionId)
    },
    onEnterReviewPhase: handleEnterReviewPhase,
    onEnterAcceptancePhase: handleEnterAcceptancePhase,
    onElementContextConsumed: (context) => {
      setInspectedElementContext((current) => (current === context ? undefined : current))
    },
    onPreviewReady: handlePreviewReady,
    publishAiMessage,
    releaseSessionExecution,
    sessionExecutions,
    selectedApiContractId: activeApiEndpoint?.apiContractId,
    selectedEndpointId: activeApiEndpoint?.endpointId,
    selectedEntityId:
      activeDetailTarget.type === 'entity' ? activeDetailTarget.entityId : undefined,
    selectedSkills,
    selectedPageId: activePageOption?.pageId || activePageOption?.key,
    selectedPageLabel: activePageOption?.label,
    inspectedElementContext,
    // 普通输入统一进入 Coordinator 对话端点，由后端自动分类意图。
    conversationEnabled: true,
    conversationInputDisabled: acceptanceInputDisabled,
    inputMode: 'conversation',
    setDraftByKey,
    setSelectedSkillsByKey,
    setSessionMessages,
    updateSessionExecutionPhase,
    updateSessionExecutionStatus
  })

  // 重入使用当前 Thread 的公开投影；历史消息只补充正文，不重新锁住底部输入区。
  // 入口允许浏览文件和历史，当前会话校准完成前不能借用其它会话的快照或旧操作。
  const awaitingSessionState = !sessionStatusReady && !localWorkflowLoading
  const sessionActionsLocked = awaitingSessionState && !isApplicationPlanningPhase
  const currentWorkbenchWorkflow = awaitingSessionState ? undefined : localWorkflowLoading
    ? localActiveWorkflow
    : resolveCurrentWorkbenchWorkflow(runtimeWorkflow, applicationLifecycle)
  const restoredRun = localWorkflowLoading || awaitingSessionState
    ? { messages, workflow: undefined }
    : restoreWorkbenchPresentation(messages, applicationLifecycle, activeSession, currentWorkbenchWorkflow)
  // 本地历史可能还带着上次审查的模型重试动作，不能覆盖已签发的整轮重跑入口。
  const activeWorkflow = awaitingSessionState ? undefined : currentWorkbenchWorkflow || restoredRun.workflow ||
    (localActiveWorkflow && resolveCurrentWorkbenchWorkflow(localActiveWorkflow, applicationLifecycle))
  const displayedMessages = restoredRun.messages
  const designMessages = isDesignPhase ? designConversationMessages(displayedMessages, designArtifactView.selection) : displayedMessages
  const designConversationBusy = designConversationRunningHere(displayedMessages, designArtifactView.selection, currentPlanningWorkflow)
  const designQuestionHere = designArtifactView.selection.type === 'document' &&
    currentPlanningWorkflow !== undefined &&
    designClarificationRequiresDrawer(currentPlanningWorkflow)
  const restoredRunRunning = !planEnded && workbenchWorkflowRunning(currentWorkbenchWorkflow)
  const loading = localWorkflowLoading || restoredRunRunning
  const [stopGenerationPending, setStopGenerationPending] = useState(false)
  const stopGenerationPendingRef = useRef(false)
  const stopping = stopGenerationPending || localWorkflowStopping || (restoredRunRunning && currentWorkbenchWorkflow?.summary.status === 'stopping')
  const planningStopPending = isApplicationPlanningPhase && !runningDevelopmentExecution &&
    planningStopInProgress(planningState, stopGenerationPending)
  // 冷重入轮询同一 Thread 的 checkpoint，后台到达确认或终态后立即更新原控制栏。
  useWorkbenchRunRefresh(
    sessionStatusReady && !localWorkflowLoading && restoredRunRunning ? currentWorkbenchWorkflow?.runId : undefined,
    activeSession?.key,
    refreshExecutionRecoveryLifecycle
  )

  // 同一归属决定结束按钮显示和调用路径；重开后仍运行的 Backend Run 也保留结束入口。
  const currentGenerationOwner = generationControlOwner(
    localWorkflowLoading,
    restoredRunRunning,
    isApplicationPlanningPhase && activeWorkbenchPhase === derivedWorkbenchPhase &&
      (planningGenerationRunning(planningState) || (isDesignPhase && uiDesignPoolBusy))
  )
  const currentGenerationLoading = stopGenerationPending || currentGenerationOwner !== undefined

  /** 后端真实停止后等待原会话保存；继续入口仍由当前节点事实决定。 */
  const stopPlanningAndPersist = async (): Promise<void> => {
    const stoppedSession = activeSessionRef.current
    await onStopPlanning()
    await flushPlanningSession(stoppedSession)
  }

  /** 点击后立即显示停止进度，等待所属执行收口，期间拒绝重复点击。 */
  const handleStopCurrentGeneration = (): void => {
    if (stopGenerationPendingRef.current) return
    stopGenerationPendingRef.current = true
    setStopGenerationPending(true)
    // 即使生成状态先于停止请求回执消失，也保留按钮上的 loading，直到请求真正完成。
    void (async () => {
      try {
        if (currentGenerationOwner === 'planning') {
          await stopPlanningAndPersist()
          // Backend 已排空 UI writer，清掉尚未入队的本地页面意图与预览加载态。
          setUiDesignActingPageIds([])
        }
        else await handleEndPlan(currentWorkbenchWorkflow?.runId || activeWorkflow?.runId)
      } catch (reason) {
        if (!isAuthenticationFailure(reason)) message.error(formatError(reason, '停止生成失败'))
      } finally {
        stopGenerationPendingRef.current = false
        setStopGenerationPending(false)
      }
    })()
  }

  // 普通二次修改发送前清理旧的页面详细设计标记，避免历史 Workflow 触发进度卡片。
  const handleConversationSend = useCallback(
    async (
      workflowDebug?: WorkflowDebugOptions,
      confirmScopeBeforeExecution?: boolean
    ): Promise<void> => {
      setGeneratingDetailTargetKey('')
      await handleSend(workflowDebug, confirmScopeBeforeExecution)
    },
    [handleSend]
  )

  // 规划完成通知只负责返回开发界面，保持右侧已有对话和草稿。
  useEffect(() => {
    // 不依赖聊天历史，也不准备开发输出会话。
    onRevisionContinuationHandlerChange(handleRevisionContinuation)
    return () => onRevisionContinuationHandlerChange(undefined)
  }, [handleRevisionContinuation, onRevisionContinuationHandlerChange])

  /** 显式重试界面交接，不消费开发续接或重放用户修改要求。 */
  const retryRevisionDevelopmentHandoff = async (): Promise<void> => {
    if (!revisionHandoffFailure) return
    try {
      await handleRevisionContinuation(revisionHandoffFailure.handoff)
    } catch (error) {
      setRevisionHandoffFailure((current) => current && ({ ...current,
        error: formatError(error, '暂时无法返回开发阶段，请重新同步。') }))
    }
  }
  const copy = chatCopy[editorMode]

  // 创建计划阶段：激活当前阶段的独立聊天/Graph 会话，并注册流式注入句柄，
  // 让 AppEntryPage 把 Runtime 输出的 onContent/onWorkflow 注入当前 session 的 messages。
  const planningSessionKeyRef = useRef<string>('')
  // 保存父层唯一 Planning State 的最新引用，供会话键晚于流式事件就绪时补齐最终确认卡。
  const planningCurrentStateRef = useRef(planningState)
  planningCurrentStateRef.current = planningState
  // sessionKey 就绪前缓存的流式 chunk，就绪后回放，避免最早的规划消息丢失。
  const pendingPlanningChunksRef = useRef<
    Array<{ content?: string; workflow?: WorkflowRunPayload }>
  >([])
  // 用户提交规划确认后置 true，下一次 workflow chunk 到达时新增消息卡片（新一轮），
  // 而非覆盖上一轮的对话卡片。同 runId 续跑也能正确区分轮次。
  const planningNewRoundRef = useRef(false)
  // 记录最近一次见到的 UI 确认阶段 workflow runId。UI 确认阶段轮询 no-op resume 时，
  // 后端会先流式发出 summary.message（"UI设计稿已生成…"）作为纯 content，再发 workflow
  // 快照。纯 content 到达时 lastMessage 可能已无 workflow（被前一次 content 合并污染），
  // 导致 lastIsUiDesignConfirmationCard 判断失效、新增无 workflow 的 content 消息卡片，
  // 之后所有轮询 chunk 都因 lastMessage 无 workflow 而重复新增卡片。用此 ref 标记"当前
  // 处于 UI 确认阶段"，纯 content 分支据此丢弃轮询 content，只让 workflow 快照更新卡片。
  const lastUiDesignRunIdRef = useRef<string | undefined>(undefined)
  // 二次修改 TechnicalPlan 确认只是在原 checkpoint 上签发开发 continuation；
  // 期间不展示 technical_planning 的 resume 过渡帧，避免误导为再次生成技术规划。
  const suppressRevisionTechnicalPlanTransitionRef = useRef(false)
  // 规划消息自增 id 计数器，避免同一毫秒内新增多条消息导致 React key 重复。
  const planningMessageIdRef = useRef(0)
  // 按入口门禁锁定设计到规划的原地交接；新 revision 的新门禁不能复用旧锁。
  const planningStageTransitionRef = useRef('')
  // 用 ref 持有最新的 session 操作函数，避免 effect 依赖它们导致循环。
  const getSessionMessagesRef = useRef(getSessionMessages)
  const setSessionMessagesRef = useRef(setSessionMessages)
  const activeSessionIdRef = useRef(activeSessionId)
  const activeSessionRef = useRef(activeSession)
  const applicationLifecycleRef = useRef(applicationLifecycle)
  getSessionMessagesRef.current = getSessionMessages
  setSessionMessagesRef.current = setSessionMessages
  activeSessionIdRef.current = activeSessionId
  activeSessionRef.current = activeSession
  applicationLifecycleRef.current = applicationLifecycle
  const { persistPlanningSession, flushPlanningSession } = usePlanningSessionPersistence({
    identity: activeSession,
    workflow: currentPlanningWorkflow,
    getMessages: getSessionMessages,
    setMessages: setSessionMessages,
    persist: persistSession
  })

  // 把用户的规划操作（确认/放弃/填表/进入下一阶段）作为一条 user 消息留痕到对话区，
  // 让用户能看到自己每一步操作的痕迹，而非只看到产品 Agent 的回复。
  // answers 是结构化确认答案，转成可读文案后追加为 user 消息。
  // 同时追加一条 assistant 占位消息（loading 态），让用户看到产品 Agent 正在处理，
  // 避免操作后界面像卡死一样无反馈；后续流式 chunk 到达时更新该占位消息。
  const appendPlanningUserMessage = useCallback(
    (
      answers?: WorkflowClarificationAnswers,
      withLoadingPlaceholder = true
    ): PlanningSubmissionTransaction | undefined => {
      const sessionKey = planningSessionKeyRef.current
      if (!sessionKey || !answers) return
      const text = planningUserMessageText(answers)
      const artifactKey = designMessageContextRef.current.enabled ? designMessageContextRef.current.key : undefined
      const userMessageId = Date.now() * 1000 + (planningMessageIdRef.current++ % 1000)
      const assistantPlaceholderId = userMessageId + 1
      const messageIds = [
        ...(text ? [userMessageId] : []),
        ...(withLoadingPlaceholder ? [assistantPlaceholderId] : [])
      ]
      setSessionMessagesRef.current(sessionKey, (prev) => [
        ...prev,
        ...(text
          ? [
            {
              id: userMessageId,
              role: 'user' as const,
              content: text,
              designArtifactKey: artifactKey,
              createdAt: userMessageId
            }
          ]
          : []),
        ...(withLoadingPlaceholder
          ? [
            {
              id: assistantPlaceholderId,
              role: 'assistant' as const,
              content: '',
              planningLoading: true,
              designArtifactKey: artifactKey,
              createdAt: assistantPlaceholderId
            }
          ]
          : [])
      ])
      return { sessionKey, messageIds }
    },
    []
  )

  /** 提交失败时只撤销本次乐观消息，使原确认卡恢复为当前可操作项。 */
  const rollbackPlanningSubmission = useCallback(
    (transaction?: PlanningSubmissionTransaction): void => {
      if (!transaction) return
      setSessionMessagesRef.current(transaction.sessionKey, (messages) =>
        rollbackPlanningSubmissionMessages(messages, transaction)
      )
    },
    []
  )

  // 把一条流式 chunk 注入指定 session 的 messages（构造/更新 assistant 消息）。
  // 同一轮规划的流式 chunk 更新最后一条 assistant 消息；
  // 新一轮（用户提交确认后，或 runId 变化）新增消息卡片，保留历史对话。
  const injectPlanningChunk = (
    sessionKey: string,
    incomingChunk: { content?: string; workflow?: WorkflowRunPayload }
  ): void => {
    // 计划确认后的节点计数只是平台状态，不作为规划 Agent 的新一轮回复落盘。
    const chunk =
      isTechnicalPlanningPhase && isWorkflowCompletionStatusMessage(incomingChunk.content)
        ? { ...incomingChunk, content: undefined }
        : incomingChunk
    if (
      shouldSuppressConfirmedTechnicalPlanTransitionChunk(
        chunk.workflow,
        suppressRevisionTechnicalPlanTransitionRef.current
      )
    ) {
      return
    }
    // 非过渡帧代表确认失败、重新进入待确认或流程已经离开 technical_planning；
    // 立即恢复普通消息投影，确保真实错误和后续生成进度仍可见。
    if (suppressRevisionTechnicalPlanTransitionRef.current && chunk.workflow) {
      suppressRevisionTechnicalPlanTransitionRef.current = false
    }
    const currentMessages = getSessionMessagesRef.current(sessionKey)
    // 停止是独立回执，不能按同 Run 的流式更新规则覆盖最后一张历史卡。
    if (chunk.workflow && workflowEndedPlanControl(chunk.workflow)) {
      const workflow = chunk.workflow
      const messageId = Date.now() * 1000 + (planningMessageIdRef.current++ % 1000)
      planningNewRoundRef.current = false
      lastUiDesignRunIdRef.current = undefined
      setSessionMessagesRef.current(sessionKey, (messages) => appendPlanningEndMessage(messages, workflow, messageId))
      persistPlanningSession(sessionKey)
      return
    }
    const lastMessage: AgentChatMessage | undefined = currentMessages[currentMessages.length - 1]
    if (!planningNewRoundRef.current && chunk.workflow &&
      shouldPreserveTechnicalPlanningReply(lastMessage?.workflow, chunk.workflow)) return
    const messageId = Date.now() * 1000 + (planningMessageIdRef.current++ % 1000)
    const lastWorkflowRunId = lastMessage?.workflow?.runId
    const chunkWorkflowRunId = chunk.workflow?.runId
    // 判断是否属于同一轮规划：runId 一致且未提交过新轮。
    const sameRun =
      !planningNewRoundRef.current &&
      lastMessage?.role === 'assistant' &&
      Boolean(lastWorkflowRunId) &&
      Boolean(chunkWorkflowRunId) &&
      lastWorkflowRunId === chunkWorkflowRunId
    // 创建规划的确认卡（需求/产品/UI/阶段入口/技术）在轮询或 resume 时会触发
    // 新 runId（每次 resume 都 randomUUID），且中途流式快照可能丢失 clarification.mode。
    // 只要最后一条消息与本次快照是同一种确认卡、且未显式开启新轮，就视为同轮更新，
    // 更新同一张卡片而非新增——否则每次轮询都会新建一张同 phase 的确认卡并残留 loading。
    const lastClarificationMode = lastMessage?.workflow?.summary?.clarification as
      | { mode?: string }
      | undefined
    const chunkClarificationMode = chunk.workflow?.summary?.clarification as
      | { mode?: string }
      | undefined
    const lastMode = lastClarificationMode?.mode
    const chunkMode = chunkClarificationMode?.mode
    const sameDesignConfirmation =
      !planningNewRoundRef.current &&
      lastMessage?.role === 'assistant' &&
      Boolean(lastMode) &&
      PLANNING_CONFIRMATION_MODES.has(String(lastMode)) &&
      // 中途流式快照可能丢失 mode（undefined），此时沿用最后一张确认卡的判定；
      // 只有 chunk 明确带了不同 mode 才不算同轮。
      (!chunkMode || chunkMode === lastMode)
    // UI 设计稿确认阶段的轮询 no-op resume 每次产生新 runId，且中途流式快照可能
    // 丢失 clarification.mode，导致 sameDesignConfirmation 失效、走"新一轮"分支
    // 每次新增一张"UI设计稿已生成"消息卡片。phase=ui_confirmation 在 running 期间
    // 不丢失，用它作为权威判据：最后一条已是 UI 确认卡时，同阶段 chunk 视为同轮更新，
    // 只刷新卡片页面状态，不新增消息。
    const lastPhase = lastMessage?.workflow?.summary?.phase
    const chunkPhase = chunk.workflow?.summary?.phase
    const sameUiDesignPhase =
      !planningNewRoundRef.current &&
      lastMessage?.role === 'assistant' &&
      Boolean(lastWorkflowRunId) &&
      lastPhase === 'ui_confirmation' &&
      (!chunkPhase || chunkPhase === 'ui_confirmation')

    if (chunk.workflow) {
      const incomingWorkflow = chunk.workflow
      // 记录最近一次 UI 确认阶段 workflow 的 runId，供纯 content 分支识别轮询 content。
      if (incomingWorkflow.summary?.phase === 'ui_confirmation') {
        lastUiDesignRunIdRef.current = incomingWorkflow.runId
      }
      // 新一轮 content 先于 workflow 到达时，content 已新增为无 workflow 的消息；
      // workflow 到达时应合并到该消息，而非再新增一条。
      const mergeIntoContentOnly =
        !sameRun &&
        !sameDesignConfirmation &&
        !sameUiDesignPhase &&
        lastMessage?.role === 'assistant' &&
        !lastWorkflowRunId &&
        (planningNewRoundRef.current || currentMessages.length > 0)
      if (sameRun || sameDesignConfirmation || sameUiDesignPhase || mergeIntoContentOnly) {
        // 同一轮或合并 content-only 消息：更新最后一条消息的 workflow 与 content。
        planningNewRoundRef.current = false
        // 判断该 chunk 是否已经携带可见状态。首次创建沿用原有阶段判定；
        // 只有设计变更轮次才由聊天活动块承接 requirements/UI 等实时进度。
        const chunkSettlesLoading = planningWorkflowSettlesLoading(incomingWorkflow)
        const chunkHasContent = Boolean(chunk.content?.trim())
        const chunkActivity = planningWorkflowActivity(incomingWorkflow)
        const chunkIsPlanningRunning =
          incomingWorkflow.summary?.status === 'running' &&
          (['product_planning', 'project_planning', 'technical_planning'].includes(
            String(incomingWorkflow.summary?.phase || '')
          ) ||
            chunkActivity?.status === 'running')
        const hasSubstantiveWorkflow =
          chunkSettlesLoading || chunkHasContent || chunkIsPlanningRunning
        setSessionMessagesRef.current(sessionKey, (prev) => {
          const updated = [...prev]
          const prevMessage = updated[updated.length - 1]
          const mergedWorkflow = retainApplicationPlanningInterrupt(prevMessage.workflow, incomingWorkflow)
          // UI 确认阶段 adjust 期间，节点运行中的流式帧 clarification 常投影成空壳（无 mode、
          // 无 pages）。retainApplicationPlanningInterrupt 在 !sameRun / 无 prev interrupt 时
          // 直接采用 incoming，空壳 clarification 覆盖原卡，卡片闪烁「暂无可展示的页面设计稿」。
          // 这里只在 ui_confirmation 阶段、合并后 clarification 缺 pages 时，从原卡补回 pages，
          // 不影响其它阶段（产品对话等新 run 不会被带进旧 UI clarification）。
          const prevClarPages = (prevMessage?.workflow?.summary?.clarification as { pages?: unknown[] } | undefined)?.pages
          const mergedClar = mergedWorkflow?.summary?.clarification as { pages?: unknown[]; mode?: string } | undefined
          const mergedPagesEmpty = !mergedClar?.pages || !Array.isArray(mergedClar.pages) || mergedClar.pages.length === 0
          const prevPagesAvailable = Array.isArray(prevClarPages) && prevClarPages.length > 0
          const inUiConfirmation = mergedWorkflow?.summary?.phase === 'ui_confirmation'
          const finalWorkflow = (inUiConfirmation && mergedPagesEmpty && prevPagesAvailable && prevMessage?.workflow?.summary?.clarification)
            ? {
                ...mergedWorkflow,
                summary: {
                  ...mergedWorkflow.summary,
                  clarification: prevMessage.workflow.summary.clarification
                },
                state: {
                  ...mergedWorkflow.state,
                  clarification: prevMessage.workflow.summary.clarification
                }
              }
            : mergedWorkflow
          updated[updated.length - 1] = {
            ...prevMessage,
            workflow: finalWorkflow,
            designArtifactKey: prevMessage.designArtifactKey || designConversationArtifactKey(incomingWorkflow),
            content: chunk.content ?? prevMessage.content,
            planningLoading: hasSubstantiveWorkflow ? false : prevMessage.planningLoading
          }
          return updated
        })
      } else {
        // 新一轮：纯进度快照（content 空、无待确认 clarification）不创建消息卡片，
        // 避免空白卡片占位；待 content 或 clarification 到达后再创建。
        // 例外：计划阶段 running 期间创建卡片显示生成加载态，
        // 让用户看到规划进度，而非长时间无反馈。
        const hasContent = Boolean(chunk.content?.trim())
        const requiresInput = isApplicationPlanningPhase
          ? planningWorkflowRequiresUserInput(incomingWorkflow)
          : workflowCardRequiresUserInput(incomingWorkflow)
        const chunkActivity = planningWorkflowActivity(incomingWorkflow)
        const isPlanningRunning =
          incomingWorkflow.summary?.status === 'running' &&
          (['product_planning', 'project_planning', 'technical_planning'].includes(
            String(incomingWorkflow.summary?.phase || '')
          ) ||
            chunkActivity?.status === 'running')
        // 冷同步可能只有 failed Workflow；空会话也必须接入它，失败卡才能定位本轮 Run。
        if (!hasContent && !requiresInput && !isPlanningRunning && incomingWorkflow.summary?.status !== 'failed') {
          return
        }
        // 新一轮：新增消息卡片，保留历史；清除新轮标志。
        planningNewRoundRef.current = false
        setSessionMessagesRef.current(sessionKey, (prev) => [
          ...prev,
          {
            id: messageId,
            role: 'assistant',
            content: chunk.content || '',
            workflow: incomingWorkflow,
            designArtifactKey: lastMessage?.designArtifactKey || designConversationArtifactKey(incomingWorkflow),
            createdAt: messageId
          }
        ])
      }
    } else if (chunk.content !== undefined && chunk.content.trim()) {
      // 纯 content 流式（非空）：同一轮内更新最后一条 assistant 消息，否则新增。
      // UI 确认阶段的单页动作（runId 变化）也更新同一条卡片。
      // 计划阶段流式 token 到达时，最后一条消息可能已是规划 workflow 卡片，
      // 此时合并 content 而不是新增重复消息。
      // 到该卡片，而非新增重复卡片。
      // 用户刚提交后（planningNewRoundRef=true）追加的 assistant 占位消息（无 workflow）
      // 也应被流式 content 更新，而非新增重复卡片。
      // UI 确认阶段轮询 no-op resume 会先流式发出 summary.message（"UI设计稿已生成…"）
      // 作为纯 content，再发 workflow 快照。轮询每次产生新 runId，且中途 workflow 快照的
      // phase 可能为 null、lastMessage 的 workflow 可能残缺，导致 lastIsUiDesignConfirmationCard
      // 和基于 lastMessage 的判断全部失效，纯 content 被放行新增无 workflow 卡片，之后所有
      // 轮询 chunk 都因 lastMessage 无 workflow 而重复新增。这里用 lastUiDesignRunIdRef 兜底：
      // 只要最近见过 UI 确认阶段 workflow 且未显式开启新轮，就认定纯 content 是 UI 轮询的
      // summary.message 噪音，直接丢弃，只让 workflow 快照更新卡片。不依赖 lastMessage 的
      // phase/runId——它们在轮询期间不可靠。
      const uiPollContentGuard =
        !planningNewRoundRef.current && Boolean(lastUiDesignRunIdRef.current)
      if (uiPollContentGuard) return
      const lastIsPlanningStage =
        lastMessage?.role === 'assistant' &&
        ['product_planning', 'project_planning', 'technical_planning'].includes(
          String(lastMessage?.workflow?.summary?.phase || '')
        )
      const lastIsPlaceholder =
        planningNewRoundRef.current && lastMessage?.role === 'assistant' && !lastWorkflowRunId
      // 最后一条已是稳定的 workflow 卡片（待确认/已完成）：后续纯 content（如「还有 N 个问题
      // 需要补充」状态摘要）应合并到该卡片而非新建重复消息，渲染时由 effectiveAssistantContent
      // 隐藏（showWorkflowCard && requiresClarification）。
      const lastIsStableWorkflowCard =
        lastMessage?.role === 'assistant' &&
        Boolean(lastWorkflowRunId) &&
        (lastMessage?.workflow?.summary?.status === 'requires_user_input' ||
          lastMessage?.workflow?.summary?.status === 'completed')
      // UI 确认卡片的轮询 text/delta（如「还有 N 个问题需要补充」）会短暂替代卡片造成闪烁。
      // 最后一条消息已是 UI 确认卡时直接丢弃纯 content，卡片持续显示不闪烁。
      const lastIsUiDesignConfirmationCard =
        lastMessage?.role === 'assistant' &&
        Boolean(lastWorkflowRunId) &&
        (lastMessage?.workflow?.summary?.phase === 'ui_confirmation' ||
          (lastMessage?.workflow?.summary?.clarification as { mode?: string } | undefined)?.mode ===
          'ui_design_confirmation')
      if (lastIsUiDesignConfirmationCard) return
      const appendToLast =
        lastMessage?.role === 'assistant' &&
        (lastIsPlaceholder ||
          lastIsStableWorkflowCard ||
          (!planningNewRoundRef.current &&
            (sameDesignConfirmation ||
              lastIsPlanningStage ||
              !lastWorkflowRunId ||
              (Boolean(chunkWorkflowRunId) && lastWorkflowRunId === chunkWorkflowRunId))))
      if (appendToLast) {
        planningNewRoundRef.current = false
        setSessionMessagesRef.current(sessionKey, (prev) => {
          const updated = [...prev]
          updated[updated.length - 1] = {
            ...updated[updated.length - 1],
            content: chunk.content || '',
            planningLoading: false
          }
          return updated
        })
      } else {
        planningNewRoundRef.current = false
        setSessionMessagesRef.current(sessionKey, (prev) => [
          ...prev,
          {
            id: messageId,
            role: 'assistant',
            content: chunk.content || '',
            designArtifactKey: lastMessage?.designArtifactKey || designConversationArtifactKey(planningCurrentStateRef.current?.workflow),
            createdAt: messageId
          }
        ])
      }
    }
    // 空 content 且无 workflow：丢弃，不创建空白消息。
    // workflow 到达稳定点（待确认/已完成）时延迟落盘，便于切换工作区或重启后恢复历史。
    if (chunk.workflow) {
      const stable = planningWorkflowSettlesLoading(chunk.workflow)
      if (stable) {
        persistPlanningSession(sessionKey)
      }
    }
  }

  // ensurePlanningSession 用 ref 持有，避免 effect 依赖它循环。
  const ensurePlanningSessionRef = useRef(ensurePlanningSession)
  ensurePlanningSessionRef.current = ensurePlanningSession
  const injectPlanningChunkRef = useRef(injectPlanningChunk)
  injectPlanningChunkRef.current = injectPlanningChunk
  const activeFormalRevision = applicationLifecycle?.activeFormalRevision
  const businessPlanningSessionActive = planningAccess.stageActive
  const planningSessionPhase = isTechnicalPlanningPhase ? 'planning' : 'product'
  const existingPlanningSession = useMemo(
    () => businessPlanningSessionActive && planningState?.threadId
      ? allSessions.find((session) => session.workbenchPhase === planningSessionPhase &&
        planningSessionOwnsThread(session, planningState.threadId))
      : sessionToRestoreForPhase(allSessions, planningSessionPhase),
    [allSessions, planningSessionPhase, businessPlanningSessionActive, planningState?.threadId]
  )
  const pendingDagDeclaredSessionId = pendingDagOwnerSessionId(applicationLifecycle) || ''
  const pendingDagDeclaredSession = useMemo(
    () =>
      pendingDagDeclaredSessionId
        ? allSessions.find((session) => session.id === pendingDagDeclaredSessionId)
        : undefined,
    [allSessions, pendingDagDeclaredSessionId]
  )
  const pendingDagExecution = useMemo(
    () =>
      pendingDagConfirmationExecution(applicationLifecycle, pendingDagDeclaredSession?.threadId),
    [applicationLifecycle, pendingDagDeclaredSession?.threadId]
  )
  const pendingDagSession = useMemo(
    () =>
      pendingDagDeclaredSession ||
      (!pendingDagDeclaredSessionId && pendingDagExecution
        ? allSessions.find((session) => session.threadId === pendingDagExecution.threadId)
        : undefined),
    [allSessions, pendingDagDeclaredSession, pendingDagDeclaredSessionId, pendingDagExecution]
  )
  // owner 字段尚未随 lifecycle 到达时，只允许用 execution 的精确 thread 识别当前页面对话；
  // 不扫描消息内容，也不把 Workflow Run 当作长期 owner。
  const activeSessionOwnsPendingThread = Boolean(
    !pendingDagDeclaredSessionId &&
    pendingDagExecution &&
    activeSession?.threadId === pendingDagExecution.threadId
  )
  const pendingDagSessionId =
    pendingDagDeclaredSessionId ||
    pendingDagSession?.id ||
    (activeSessionOwnsPendingThread ? activeSession?.sessionId || '' : '')
  const pendingDagSessionIdentity = useMemo(
    () =>
      sessionIdentityFromSummary(pendingDagSession, editorMode, application.workspaceRoot || ''),
    [application.workspaceRoot, editorMode, pendingDagSession]
  )
  const pendingDagSessionMessages = useMemo(
    () =>
      pendingDagSessionIdentity
        ? getSessionMessages(pendingDagSessionIdentity.key)
        : pendingDagSessionId && activeSession?.sessionId === pendingDagSessionId
          ? messages
          : [],
    [
      activeSession?.sessionId,
      getSessionMessages,
      messages,
      pendingDagSessionId,
      pendingDagSessionIdentity
    ]
  )
  const pendingDagWorkflow = pendingDagConfirmationWorkflow(
    pendingDagSessionMessages,
    pendingDagExecution,
    applicationLifecycle
  )
  const currentSessionId = activeSessionId || ''
  const developmentRetry = useDevelopmentRetry(application, editorMode, onApplicationLifecycleChange,
    () => refreshExecutionRecoveryLifecycle(true))
  const [planRefreshKey, setPlanRefreshKey] = useState(0)
  const retryState = developmentRetry.state
  const retrySelected = retryState && developmentTargetKey(retryState.target) === developmentTargetKey(
    apiTarget || { pageId: artifactOutlineProps.selectedPageId })
  const sessionDevelopment = pageDevelopmentPresentation(sessionExecutions, application.workspaceRoot || '',
    artifactOutlineProps.selectedPageId, getSessionMessages, apiTarget)
  // 按执行的真实目标更新目录。选中项只决定详情能否操作这一轮开发。
  const retryExecution = retryState?.running ? { target: retryState.target, runtime: {
    stage: retryState.stage, planConfirmation: retryState.planConfirmation, deletionStep: retryState.deletionStep,
    runId: retryState.workflow?.runId, tasks: liveBuildTasks(retryState.workflow)
  } } : undefined
  const pageDevelopment = retryExecution ? retrySelected ? {
    runtime: retryExecution.runtime,
    disabledReason: undefined
  } : { runtime: undefined, disabledReason: '当前应用正在重试其他页面或 API，请等待完成。' } : sessionDevelopment
  const retryWorkflow = retrySelected ? retryState?.workflow : undefined
  const generationDetailsDisabledReason = loadingSessions ? '正在读取开发会话…'
    : pageDevelopmentSession(sessions, artifactOutlineProps.selectedPageId, apiTarget)
      ? undefined : `当前${apiTarget ? '接口' : '页面'}暂无开发会话。`
  const duplicateUnitTestWorkflow = pageUnitTestConfirmationWorkflow(
    activeWorkflow, activeSession?.developmentTarget, artifactOutlineProps.selectedPageId, apiTarget)
  const pendingPlanOwnerSessionId = applicationOwnership.pendingPlan?.ownerSessionId
  const pendingPlanActionable = Boolean(
    applicationOwnership.actionablePending && applicationOwnership.state !== 'invalid_pending_owner'
  )
  const pendingPlanOwnedByCurrentSession = Boolean(
    pendingPlanActionable &&
    pendingPlanOwnerSessionId &&
    pendingPlanOwnerSessionId === currentSessionId
  )
  // ownerSessionId 缺失时不能把所有会话误判为 owner 以外的会话，否则会造成全局只读。
  const pendingPlanOwnedByOtherSession = Boolean(
    pendingPlanActionable &&
    pendingPlanOwnerSessionId &&
    pendingPlanOwnerSessionId !== currentSessionId
  )
  const invalidPendingPlanProjection = applicationOwnership.state === 'invalid_pending_owner'
  useEffect(() => {
    if (!invalidPendingPlanProjection) return
    // 无 owner 的 PendingPlan projection 只记录诊断，不升级为全应用会话锁。
    console.error(
      '[PendingPlanOwnership] invalid pending-plan projection: ownerSessionId is missing.',
      {
        applicationId: application.id,
        planningRunId: applicationOwnership.pendingPlan?.planningRunId,
        workflowRunId: applicationOwnership.pendingPlan?.workflowRunId
      }
    )
  }, [
    application.id,
    applicationOwnership.pendingPlan?.planningRunId,
    applicationOwnership.pendingPlan?.workflowRunId,
    invalidPendingPlanProjection
  ])
  const hasOwnedPendingPlan = Boolean(pendingDagExecution && pendingPlanOwnedByCurrentSession)
  const planningSessionRunActive = isApplicationPlanningPhase && planningPhaseRunning
  const planningRunLockedByOtherSession = Boolean(
    planningSessionRunActive &&
    (!existingPlanningSession || existingPlanningSession.id !== activeSessionId)
  )
  const otherSessionExecutionLocked =
    sessionExecutionLocked ||
    applicationMutationReadonly ||
    planningRunLockedByOtherSession ||
    pendingPlanOwnedByOtherSession
  // 当前可见会话只要仍有 active runtime entry，就必须保留自己的 Workflow 控制入口。
  // 该判断独立于 ownership 的 loading/conflicted 投影，避免 LockDock 覆盖停止/结束按钮。
  const currentSessionExecuting = hasActiveSessionExecution(sessionExecutions, activeSession) || restoredRunRunning
  const showSessionExecutionLock = otherSessionExecutionLocked && !currentSessionExecuting
  const phaseSessionRunActive =
    Boolean(phaseExecution) ||
    planningSessionRunActive ||
    applicationOwnership.state === 'owned' ||
    applicationOwnership.state === 'conflicted'
  const applicationOwnerSession = applicationOwnership.owner
    ? allSessions.find((session) =>
      applicationOwnership.owner?.sessionId
        ? session.id === applicationOwnership.owner.sessionId
        : applicationOwnership.owner?.threadId &&
        session.threadId === applicationOwnership.owner.threadId
    )
    : undefined
  const phaseExecutionSessionTitle =
    applicationOwnership.owner?.title ||
    applicationOwnerSession?.title ||
    (phaseExecution
      ? allSessions.find((session) => session.id === phaseExecution.identity.sessionId)?.title
      : pendingDagSession?.title || existingPlanningSession?.title)
  // 推进标记沿用实际流程归属；空闲时展示最近会话，浏览历史不会转移该标记或执行门禁。
  const advancingSessionId =
    isApplicationPlanningPhase ? (businessPlanningSessionActive ? existingPlanningSession?.id : undefined) :
    applicationOwnerSession?.id ||
    phaseExecution?.identity.sessionId ||
    pendingDagSessionId ||
    sessions[0]?.id
  const applicationOwnerStatus = applicationOwnership.owner?.status
  const phaseExecutionStatus =
    applicationOwnerStatus === 'awaiting_confirmation' || applicationOwnerStatus === 'awaiting_user'
      ? 'awaiting_user'
      : applicationOwnerStatus === 'starting'
        ? 'starting'
        : applicationOwnerStatus === 'stopping'
          ? 'stopping'
          : applicationOwnerStatus === 'running'
            ? 'running'
            : phaseExecution?.status || 'running'
  const phaseExecutionLabel = applicationOwnership.owner?.workbenchPhase
    ? WORKBENCH_PHASE_AGENTS[applicationOwnership.owner.workbenchPhase].label
    : WORKBENCH_PHASE_AGENTS[activeWorkbenchPhase].label
  // 设计稿转交和历史新建对话共用同一个归属门禁，浏览页面不能绕过当前流程。
  const sessionCreationDisabled = phaseSessionRunActive || isApplicationPlanningPhase
  const sessionCreationDisabledReason = !sessionCreationDisabled ? '' :
    pendingPlanActionable || applicationOwnerStatus === 'awaiting_confirmation' || applicationOwnerStatus === 'awaiting_user'
      ? '当前有计划或流程待确认，请先处理后再返回。'
      : applicationOwnership.state === 'conflicted'
        ? '当前流程归属存在冲突，请先处理当前流程后再返回。'
      : phaseExecutionStatus === 'stopping'
        ? '当前流程正在停止，请等待停止完成后再返回。'
        : phaseSessionRunActive
          ? '当前有流程正在进行，请等待流程结束后再返回。'
          : '当前处于规划流程，请先完成当前流程后再返回。'
  // 规划真实运行期间保留原开发输入限制；停止、待继续及文档状态不形成锁。
  const workflowInputLocked = sessionActionsLocked || workspaceBusy || pendingPlanActionable ||
    Boolean(developmentPlanningBlock && !currentSessionExecuting)
  const builtinPatch = useBuiltinPatchCard(application.workspaceRoot || '', !isApplicationPlanningPhase)
  const builtinPatchDisabled = workflowInputLocked || loading || currentGenerationLoading || endingPlan
  const builtinPatchContent = builtinPatch.card && (
    <BuiltinPatchCard card={builtinPatch.card} disabled={builtinPatchDisabled} />
  )
  /** 仅将权限补丁发往独立动作，其他调试项仍由原工作流处理。 */
  async function sendWithBuiltinPatch(
    options: WorkflowDebugOptions | undefined,
    fallback: () => Promise<void>
  ): Promise<void> {
    if (options?.enabled && options.resumeFrom === BUILTIN_AUTHORIZATION_PATCH_NODE) {
      if (!builtinPatchDisabled) await builtinPatch.execute('run_patch')
      return
    }
    await fallback()
  }
  const displayedSessionRunStates =
    planningSessionRunActive && existingPlanningSession
      ? { ...sessionRunStates, [existingPlanningSession.id]: 'running' as const }
      : sessionRunStates
  // 会话为空也是有效展示结果，不能阻止已有文件资产进入工作台。
  useEffect(() => {
    onSessionHistoryReadyChange(!loadingSessions && !sessionError, sessionError)
  }, [loadingSessions, onSessionHistoryReadyChange, sessionError])

  useEffect(() => {
    // 浏览阶段只加载最近会话；仅当前业务阶段接收新的规划事件，不把上游事件写入历史计划。
    planningSessionKeyRef.current = ''
    if (!isApplicationPlanningPhase || loadingSessions || !businessPlanningSessionActive) return
    // 技术修订已创建 PLAN 会话；入场前无节点的短暂需求视图不能额外创建 DESIGN 空会话。
    if (planningSessionPhase === 'product' && planningThreadId &&
        pendingTechnicalRevisionEntry?.threadId === planningThreadId) return
    const current = planningCurrentStateRef.current
    const canCreateForExecution =
      current?.transportState === 'running' ||
      (!restorePlanningArtifactsFromDisk && Boolean(planningThreadId))
    const session = existingPlanningSession
      ? loadSessionIdentity(existingPlanningSession.id)
      : canCreateForExecution && planningThreadId
        ? ensurePlanningSessionRef.current(planningThreadId, planningSessionPhase)
        : undefined
    if (!session) return
    let cancelled = false
    void session
      .then((identity) => {
        if (cancelled) return
        planningSessionKeyRef.current = identity.key
        const pending = pendingPlanningChunksRef.current
        pendingPlanningChunksRef.current = []
        for (const chunk of pending) injectPlanningChunk(identity.key, chunk)
        // 绑定晚于重连结果时，Canonical State 已有最终失败但流事件可能已经投递完；
        // 在当前业务阶段补接这份权威快照，不读取旧会话来决定能否重试。
        const workflow = planningSnapshotForStage(planningCurrentStateRef.current?.workflow, planningSessionPhase)
        if (workflow) injectPlanningChunk(identity.key, { workflow })
      })
      .catch((error) => {
        if (!cancelled) onSessionHistoryReadyChange(false, formatError(error, '读取阶段会话失败'))
      })
    return () => {
      cancelled = true
    }
    // 会话正文与注入方法使用现有 ref；仅阶段入口或会话身份变化时重新绑定。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    isApplicationPlanningPhase,
    loadingSessions,
    businessPlanningSessionActive,
    existingPlanningSession?.id,
    planningSessionPhase,
    planningThreadId,
    pendingTechnicalRevisionEntry?.threadId,
    restorePlanningArtifactsFromDisk,
    planningState?.transportState
  ])

  useEffect(() => {
    if (!onPlanningStreamReady) return
    // 不依赖创建计划阶段：工作台刚进入时 lifecycle 尚未加载，阶段推导可能尚未就绪，
    // 若此时不注册句柄，Runtime 最早的流式数据（"正在生成需求文档大纲…"）会被丢弃。
    // 总是注册，chunk 到达时 sessionKey 未就绪则缓存，待 ensurePlanningSession 完成后回放。
    const injectChunk = (chunk: { content?: string; workflow?: WorkflowRunPayload }): void => {
      const sessionKey = planningSessionKeyRef.current
      if (!sessionKey) {
        pendingPlanningChunksRef.current.push(chunk)
        return
      }
      injectPlanningChunkRef.current(sessionKey, chunk)
    }
    onPlanningStreamReady(injectChunk)
    return () => {
      onPlanningStreamReady(null)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onPlanningStreamReady])

  // 需求文档确认：不再自动跳过，改为展示产物确认行（放弃/确认保存），
  // 用户手动确认后流转到 UI 确认。右侧自动打开需求文档 tab 展示内容。

  const workflowIdentity = {
    runId: activeWorkflow?.runId,
    threadId: activeWorkflow?.threadId || activeSession?.threadId
  }
  const activeExecutionRecovery = useMemo(
    () => sessionStatusReady ? executionRecoveryForSession(applicationLifecycle, activeSession?.sessionId) : undefined,
    [applicationLifecycle, activeSession?.sessionId, sessionStatusReady]
  )
  // 实体数据源绑定以聊天样式呈现，并作为独立流程结束。
  const entityDesignChatActive = Boolean(
    activeDetailTarget.type === 'entity' &&
    (!activeWorkflow || String(activeWorkflow.summary.phase || '') === 'entity_source_binding')
  )
  const targetExecutionContext = activeApiEndpoint
    ? planExecutionContextForEndpoint(
      applicationLifecycle,
      activeApiEndpoint.apiContractId,
      activeApiEndpoint.endpointId,
      workflowIdentity
    )
    : activeDetailTarget.type === 'entity'
      ? entityDesignChatActive
        ? // EntitySourceBinding 不归属页面/应用级执行上下文；
        // 置空执行态可避免应用级 execution 把计划模式置为非空闲，
        // 从而抑制未设计实体与页面/接口一致的锁定引导卡片。
        { execution: undefined, dependencyLocked: false }
        : // 实体设计确认后进入构建：只按当前 Workflow 自身执行定位，
        // 不再回退到应用级 execution，避免旧执行状态污染构建阶段 UI。
        planExecutionContextForRun(applicationLifecycle, workflowIdentity)
      : planExecutionContextForPage(
        applicationLifecycle,
        activePageOption?.pageId || activePageId,
        workflowIdentity
      )
  const scopedExecution = targetExecutionContext.execution
  const acceptanceExecutionRunId = ownedAcceptanceExecution(
    applicationLifecycle,
    activeSession
  )?.runId
  const acceptancePreviewRequest = useMemo(
    () =>
      editorMode === 'frontend' &&
      activeWorkbenchPhase === 'acceptance' &&
      activeSession?.workspaceRoot === application.workspaceRoot
        ? acceptancePreviewRequestForWorkflow(
            currentWorkbenchWorkflow,
            applicationLifecycle,
            activeSession
          )
        : undefined,
    [
      editorMode,
      activeWorkbenchPhase,
      activeSession,
      application.workspaceRoot,
      currentWorkbenchWorkflow,
      applicationLifecycle
    ]
  )
  const currentAcceptancePreview =
    acceptancePreviewRequest?.key === handledAcceptancePreviewKey
      ? undefined
      : acceptancePreviewRequest
  const latestWorkflowForDisplay = resolveWorkflowForDisplay(activeWorkflow, displayedMessages)
  // 新建对话的空白草稿不归属于任何历史 Run；应用级 execution 不能重新锁住输入区。
  const detachedConversationDraft =
    !isApplicationPlanningPhase && !activeSession && activeDetailTarget.type === 'none'
  // 底部和正文共用当前 Runtime / checkpoint；旧来源 execution 不能把完成结果改回待确认。
  const displayedPlanExecutionMode =
    detachedConversationDraft || planEnded
      ? 'idle'
      : deriveDisplayedPlanExecutionMode(currentWorkbenchWorkflow, loading, stopping)
  const workspaceRoot = application.workspaceRoot || '未选择工作目录'
  // 直接用左侧已有选择划分显示范围，不增加归属查询或业务校验。
  const artifactView = artifactOutlineProps.selectedPageId ? `page:${artifactOutlineProps.selectedPageId}`
    : artifactOutlineProps.selectedApiEndpointKey ? `api:${artifactOutlineProps.selectedApiEndpointKey}`
      : artifactOutlineProps.selectedEntityId ? `entity:${artifactOutlineProps.selectedEntityId}`
        : artifactOutlineProps.selectedDocumentKey ? `document:${artifactOutlineProps.selectedDocumentKey}`
          : 'application'
  const artifactFeedback = workspaceOnLeft ? modificationArtifact(activeSession) : undefined
  const conversationTab: ConversationTab = {
    type: 'conversation', key: activeSessionId ? `conversation:${activeSessionId}` : 'conversation-draft',
    sessionId: activeSessionId,
    label: artifactFeedback && activeSession?.developmentTarget
      ? modificationTitle(activeSession.developmentTarget.label, artifactFeedback)
      : assistantConversationLabel(messages, sessions.find((session) => session.id === activeSessionId)?.title || '新会话')
  }
  const assistantScope = JSON.stringify([application.id, workspaceRoot, iterationToken])
  const assistantTabs = useAssistantTabs(assistantScope,
    workspaceOnLeft ? conversationTab : undefined, artifactView)
  /** 只在本次确认收到 Build 开始回执后关闭所属产物的调整标签，不影响调试或其他会话。 */
  const handlePageDevelopment: typeof developmentRetry.retry = (request, label, stage) => {
    const tab = request.action === 'confirm' && assistantTabs.tabs.find((item) =>
      item.type === 'page-task-plan' && item.pageId === (request.pageId ?? request.endpointId) &&
      item.apiContractId === request.apiContractId)
    const result = developmentRetry.retry(request, label, stage, tab ? () => assistantTabs.closeTab(tab.key) : undefined)
    // 调整期间即使切走再回来，两个视图也应重读同一份最新草稿。
    return request.action === 'revise' || request.action === 'regenerate'
      ? result.finally(() => setPlanRefreshKey((key) => key + 1)) : result
  }
  useModificationConversations(assistantScope, allSessions, loadingSessions, assistantTabs.openTab, assistantTabs.closeSessionTabs)
  const pageDesign = usePageDesign({
    scope: assistantScope, workspaceRoot, pages: displayedPlanningPages,
    selectedPageId: workspaceOnLeft ? artifactOutlineProps.selectedPageId : undefined,
    editing: artifactFeedback === 'ui-design' && assistantTabs.activeTab?.key === conversationTab.key,
    onModify: (pageId, label) => openPageModification(pageId, label, 'ui-design')
  })
  // 没有标签时复用工作区全宽布局，只收起显示区域，不改变原有分栏设置。
  const assistantPanelEmpty = workspaceOnLeft && assistantTabs.tabs.length === 0
  const temporaryChats = useTemporaryChats(application.workspaceRoot || '', application.id)
  const [unitTestDecisionVisible, setUnitTestDecisionVisible] = useState(false)
  const [pageModificationFocusRequest, setPageModificationFocusRequest] = useState(0)
  const pagePlanView = workspaceOnLeft && assistantTabs.activeTab?.type === 'page-task-plan'
    ? assistantTabs.activeTab : undefined
  const workflowPlanView = workspaceOnLeft && assistantTabs.activeTab?.type === 'workflow-plan'
    ? assistantTabs.activeTab : undefined
  const assistantTool = workspaceOnLeft && (assistantTabs.activeTab?.type === 'field-mapping' ||
    assistantTabs.activeTab?.type === 'internal-api-debug') ? assistantTabs.activeTab : undefined
  // 服务运行状态的原订阅只跟随可见调试工具，隐藏页签不持续拉取日志。
  useLayoutEffect(() => {
    setAssistantDebugVisible(Boolean(internalDebugAllowed && assistantTool?.type === 'internal-api-debug' && rightPanelLayout !== 'full'))
  }, [internalDebugAllowed, assistantTool?.type, rightPanelLayout])
  /** 调试沿右侧原标签栏打开，完整接口定位仍交给原调试组件。 */
  const openInternalDebugTab = useCallback((optionKey?: string): void => {
    const selectionRequest = optionKey ? { scope: internalDebugSelectionScope, optionKey, requestKey: crypto.randomUUID() } : undefined
    if (workspaceOnLeft) {
      assistantTabs.openTab({ type: 'internal-api-debug', key: 'internal-api-debug', label: '接口调试', selectionRequest })
      setRightPanelLayout('split')
    } else {
      setRightPanel({ type: 'internal-api-debug', selectionRequest })
      ensureRightPanelVisible()
    }
  }, [workspaceOnLeft, assistantTabs.openTab, internalDebugSelectionScope, setRightPanelLayout, setRightPanel, ensureRightPanelVisible])
  /** 每个产物复用一个字段映射标签，切换目标仍由常驻映射组件缓存各接口草稿。 */
  const openFieldMappingTab = useCallback((target?: ApiDesignConfigTarget, gateWorkflow?: WorkflowRunPayload): void => {
    setApiDesignConfigTarget(target)
    setApiDesignConfigGateWorkflow(gateWorkflow)
    assistantTabs.openTab({ type: 'field-mapping', key: 'field-mapping', label: '字段映射', target, gateWorkflow })
    setRightPanelLayout('split')
  }, [assistantTabs.openTab, setRightPanelLayout])
  /** 仅“AI调整任务”打开右侧对话，保留左侧当前草稿。 */
  const openPageTaskPlan = useCallback((pageId: string, label: string): void => {
    assistantTabs.openTab({ type: 'page-task-plan', key: `page-task-plan:${pageId}`,
      pageId, pageLabel: label, label: `AI调整任务 · ${label}` }, `page:${pageId}`)
    setRightPanelLayout('split')
  }, [assistantTabs.openTab, setRightPanelLayout])
  /** 接口调整对话与页面共用入口，按完整分组身份隔离。 */
  const openEndpointTaskPlan = (target: { apiContractId: string; endpointId: string }, label: string): void => {
    assistantTabs.openTab({ type: 'page-task-plan', key: `endpoint-task-plan:${target.apiContractId}:${target.endpointId}`,
      pageId: target.endpointId, apiContractId: target.apiContractId, pageLabel: label, label: `AI调整任务 · ${label}` },
    `api:${target.apiContractId}:${target.endpointId}`)
    setRightPanelLayout('split')
  }
  const activePageTitle =
    activePageOption?.label || application.defaultPage || application.pages?.[0] || '页面'
  const activePage = useMemo(
    () => findPageMenuItem(application.menus?.items || [], activePageTitle),
    [activePageTitle, application.menus?.items]
  )
  const activeApiEndpointOption = useMemo(() => {
    if (!activeApiEndpoint) return undefined
    for (const contract of developmentPlanningApiContracts) {
      for (const [endpointIndex, endpoint] of contract.endpoints.entries()) {
        const endpointId = endpoint.id || String(endpointIndex + 1)
        const apiContractId = endpoint.apiContractId || contract.id
        const endpointKey = `${apiContractId}:${endpointId}`
        if (
          endpointKey === activeApiEndpoint.endpointKey ||
          (apiContractId === activeApiEndpoint.apiContractId &&
            endpointId === activeApiEndpoint.endpointId)
        ) {
          return { contract, endpoint, endpointId, endpointKey, apiContractId }
        }
      }
    }
    return undefined
  }, [activeApiEndpoint, developmentPlanningApiContracts])
  const activeEntityOption = useMemo(() => {
    if (activeDetailTarget.type !== 'entity') return undefined
    return (
      developmentPlanningEntities.find((entity) => entity.id === activeDetailTarget.entityId) || {
        id: activeDetailTarget.entityId,
        label: activeDetailTarget.label,
        purpose: '',
        dataSourceType: '',
        designed: false,
        hasDetailPlan: false
      }
    )
  }, [activeDetailTarget, developmentPlanningEntities])
  // 旧映射关联的整份技术规划可能已经更新。只核对用户选中的接口，不批量请求其他映射。
  const waitingMapping = activeApiEndpointOption?.endpoint.detailPlanStatus === 'awaiting_check'
    && activeApiEndpointOption.endpoint.changeStatus !== 'deleted' ? activeApiEndpointOption : undefined
  const checkedMapping = useEndpointDesignDetail(application.workspaceRoot, waitingMapping, apiDesignRefreshKey)
  const checked = waitingMapping && !checkedMapping.loading && !checkedMapping.error &&
    checkedMapping.detail?.apiContractId === waitingMapping.apiContractId &&
    checkedMapping.detail.endpointId === waitingMapping.endpointId ? checkedMapping.detail : undefined
  const mappingAwaitingCheck = waitingMapping && !checked
  const mappingConfigured = checked?.designed ?? Boolean(
    activeApiEndpointOption?.endpoint.designed || activeApiEndpointOption?.endpoint.hasDetailPlan)
  const activeHeaderTarget =
    activeDetailTarget.type === 'entity'
      ? {
          type: 'entity' as const,
          title: activeDetailTarget.label,
          path: activeDetailTarget.entityId,
          description:
            activeEntityOption?.purpose || activeDetailTarget.label || '当前实体详细设计',
          keyFeatures: [
            `实体 ID：${activeDetailTarget.entityId}`,
            activeEntityOption?.designed || activeEntityOption?.hasDetailPlan
              ? '状态：已设计'
              : '状态：待设计'
          ]
        }
      : activeApiEndpoint
        ? {
            type: 'api' as const,
            title: activeApiEndpointOption?.endpoint.name || activeApiEndpoint.label,
            path:
              activeApiEndpointOption?.endpoint.path ||
              activeApiEndpoint.label.replace(/^[A-Z]+\s+/, ''),
            description:
              activeApiEndpointOption?.endpoint.summary ||
              `接口来自 ${activeApiEndpointOption?.contract.label || activeApiEndpoint.apiContractId}`,
            keyFeatures: [
              `Method：${activeApiEndpointOption?.endpoint.method || activeApiEndpoint.label.split(' ')[0] || 'API'}`,
              `Contract：${activeApiEndpointOption?.contract.label || activeApiEndpoint.apiContractId}`,
              mappingAwaitingCheck ? '状态：映射待检测' : mappingConfigured
                ? '状态：已设计'
                : '状态：待设计'
            ]
          }
        : {
          type: 'page' as const,
          title: activePageTitle,
          path: activePageOption?.path || activePage?.path || '/',
          description:
            activePageOption?.purpose ||
            activePage?.purpose ||
            application.senario ||
            '当前应用页面',
          keyFeatures: activePage?.keyFeatures || []
        }
  const activeHeaderStatus = pageContextStatus(
    activeDetailTarget.type === 'entity'
      ? Boolean(activeEntityOption?.designed || activeEntityOption?.hasDetailPlan)
      : activeApiEndpoint
        ? mappingConfigured
        : Boolean(activePageOption?.designed || activePageOption?.hasDetailPlan),
    activeDetailTarget.type === 'entity'
      ? []
      : activeApiEndpoint
        ? []
        : activePage?.developmentTasks || [],
    displayedPlanExecutionMode,
    activeHeaderTarget.type,
    activeDetailTarget.type === 'entity'
      ? undefined
      : activeApiEndpoint
        ? undefined
        : activePageOption?.taskSummary,
    mappingAwaitingCheck
  )
  // 正式修订失败必须同时看到 lifecycle 失败态和 V2 Attempt 的 retryable 投影，才能提供安全重试。
  const templateReconcileRetryable = isTemplateReconcileRetryable(
    (latestWorkflowForDisplay?.summary?.templatePreparation ||
      latestWorkflowForDisplay?.state?.templatePreparation ||
      latestWorkflowForDisplay?.state?.templatePreparation) as
    | WorkflowTemplatePreparation
    | undefined
  )
  const currentStageSessionTargetKey = workflowDetailTargetKey(latestWorkflowForDisplay)
  const stageOutputContextAligned = activeTargetKey
    ? currentStageSessionTargetKey === activeTargetKey
    : !currentStageSessionTargetKey
  const stageOutputMessages = useMemo(
    () =>
      hasOwnedPendingPlan
        ? pendingDagSessionMessages
        : pendingDagExecution
          ? []
          : stageOutputContextAligned
            ? displayedMessages
            : [],
    [
      pendingDagExecution,
      hasOwnedPendingPlan,
      pendingDagSessionMessages,
      stageOutputContextAligned,
      displayedMessages
    ]
  )
  const stageOutputWorkflow = hasOwnedPendingPlan
    ? pendingDagWorkflow
    : !pendingDagExecution && stageOutputContextAligned
      ? latestWorkflowForDisplay
      : undefined
  const currentDagSnapshot = useMemo(
    () => latestDagGenerationSnapshot(stageOutputMessages, applicationLifecycle),
    [applicationLifecycle, stageOutputMessages]
  )
  const dagConfirmationPlan = useMemo(
    () => (hasOwnedPendingPlan ? currentDagConfirmationPlan(stageOutputWorkflow) : undefined),
    [hasOwnedPendingPlan, stageOutputWorkflow]
  )
  const dagConfirmationTargetReview = useMemo(
    () =>
      hasOwnedPendingPlan ? currentDagConfirmationTargetReview(stageOutputWorkflow) : undefined,
    [hasOwnedPendingPlan, stageOutputWorkflow]
  )
  const dagConfirmationIdentity = hasOwnedPendingPlan
    ? currentDagConfirmationDraftIdentity(stageOutputWorkflow)
    : undefined
  const dagConfirmationIdentityKey = pendingDagPlanIdentityKey(dagConfirmationIdentity)
  const dagConfirmationHasIdentity = Boolean(dagConfirmationIdentityKey)
  const [dagConfirmationSubmissionError, setDagConfirmationSubmissionError] = useState('')
  useEffect(() => {
    setDagConfirmationSubmissionError('')
  }, [pendingDagExecution?.runId])
  const dagConfirmationErrors = useMemo(
    () =>
      hasOwnedPendingPlan
        ? [
          ...currentDagConfirmationErrors(stageOutputWorkflow),
          ...(!dagConfirmationHasIdentity
            ? ['当前待确认计划的确认信息不完整，请刷新后重试。']
            : []),
          ...(dagConfirmationSubmissionError ? [dagConfirmationSubmissionError] : [])
        ]
        : [],
    [
      dagConfirmationHasIdentity,
      dagConfirmationSubmissionError,
      hasOwnedPendingPlan,
      stageOutputWorkflow
    ]
  )
  const dagPendingPlanCompletion: DagPendingPlanCompletion | undefined = hasOwnedPendingPlan
    ? {
        planningRunId: dagConfirmationIdentity?.planningRunId,
        summary: dagGenerationCompletionSummary(
          currentDagSnapshot,
          dagConfirmationIdentity?.planningRunId
        )
      }
    : undefined
  const stageOutputSessionKey =
    hasOwnedPendingPlan && pendingDagExecution
      ? `${application.id}:pending-dag:${currentSessionId}:${dagConfirmationIdentityKey || pendingDagExecution.runId}`
      : `${application.id}:${activeTargetKey || 'free-chat'}:${activeSession?.key || draftKey}`
  const stageOutputMatchesSession =
    rightPanel?.type === 'stage-output' && rightPanel.sessionKey === stageOutputSessionKey
  const pendingDagGuidanceStorage = useMemo(() => browserPendingDagGuidanceStorage(), [])
  const dagGuidanceStorageKey = pendingDagGuidanceStorageKey(application.id, currentSessionId)
  const scopedPendingDagGuidanceKey =
    dagGuidanceStorageKey && dagConfirmationIdentityKey
      ? `${dagGuidanceStorageKey}:${dagConfirmationIdentityKey}`
      : ''
  const lastAutoGuidedPendingDagKeyRef = useRef('')
  const [pendingDagAttentionKey, setPendingDagAttentionKey] = useState('')

  /** 记录用户已主动选择右侧内容，避免待确认状态刚就绪时再抢回 Tab。 */
  const markPendingDagPlanGuided = useCallback((): void => {
    if (!dagConfirmationIdentityKey || !scopedPendingDagGuidanceKey) return
    lastAutoGuidedPendingDagKeyRef.current = scopedPendingDagGuidanceKey
    recordPendingDagPlanAutoGuided(
      pendingDagGuidanceStorage,
      dagGuidanceStorageKey,
      dagConfirmationIdentityKey
    )
  }, [
    dagConfirmationIdentityKey,
    dagGuidanceStorageKey,
    pendingDagGuidanceStorage,
    scopedPendingDagGuidanceKey
  ])

  /** 左侧按钮每次都可主动返回确认视图，且不会重置已打开确认卡的阅读位置。 */
  const handleOpenPendingDagConfirmation = useCallback((): void => {
    if (workspaceOnLeft && pendingDagExecution?.scope === 'page') {
      const page = displayedPlanningPages.find((item) => item.pageId === pendingDagExecution.targetId)
      if (page) {
        artifactOutlineProps.onPageSelect(page)
        return
      }
    }
    if (workspaceOnLeft && hasOwnedPendingPlan) {
      assistantTabs.openTab({ type: 'workflow-plan', key: `workflow-plan:${stageOutputSessionKey}`,
        label: '待确认任务', sessionKey: stageOutputSessionKey })
      setRightPanelLayout('split')
      return
    }
    const navigation = pendingDagManualNavigationDecision(
      hasOwnedPendingPlan,
      rightPanel?.type === 'stage-output' &&
        rightPanel.sessionKey === stageOutputSessionKey &&
        rightPanel.view === 'confirmation'
    )
    if (navigation === 'unavailable') return
    markPendingDagPlanGuided()
    ensureRightPanelVisible()
    if (navigation === 'already-showing') {
      return
    }
    setRightPanel({
      type: 'stage-output',
      sessionKey: stageOutputSessionKey,
      view: 'confirmation'
    })
  }, [
    workspaceOnLeft,
    pendingDagExecution?.scope,
    pendingDagExecution?.targetId,
    displayedPlanningPages,
    artifactOutlineProps.onPageSelect,
    assistantTabs.openTab,
    setRightPanelLayout,
    ensureRightPanelVisible,
    hasOwnedPendingPlan,
    markPendingDagPlanGuided,
    rightPanel,
    setRightPanel,
    stageOutputSessionKey
  ])

  // Tab 高亮只维持短暂的一次过渡；系统减少动态效果时由样式直接关闭动画。
  useEffect(() => {
    if (!pendingDagAttentionKey) return undefined
    const timeout = window.setTimeout(() => setPendingDagAttentionKey(''), 1400)
    return () => window.clearTimeout(timeout)
  }, [pendingDagAttentionKey])

  // PendingPlan 被消费后在绘制前回退右侧内容，避免 Tab 已移除但面板短暂空白。
  useLayoutEffect(() => {
    if (isApplicationPlanningPhase || hasOwnedPendingPlan || rightPanel?.type !== 'stage-output') {
      return
    }
    setRightPanel({ type: 'outline' })
  }, [hasOwnedPendingPlan, isApplicationPlanningPhase, rightPanel, setRightPanel])

  // 只对新的、身份完整的 PendingPlan 自动导航一次；确认 Tab 后续由用户自行控制。
  useEffect(() => {
    if (isApplicationPlanningPhase) return
    if (pendingDagExecution && hasOwnedPendingPlan) {
      if (!dagConfirmationIdentityKey || !dagGuidanceStorageKey || !scopedPendingDagGuidanceKey) {
        return
      }
      if (workspaceOnLeft ||
          (rightPanel?.type === 'outline' && artifactOutlineProps.selectedPageId)) {
        // 开发概览直接审阅任务，生成结束不打开调整对话。
        lastAutoGuidedPendingDagKeyRef.current = scopedPendingDagGuidanceKey
        return
      }
      const alreadyGuided =
        wasPendingDagPlanAutoGuided(
          pendingDagGuidanceStorage,
          dagGuidanceStorageKey,
          dagConfirmationIdentityKey
        ) || lastAutoGuidedPendingDagKeyRef.current === scopedPendingDagGuidanceKey
      if (alreadyGuided) {
        lastAutoGuidedPendingDagKeyRef.current = scopedPendingDagGuidanceKey
        // 同一 Tab 已被用户打开时只修正身份和视图，不打断用户切到的其他面板。
        if (
          rightPanel?.type === 'stage-output' &&
          (rightPanel.sessionKey !== stageOutputSessionKey || rightPanel.view !== 'confirmation')
        ) {
          setRightPanel({
            type: 'stage-output',
            sessionKey: stageOutputSessionKey,
            view: 'confirmation'
          })
        }
        return
      }
      if (
        !shouldAutoGuidePendingDagPlan(
          scopedPendingDagGuidanceKey,
          lastAutoGuidedPendingDagKeyRef.current
        )
      ) {
        return
      }
      lastAutoGuidedPendingDagKeyRef.current = scopedPendingDagGuidanceKey
      recordPendingDagPlanAutoGuided(
        pendingDagGuidanceStorage,
        dagGuidanceStorageKey,
        dagConfirmationIdentityKey
      )
      setPendingDagAttentionKey(scopedPendingDagGuidanceKey)
      ensureRightPanelVisible()
      if (
        rightPanel?.type === 'stage-output' &&
        rightPanel.sessionKey === stageOutputSessionKey &&
        rightPanel.view === 'confirmation'
      ) {
        return
      }
      setRightPanel({
        type: 'stage-output',
        sessionKey: stageOutputSessionKey,
        view: 'confirmation'
      })
      return
    }
  }, [
    dagConfirmationIdentityKey,
    workspaceOnLeft,
    pendingDagExecution?.scope,
    artifactOutlineProps.selectedPageId,
    dagGuidanceStorageKey,
    ensureRightPanelVisible,
    hasOwnedPendingPlan,
    isApplicationPlanningPhase,
    pendingDagExecution,
    pendingDagGuidanceStorage,
    rightPanel,
    scopedPendingDagGuidanceKey,
    setRightPanel,
    stageOutputSessionKey
  ])
  const activeWorkflowPhase = String(
    activeWorkflow?.summary?.phase ||
    activeWorkflow?.state?.phase ||
    activeWorkflow?.state?.phase ||
    ''
  )
  const {
    available: testReportAvailable,
    content: testReportContent,
    error: testReportError,
    loading: testReportLoading,
    path: testReportPath
  } = useTestReportPanel({
    activeWorkflowPhase,
    applicationId: application.id,
    isApplicationPlanningPhase,
    reportPhaseActive: activeWorkbenchPhase === 'test',
    ensureRightPanelVisible,
    rightPanel,
    rightPanelOpen: rightPanelLayout !== 'hidden',
    setRightPanel,
    workflow: latestWorkflowForDisplay,
    workspaceRoot: application.workspaceRoot
  })
  const {
    available: reviewReportAvailable,
    content: reviewReportContent,
    error: reviewReportError,
    loading: reviewReportLoading,
    path: reviewReportPath
  } = useCodeReviewReportPanel({
    activeWorkflowPhase,
    applicationId: application.id,
    isApplicationPlanningPhase,
    reportPhaseActive: activeWorkbenchPhase === 'review',
    rightPanel,
    rightPanelOpen: rightPanelLayout !== 'hidden',
    setRightPanel,
    workflow: latestWorkflowForDisplay,
    workspaceRoot: application.workspaceRoot
  })
  const codeDiffPanel = codeDiffPanelForSession(rightPanel, activeWorkbenchPhase, draftKey)
  const workspaceTabs: WorkspaceTab[] = isDesignPhase
    ? (designDocs || []).map((doc) => ({
        key: doc.key,
        label: doc.title,
        // 当前阶段的文档即使尚未落盘也允许切回，内容区继续展示对应 loading。
        available: doc.available || doc.key === generatingDesignDocKey
      }))
    : [
        { key: 'outline', label: '应用产物', available: true },
        // 开发阶段的调试与映射只在右侧标签打开，不重复放在左侧工作区顶部。
        ...(internalDebugAllowed && !workspaceOnLeft ? [{ key: 'internal-api-debug' as const, label: '接口调试', available: true }] : []),
        { key: 'preview', label: '页面预览', available: Boolean(application.workspaceRoot) },
        { key: 'source', label: '代码', available: Boolean(application.workspaceRoot) },
        ...(!isFrontendOnly && !workspaceOnLeft && !isTechnicalPlanningPhase ? [{ key: 'field-mapping' as const, label: '字段映射', available: Boolean(application.workspaceRoot) }] : []),
        ...(shouldRenderPendingDagConfirmationTab(hasOwnedPendingPlan) && !workspaceOnLeft
          ? [
              {
                key: 'stage-output' as const,
                label: '待确认任务',
                available: true,
                pending: true,
                attention: Boolean(
                  scopedPendingDagGuidanceKey &&
                    pendingDagAttentionKey === scopedPendingDagGuidanceKey
                )
              }
            ]
          : [])
      ]
  // 开发阶段（非计划阶段）的兜底落在「开发产物」上，避免失效 Tab 留下空白内容区。
  const activeWorkspaceTab: WorkspaceTabKey = isDesignPhase
    ? activeDesignDocKey ||
      designDocs?.find((doc) => doc.available)?.key ||
      designDocs?.[0]?.key ||
      'requirement-spec'
    : rightPanel?.type === 'internal-api-debug' && internalDebugAllowed
      ? 'internal-api-debug'
      : rightPanel?.type === 'field-mapping'
        ? 'field-mapping'
        : rightPanel?.type === 'preview'
          ? 'preview'
          : rightPanel?.type === 'source'
            ? 'source'
            : rightPanel?.type === 'stage-output' && hasOwnedPendingPlan
              ? 'stage-output'
              : 'outline'
  const openWorkspaceTab = useCallback(
    (key: WorkspaceTabKey) => {
      if (isDesignPhase) {
        // 已生成文档与当前生成中的文档均可切回；其他未开始的文档保持禁用。
        const target = designDocs?.find((doc) => doc.key === key)
        if (!target || (!target.available && target.key !== generatingDesignDocKey)) return
        setRightPanel({ type: 'doc', docKey: key as WorkspaceDocKey })
      } else if (key === 'field-mapping') {
        setRightPanel({ type: 'field-mapping' })
      } else if (key === 'outline') {
        setRightPanel({ type: 'outline' })
      } else if (key === 'internal-api-debug' && internalDebugAllowed) {
        setRightPanel({ type: 'internal-api-debug' })
      } else if (key === 'preview') {
        if (acceptancePreviewRequest) setHandledAcceptancePreviewKey(acceptancePreviewRequest.key)
        setRightPanel({ type: 'preview' })
      } else if (key === 'source') {
        setRightPanel({ type: 'source' })
      }
    },
    [
      acceptancePreviewRequest,
      designDocs,
      generatingDesignDocKey,
      internalDebugAllowed,
      isDesignPhase,
      setRightPanel
    ]
  )

  // 离开开发会话后退出旧差异，避免切回分栏时重新出现其他会话的文件。
  useEffect(() => {
    if (isApplicationPlanningPhase || rightPanel?.type !== 'diff' || codeDiffPanel) return
    if (reviewReportAvailable) {
      setRightPanel({ type: 'review-report' })
      return
    }
    setRightPanel(testReportAvailable ? { type: 'test-report' } : { type: 'outline' })
  }, [
    codeDiffPanel,
    isApplicationPlanningPhase,
    reviewReportAvailable,
    rightPanel,
    setRightPanel,
    testReportAvailable
  ])
  const displayedWorkspaceTabs: WorkspaceTab[] = isApplicationPlanningPhase
    ? workspaceTabs
    : activeWorkbenchPhase === 'test'
      ? [{ key: 'test-report', label: '测试报告', available: true }]
      : activeWorkbenchPhase === 'review'
        ? [{ key: 'review-report', label: '审查报告', available: true }]
        : workspaceTabs
  const displayedWorkspaceTab: WorkspaceTabKey =
    !isApplicationPlanningPhase && rightPanel?.type === 'test-report'
      ? 'test-report'
      : !isApplicationPlanningPhase && rightPanel?.type === 'review-report'
        ? 'review-report'
        : activeWorkspaceTab
  /** 在开发阶段处理阶段产物及测试/审查报告 tab，其余 tab 继续复用既有切换逻辑。 */
  const openDisplayedWorkspaceTab = useCallback(
    (key: WorkspaceTabKey): void => {
      if (!isApplicationPlanningPhase && hasOwnedPendingPlan) markPendingDagPlanGuided()
      if (workspaceOnLeft && key === 'internal-api-debug') {
        openInternalDebugTab(apiTarget ? JSON.stringify([apiTarget.apiContractId, apiTarget.endpointId]) : undefined)
        return
      }
      if (workspaceOnLeft && key === 'field-mapping') {
        openFieldMappingTab(apiTarget || apiDesignConfigTarget)
        return
      }
      if (key === 'stage-output' && !isApplicationPlanningPhase) {
        handleOpenPendingDagConfirmation()
        return
      }
      if (key === 'test-report' && !isApplicationPlanningPhase) {
        if (testReportAvailable) setRightPanel({ type: 'test-report' })
        return
      }
      if (key === 'review-report' && !isApplicationPlanningPhase) {
        if (reviewReportAvailable) setRightPanel({ type: 'review-report' })
        return
      }
      openWorkspaceTab(key)
    },
    [
      handleOpenPendingDagConfirmation,
      workspaceOnLeft, openInternalDebugTab, openFieldMappingTab, apiTarget, apiDesignConfigTarget,
      hasOwnedPendingPlan,
      isApplicationPlanningPhase,
      markPendingDagPlanGuided,
      openWorkspaceTab,
      reviewReportAvailable,
      setRightPanel,
      testReportAvailable
    ]
  )
  const conversationActive = conversationRunning || isConversationWorkflow(latestWorkflowForDisplay)
  // 确认卡和继续入口均读取当前规划现场，聊天历史不裁决恢复展示。
  const pendingRevisionStart = isApplicationPlanningPhase
    ? pendingFormalRevisionStart(currentPlanningWorkflow, activeSession) : undefined
  const pendingRevisionStartError = pendingRevisionStart && planningState?.transportState !== 'running' &&
    planningState?.transportState !== 'reconciling'
    ? '正式修改尚未启动，请重试提交已确认的修改要求。' : undefined
  const sessionPlanningFailureState = planningFailureStateForSession({
    state: planningState,
    session: activeSession,
    currentPhase: activeWorkbenchPhase,
    executionPhase: derivedWorkbenchPhase
  })
  const planningError = sessionPlanningFailureState?.error
  // 生成校验失败仍保留原生重试门，但展示只归当前会话的底部错误入口。
  const technicalFailureWorkflow = sessionPlanningFailureState?.transportState !== 'running' &&
    isTechnicalPlanGenerationFailure(sessionPlanningFailureState?.workflow)
    ? sessionPlanningFailureState?.workflow : undefined
  const technicalPlanningError = technicalPlanGenerationFailureMessage(technicalFailureWorkflow)
  // 网络连接独立于业务 Run 归属：确认尚未到达服务端时，不能被旧恢复源过滤成健康。
  const planningConnection = planningConnectionForSession({
    state: planningState,
    session: activeSession,
    sessionWorkflow: resolveWorkflowForDisplay(undefined, displayedMessages),
    currentPhase: activeWorkbenchPhase,
    executionPhase: derivedWorkbenchPhase
  })
  const workflowConnection = isApplicationPlanningPhase
    ? planningConnection || initialConnectionState(true)
    : (templateGenerationRecoverable || templateReconcileRetryable) && planningState
      ? planningState.connection
      : connectionState
  const acceptanceRuntime = previewRuntime.control.snapshot?.runtime
  const acceptanceLaunchError =
    displayedPlanExecutionMode === 'awaiting_acceptance' &&
    currentAcceptancePreview &&
    acceptanceRuntime?.attemptId === currentAcceptancePreview.attemptId &&
    acceptanceRuntime.status === 'failed'
      ? acceptanceRuntime.frontend.message ||
        acceptanceRuntime.backend.message ||
        '验收预览服务未就绪，请重试。'
      : undefined
  const previewFallbackError = previewRuntime.control.busy ? undefined
    : previewRuntime.control.error ||
      acceptanceLaunchError ||
      ((previewRuntime.repairState?.interrupted && acceptanceRuntime?.status !== 'running') ||
      previewRuntime.repairState?.status === 'failed'
        ? previewRuntime.repairState.message
        : undefined)
  const previewConnectionUnavailable = previewRuntime.connection.status === 'unavailable'
  // 二次修改断线走原 Workbench 对账与恢复；预览订阅断线不能抢走它的重试入口。
  const conversationNeedsRecovery = conversationUsesWorkflowRecovery({
    conversationActive, workflowConnectionStatus: workflowConnection.status,
    previewConnectionUnavailable, hasRecovery: Boolean(activeExecutionRecovery), hasError: Boolean(error)
  })
  // 规划已有当前失败或恢复入口时，模板启动留下的预览错误不能抢走规划续接重试。
  const planningNeedsRecovery =
    isApplicationPlanningPhase &&
    Boolean(
      planningError ||
        technicalPlanningError ||
        sessionPlanningFailureState?.recoveryActionError ||
        sessionPlanningFailureState?.syncError ||
        applicationPlanningRecoveryIncident(sessionPlanningFailureState)
    )
  const currentPreviewRetry =
    !conversationNeedsRecovery &&
    !pendingRevisionStart &&
    !planningNeedsRecovery &&
    (previewConnectionUnavailable ||
      (previewFallbackError && workflowConnection.status === 'healthy'))
      ? () => {
          void previewRuntime.retry()
        }
      : undefined
  const activeConnectionState = prioritizedConnection(workflowConnection, previewRuntime.connection)
  const planningReconnectRef = useRef<{ scope: string; status: string }>()
  const reconcilePlanningRef = useRef(onReconcilePlanning)
  reconcilePlanningRef.current = onReconcilePlanning
  useEffect(() => {
    const scope = `${workspaceRoot}:${planningThreadId}`
    const previous = planningReconnectRef.current
    planningReconnectRef.current = { scope, status: activeConnectionState.status }
    // 兜底连接可能来自预览订阅；健康重连只证明可达，需再读规划生成池的权威中断投影。
    // 只针对同工作区/规划线程的一次重连，复用现有 single-flight AG-UI Get，绝不自动重试节点。
    if (isApplicationPlanningPhase && planningThreadId && previous?.scope === scope &&
      previous.status === 'unavailable' && activeConnectionState.status === 'healthy' &&
      planningState?.transportState === 'idle') reconcilePlanningRef.current?.()
  }, [workspaceRoot, planningThreadId, isApplicationPlanningPhase, activeConnectionState.status, planningState?.transportState])
  // 模板失败和中断由对话内专用卡片承载，规划状态里的同一错误不再重复弹全局通知。
  const templateRecoveryInline = templateGenerationRecoverable || templateReconcileRetryable
  // 新一轮工作台执行已经开始时，旧失败投影只能留在历史记录，不能继续占用当前控制面。
  const workbenchExecutionInProgress = workbenchRecoveryCoveredByExecution({
    isApplicationPlanningPhase,
    recoveryRunning,
    loading,
    planExecutionMode: displayedPlanExecutionMode
  })
  // End 成功后立即隐藏旧 Recovery；Backend lifecycle 投影更新前也不能再点旧重试。
  const endedWorkbenchRecovery = !isApplicationPlanningPhase && planEnded
  // 规划读取失败属于工作区同步，不依赖当前历史会话的 Run，也不能伪装成连接错误。
  const planningStateReadError = isApplicationPlanningPhase ? planningState?.syncError : undefined
  const recoveryProjectionError =
    lifecycleSyncError || planningStateReadError || (activeConnectionState.status === 'healthy' && sessionStatusError) || (isApplicationPlanningPhase && planningState?.checkpointMissing
      ? undefined
      : executionRecoveryReadError(applicationLifecycle))
  // 恢复投影失败只重新读取该投影，不误派发到另一个独立节点或执行旧动作。
  const retryRecoveryProjection = recoveryProjectionError
    ? () => {
        if (planningStateReadError) {
          if (planningState?.transportState !== 'reconciling') onReconcilePlanning?.()
          return
        }
        if (recoveryProjectionSyncing) return
        setRecoveryProjectionSyncing(true)
        void refreshExecutionRecoveryLifecycle().finally(() => setRecoveryProjectionSyncing(false))
      }
    : undefined
  const currentRecoveryIncident =
    Boolean(pendingRevisionStart) || Boolean(recoveryProjectionError) ||
    workbenchExecutionInProgress ||
    endedWorkbenchRecovery ||
    Boolean(workflowCodeReviewRetry(activeWorkflow)) ||
    templateRecoveryInline ||
    Boolean(currentPreviewRetry)
      ? undefined
      : isApplicationPlanningPhase
        ? applicationPlanningRecoveryIncident(sessionPlanningFailureState)
        : workbenchRecoveryIncident(activeExecutionRecovery, latestWorkflowForDisplay)
  const globalFallbackError =
    pendingRevisionStartError || recoveryProjectionError ||
    technicalPlanningError ||
    (!planningNeedsRecovery && !conversationNeedsRecovery ? previewFallbackError : undefined) ||
    (!templateRecoveryInline && !workbenchExecutionInProgress && !endedWorkbenchRecovery
      ? isApplicationPlanningPhase
        ? sessionPlanningFailureState?.syncError ||
          planningError ||
          sessionPlanningFailureState?.recoveryActionError ||
          planningConversationFallbackFailure(messages, sessionPlanningFailureState)
        : error ||
          (previewRuntime.repairSession ? undefined : latestConversationFailure(messages))
      : undefined)
  const globalFallback = globalFallbackState({
    connectionStatus: activeConnectionState.status,
    hasRecoveryIncident: Boolean(currentRecoveryIncident),
    recoveryEnded: endedWorkbenchRecovery,
    recoveryError:
      (isApplicationPlanningPhase && planningState?.checkpointMissing) ||
      workbenchExecutionInProgress ||
      templateRecoveryInline ||
      Boolean(currentPreviewRetry)
        ? undefined
        : buildFailureMessageForDisplay(recoveryError, latestWorkflowForDisplay),
    globalFallbackError: buildFailureMessageForDisplay(globalFallbackError, latestWorkflowForDisplay)
  })
  const globalFallbackScopeDenied = isDirectModificationScopeDenied(
    latestWorkflowForDisplay,
    globalFallback.error
  )
  const authorizationRecoveryOwner = !isApplicationPlanningPhase &&
    activeConnectionState.status === 'healthy' && !recoveryProjectionError &&
    !pendingRevisionStart && !currentPreviewRetry && !templateRecoveryInline &&
    !revisionHandoffFailure && !previewFallbackError &&
    !pendingRevisionStartError && (currentRecoveryIncident || globalFallback.error)
    ? authorizationBootstrapRecoveryOwner({ candidate: activeExecutionRecovery,
        workflow: latestWorkflowForDisplay, incident: currentRecoveryIncident, messages: displayedMessages })
    : undefined
  const authorizationRecoveryNotice = authorizationRecoveryOwner ? {
    ...authorizationRecoveryOwner,
    notice: currentRecoveryIncident ? <RecoverySurface
      inlineAuthorizationBootstrap isApplicationPlanningPhase={false}
      activeExecutionRecovery={activeExecutionRecovery} currentWorkflow={latestWorkflowForDisplay}
      onExecuteRecoveryAction={(candidate) => { void handleExecuteRecoveryAction(candidate) }}
      onRetryCurrentRecovery={() => { void retryCurrentRecovery() }}
      recoveryError={recoveryError} recoveryRunning={recoveryRunning}
    /> : <AuthorizationBootstrapRetryNotice message={globalFallback.error}
      onRetry={() => { void retryCurrentRecovery() }} retrying={recoveryRunning} />
  } : undefined
  const builtinAuthorizationActions = !isApplicationPlanningPhase && activeWorkflow &&
    activeWorkflow.runId === latestWorkflowForDisplay?.runId
    ? {
        runId: activeWorkflow.runId,
        threadId: activeWorkflow.threadId,
        continueDisabled: loading || workspaceBusy || workbenchExecutionInProgress ||
          activeConnectionState.status !== 'healthy'
      }
    : undefined
  // 无当前执行所属会话时，不把共享规划、预览或投影错误转交给其他会话和阶段。
  const showGlobalFallback =
    !authorizationRecoveryNotice && globalFallback.visible && (activeConnectionState.status !== 'healthy' ||
      !isApplicationPlanningPhase || Boolean(recoveryProjectionError) || Boolean(pendingRevisionStartError) || Boolean(sessionPlanningFailureState))
  const revisionHandoffErrorVisible = Boolean(revisionHandoffFailure &&
    revisionContinuationRecoveryVisible(
      revisionHandoffFailure.handoff.continuation, activeSession?.threadId,
      undefined))
  // 所有能明确归属会话的失败恢复都留在原聊天区；共享连接和工作区读取故障才弹全局提示。
  const sessionRecoveryInline = recoveryNoticeIsInline({
    revisionHandoff: revisionHandoffErrorVisible,
    connectionStatus: activeConnectionState.status,
    planningEndRequested: Boolean(isApplicationPlanningPhase && sessionPlanningFailureState?.endRequested),
    hasRecoveryIncident: Boolean(currentRecoveryIncident),
    pendingRevisionStart: Boolean(pendingRevisionStart),
    sharedReadError: Boolean(lifecycleSyncError || recoveryProjectionError),
    previewRetry: Boolean(currentPreviewRetry),
    hasSessionOwner: Boolean(isApplicationPlanningPhase ? sessionPlanningFailureState : activeSession)
  })
  // 正常首次连接不弹错误通知；真正断连与已有错误的重连仍沿用原连接卡片。
  const fallbackErrorVisible = showGlobalFallback && !planningHistoryOnly &&
    (Boolean(activeConnectionState.lastError) || activeConnectionState.status === 'unavailable' ||
      Boolean(globalFallback.error) || Boolean(currentRecoveryIncident))
  // 共享故障不绑定当前会话，避免切换会话重新弹出；任务故障按所属会话和 Run 区分。
  const globalErrorNoticeId = revisionHandoffErrorVisible
    ? JSON.stringify(['handoff', revisionHandoffFailure?.handoff.continuation.changeId, revisionHandoffFailure?.error])
    : !fallbackErrorVisible ? undefined
      : activeConnectionState.status !== 'healthy'
        ? connectionErrorNoticeId(activeConnectionState, activeConnectionState === previewRuntime.connection ? 'preview' : 'backend')
        : lifecycleSyncError || recoveryProjectionError
          ? JSON.stringify(['workspace-read', lifecycleSyncError || recoveryProjectionError])
          : previewFallbackError
            ? JSON.stringify(['preview', previewFallbackError])
            : JSON.stringify(['task', activeSession?.key || draftKey,
              sessionPlanningFailureState?.recovery?.sourceRunId || activeExecutionRecovery?.sourceRunId || latestWorkflowForDisplay?.runId,
              globalFallback.error || currentRecoveryIncident?.failureMessage || currentRecoveryIncident?.recoveryMessage])
  const acceptanceAwaiting = shouldShowAcceptanceDecisionDock({
    activePhase: activeWorkbenchPhase,
    planExecutionMode: displayedPlanExecutionMode,
    acceptancePassed
  })
  const acceptancePreviewPath = activeHeaderTarget.type === 'page' ? activeHeaderTarget.path : '/'
  const readyAcceptancePreview = useMemo(
    () =>
      acceptanceAwaiting && !versionReadOnly && !showGlobalFallback
        ? acceptancePreviewWhenReady(
            currentAcceptancePreview,
            acceptanceRuntime,
            acceptancePreviewPath,
            externalBrowserPreview
          )
        : undefined,
    [
      acceptanceAwaiting,
      versionReadOnly,
      showGlobalFallback,
      currentAcceptancePreview,
      acceptanceRuntime,
      acceptancePreviewPath,
      externalBrowserPreview
    ]
  )
  const preloadingAcceptancePreview =
    readyAcceptancePreview?.reveal === 'iframe-load' ? readyAcceptancePreview : undefined
  const visiblePreview = showRightPanel && rightPanel?.type === 'preview' ? rightPanel : undefined
  const previewPane: Extract<RightPanelState, { type: 'preview' }> | undefined = preloadingAcceptancePreview
    ? {
        type: 'preview',
        requestKey: preloadingAcceptancePreview.key,
        url: preloadingAcceptancePreview.url,
        acceptanceLoadKey: preloadingAcceptancePreview.key
      }
    : visiblePreview

  /** 在当前验收请求的展示条件满足后打开预览并清除该待展示请求。 */
  const revealAcceptancePreview = useCallback((): void => {
    if (!readyAcceptancePreview || !currentAcceptancePreview) return
    openWorkflowPreview(readyAcceptancePreview, preloadingAcceptancePreview?.key)
    setHandledAcceptancePreviewKey(currentAcceptancePreview.key)
  }, [
    currentAcceptancePreview,
    openWorkflowPreview,
    preloadingAcceptancePreview?.key,
    readyAcceptancePreview
  ])

  useEffect(() => {
    // 外部浏览器由用户打开，当前轮次服务就绪即可在工作台展示预览入口。
    if (readyAcceptancePreview?.reveal === 'service-ready') revealAcceptancePreview()
  }, [readyAcceptancePreview, revealAcceptancePreview])

  const acceptancePreviewFocus = acceptancePreviewCanFocus(
    activeWorkbenchPhase,
    Boolean(visiblePreview && !currentAcceptancePreview),
    showGlobalFallback,
    displayedPlanExecutionMode
  )
  // 入口反映实际占位：空面板靠右，验收专注预览只显示全宽这一档。
  const displayedRightPanelLayout = acceptancePreviewFocus
    ? 'full'
    : showRightPanel
      ? rightPanelLayout
      : 'hidden'
  const activeSessionUpdatedAt = sessions.find(
    (session) => session.id === activeSessionId
  )?.updatedAt
  const entityDetailTarget = activeDetailTarget.type === 'entity' ? activeDetailTarget : undefined
  // 仅保留当前实体运行的身份判断，不再展示独立实体信息或设计面板。
  const entitySessionActive = Boolean(entityDetailTarget && activeSession)

  // 实体会话真实开始运行（进入 loading）时记录，切换会话后复位。
  // 合并原两个 effect：切换会话时 reset（依赖 activeSessionId），运行中 set true（依赖 loading 等）。
  // 用 ref 记录上次 activeSessionId，在同一个 effect 里区分"切换会话"和"同会话内 loading 变化"。
  const lastEntitySessionIdRef = useRef<string | undefined>(undefined)
  useEffect(() => {
    if (lastEntitySessionIdRef.current !== activeSessionId) {
      entityRunWasLiveRef.current = false
      lastEntitySessionIdRef.current = activeSessionId
    }
    if (!loading || activeDetailTarget.type !== 'entity' || !entitySessionActive) return
    entityRunWasLiveRef.current = true
  }, [activeSessionId, activeDetailTarget, entitySessionActive, loading])

  // 独立实体绑定确认后回到实体信息页；等待用户的子 Run 不能清空当前会话。
  useEffect(() => {
    if (activeDetailTarget.type !== 'entity') return
    // 只对当前会话内刚结束的实时运行触发跳转，避免打开历史设计会话时误跳。
    if (!activeWorkflow || loading) return
    const workflow = activeWorkflow
    const events = Array.isArray(workflow.events) ? workflow.events : []
    const runFinished = events.some((event) => String(event.type || '') === 'workflow.run.finished')
    if (!runFinished) return
    const runStatus = String(workflow.summary.status || '')
    if (runStatus !== 'completed' && runStatus !== 'finished') return
    // 历史会话恢复的已完成快照同样带 run.finished；只有本应用会话内
    // 真实运行过（loading 过）的 run 完成才允许跳回信息面板。
    if (!entityRunWasLiveRef.current) return
    const runId = workflow.runId
    if (!runId || handledEntityDesignRunRef.current.has(runId)) return
    handledEntityDesignRunRef.current.add(runId)
    entityRunWasLiveRef.current = false
    clearActiveSession()
    onPlanningArtifactsRefresh()
  }, [
    activeDetailTarget,
    activeWorkflow,
    clearActiveSession,
    loading,
    onPlanningArtifactsRefresh
  ])

  // 页面目录刷新时保留当前页面上下文；仅在清单稳定且当前页面失效时回退。
  useEffect(() => {
    if (activeApiEndpoint) return
    setActiveDetailTarget((currentTarget) => {
      if (currentTarget.type === 'endpoint') return currentTarget
      if (currentTarget.type === 'entity') return currentTarget
      if (currentTarget.type === 'none') return currentTarget
      const currentPageId = currentTarget.pageId
      if (displayedPlanningPages.length === 0) return currentTarget
      if (displayedPlanningPages.some((page) => page.pageId === currentPageId)) {
        return currentTarget
      }
      const fallbackPageId =
        displayedPlanningPages.find((page) => page.designed)?.pageId ||
        displayedPlanningPages[0]?.pageId ||
        ''
      return fallbackPageId ? { type: 'page', pageId: fallbackPageId } : { type: 'none' }
    })
  }, [activeApiEndpoint, displayedPlanningPages])

  /** 验收不通过时先结束旧执行并释放占用，再建立开发对话；失败留在原验收入口。 */
  const handleAcceptanceReject = useCallback(async (): Promise<void> => {
    if (acceptanceRejectingRef.current) return
    acceptanceRejectingRef.current = true
    setAcceptanceRejecting(true)
    try {
      if (!acceptanceExecutionRunId) {
        throw new Error('当前会话的验收执行已变化，请刷新后重试。')
      }
      // 复用现有 AG-UI End，收到后端成功回执后才切换会话，不在本地假装释放资源。
      if (!(await handleEndPlan(acceptanceExecutionRunId))) {
        throw new Error('尚未结束原验收执行，请重试“不通过，进入对话”。')
      }
      await createDevelopmentConversation('验收反馈：二次修改')
      setActiveView('chat')
      setActiveDetailTarget({ type: 'none' })
      // 验收预览会隐藏对话区，返回开发时必须同步恢复分栏。
      setRightPanelLayout('split')
      switchPhase('development')
    } catch (error) {
      message.error(formatError(error, '进入开发阶段失败'))
    } finally {
      acceptanceRejectingRef.current = false
      setAcceptanceRejecting(false)
    }
  }, [
    acceptanceExecutionRunId,
    createDevelopmentConversation,
    handleEndPlan,
    setRightPanelLayout,
    switchPhase
  ])

  /** 将验收决定提交到原 Workflow，由后端完成执行、释放资源并回传通过状态。 */
  const handleAcceptanceApprove = async (): Promise<void> => {
    if (acceptanceSubmittingRef.current) return
    acceptanceSubmittingRef.current = true
    setAcceptanceSubmitting(true)
    try {
      // 不再乐观改写 lifecycle；断线或业务失败时保留真实的等待/重试入口。
      await handleAcceptPreview()
    } finally {
      acceptanceSubmittingRef.current = false
      setAcceptanceSubmitting(false)
    }
  }

  /** 使用当前前端端口和所选页面路由打开独立全屏预览窗口。 */
  const handleOpenFullscreenPreview = async (): Promise<void> => {
    setPreviewError('')

    try {
      const targetUrl = composePreviewUrl(runtimePreviewBaseUrl, activeHeaderTarget.path)
      if (!targetUrl) {
        throw new Error(runtimePreviewLaunchError || '前端服务尚未启动完成，暂时无法预览页面')
      }
      await openPreviewWindow(targetUrl)
    } catch (caughtError) {
      setPreviewError(caughtError instanceof Error ? caughtError.message : '无法打开网页预览')
    }
  }

  /** 用被点击卡片的变更集打开差异，并记录当前会话以隔离后续导航。 */
  const handleOpenCodeChangeFile = (
    codeChanges: WorkspaceCodeChangeSet,
    selectedPath: string
  ): void => {
    if (activeWorkbenchPhase !== 'development') return
    if (hasOwnedPendingPlan) markPendingDagPlanGuided()
    ensureRightPanelVisible()
    setRightPanel({ type: 'diff', sessionKey: draftKey, codeChanges, selectedPath })
  }

  const handleShowSkills = (): void => {
    // 已打开时再次点击 = 收起（与对话管理/数据源 toggle 行为一致）。
    // 打开/关闭 drawer 都不动右侧 preview——drawer 是 absolute 覆盖，与右侧布局无冲突；
    // 之前"打开时清空右侧"会让主区宽度瞬时从 66.67% → 100%，与 drawer 淡入叠加产生视觉闪烁。
    setActiveView((current) => (current === 'skills' ? 'chat' : 'skills'))
  }

  const handleShowSettings = (): void => {
    setActiveView((current) => (current === 'settings' ? 'chat' : 'settings'))
  }

  /**
   * 监听全局「打开设置」事件：发布弹窗等深层组件在缺仓库地址等场景下需要引导用户跳到设置，
   * 但 WorkbenchPage → LeftPanel → AiChatPanel 的回调链路过长，使用 CustomEvent 解耦。
   * 与 handleShowSettings 的 toggle 语义不同：事件触发是"打开"，已开就保持，不再切回 chat。
   */
  useEffect(() => {
    const handler = (): void => {
      setActiveView('settings')
    }
    window.addEventListener(OPEN_SETTINGS_EVENT, handler)
    return () => window.removeEventListener(OPEN_SETTINGS_EVENT, handler)
  }, [])

  /** 在当前对话之上打开数据来源抽屉，保留右侧映射与会话上下文。 */
  const handleShowDataSources = (): void => {
    setPreviewError('')
    setActiveView((current) => (current === 'dataSources' ? 'chat' : 'dataSources'))
  }

  /** 在当前对话之上打开外部 API 抽屉，复用数据来源的导航保护。 */
  const handleShowExternalApis = (): void => {
    setPreviewError('')
    setActiveView((current) => (current === 'externalApis' ? 'chat' : 'externalApis'))
  }

  /** 从历史面板进入空白对话草稿，首轮发送前不创建历史记录。 */
  const handleCreateChatSession = (): void => {
    if (sessionCreationDisabled) return
    setPreviewError('')
    setRightPanel(undefined)
    setActiveView('chat')
    setInteractingDetailTargetKey('')
    setGeneratingDetailTargetKey('')
    setActiveDetailTarget({ type: 'none' })
    handleCreateSessionFromList()
  }

  /** 启动当前页面的详细设计；页面状态后续由正式开发产物更新。 */
  const handleStartPageDesign = async (
    pageId: string,
    pageLabel: string,
    hasDetailPlan: boolean,
    templateParams?: {
      templateId?: string
      templateName?: string
      templateSourcePath?: string
    }
  ): Promise<boolean> => {
    const targetKey = pageDetailTargetKey(pageId)
    setInteractingDetailTargetKey(targetKey)
    setGeneratingDetailTargetKey(hasDetailPlan ? '' : targetKey)
    setActiveDetailTarget({ type: 'page', pageId })
    const started = await handleStartDetailConfirmation(
      pageId,
      pageLabel,
      hasDetailPlan,
      templateParams
    )
    if (started) {
      onPlanningArtifactsRefresh()
    } else {
      setGeneratingDetailTargetKey((current) => (current === targetKey ? '' : current))
    }
    return started
  }

  /** 从空白对话快捷任务创建通用历史会话，并仅为本次正式运行设置页面、Endpoint 或实体目标。 */
  const handleQuickTaskStart = async (task: QuickTaskItem): Promise<void> => {
    if (pendingPlanActionable) return
    // 兜底：本轮未变更的产物不得进入开发流程（与按钮禁用同一条判定）。
    // 已删除的页面照常进入开发流程，由 workflow 负责删除它的代码与设计稿。
    if (quickTaskBlocked(task)) return
    setPreviewError('')
    setRightPanel(undefined)
    setActiveView('chat')
    if (task.kind === 'page') {
      await handleStartPageDesign(task.pageId, task.pageLabel, task.hasDetailPlan)
      return
    }
    if (task.kind === 'entity') return
    await handleStartEndpointDevelopment({
      apiContractId: task.apiContractId,
      endpointId: task.endpointId,
      endpointLabel: task.endpointLabel,
      hasDetailPlan: task.hasDetailPlan
    })
  }

  /** 从完成/结束引导在当前会话追加新目标，保留正式开发门禁且不创建第二个可见会话。 */
  const handleNextDevelopmentStart = async (task: QuickTaskItem): Promise<void> => {
    if (loading || workflowInputLocked || otherSessionExecutionLocked || pendingPlanActionable || !activeSession) return
    // 兜底：本轮未变更的产物不得进入开发流程。按钮已禁用，
    // 这里再拦一次，防止快捷路径或键盘触发绕过禁用态。
    if (quickTaskBlocked(task)) return
    if (activeWorkbenchPhase !== 'development') {
      switchPhase('development')
      await handleQuickTaskStart(task)
      return
    }
    setPreviewError('')
    setRightPanel(undefined)
    setActiveView('chat')
    setGeneratingDetailTargetKey('')
    if (task.kind === 'page') {
      setActiveDetailTarget({ type: 'page', pageId: task.pageId })
      await handleStartDetailConfirmation(task.pageId, task.pageLabel, task.hasDetailPlan, undefined, true)
    } else if (task.kind === 'endpoint') {
      setActiveDetailTarget({ type: 'endpoint', apiContractId: task.apiContractId,
        endpointId: task.endpointId, endpointKey: `${task.apiContractId}:${task.endpointId}`, label: task.endpointLabel })
      await handleStartEndpointDevelopment({ ...task, reuseCurrentSession: true })
    }
    onPlanningArtifactsRefresh()
  }
  const candidateNextDevelopmentStep = !loading &&
    !loadingSessions && !previewRuntime.repairSession
    ? developmentNextStep(displayedMessages, applicationLifecycle) : undefined
  const nextDevelopmentStep = activeWorkbenchPhase === 'development'
    ? candidateNextDevelopmentStep : undefined
  const completionShortcut = developmentWorkbenchReady
    ? developmentCompletionShortcut(
        nextDevelopmentStep,
        displayedPlanningPages,
        isFrontendOnly ? [] : developmentPlanningApiContracts,
        applicationLifecycle?.developmentArtifacts
      )
    : undefined
  const nextDevelopmentTasks = buildQuickTasks(displayedPlanningPages,
    isFrontendOnly ? [] : developmentPlanningApiContracts, [], applicationLifecycle?.developmentArtifacts)

  /** 使用预览面板的目标路由加载当前服务，避免复用重启前的端口。 */
  const showPreviewPage = (path: string): void => {
    setPreviewError('')
    setRightPanel({ type: 'preview', pageRequest: { path, key: crypto.randomUUID() } })
  }
  const serviceControl = {
    ...previewRuntime.control,
    frontendOnly: isFrontendOnly,
    showDatabaseCheck:
      !isFrontendOnly &&
      application.datasource.type === 'database' &&
      application.datasource.db?.useBuiltin === true,
  }
  const developmentPreview = useDevelopmentPreview(serviceControl,
    workspaceOnLeft ? JSON.stringify([assistantScope, rightPanel?.type, artifactView, showRightPanel]) : '',
    showPreviewPage, () => { message.success('预览服务已启动') })
  const serviceAction = workspaceOnLeft && application.workspaceRoot ? (
    <DevelopmentServiceButton status={developmentPreview.status} onOpen={() => developmentPreview.showService('manage')} />
  ) : undefined
  const handleInspectedElement = useElementModification({
    scope: workspaceOnLeft && visiblePreview
      ? JSON.stringify([assistantScope, editorMode, artifactView, visiblePreview.pageRequest?.key]) : '',
    activeTab: assistantTabs.activeTab,
    activeSessionId,
    blockedReason: sessionCreationDisabledReason || (deletingSessionId ? '正在关闭对话，请稍后再选择元素。' : ''),
    prepare: () => prepareElementModificationSession(iterationToken, artifactView),
    open: (sessionId) => {
      setActiveView('chat')
      assistantTabs.openTab({ type: 'conversation', key: `conversation:${sessionId}`, sessionId, label: '元素修改' })
      setRightPanelLayout('split')
    },
    attach: (context) => {
      setInspectedElementContext(context)
      if (context && workspaceOnLeft) setPageModificationFocusRequest((value) => value + 1)
    },
    onError: (error) => message.error(formatError(error, '打开元素修改对话失败'))
  })

  /** 打开完成产物对应的面板，页面只传路由，服务就绪后由原预览导航。 */
  const handleOpenCompletedTarget = (): void => {
    if (!completionShortcut) return
    ensureRightPanelVisible()
    if (completionShortcut.type === 'preview') {
      showPreviewPage(completionShortcut.path)
      return
    }
    openInternalDebugTab(completionShortcut.optionKey)
  }

  /** 从对话管理恢复原有会话，保留工作流与目标的既有归属。 */
  const handleOpenChatSession = async (sessionId: string): Promise<void> => {
    setActiveView('chat')
    setInteractingDetailTargetKey('')
    setGeneratingDetailTargetKey('')
    setActiveDetailTarget({ type: 'none' })
    await handleOpenSession(sessionId)
    if (workspaceOnLeft) assistantTabs.openTab({ type: 'conversation', key: `conversation:${sessionId}`,
      sessionId, label: allSessions.find((session) => session.id === sessionId)?.title || '会话' })
  }

  /** 直接打开该页原来的开发会话，完整沿用卡片、单任务重试与修复链路。 */
  const openPageTaskDetails = (pageId: string): void => {
    const session = pageDevelopmentSession(sessions, pageId)
    if (!session) return
    setRightPanelLayout('split')
    void handleOpenChatSession(session.id)
  }

  /** 打开可刷新恢复的页面修改对话，发送仍沿原 AG-UI 意图入口。 */
  const openPageModification = async (pageId: string, label: string, artifact?: 'ui-design'): Promise<void> => {
    if (sessionCreationDisabled) throw new Error(sessionCreationDisabledReason)
    const identity = await ensureModificationSession({ type: 'page', pageId, label }, artifact)
    setActiveView('chat')
    setInteractingDetailTargetKey('')
    setGeneratingDetailTargetKey('')
    setActiveDetailTarget({ type: 'page', pageId })
    assistantTabs.openTab({ type: 'conversation', key: `conversation:${identity.sessionId}`,
      sessionId: identity.sessionId, label: modificationTitle(label, artifact) }, `page:${pageId}`)
    setRightPanelLayout('split')
    setPageModificationFocusRequest((value) => value + 1)
  }

  /** API 生成详情打开原开发会话，完整复用既有任务与重试卡片。 */
  const openEndpointTaskDetails = (target: { apiContractId: string; endpointId: string }): void => {
    const session = pageDevelopmentSession(sessions, '', target)
    if (!session) return
    setRightPanelLayout('split')
    void handleOpenChatSession(session.id)
  }

  /** 打开接口修改对话，不自动发送或替用户确认正式修改。 */
  const openEndpointModification = async (
    target: { apiContractId: string; endpointId: string }, label: string, artifact?: 'api-contract'
  ): Promise<void> => {
    if (sessionCreationDisabled) throw new Error(sessionCreationDisabledReason)
    const identity = await ensureModificationSession({ type: 'endpoint', ...target, label }, artifact)
    setActiveView('chat')
    setInteractingDetailTargetKey('')
    setGeneratingDetailTargetKey('')
    setActiveDetailTarget({ type: 'endpoint', ...target, endpointKey: `${target.apiContractId}:${target.endpointId}`, label })
    assistantTabs.openTab({ type: 'conversation', key: `conversation:${identity.sessionId}`,
      sessionId: identity.sessionId, label: modificationTitle(label, artifact) }, `api:${target.apiContractId}:${target.endpointId}`)
    setRightPanelLayout('split')
    setPageModificationFocusRequest((value) => value + 1)
  }

  /** 标签切换仅选择现有会话，计划和工具标签不改变正式 Workflow 的归属。 */
  const activateAssistantTab = (tab: AssistantTab | undefined): void => {
    if (tab?.type === 'field-mapping') {
      setApiDesignConfigTarget(tab.target)
      setApiDesignConfigGateWorkflow(tab.gateWorkflow)
      return
    }
    if (tab?.type !== 'conversation') return
    if (tab.sessionId && tab.sessionId !== activeSessionId) {
      void handleOpenChatSession(tab.sessionId)
    } else if (!tab.sessionId && activeSessionId) {
      handleCreateSessionFromList()
    }
  }

  const activateAssistantTabRef = useRef(activateAssistantTab)
  activateAssistantTabRef.current = activateAssistantTab
  /** 切回产物时沿原标签切换行为显示此前选中的会话，计划和工具标签只改变显隐。 */
  useLayoutEffect(() => {
    if (workspaceOnLeft) activateAssistantTabRef.current(assistantTabs.activeTab)
  }, [workspaceOnLeft, artifactView, assistantTabs.activeTab?.key, activeSessionId, loadingSessions])

  /** 修改对话关闭即删除；运行时先明确提示，等待真实停止后再清理。 */
  const closeAssistantTab = (key: string): void => {
    const tab = assistantTabs.tabs.find((item) => item.key === key)
    const session = tab?.type === 'conversation' ? allSessions.find((item) => item.id === tab.sessionId) : undefined
    /** 保留未能停止或删除的标签，让用户可以重试。 */
    const close = async (): Promise<void> => {
      if (session && isModificationSession(session)) await handleDeleteSession(session.id)
      const next = assistantTabs.closeTab(key)
      // 从全屏改稿关闭最后一个标签时恢复左侧工作区，避免两侧同时隐藏。
      if (!next && modificationArtifact(session) && rightPanelLayout === 'hidden') setRightPanelLayout('split')
      activateAssistantTab(next)
    }
    const running = session && (displayedSessionRunStates[session.id] || sessionExecutions.some((entry) =>
      entry.identity.sessionId === session.id && entry.identity.workspaceRoot === application.workspaceRoot))
    if (isModificationSession(session) && running) {
      confirmWorkspaceAction({ title: '关闭会停止当前执行', content: '关闭后将删除这个修改对话，已保存的修改成果会保留。',
        okText: '停止并关闭', cancelText: '取消', okButtonProps: { danger: true }, onOk: close })
    } else {
      void close().catch((error) => message.error(formatError(error, '关闭对话失败')))
    }
  }

  /** 打开 DAG Planning owner 会话；跨工作台阶段时先激活目标再切换视图。 */
  const handleOpenApplicationSession = async (sessionId: string): Promise<void> => {
    const targetSession = allSessions.find((session) => session.id === sessionId)
    if (!targetSession || targetSession.workbenchPhase === activeWorkbenchPhase) {
      await handleOpenChatSession(sessionId)
      return
    }
    setActiveView('chat')
    setInteractingDetailTargetKey('')
    setGeneratingDetailTargetKey('')
    setActiveDetailTarget({ type: 'none' })
    await handleOpenSessionById(sessionId)
    switchPhase(targetSession.workbenchPhase)
  }

  // 点击系统通知只切换浏览位置。产物开发可以没有会话，直接复用目录的只读选择操作。
  useNotificationDestination(!loadingSessions && !planningCatalogStatus?.loading, (target) => {
    if (versionReadOnly) {
      message.info('当前正在查看历史版本，请切回开发版本查看任务。')
      return
    }
    handleSidebarNavigation(() => {
      const { artifact, phase, sessionId, threadId } = target
      setRightPanelLayout('split')
      const session = allSessions.find((item) => item.workbenchPhase === phase &&
        (sessionId ? item.id === sessionId : !artifact && planningSessionOwnsThread(item, threadId)))
      if (session) void handleOpenApplicationSession(session.id)
      else switchPhase(phase)
      if (artifact?.type === 'page') {
        const page = developmentPlanningPages.find((item) => item.pageId === artifact.pageId)
        if (page) artifactOutlineProps.onPageSelect(page)
        else message.info('当前项目中未找到通知对应的页面。')
      } else if (artifact?.type === 'endpoint') {
        const { apiContractId, endpointId } = artifact
        const contract = developmentPlanningApiContracts.find((item) => item.endpoints.some(
          (endpoint) => (endpoint.apiContractId || item.id) === apiContractId && endpoint.id === endpointId))
        const endpoint = contract?.endpoints.find((item) => item.id === endpointId &&
          (item.apiContractId || contract.id) === apiContractId)
        if (endpoint) artifactOutlineProps.onApiEndpointSelect({
          apiContractId, endpointId, endpointKey: apiEndpointSelectionKey(apiContractId, endpointId),
          label: endpoint.name || endpoint.path || endpointId
        })
        else message.info('当前项目中未找到通知对应的接口。')
      } else if (sessionId && !session) {
        message.info('未找到通知对应的会话。')
      }
    })
  })

  /** 返回当前运行 Thread 的需求或计划会话，仅切换浏览位置，不发起后台任务。 */
  const handleReturnToCurrentPlanning = (): void => {
    if (!developmentPlanningBlock) return
    const current = allSessions.find((session) =>
      session.workbenchPhase === developmentPlanningBlock.phase &&
      planningSessionOwnsThread(session, planningState?.threadId))
    if (current) void handleOpenApplicationSession(current.id)
    else switchPhase(developmentPlanningBlock.phase)
  }

  /** 始终用原会话身份提交固定 DAG 卡；确认启动后才把中央对话切回该会话。 */
  const handlePinnedDagConfirmation = async (
    action: WorkflowBuildTaskPlanConfirmation
  ): Promise<void> => {
    if (!pendingDagWorkflow || !pendingDagSessionId) {
      setDagConfirmationSubmissionError('原会话仍在恢复中，请稍后重试。')
      return
    }
    try {
      setDagConfirmationSubmissionError('')
      const identity = await loadSessionIdentity(pendingDagSessionId)
      // Confirm、Abandon 与 Regenerate 都必须精确绑定服务端 DraftIdentity；缺失时 fail closed，
      // 绝不提交无身份的 Graph 请求，否则 Backend 只会按 stale 拒绝。
      const identityBoundAction = bindDagConfirmationDraftIdentity(pendingDagWorkflow, action)
      if (!identityBoundAction) {
        setDagConfirmationSubmissionError('当前待确认计划的确认信息不完整，请刷新后重试。')
        return
      }
      const submitted = await handleSubmitClarification(
        pendingDagWorkflow,
        { build_task_plan_confirmation: identityBoundAction },
        {
          sessionIdentity: identity,
          onExecutionStarted:
            action.action !== 'abandon'
              ? () => {
                void handleOpenChatSession(pendingDagSessionId)
              }
              : undefined
        }
      )
      if (!submitted) {
        setDagConfirmationSubmissionError(
          action.action === 'confirm'
            ? '确认提交失败，任务计划仍保持待确认；请重试或放弃流程。'
            : action.action === 'regenerate'
              ? '重新生成启动失败；请刷新查看当前任务规划状态。'
              : '放弃提交失败，当前任务规划仍保持待确认；请重试。'
        )
      }
    } catch (error) {
      setDagConfirmationSubmissionError(
        formatError(
          error,
          action.action === 'confirm'
            ? '确认提交失败，任务计划仍保持待确认'
            : action.action === 'regenerate'
              ? '重新生成失败；旧任务规划可能已被丢弃，请刷新查看最新状态'
              : '放弃提交失败，当前任务规划仍保持待确认'
        )
      )
    }
  }

  /** 从阶段交接回执打开对应会话，不改变后端权威 Graph 身份。 */
  const handleOpenRevisionSession = async (
    handoff: NonNullable<AgentChatMessage['revisionHandoff']>
  ): Promise<void> => {
    try {
      setActiveView('chat')
      setActiveDetailTarget({ type: 'none' })
      const phase =
        handoff.kind === 'revision_development'
          ? 'development'
          : handoff.kind === 'revision_planning'
            ? 'planning'
            : initialFormalRevisionPhase(handoff.formalBranch)
      // 先验证并登记目标阶段会话，再切换阶段；否则阶段恢复 effect 可能用旧选择覆盖显式目标。
      await openSessionForPhase(handoff, phase)
      switchPhase(phase)
    } catch (error) {
      message.error(formatError(error, '打开正式修改会话失败'))
    }
  }

  /** 把已提交的卡片结果写回来源消息，恢复会话时仍能显示最终状态。 */
  const persistWorkflowCardResult = async (
    sourceSession: typeof activeSession,
    workflow: WorkflowRunPayload,
    result: 'confirmed' | 'cancelled' | 'submitted'
  ): Promise<void> => {
    if (!sourceSession) return
    const currentMessages = getSessionMessages(sourceSession.key)
    let changed = false
    const nextMessages = currentMessages.map((item) => {
      if (item.role !== 'assistant' || item.workflow?.runId !== workflow.runId) return item
      if (item.workflowCardResult === result) return item
      changed = true
      return { ...item, workflowCardResult: result }
    })
    if (!changed) return
    setSessionMessages(sourceSession.key, nextMessages)
    try {
      await persistSession({
        editorMode: sourceSession.editorMode,
        messages: nextMessages,
        sessionId: sourceSession.sessionId,
        threadId: sourceSession.threadId,
        revisionContext: sourceSession.revisionContext
      })
    } catch (error) {
      message.warning(formatError(error, '工作流卡片状态保存失败'))
    }
  }

  /** 提交详细设计确认后进入 DAG/构建链路，停止使用详细设计生成进度遮罩。 */
  const prdDirty = useRef(false)
  const handleSubmitWorkflowClarification = async (
    workflow: WorkflowRunPayload,
    answers: ClarificationAnswers,
    editedRequirementSpec?: Record<string, unknown>,
    fromArtifact = false
  ): Promise<void> => {
    setGeneratingDetailTargetKey('')
    // 设计阶段：规划确认直接交给应用根部的 Planning Runtime。
    if (isApplicationPlanningPhase) {
      // 空答案 = UI 设计稿生成池轮询（no-op resume）：不开启新一轮、不追加用户消息，
      // 也不走 ensureApplicationPlanningAction（空 answers 会被误判为 confirm）。
      // 直接把空 answers 传给 onSubmitPlanningClarification，由 Runtime 沿用只读恢复路径。
      const isUiDesignPoll = !answers || Object.keys(answers).length === 0
      if (isUiDesignPoll) {
        void onSubmitPlanningClarification(workflow, {}, editedRequirementSpec).catch(
          () => undefined
        )
        return
      }
      const planningAnswers = ensureApplicationPlanningAction(workflow, answers)
      if (prdDirty.current && (planningAnswers.__applicationPlanningAction === 'confirm' ||
          (planningWorkflowPhase(workflow) === 'technical_planning' && planningAnswers.__applicationPlanningAction === 'revise'))) {
        message.warning('原文有未保存的修改，请先保存或取消修改。')
        return
      }
      const shownSpec = requirementSpecFromWorkflow(currentPlanningWorkflow)
      if (planningAnswers.__applicationPlanningAction === 'confirm' &&
          shownSpec?.confirmation_status === 'pending_user_confirmation' && shownSpec.sourceSha256) {
        editedRequirementSpec = { sourceSha256: shownSpec.sourceSha256 }
      }
      const planningCardResult = planningWorkflowCardResult(planningAnswers)
      const sourceSession = activeSession
      const revisionDraftAction =
        planningAnswers && typeof planningAnswers.revision_draft_interaction === 'object'
          ? String(
            (planningAnswers.revision_draft_interaction as { action?: unknown }).action || ''
          )
          : ''
      const technicalPlanConfirmed =
        planningAnswers.__applicationPlanningAction === 'confirm' &&
        planningWorkflowPhase(workflow) === 'technical_planning'
      const revisionTechnicalPlanConfirmed =
        Boolean(activeFormalRevision) &&
        (revisionDraftAction === 'confirm' ||
          technicalPlanConfirmed)
      // UI 设计稿的单页动作（换一换/选模板/调整）是同一轮内的更新，不新增消息卡片，
      // 只更新现有卡片；确认全部与进入规划等推进到下一阶段的操作才新增卡片并留痕。
      const isUiDesignPageAction =
        planningAnswers && 'ui_design_action' in planningAnswers
      let planningSubmission: PlanningSubmissionTransaction | undefined
      if (!isUiDesignPageAction) {
        planningNewRoundRef.current = true
        // 离开 UI 确认阶段（确认全部/进入规划）：清空 UI 确认阶段标记，
        // 避免后续阶段的纯 content 被误当作 UI 轮询 content 丢弃。
        lastUiDesignRunIdRef.current = undefined
        if (planningAnswers.__applicationPlanningAction === 'enter_planning' &&
            !planningStageEntryTransferred(workflow)) {
          const checkpointThreadId = String(planningThreadId || workflow.threadId || '').trim()
          if (!checkpointThreadId) {
            message.error('当前规划 checkpoint 标识缺失，请重新打开应用后重试。')
            return
          }
          // 每次进入计划阶段都使用独立的会话与后台线程，服务端校验后交接当前确认门。
          // 本地设计会话仅用于可选的交接回执；缺失时仍进入计划阶段，
          // 资产读取与后端确认不以本机是否保留设计聊天历史为前提。
          const formalRevisionSourceSession = activeFormalRevision
            ? formalRevisionPlanningSourceSession(allSessions, currentPlanningWorkflow, application.id)
            : undefined
          const sourceIdentity = activeFormalRevision
            ? formalRevisionSourceSession
              ? await loadSessionIdentity(formalRevisionSourceSession.id).catch(() => undefined)
              : undefined
            : activeSession
          const revisionContext = bindRevisionSessionChangeId(
            sourceIdentity?.revisionContext,
            currentPlanningWorkflow
          )
          const planningInterrupt = [workflow.state]
            .map((value) => value?.application_planning_interrupt)
            .find((value) => value && typeof value === 'object' && !Array.isArray(value)) as
            | Record<string, unknown>
            | undefined
          const gateIdentity =
            String(planningInterrupt?.gateId || '').trim() ||
            String(planningInterrupt?.artifactRevision || '').trim() ||
            workflow.runId
          const stageEntryKey = planningStageTransitionKey(
            checkpointThreadId,
            gateIdentity,
            revisionContext
          )
          if (planningStageTransitionRef.current === stageEntryKey) return
          planningStageTransitionRef.current = stageEntryKey
          // 用户确认进入计划阶段后立即收起设计右侧抽屉，等待后续有新澄清时再弹出。
          if (isDesignPhase) designArtifactView.closeConversation()
          setPlanningEntry({ workspace: application.workspaceRoot, key: stageEntryKey })
          let planningIdentity: SessionIdentity | undefined
          let sourceMessages: AgentChatMessage[] = []
          let sourceMessagesWithReceipt: AgentChatMessage[] = []
          let sourceReceiptAdded = false
          let sourceReceiptPersisted = false
          const stageEntryOutcome = await runPlanningStageEntryTransaction({
            prepare: async () => {
              // 先建立独立 PLAN 会话，再通过 AG-UI 交接服务端产物与确认状态。
              planningIdentity = await ensurePlanningSession(
                stageEntryKey,
                'planning',
                revisionContext,
                sourceIdentity
              )
              if (revisionContext) {
                const targetContext = { ...revisionContext, planningThreadId: planningIdentity.threadId }
                planningIdentity = { ...planningIdentity, revisionContext: targetContext }
                await persistSession({ editorMode: planningIdentity.editorMode, sessionId: planningIdentity.sessionId,
                  threadId: planningIdentity.threadId, revisionContext: targetContext,
                  messages: getSessionMessages(planningIdentity.key) })
              }
              if (revisionContext?.changeId && sourceIdentity) {
                sourceMessages = getSessionMessages(sourceIdentity.key)
                const receiptExists = sourceMessages.some(
                  (item) =>
                    item.revisionHandoff?.kind === 'revision_planning' &&
                    item.revisionHandoff.changeId === revisionContext.changeId &&
                    item.revisionHandoff.targetSessionId === planningIdentity?.sessionId
                )
                if (!receiptExists) {
                  sourceReceiptAdded = true
                  const receiptId = Date.now() * 1000
                  const nextSourceMessages: AgentChatMessage[] = [
                    ...sourceMessages,
                    {
                      id: receiptId,
                      role: 'assistant',
                      content: '',
                      revisionHandoff: {
                        kind: 'revision_planning',
                        formalBranch: revisionContext.formalBranch,
                        targetSessionId: planningIdentity.sessionId,
                        targetConversationThreadId: planningIdentity.threadId,
                        impactInteractionId: revisionContext.impactInteractionId,
                        changeId: revisionContext.changeId,
                        request: String(
                          activeFormalRevision?.request ||
                          '需求设计已确认，进入本次二次修改的技术计划阶段。'
                        )
                      },
                      createdAt: receiptId
                    }
                  ]
                  sourceMessagesWithReceipt = nextSourceMessages
                  setSessionMessages(sourceIdentity.key, nextSourceMessages)
                  await persistSession({
                    editorMode: sourceIdentity.editorMode,
                    messages: nextSourceMessages,
                    sessionId: sourceIdentity.sessionId,
                    threadId: sourceIdentity.threadId,
                    revisionContext
                  })
                  sourceReceiptPersisted = true
                }
              }
              planningSessionKeyRef.current = planningIdentity.key
              planningSubmission = appendPlanningUserMessage(planningAnswers)
              switchPhase('planning')
              return planningIdentity
            },
            execute: async () => {
              await onSubmitPlanningClarification(workflow, planningAnswers, editedRequirementSpec, undefined, undefined, false,
                { threadId: planningIdentity!.threadId, phase: 'planning' })
            },
            rollback: async () => {
              if (planningStageTransitionRef.current === stageEntryKey) {
                planningStageTransitionRef.current = ''
              }
              let sourceReceiptRolledBack = true
              if (sourceIdentity && sourceReceiptAdded) {
                setSessionMessages(sourceIdentity.key, sourceMessages)
                if (sourceReceiptPersisted) {
                  try {
                    await persistSession({
                      editorMode: sourceIdentity.editorMode,
                      messages: sourceMessages,
                      sessionId: sourceIdentity.sessionId,
                      threadId: sourceIdentity.threadId,
                      revisionContext
                    })
                  } catch (rollbackError) {
                    sourceReceiptRolledBack = false
                    // 磁盘仍保留回执时，内存也恢复为同一状态，并保留目标会话维持可跳转关系。
                    setSessionMessages(sourceIdentity.key, sourceMessagesWithReceipt)
                    message.warning(formatError(rollbackError, '计划阶段交接回执回滚失败'))
                  }
                }
              }
              if (planningIdentity && sourceReceiptRolledBack) {
                try {
                  await discardPreparedSession(planningIdentity)
                } catch (rollbackError) {
                  message.warning(formatError(rollbackError, '预创建规划会话清理失败'))
                }
              }
              planningSessionKeyRef.current = ''
              switchPhase('product')
            }
          }).finally(() => {
            // 交接成功或回滚失败都必须结束当前工作区的临时展示态。
            setPlanningEntry((current) => current?.key === stageEntryKey &&
              current.workspace === application.workspaceRoot ? undefined : current)
          })
          if (stageEntryOutcome.status === 'frontend_handoff_failed') {
            message.error(formatError(stageEntryOutcome.error, '进入计划阶段失败'))
          } else if (
            stageEntryOutcome.status === 'backend_failed' &&
            stageEntryOutcome.error instanceof ApplicationPlanningSubmissionNotCommittedError
          ) {
            planningNewRoundRef.current = false
            rollbackPlanningSubmission(planningSubmission)
            message.error(stageEntryOutcome.error.message)
          } else if (stageEntryOutcome.status === 'completed' && planningCardResult) {
            await persistWorkflowCardResult(sourceSession, workflow, planningCardResult)
          } else if (stageEntryOutcome.status === 'backend_failed') {
            // 未知交接结果保留目标会话，以相同入口重试；只有服务端已接管时留在计划阶段。
            planningStageTransitionRef.current = ''
            rollbackPlanningSubmission(planningSubmission)
            if (planningCurrentStateRef.current?.threadId !== planningIdentity?.threadId) switchPhase('product')
            message.error(formatError(stageEntryOutcome.error, '阶段交接失败，请同步后重试'))
          }
          return
        } else {
          // 确认/放弃/填表保留用户消息；TechnicalPlan 确认不预置没有模型回复的 Agent 加载消息。
          // 技术规划确认后等待模板更新完成，再返回开发界面；不启动开发 Workflow。
          suppressRevisionTechnicalPlanTransitionRef.current = revisionTechnicalPlanConfirmed
          planningSubmission = appendPlanningUserMessage(
            planningAnswers,
            !revisionTechnicalPlanConfirmed && !technicalPlanConfirmed
          )
          // 设计阶段在右侧抽屉完成澄清或确认提交后立即收起抽屉，待下一次有澄清事项时自动再弹起。
          if (isDesignPhase) designArtifactView.closeConversation()
        }
      }
      await onSubmitPlanningClarification(workflow, planningAnswers, editedRequirementSpec)
        .then(async () => {
          if (planningCardResult && !isUiDesignPageAction) {
            await persistWorkflowCardResult(sourceSession, workflow, planningCardResult)
          }
        })
        .catch((reason) => {
          if (reason instanceof ApplicationPlanningSubmissionNotCommittedError) {
            planningNewRoundRef.current = false
            rollbackPlanningSubmission(planningSubmission)
            if (fromArtifact) throw reason
            message.error(reason.message)
            return
          }
          if (revisionTechnicalPlanConfirmed) {
            suppressRevisionTechnicalPlanTransitionRef.current = false
            planningNewRoundRef.current = false
            rollbackPlanningSubmission(planningSubmission)
            if (fromArtifact) throw reason
            message.error(
              formatError(reason, '技术规划确认未提交成功，上一轮规划连接未能正常结束，请重试')
            )
            return
          }
          // 尚无回复的失败提交不作为成功发送留痕；只撤销本次消息，不影响卡片填写和其他流式结果。
          if (planningSubmission) {
            const transaction = planningSubmission
            setSessionMessagesRef.current(transaction.sessionKey, (messages) =>
              rollbackUnansweredPlanningSubmission(messages, transaction)
            )
            planningNewRoundRef.current = false
            persistPlanningSession(transaction.sessionKey)
          }
          if (fromArtifact) throw reason
          message.error(formatError(reason, '后端服务暂时不可用，请重新同步后重试。'))
        })
      return
    }
    const revisionImpactDecision = answers.revision_impact_confirmation
    if (revisionImpactDecision === 'approved' || revisionImpactDecision === 'rejected') {
      const sourceSession = activeSession
      const submitted = await handleSubmitClarification(workflow, answers)
      if (submitted) {
        await persistWorkflowCardResult(
          sourceSession,
          workflow,
          revisionImpactDecision === 'approved' ? 'confirmed' : 'cancelled'
        )
      }
      return
    }
    await handleSubmitClarification(workflow, answers)
  }

  /** 底部重试复用当前原生门禁的原恢复答案及提交事务，不创建新的恢复协议。 */
  const handleRetryTechnicalPlanning = (retryAdvice?: string): void => {
    if (!technicalFailureWorkflow || otherSessionExecutionLocked ||
      planningState?.transportState === 'running' || planningState?.transportState === 'reconciling') return
    void handleSubmitWorkflowClarification(technicalFailureWorkflow, {
      planning_recovery: '请重新生成技术规划，并修复全部结构和契约错误。',
      ...(retryAdvice?.trim() ? { __retryAdvice: retryAdvice.trim() } : {})
    }).catch((reason) => message.error(formatError(reason, '重试技术规划失败')))
  }

  /** 打开并定位右侧字段映射；确认后只更新当前门禁的本地配置状态。 */
  const handleOpenApiDesignConfig = useCallback(
    (target: ApiDesignConfigTarget, _workflow?: WorkflowRunPayload): void => {
      if (workspaceOnLeft) {
        openFieldMappingTab(target, _workflow)
        return
      }
      setApiDesignConfigTarget(target)
      setApiDesignConfigGateWorkflow(_workflow)
      setRightPanel({ type: 'field-mapping' })
      ensureRightPanelVisible()
    },
    [workspaceOnLeft, openFieldMappingTab, setRightPanel, ensureRightPanelVisible]
  )

  /** 保存独立映射后更新当前门禁的已配置标记，不触发检测或继续开发。 */
  const handleApiDesignConfigSaved = useCallback(
    async (target: ApiDesignConfigTarget, _result: EndpointDesignSaveResult): Promise<void> => {
      void _result
      const gateWorkflow = apiDesignConfigGateWorkflow
      setApiDesignConfigGateWorkflow(undefined)
      if (gateWorkflow) {
        const scopeKey = `${gateWorkflow.threadId}:${gateWorkflow.runId}`
        const mappingKey = `${scopeKey}:${target.apiContractId}:${target.endpointId}`
        setApiDesignSavedMappingKeys((current) => {
          const next = new Set(current)
          next.add(mappingKey)
          return next
        })
      }
      setApiDesignRefreshKey((value) => value + 1)
      onPlanningArtifactsRefresh()
    },
    [apiDesignConfigGateWorkflow, onPlanningArtifactsRefresh]
  )

  // 委托 Runtime 保存需求草稿；这里只刷新右侧文档缓存和提示，不写入规划当前状态。
  const handleSaveRequirementSpec = useCallback(
    async (
      _workflow: WorkflowRunPayload,
      spec: Record<string, unknown>
    ): Promise<Record<string, unknown> | undefined> => {
      if (!application.workspaceRoot || planningHistoryOnly) return undefined
      try {
        const saved = await onSavePlanningRequirementSpec(spec)
        message.success('已重新提取需求和产品规划，请审阅后确认')
        setProductPlanFile(saved.productPlan)
        setRequirementSpecFile(saved.requirementSpec)
        setDesignDocFileContent((current) => ({
          ...current,
          'requirement-spec': saved.artifact.content
        }))
        return saved.requirementSpec
      } catch (reason) {
        if (isAuthenticationFailure(reason)) return undefined
        message.error(formatError(reason, '保存需求文档失败'))
        return undefined
      }
    },
    [application.workspaceRoot, onSavePlanningRequirementSpec, planningHistoryOnly]
  )

  /** 规划消息提交时立即清空输入；失败仅恢复未被用户继续编辑的原会话草稿。 */
  const clearPlanningComposerDraft = (): (() => void) => {
    const submitted = { key: draftKey, value: draft }
    planningComposerDraftRef.current = { key: draftKey, value: '' }
    if (isDesignPhase) {
      const update = designArtifactView.setDraft
      update('')
      return () => update((value) => value || submitted.value)
    }
    setDraftByKey(draftKey, '')
    return () => {
      const current = planningComposerDraftRef.current
      if (current.key === submitted.key && !current.value) {
        planningComposerDraftRef.current = submitted
        setDraftByKey(submitted.key, submitted.value)
      }
    }
  }

  /** 返回需求时创建独立线程，并把本次正式修订的来源身份交给目标会话。 */
  const prepareDesignThread = async (): Promise<SessionIdentity> => {
    if (!currentPlanningWorkflow) throw new Error('当前规划状态尚未同步。')
    const source = allSessions.find((session) => session.threadId === planningThreadId)
    const context = bindRevisionSessionChangeId(source?.revisionContext || activeSession?.revisionContext, currentPlanningWorkflow)
    let identity = await ensurePlanningSessionRef.current(
      `design-reentry:${currentPlanningWorkflow.threadId}:${currentPlanningWorkflow.runId}`, 'product', context
    )
    if (context) {
      const revisionContext = { ...context, planningThreadId: identity.threadId }
      await persistSession({ editorMode: identity.editorMode, sessionId: identity.sessionId,
        threadId: identity.threadId, revisionContext, messages: getSessionMessages(identity.key) })
      identity = { ...identity, revisionContext }
    }
    return identity
  }

  /** 自由输入分离正文与执行目标；指定上游节点或识别出上游修改后交接独立线程。 */
  const handleInitialProductConversationSend = async (
    sourceRequest = draft, conversationTarget?: PlanningConversationInput['conversationTarget'], inventoryBaseline?: InventoryBaseline
  ): Promise<void> => {
    const trimmed = sourceRequest.trim()
    const displayRequest = planningConversationText({ request: trimmed, conversationTarget })
    if (!trimmed || productConversationSendDisabled || workflowInputLocked) {
      return
    }
    // 无存档或已明确找不到入口时，用户的新提问直接发起业务流程，不再提交旧确认。
    if (
      !currentPlanningWorkflow ||
      planningState?.recovery?.reasonCode === 'RETRY_ENTRY_NOT_FOUND'
    ) {
      setGeneratingDetailTargetKey('')
      planningNewRoundRef.current = true
      lastUiDesignRunIdRef.current = undefined
      appendPlanningUserMessage({ design_change_request: displayRequest })
      const restoreDraft = clearPlanningComposerDraft()
      try {
        await onStartIterationPlanning(trimmed)
      } catch (reason) {
        restoreDraft()
        throw reason
      }
      return
    }
    // 设计阶段二次修改同样不能沿用开发阶段页面的临时生成状态。
    setGeneratingDetailTargetKey('')
    planningNewRoundRef.current = true
    lastUiDesignRunIdRef.current = undefined
    const submission = appendPlanningUserMessage({ design_change_request: displayRequest })
    // 契约冲突从独立卡片发起，保留主输入框里尚未发送的内容。
    const restoreDraft = inventoryBaseline ? () => {} : clearPlanningComposerDraft()
    if (isTechnicalPlanningPhase) {
      try {
        await onSubmitPlanningClarification(currentPlanningWorkflow, {}, undefined, undefined, trimmed, true,
          async () => {
            // 指定上游节点或无目标时识别为上游修改，才创建独立 DESIGN 线程。
            const identity = await prepareDesignThread()
            if (inventoryBaseline && workspaceRoot) {
              contractInventoryRef.current = { root: workspaceRoot, scope: iterationToken,
                from: currentPlanningWorkflow.threadId, baseline: inventoryBaseline }
            }
            if (submission) {
              setSessionMessagesRef.current(submission.sessionKey, (messages) =>
                messages.filter((item) => !(submission.messageIds.includes(item.id) && item.planningLoading)))
              persistPlanningSession(submission.sessionKey)
            }
            planningSessionKeyRef.current = identity.key
            planningNewRoundRef.current = true
            appendPlanningUserMessage({ design_change_request: displayRequest })
            setActiveView('chat')
            setActiveDetailTarget({ type: 'none' })
            switchPhase('product', 'auto')
            return { threadId: identity.threadId, phase: 'product' }
          }, conversationTarget)
      } catch (reason) {
        restoreDraft()
        message.error(reason instanceof Error ? reason.message : '技术规划对话失败，请重试。')
      }
      return
    }
    try {
      // 只有当前业务需求会话能提交；浏览历史不再创建独立提问会话或转移执行。
      await onSubmitPlanningClarification(currentPlanningWorkflow, {}, undefined, undefined, trimmed, false, undefined, conversationTarget)
    } catch (reason) {
      restoreDraft()
      message.error(formatError(reason, '需求对话失败'))
    }
  }

  /** 在当前设计或计划会话中从所选节点继续，并保留本轮消息的乐观回滚。 */
  const handleApplicationPlanningNodeSend = async (
    workflowDebug: WorkflowDebugOptions,
    debugStage: ApplicationPlanningDebugStage
  ): Promise<void> => {
    if (planningHistoryOnly) return
    const node = workflowDebug.resumeFrom || ''
    const request = draft.trim() || `从节点 ${node} 开始执行。`
    setGeneratingDetailTargetKey('')
    planningNewRoundRef.current = true
    lastUiDesignRunIdRef.current = undefined
    const transaction = appendPlanningUserMessage({ design_change_request: request })
    const restoreDraft = clearPlanningComposerDraft()
    try {
      await onStartIterationPlanning(request, workflowDebug, debugStage)
    } catch (reason) {
      restoreDraft()
      rollbackPlanningSubmission(transaction)
      if (!isAuthenticationFailure(reason)) {
        message.error(formatError(reason, '启动规划节点失败'))
      }
    }
  }

  /** 仅让当前业务阶段沿原审阅门提交，完成后的历史阶段不再提供自由对话入口。 */
  const handleProductConversationSend = async (conversation?: PlanningConversationInput): Promise<void> => {
    if (planningHistoryOnly) return
    if (initialProductPlanningAvailable) {
      const target = conversation?.conversationTarget || (isDesignPhase
        ? designArtifactView.selection.type === 'ui-design' ? 'ui_confirmation' : 'requirements' : undefined)
      const request = conversation?.request ?? draft
      const pageId = designArtifactView.selection.type === 'ui-design' ? designArtifactView.selection.pageId : undefined
      const pageName = pageId ? uiDesignPages.find((page) => page.pageId === pageId)?.name : undefined
      // 显式节点优先，单页修改把页面身份放入原产品对话请求，不造第二套后端提交契约。
      await handleInitialProductConversationSend(pageId && !conversation?.conversationTarget
        ? `请修改页面“${pageName || pageId}”（${pageId}）的 UI 设计稿：${request}` : request, target)
    }
  }

  /** 用户确认进入开发后，先等后端记录成功，再切换阶段和当前对话。 */
  const handleEnterDevelopment = useCallback(async (): Promise<void> => {
    try {
      await markApplicationEnteredDevelopment(application, planningThreadId || currentPlanningWorkflow!.threadId)
    } catch (reason) {
      message.error(formatError(reason, '保存进入开发状态失败'))
      return
    }
    setEnterDevConfirmed(true)
    clearActiveSession()
    setActiveDetailTarget({ type: 'none' })
    setInteractingDetailTargetKey('')
    setGeneratingDetailTargetKey('')
    setRightPanel(undefined)
    setActiveView('chat')
    switchPhase('development')
  }, [application, planningThreadId, currentPlanningWorkflow, switchPhase, clearActiveSession, setRightPanel])

  /** 把底部结构化确认转换为当前 Workflow 已支持的确认答案。 */
  const handleConfirmPlanInteraction = (decision: 'reject' | 'once' | 'always'): void => {
    if (!activeWorkflow || !scopedExecution?.pendingInteraction) return
    const interactionType = scopedExecution.pendingInteraction.type
    const answerKey =
      interactionType === 'repair_scope_confirmation'
        ? 'repair_scope_confirmation'
        : 'agent_approval'
    const answer = planInteractionAnswer(interactionType, decision)
    void handleSubmitClarification(activeWorkflow, { [answerKey]: answer })
  }

  /** 用户关闭技能后立即清理当前会话草稿中的同名标签。 */
  const handleSkillDisabled = (skillName: string): void => {
    const nextSkills = selectedSkills.filter((skill) => skill.name !== skillName)
    if (nextSkills.length !== selectedSkills.length) {
      setSelectedSkillsByKey(draftKey, nextSkills)
    }
  }

  // 当前设计确认卡和右侧预览共享材料摘要；历史分支或历史会话不能读取和改绑。
  const screenshotReferences = useRequirementMaterialReferences(
    application.workspaceRoot,
    currentPlanningWorkflow,
    isDesignPhase && businessPlanningSessionActive && !planningHistoryOnly && !versionReadOnly
  )

  const layoutControl = versionReadOnly || workspaceOnLeft || isDesignPhase ? undefined : (
    <RightPanelLayoutControl
      layoutLocked={acceptancePreviewFocus}
      onChange={handleRightPanelLayoutChange}
      value={displayedRightPanelLayout}
    />
  )
  const designConversationLayoutControl = isDesignPhase && !versionReadOnly &&
    designArtifactView.selection.type !== 'material' ? (
    <RightPanelLayoutControl
      onChange={designArtifactView.setConversationLayout}
      value={designArtifactView.conversationLayout}
    />
  ) : undefined

  const fieldMappingPanelProps: ComponentProps<typeof FieldMappingWorkspace> = {
    runiuEnabled: application.runiu?.enabled === true && application.auth.enable,
    workspaceRoot, target: apiDesignConfigTarget, contracts: developmentPlanningApiContracts,
    databaseMode: application.datasource.type === 'database'
      ? application.datasource.db?.useBuiltin === true ? 'builtin' : application.datasource.db?.dbidMode
        ? 'dbid' : application.datasource.db?.plantMode ? 'direct' : 'external' : undefined,
    onOpenDatabaseSources: handleMappingDatabaseSources,
    sourceRefreshKey: mappingSourceRefreshKey,
    onSaved: handleApiDesignConfigSaved
  }
  const canOpenRuniuApis = fieldMappingPanelProps.runiuEnabled && application.engineering?.type !== 'frontend'
  /** 计划阶段保留孺牛管理入口，技术配置未启用时提示用户先确认配置。 */
  const handleShowRuniuApis = (): void => {
    if (canOpenRuniuApis) {
      setActiveView('runiuApis')
      return
    }
    message.info('请先在「技术配置」中选择前后端工程，启用一号通登录和孺牛，然后确认技术配置。')
  }
  const internalDebugPanelProps: ComponentProps<typeof InternalApiDebugPanel> = {
    workspaceRoot, contracts: developmentPlanningApiContracts, artifacts: applicationLifecycle?.developmentArtifacts,
    selectionRequest: workspaceOnLeft && assistantTool?.type === 'internal-api-debug'
      ? assistantTool.selectionRequest : internalDebugSelectionRequest,
    catalogLoading: planningCatalogStatus?.loading, catalogError: planningCatalogStatus?.error,
    onCatalogRetry: onPlanningCatalogRetry, control: previewRuntime.control, logsOpen: internalDebugLogsOpen,
    onLogsOpenChange: (open) => setInternalDebugLogsScope(open ? internalDebugScope : undefined)
  }
  // 恢复入口与对话显隐分离：设计阶段在中央唯一展示，其他阶段保留底部原位置。
  const recoveryNotice = !planningStopPending ? (
    <WorkbenchRecoveryNotice workspace={workspaceRoot} noticeId={globalErrorNoticeId}
      inline={isDesignPhase || sessionRecoveryInline}>
      {revisionHandoffErrorVisible && revisionHandoffFailure ? (
        <AgentErrorCard title="返回开发阶段失败" error={revisionHandoffFailure.error}
          retryLabel="重新同步" onRetry={() => { void retryRevisionDevelopmentHandoff() }} />
      ) : activeConnectionState.status !== 'healthy' ? (
        <ConnectionStatusBanner connection={activeConnectionState}
          scope={activeConnectionState === previewRuntime.connection ? 'preview' : 'backend'}
          onReconnect={activeConnectionState === previewRuntime.connection ? () => { void previewRuntime.reconnect() }
            : isApplicationPlanningPhase ? onReconcilePlanning : () => { void refreshExecutionRecoveryLifecycle() }} />
      ) : isApplicationPlanningPhase && sessionPlanningFailureState?.endRequested ? (
        <AgentErrorCard title="任务尚未结束"
          error={sessionPlanningFailureState.recoveryActionError || '正在等待后台退出，请稍候。'}
          retryLabel="重试结束任务" retrying={sessionPlanningFailureState.transportState === 'running'}
          onRetry={() => { void stopPlanningAndPersist().catch((reason) => {
            if (!isAuthenticationFailure(reason)) message.error(formatError(reason, '结束任务失败'))
          }) }} />
      ) : currentRecoveryIncident ? (
        <RecoverySurface actionDisabled={isApplicationPlanningPhase &&
          (planningState?.transportState === 'running' || planningState?.transportState === 'reconciling')}
          activeExecutionRecovery={activeExecutionRecovery} currentWorkflow={latestWorkflowForDisplay}
          isApplicationPlanningPhase={isApplicationPlanningPhase}
          onExecuteRecoveryAction={(recovery, advice) => { void handleExecuteRecoveryAction(recovery, advice) }}
          onRetryCurrentRecovery={(advice) => { void retryCurrentRecovery(advice) }} onRetryPlanning={handleRetryPlanning}
          planningState={sessionPlanningFailureState}
          recoveryError={isApplicationPlanningPhase ? sessionPlanningFailureState?.recoveryActionError : recoveryError}
          recoveryRunning={recoveryRunning} />
      ) : globalFallback.error === '找不到恢复入口，请手动发起流程。' ? (
        <RetryEntryNotice key={`${activeSession?.key || draftKey}:retry-entry`} />
      ) : globalFallback.error ? (
        <CodeReviewRetryAdvice enabled={Boolean(workflowCodeReviewRetry(activeWorkflow) || technicalFailureWorkflow)}
          actionLabel={workflowCodeReviewRetry(activeWorkflow) ? '重试代码审查' : '重试技术规划'}
          disabled={otherSessionExecutionLocked || recoveryRunning}
          onSubmit={(advice) => {
            if (workflowCodeReviewRetry(activeWorkflow)) void handleRetryCodeReview(advice)
            else handleRetryTechnicalPlanning(advice)
          }}>
        <AgentErrorCard title={lifecycleSyncError ? '工作区状态读取失败' : planningStateReadError ? '规划状态读取失败'
          : recoveryProjectionError ? '任务恢复状态读取失败' : technicalPlanningError ? '技术规划生成失败'
            : previewFallbackError ? '预览服务操作失败' : globalFallbackScopeDenied ? '无权修改该路径' : undefined}
          retryLabel={recoveryProjectionError ? '重新同步' : undefined}
          diagnostic={recoveryProjectionError && !lifecycleSyncError ? executionRecoveryReadDiagnostic(applicationLifecycle) : undefined}
          error={globalFallback.error} retryDisabled={Boolean(technicalPlanningError && (otherSessionExecutionLocked ||
            planningState?.transportState === 'running' || planningState?.transportState === 'reconciling'))}
          onRetry={globalFallbackScopeDenied ? undefined : pendingRevisionStart ? handleRetryPlanning
            : retryRecoveryProjection || currentPreviewRetry || (isApplicationPlanningPhase
              ? technicalFailureWorkflow ? handleRetryTechnicalPlanning : handleRetryPlanning
              : workflowCodeReviewRetry(activeWorkflow) ? () => { void handleRetryCodeReview() } : () => { void retryCurrentRecovery() })}
          retrying={recoveryRunning || revisionStartRetrying || recoveryProjectionSyncing ||
            Boolean(planningStateReadError && planningState?.transportState === 'reconciling')} />
        </CodeReviewRetryAdvice>
      ) : null}
    </WorkbenchRecoveryNotice>
  ) : <PlanningStopNotice />
  /** 中央确认继续使用原提交门禁；产物浏览不授予提交资格。 */
  const submitDesignArtifact = async (workflow: WorkflowRunPayload, answers: WorkflowClarificationAnswers,
    editedRequirementSpec?: Record<string, unknown>): Promise<void> => {
    if (sessionActionsLocked || requirementReviewLocked || planningHistoryOnly || otherSessionExecutionLocked) return
    const submit = (): Promise<void> => handleSubmitWorkflowClarification(workflow, answers, editedRequirementSpec)
    if (isStageAdvanceDecision(answers)) commitBeforeSend.requestAdvance(submit)
    else await submit()
  }
  /** 浏览切换保留未保存的需求正文，并只同步预览页，不运行产品动作。 */
  const selectDesignArtifact = (selection: DesignArtifactSelection): void => {
    if (prdDirty.current && !window.confirm('需求文档有未保存的修改，确认切换产物？')) return
    designArtifactView.select(selection)
    if (selection.type === 'ui-design' && selection.pageId) setUiDesignActivePageId(selection.pageId)
  }
  const currentDesignReview = designReviewWorkflow || currentPlanningWorkflow
  const selectedDesignPageId = designArtifactView.selection.type === 'ui-design' ? designArtifactView.selection.pageId : undefined
  const selectedDesignPage = selectedDesignPageId ? uiDesignPages.find((page) => page.pageId === selectedDesignPageId) : undefined
  const designConversationTitle = designArtifactView.selection.type === 'ui-design'
    ? selectedDesignPageId ? selectedDesignPage?.name || selectedDesignPageId : '设计清单' : '需求文档'
  const confirmationTarget = designConfirmationArtifact(currentDesignReview)
  const designConfirmationHere = designConfirmationVisibleForSelection(currentDesignReview, designArtifactView.selection)
  // 右侧推进与原 UI 确认使用同一组在途事实，浏览单页也不能绕过其他页面的生成任务。
  const designAdvanceDisabled = designStageAdvanceBlocked({
    pages: uiDesignPages,
    actingPageIds: uiDesignActingPageIds,
    savingReference: screenshotReferences.savingPageId !== undefined,
    workflowRunning: uiDesignGenerating
  })
  // 中央始终复用完整 UI 设计清单和单页面板；是否允许提交仍由当前审阅门与历史门禁决定。
  const selectedConfirmation = designArtifactView.selection.type === 'ui-design'
  const designConfirmation = selectedConfirmation && currentDesignReview ? (
      <div className={cx('design-artifact-content')} data-testid="current-design-artifact-confirmation">
        <WorkflowRunCard workflow={currentDesignReview} workspaceRoot={application.workspaceRoot}
          application={application} interactionAvailability="active"
          disabled={sessionActionsLocked || requirementReviewLocked || planningHistoryOnly || otherSessionExecutionLocked}
          onSubmitClarification={submitDesignArtifact} onSaveRequirementSpec={handleSaveRequirementSpec}
          uiDesignActivePageId={uiDesignActivePageId} onUiDesignActivePageChange={handleUiDesignActivePageChange}
          uiDesignActingPageIds={uiDesignActingPageIds} onUiDesignActingPageIdsChange={setUiDesignActingPageIds}
          uiDesignArtifactView={designArtifactView.selection.type === 'ui-design' ? { pageId: selectedDesignPageId } : undefined}
          uiDesignSourcePages={uiDesignPages}
          uiDesignReadOnly={planningHistoryOnly}
          rootPath={application.menus?.rootPath || '/'} uiDesignPreview
          onTransferToProductAgent={
            planningHistoryOnly || productConversationSendDisabled || workflowInputLocked
              ? undefined
              : handleInitialProductConversationSend
          } />
      </div>
    ) : undefined
  const designDocument = (
    <DocPanel content={requirementDocContent} workspaceRoot={application.workspaceRoot}
      docName="需求文档" title={designDocTitle} structuredDocument="requirement-doc"
      requirementSpec={requirementSpecForDoc} productPlan={requirementProductPlanForDoc}
      requirementSpecDiff={requirementSpecDiffForDoc} requirementSpecBaseline={requirementSpecBaselineForDoc}
      error={planningDocumentView.error} onRetry={planningDocumentView.retry}
      generating={designDocGenerating} sourceBlocked={designDocUpdating}
      structuredDocumentLoading={planningDocumentView.loading}
      onPrdDirty={(dirty) => { prdDirty.current = dirty }}
      onSavePrd={!planningHistoryOnly && currentPlanningWorkflow && !planningPhaseRunning
        ? (edit) => handleSaveRequirementSpec(currentPlanningWorkflow, edit) : undefined} />
  )
  const designWorkflowLocked = sessionActionsLocked || requirementReviewLocked ||
    planningHistoryOnly || otherSessionExecutionLocked || !planningWorkflowRequiresUserInput(currentDesignReview)
  const currentDesignClarificationMode = currentDesignReview
    ? planningWorkflowClarification(currentDesignReview)?.mode : undefined
  const currentDesignPhase = planningWorkflowPhase(currentDesignReview)
  return (
    <section
      className={cx(
        'ai-chat-panel',
        isDesignPhase && !versionReadOnly && 'design-artifacts-layout',
        workspaceOnLeft && 'development-workspace-left',
        showRightPanel && 'embedded-preview-open',
        // 全宽：右侧铺满、对话区归零（样式见 .right-panel-full）。
        (!isDesignPhase && rightPanelLayout === 'full' || assistantPanelEmpty) && 'right-panel-full',
        acceptanceAwaiting && 'acceptance-awaiting',
        acceptancePreviewFocus && 'acceptance-preview-focus',
        elementInspectionActive && 'element-inspection-active',
        splitDragging && 'split-dragging',
        isDesignPhase && !versionReadOnly && designArtifactView.conversationOpen &&
          designArtifactView.conversationLayout === 'full' && 'design-conversation-full'
      )}
      ref={panelRef}
      style={panelStyle}
    >
      <RequirementMaterialReferencesContext.Provider value={screenshotReferences}>
      {workspaceOnLeft && <ServiceStatusDrawer {...developmentPreview.drawer} />}
      {isDesignPhase && !versionReadOnly ? (
        <DesignArtifactWorkspace applicationId={application.id} workspaceRoot={application.workspaceRoot}
          planningCatalogStatus={planningCatalogStatus} onPlanningCatalogRetry={onPlanningCatalogRetry}
          workflow={currentDesignReview} selection={designArtifactView.selection} onSelect={selectDesignArtifact}
          pages={uiDesignPages} requirementsConfirmed={requirementsConfirmed}
          conversationOpen={designArtifactView.conversationOpen} readOnly={planningHistoryOnly}
          onOpenConversation={designArtifactView.openConversation}
          onConfirmRequirements={currentDesignReview && currentDesignClarificationMode === 'requirement_document_confirmation'
            ? () => submitDesignArtifact(currentDesignReview, { requirement_document_confirmation: '正确，继续规划' }) : undefined}
          confirmRequirementsDisabled={designWorkflowLocked || planningPhaseRunning}
          onSkipUiDesign={confirmationTarget === 'ui-design' && currentDesignReview &&
            currentDesignPhase === 'ui_confirmation' ? () => submitDesignArtifact(currentDesignReview, {
              // 跳过是用户对当前 UI 步骤的明确确认；复用原确认门，保留已有稿，不发起新生成。
              ui_design_confirmation: '跳过未生成页面，确认已有设计稿并继续', __applicationPlanningAction: 'confirm'
            }) : undefined}
          skipUiDesignDisabled={designAdvanceDisabled || designWorkflowLocked}
          onConfirmUiDesigns={confirmationTarget === 'ui-design' && currentDesignReview &&
            (currentDesignClarificationMode === 'ui_design_confirmation' || currentDesignPhase === 'ui_confirmation')
            ? () => submitDesignArtifact(currentDesignReview, {
              ui_design_confirmation: '确认全部设计稿', __applicationPlanningAction: 'confirm'
            }) : undefined}
          confirmUiDesignsDisabled={designAdvanceDisabled || designWorkflowLocked}
          onEnterPlanning={currentDesignReview && currentDesignClarificationMode === 'planning_stage_entry_confirmation'
            ? () => submitDesignArtifact(currentDesignReview, {
              planning_stage_entry: 'enter', __applicationPlanningAction: 'enter_planning'
            }) : undefined}
          enterPlanningDisabled={designAdvanceDisabled || designWorkflowLocked}
          designListInConfirmation={Boolean(designConfirmation)}
          notice={recoveryNotice}
          document={designDocument} confirmation={designConfirmation || (selectedDesignPageId ? (
            <UiDesignPreviewPanel activePageId={selectedDesignPageId} pages={selectedDesignPage ? [selectedDesignPage] : []}
              showPageList={false} selectionMissing={!selectedDesignPage}
              reading={uiDesignRead.loading} readError={uiDesignRead.error} onRetryRead={uiDesignRead.retry}
              code={selectedDesignPage?.code || ''} readOnly={planningHistoryOnly} generating={uiDesignGenerating}
              actingPageIds={uiDesignActingPageIds} onPageChange={handleUiDesignActivePageChange} />
          ) : undefined)} />
      ) : null}
      {versionReadOnly ? (
        // 历史分支：不保留历史会话，只提供应用文件与应用预览两个只读入口。
        <ReleasedVersionPanel
          application={application}
          pages={displayedPlanningPages}
          previewBaseUrl={runtimePreviewBaseUrl}
          previewErrorMessage={runtimePreviewLaunchError}
          revision={viewedBranchName}
          serviceControl={previewRuntime.control}
          workspaceRoot={workspaceRoot}
        />
      ) : (
        <div className={cx('ai-chat-assistant', isDesignPhase && (designArtifactView.conversationOpen
          ? 'design-conversation-visible' : 'design-conversation-hidden'))}>
          <SessionSidebar
            documentsOnly={isTechnicalPlanningPhase}
            temporaryChats={temporaryChats}
            planningCatalogStatus={planningCatalogStatus}
            onPlanningCatalogRetry={onPlanningCatalogRetry}
            activeSessionId={activeSessionId}
            deletingSessionId={deletingSessionId}
            forceCollapsed
            loadingSessions={loadingSessions}
            advancingSessionId={advancingSessionId}
            outlineLocked={false}
            frontendOnly={application.engineering?.type === 'frontend'}
            onBeforeNavigate={handleSidebarNavigation}
            onCreateFreeChatSession={activeWorkbenchPhase === 'development' ? undefined : handleCreateChatSession}
            onDeleteSession={handleDeleteSession}
            onOpenSession={handleOpenChatSession}
            onReturnWelcome={onReturnWelcome}
            onShowDataSources={handleShowDataSources}
            onShowExternalApis={handleShowExternalApis}
            onShowRuniuApis={handleShowRuniuApis}
            onShowSettings={handleShowSettings}
            onShowSkills={handleShowSkills}
            pages={displayedPlanningPages}
            pageTree={displayedPlanningPageTree}
            apiContracts={developmentPlanningApiContracts}
            entities={developmentPlanningEntities}
            {...artifactOutlineProps}
            currentBranch={application.branchName}
            dataSourcesActive={activeView === 'dataSources'}
            externalApisActive={activeView === 'externalApis'}
            runiuApisActive={activeView === 'runiuApis'}
            runiuEnabled={isTechnicalPlanningPhase || (activeWorkbenchPhase === 'development' && Boolean(canOpenRuniuApis))}
            dataSourcesEnabled={dataSourcesEnabled}
            sessionError={sessionError}
            sessionCreationDisabled={sessionCreationDisabled}
            historyReadOnly={planningHistoryOnly}
            sessionRunStates={displayedSessionRunStates}
            sessions={sessions}
            workbenchPhase={activeWorkbenchPhase}
            settingsActive={activeView === 'settings'}
            skillsActive={activeView === 'skills'}
            theme={theme}
            workspaceRoot={workspaceRoot}
          />
          {/* 技能/文件/设置已改为抽屉（见下方 WorkbenchDrawer），对话区不再被替换。 */}
          {
            <div className={cx('ai-chat-main')} style={{ display: assistantPanelEmpty ? 'none' : undefined }}>
              {isDesignPhase ? <header className={cx('design-conversation-heading')}>
                <span>修改：{designConversationTitle}</span>
                <Button type="text" aria-label="收起产物修改对话" onClick={designArtifactView.closeConversation}>收起</Button>
              </header> : null}
              {designArtifactView.conversationOpen ? designConversationLayoutControl : null}
              {workspaceOnLeft && <RightPanelTabs<string>
                ariaLabel="会话与任务计划"
                tabs={assistantTabs.tabs.map((tab) => ({
                  key: tab.key, available: true, closable: true, label: tab.label,
                  pending: tab.type === 'page-task-plan' || tab.type === 'workflow-plan'
                }))}
                active={assistantTabs.activeTab?.key}
                onChange={(key) => activateAssistantTab(assistantTabs.selectTab(key))}
                onCloseTab={closeAssistantTab}
              />}
              {workspaceOnLeft && <DevelopmentToolPanels key={workspaceRoot}
                active={assistantTool?.type} debugOpened={internalDebugAllowed && assistantTabs.allTabs.some((tab) => tab.type === 'internal-api-debug')}
                mapping={fieldMappingPanelProps} debug={internalDebugPanelProps} />}
              {assistantTool ? null : pagePlanView ? (
                <PageTaskPlanPanel
                  key={JSON.stringify([workspaceRoot, pagePlanView.apiContractId, pagePlanView.pageId])}
                  workspaceRoot={workspaceRoot}
                  pageId={pagePlanView.pageId}
                  apiContractId={pagePlanView.apiContractId}
                  label={pagePlanView.pageLabel}
                  refreshKey={JSON.stringify([planRefreshKey, applicationLifecycle?.revision])}
                  disabledReason={pageDevelopment.runtime
                    ? '当前任务正在执行，请等待本次任务结束。' : pageDevelopment.disabledReason}
                  onAction={handlePageDevelopment}
                />
              ) : workflowPlanView ? (
                dagConfirmationPlan && workflowPlanView.sessionKey === stageOutputSessionKey ? (
                  <StageOutputPanel confirmationPlan={dagConfirmationPlan}
                    confirmationTargetReview={dagConfirmationTargetReview} confirmationErrors={dagConfirmationErrors}
                    confirmationDisabled={loading || workspaceBusy || !dagConfirmationHasIdentity}
                    onConfirmationSubmit={(action) => { void handlePinnedDagConfirmation(action) }} />
                ) : <p role="status">当前没有待确认任务。</p>
              ) : workspaceOnLeft && !assistantTabs.activeTab ? null
                : workspaceOnLeft && loadingSessions ? (
                  <p role="status">正在切换会话…</p>
                ) : (
                <>
              {activeDetailTarget.type !== 'none' ? (
                <PageContextHeader
                  description={activeHeaderTarget.description}
                  keyFeatures={activeHeaderTarget.keyFeatures}
                  lastAnalyzedAt={activeSessionUpdatedAt}
                  pagePath={activeHeaderTarget.path}
                  pageTitle={activeHeaderTarget.title}
                  status={activeHeaderStatus}
                  targetType={activeHeaderTarget.type}
                  theme={theme}
                />
              ) : null}

              {previewError && (
                <div className={cx('preview-action-error')}>
                  <AgentErrorCard title="页面预览失败" error={previewError} />
                </div>
              )}

              <AuthorizationBootstrapRecoveryContext.Provider value={authorizationRecoveryNotice}>
                <BuiltinAuthorizationActionsContext.Provider value={builtinAuthorizationActions}>
              <MessageList
                designArtifactConversation={isDesignPhase}
                designConfirmationVisible={designConfirmationHere}
                designAdvanceDisabled={designAdvanceDisabled}
                designUiPages={uiDesignPages}
                relocatedUnitTestRunId={unitTestDecisionVisible ? duplicateUnitTestWorkflow?.runId : undefined}
                onRetryBuildTask={handleRetryBuildTask}
                onRepairBuildTask={handleRepairBuildTask}
                history={history}
                loadingHistory={loadingHistory}
                historyError={historyError}
                onLoadOlderMessages={loadOlderMessages}
                developmentNextStepContent={
                  !isApplicationPlanningPhase &&
                  latestWorkflowForDisplay &&
                  workflowClarification(latestWorkflowForDisplay)?.mode === 'development_target_selection' ? (
                    <NextDevelopmentGuide
                      key={latestWorkflowForDisplay.runId}
                      step={{
                        key: latestWorkflowForDisplay.runId,
                        reason: 'selection',
                        message: workflowClarification(latestWorkflowForDisplay)?.message
                      }}
                      tasks={nextDevelopmentTasks}
                      frontendOnly={isFrontendOnly}
                      disabled={loading || workflowInputLocked || otherSessionExecutionLocked || Boolean(pageDevelopment.runtime || pageDevelopment.disabledReason)}
                      loading={loadingSessions || !developmentPlanningReady}
                      catalogError={applicationLifecycle?.developmentArtifacts?.catalogError}
                      onStart={handleNextDevelopmentStart}
                    />
                  ) : nextDevelopmentStep ? (
                  <NextDevelopmentGuide
                    key={nextDevelopmentStep.key}
                    step={nextDevelopmentStep}
                    tasks={nextDevelopmentTasks}
                    frontendOnly={isFrontendOnly}
                    disabled={workflowInputLocked || otherSessionExecutionLocked || Boolean(pageDevelopment.runtime || pageDevelopment.disabledReason)}
                    disabledHint={pendingPlanActionable
                      ? '先处理待确认计划，再开始下一项'
                      : '当前任务结束后，即可开始下一项'}
                    loading={!developmentPlanningReady || !applicationLifecycle?.developmentArtifacts}
                    catalogError={applicationLifecycle?.developmentArtifacts?.catalogError}
                    onStart={handleNextDevelopmentStart}
                    onOpenCompletedTarget={completionShortcut ? handleOpenCompletedTarget : undefined}
                  />
                ) : undefined}
                applicationLifecycle={applicationLifecycle}
                applicationTemplatePreparationEligible={applicationTemplatePreparationEligible}
                codeChangeActionsDisabled={
                  loading || workflowInputLocked || otherSessionExecutionLocked
                }
                conversationRunning={conversationRunning}
                dagPendingPlanCompletion={dagPendingPlanCompletion}
                entityDesignSession={entityDesignChatActive}
                designPhasePlanning={isApplicationPlanningPhase}
                reusedExistingTemplate={reusingExistingTemplate}
                branchName={application.branchName}
                onOpenPendingDagConfirmation={handleOpenPendingDagConfirmation}
                // 开发空会话只展示页面/API 需求说明，不添加示例快捷入口。
                emptyContent={activeWorkbenchPhase === 'development'
                  ? <DevelopmentRequestGuide frontendOnly={isFrontendOnly} artifactFeedback={artifactFeedback} /> : !isApplicationPlanningPhase ? <></> : undefined}
                error={isApplicationPlanningPhase ? planningError : error}
                key={isDesignPhase ? JSON.stringify([activeSession?.key || draftKey, designArtifactKey(designArtifactView.selection)])
                  : activeSession?.key || draftKey}
                actionsDisabled={sessionActionsLocked || requirementReviewLocked || planningHistoryOnly || otherSessionExecutionLocked}
                loading={
                  isApplicationPlanningPhase
                    ? businessPlanningSessionActive && (!isDesignPhase || designConversationBusy) &&
                      (planningState?.transportState === 'running' ||
                        planningState?.recovery?.classification === 'running')
                    : loading
                }
                messages={designMessages}
                apiDesignSavedMappingKeys={apiDesignSavedMappingKeys}
                onOpenApiDesignConfig={handleOpenApiDesignConfig}
                onOpenCodeChangeFile={handleOpenCodeChangeFile}
                onOpenRevisionSession={handleOpenRevisionSession}
                onRetryTemplateGeneration={
                  templateGenerationRecoverable
                    ? onRetryTemplateGeneration
                    : templateReconcileRetryable
                      ? onRetryTemplateReconcile
                      : undefined
                }
                // 卡片上的「确认并返回设计阶段 / 确认并进入计划阶段」不经过输入框，
                // 点一下就直接跳阶段；这类推进同样要在没保存时先拦一下。
                // 其余澄清（阶段内审批、验收等）原样提交，见 isStageAdvanceDecision。
                onSubmitClarification={async (
                  workflow,
                  answers,
                  editedRequirementSpec
                ): Promise<void> => {
                  if (sessionActionsLocked || requirementReviewLocked || planningHistoryOnly) return
                  const submit = (): Promise<void> =>
                    handleSubmitWorkflowClarification(workflow, answers, editedRequirementSpec)
                  if (!isStageAdvanceDecision(answers)) {
                    await submit()
                    return
                  }
                  // 被拦下时立刻返回：这次提交要等用户选完才发，甚至可能不发，
                  // 这里没有可等的 Promise，只能如实返回"还没提交"。
                  commitBeforeSend.requestAdvance(submit)
                }}
                onReviseConfirmedTechnicalPlan={
                  isTechnicalPlanningPhase ? handleInitialProductConversationSend : undefined
                }
                onTransferToProductAgent={
                  planningHistoryOnly || !currentPlanningWorkflow || productConversationSendDisabled || workflowInputLocked
                    ? undefined
                    : async (instruction: string): Promise<void> => {
                        // 把 UI 调整输入框里的结构性变更请求（新增/删除整个页面）
                        // 转给产品意图识别路径。复用下方 ChatComposer 同款提交流程：
                        // 创建 DESIGN 线程并提交 design_change_request。
                        const trimmed = instruction.trim()
                        if (!trimmed) return
                        setGeneratingDetailTargetKey('')
                        planningNewRoundRef.current = true
                        lastUiDesignRunIdRef.current = undefined
                        appendPlanningUserMessage({ design_change_request: trimmed })
                        try {
                          await onSubmitPlanningClarification(
                            currentPlanningWorkflow,
                            {},
                            undefined,
                            undefined,
                            trimmed
                          )
                        } catch (reason) {
                          message.error(
                            reason instanceof Error ? reason.message : '转交产品 Agent 失败，请重试。'
                          )
                        }
                      }
                }
                reviseConfirmedTechnicalPlanDisabled={
                  productConversationSendDisabled || workflowInputLocked
                }
                application={application}
                onStartIterationPlanning={async (request) => {
                  if (planningHistoryOnly) return
                  appendPlanningUserMessage({ design_change_request: request })
                  await onStartIterationPlanning(request)
                }}
                workspaceRoot={application.workspaceRoot || undefined}
                commitDisabled={loading || workspaceBusy}
                uiDesignActivePageId={uiDesignActivePageId}
                onUiDesignActivePageChange={handleUiDesignActivePageChange}
                uiDesignActingPageIds={uiDesignActingPageIds}
                onUiDesignActingPageIdsChange={setUiDesignActingPageIds}
                onSaveRequirementSpec={handleSaveRequirementSpec}
                rootPath={application.menus?.rootPath || '/'}
                onEnterDevelopment={handleEnterDevelopment}
                generatingTemplate={generatingTemplate}
                templateGenerationOrphaned={templateGenerationOrphaned}
                templateReconcileRetryable={templateReconcileRetryable}
                planningState={businessPlanningSessionActive && !planningHistoryOnly &&
                  (!isDesignPhase || designQuestionHere || designConfirmationHere || designConversationBusy) ? planningState : undefined}
              />
                </BuiltinAuthorizationActionsContext.Provider>
              </AuthorizationBootstrapRecoveryContext.Provider>

              {milestoneCommitReminderProps && (
                <MilestoneCommitReminder
                  {...milestoneCommitReminderProps}
                  disabled={loading || workspaceBusy}
                />
              )}

              {/* 发送前提交门禁（取代原来常驻的「设计文档已确认，可保存为设计版本」提醒框）：
                  产品对话输入框在检测到未提交变更时先弹这个轻量确认框，选完再发。
                  提交本身复用 MilestoneCommitModal，文件清单/勾选/校验都只有一份实现。 */}
              <CommitBeforeSendModal
                eligibleCount={commitBeforeSend.eligibleCount}
                onCancel={commitBeforeSend.handleGateCancel}
                onDefer={commitBeforeSend.handleDeferAndAdvance}
                onReview={commitBeforeSend.handleReview}
                visible={commitBeforeSend.gateVisible}
              />
              <MilestoneCommitModal
                commit={commitBeforeSend.commit}
                disabled={loading || workspaceBusy || designArtifactsSettling}
                title="保存当前改动为版本"
              />

              {!isDesignPhase && recoveryNotice}

              {planningStopPending ? (!isDesignPhase ? <PlanningStopNotice /> : null) : planningHistoryOnly ? (
                planningHistoryNoticeVisible(activeWorkbenchPhase) ? <PlanningHistoryNotice access={planningAccess} onReturn={() => {
                  const destination = planningAccess.destination
                  if (!destination) return
                  const current = allSessions.find((session) =>
                    session.workbenchPhase === destination &&
                    planningSessionOwnsThread(session, planningState?.threadId))
                  if (destination === 'development' && runningDevelopmentExecution) {
                    void handleOpenApplicationSession(runningDevelopmentExecution.identity.sessionId)
                  } else if (destination !== 'development' && current) {
                    void handleOpenApplicationSession(current.id)
                  } else switchPhase(destination)
                }} /> : null
              ) : developmentPlanningBlock && !currentSessionExecuting ? (
                <PlanningTaskNotice block={developmentPlanningBlock} onReturn={handleReturnToCurrentPlanning} />
              ) : showSessionExecutionLock ? (
                <SessionExecutionLockDock
                  phaseLabel={phaseExecutionLabel}
                  sessionTitle={phaseExecutionSessionTitle}
                  status={phaseExecutionStatus}
                  onOpenSession={
                    applicationOwnerSession
                      ? () => {
                        void handleOpenApplicationSession(applicationOwnerSession.id)
                      }
                      : pendingPlanOwnedByOtherSession && pendingDagSession
                        ? () => {
                          void handleOpenApplicationSession(pendingDagSession.id)
                        }
                        : undefined
                  }
                />
              ) : previewRuntime.repairSession ? (
                <PreviewRepairControls
                  repair={previewRuntime.repairState}
                  busy={previewRuntime.repairBusy}
                  onAction={previewRuntime.act}
                  onRevision={(message) => {
                    void createDevelopmentConversation('预览修复：正式修订').then((identity) => {
                      setDraftByKey(identity.key, message)
                      switchPhase('development')
                    })
                  }}
                />
              ) : !entityDesignChatActive &&
                !acceptanceAwaiting &&
                (endingPlan || shouldRenderPlanExecutionDock(displayedPlanExecutionMode, conversationActive)) ? (
                <WorkspaceDebugDock
                  controlsOnly={conversationActive}
                  activeWorkflow={activeWorkflow}
                  builtinPatchContent={builtinPatchContent}
                  copy={copy}
                  initialResumeFrom={workflowResumeNode(activeWorkflow, scopedExecution?.phase)}
                  loading={loading}
                  onSend={(options) => sendWithBuiltinPatch(options, () =>
                    planExecutionShowsDebugResume(displayedPlanExecutionMode) && activeWorkflow
                      ? handleResumePlan(options)
                      : handleSend(options))}
                  onStopGenerating={handleStopCurrentGeneration}
                  rightContent={
                    <PlanExecutionDock
                      dependencyLocked={targetExecutionContext.dependencyLocked}
                      execution={scopedExecution}
                      developmentTotals={developmentTotals}
                      mode={endingPlan || displayedPlanExecutionMode === 'idle' ? 'stopping' : displayedPlanExecutionMode}
                      testEntryGate={applicationLifecycle?.testEntryGate}
                      onAccept={handleAcceptPreview}
                      onConfirmInteraction={handleConfirmPlanInteraction}
                      ending={endingPlan}
                      onEnd={async () => {
                        await handleEndPlan(currentWorkbenchWorkflow?.runId)
                      }}
                      onOpenPreview={() => void handleOpenFullscreenPreview()}
                    />
                  }
                  stopping={stopping}
                  workspaceBusy={workflowInputLocked}
                  workspaceRoot={workspaceRoot}
                />
              ) : (
                <>
                  <ChatComposer
                    key={artifactFeedback || 'default'}
                    artifactFeedback={artifactFeedback}
                    activeWorkflow={activeWorkflow}
                    builtinPatchContent={builtinPatchContent}
                    copy={copy}
                    debugStage={
                      isDesignPhase
                        ? 'design'
                        : isTechnicalPlanningPhase
                          ? 'planning'
                          : 'development'
                    }
                    draft={draft}
                    focusRequest={pageModificationFocusRequest}
                    initialResumeFrom={
                      isDesignPhase
                        ? 'design_intent_analysis'
                        : isTechnicalPlanningPhase
                          ? 'technical_planning'
                          : workflowResumeNode(activeWorkflow, scopedExecution?.phase)
                    }
                    inspectedElementContext={artifactFeedback ? undefined : inspectedElementContext}
                    inputDisabled={acceptanceInputDisabled}
                    loading={currentGenerationLoading}
                    onDraftChange={setComposerDraft}
                    onInspectedElementContextClear={() => setInspectedElementContext(undefined)}
                    onSelectedSkillsChange={(value) => setSelectedSkillsByKey(draftKey, value)}
                    placeholder={
                      artifactFeedback === 'api-contract' ? '描述这个接口的契约需要调整的内容…'
                      : artifactFeedback === 'ui-design' ? '描述这个页面的设计稿需要调整的内容…' : acceptanceInputDisabled
                        ? '验收阶段不可发送消息'
                        : isTechnicalPlanningPhase
                          ? '可以询问方案或提出修改意见，输入 @ 指定要执行的节点…'
                          : productConversationAvailable
                            ? PRODUCT_CONVERSATION_PLACEHOLDER
                            : undefined
                    }
                    showScopeConfirmationToggle={
                      artifactFeedback !== 'api-contract' &&
                      !acceptanceInputDisabled &&
                      !productConversationAvailable &&
                      !isApplicationPlanningPhase
                    }
                    initialScopeConfirmationEnabled={
                      activeWorkflow?.summary.status === 'requires_user_input' &&
                      [
                        'direct_modification_clarification',
                        'implementation_fix_confirmation'
                      ].includes(String(activeWorkflow.summary.clarification?.mode || ''))
                        ? activeWorkflow.summary.clarification?.confirmScopeBeforeExecution
                        : undefined
                    }
                    sendDisabled={productConversationSendDisabled}
                    sendDisabledHint={
                      planningReturnedToDesign
                        ? '已返回需求阶段，请完成上游确认后重新进入计划阶段。'
                        : productConversationSendDisabled
                        ? PRODUCT_CONVERSATION_RUNNING_HINT
                        : undefined
                    }
                    // 产品阶段始终使用 Product Coordinator；完成态修改再进入 formal revision。
                    // 当前节点的澄清和确认只能通过上方结构化卡片提交，不能劫持普通输入语义。
                    // 产品对话分支过一层发送门禁：有未提交变更时这次发送会被暂存，
                    // 用户选完「稍后 / 审阅并提交」再由 hook 放行。
                    // 开发阶段这条输入框不在这里拦 —— 它发出的请求即使被判定为跳阶段，
                    // 也一定会先落到「正式修改确认」卡上，由上面的 onSubmitClarification 拦。
                    onSend={
                      productConversationAvailable
                        ? async (workflowDebug, _confirmScope, conversation) => {
                          if (workflowDebug?.enabled && (isDesignPhase || isTechnicalPlanningPhase)) {
                            const debugStage = isDesignPhase ? 'design' : 'planning'
                            commitBeforeSend.requestAdvance(() =>
                              handleApplicationPlanningNodeSend(workflowDebug, debugStage)
                            )
                            return
                          }
                          commitBeforeSend.requestAdvance(() => handleProductConversationSend(conversation))
                        }
                        : (options, confirmScope) => sendWithBuiltinPatch(options, () =>
                          handleConversationSend(options, confirmScope))
                    }
                    onStopGenerating={handleStopCurrentGeneration}
                    stopping={stopping}
                    selectedSkills={selectedSkills}
                    workspaceBusy={workflowInputLocked}
                    workspaceBusyHint={artifactFeedback === 'api-contract' && pendingPlanActionable
                      ? '请先处理待确认的任务计划' : undefined}
                    workspaceRoot={workspaceRoot}
                  />
                  {!entityDesignChatActive &&
                    displayedPlanExecutionMode !== 'idle' &&
                    !conversationActive ? (
                    <WorkspaceDebugDock
                      activeWorkflow={activeWorkflow}
                      builtinPatchContent={builtinPatchContent}
                      copy={copy}
                      initialResumeFrom={workflowResumeNode(activeWorkflow, scopedExecution?.phase)}
                      loading={currentGenerationLoading}
                      onSend={(options) => sendWithBuiltinPatch(options, () => handleSend(options))}
                      onStopGenerating={handleStopCurrentGeneration}
                      stopping={stopping}
                      workspaceBusy={workflowInputLocked}
                      workspaceRoot={workspaceRoot}
                    />
                  ) : null}
                </>
              )}
                </>
              )}
            </div>
          }
          {!showRightPanel && layoutControl}
        </div>
      )}

      {(activeView === 'dataSources' && !isFrontendOnly) || activeView === 'externalApis' ? (
        <DataSourcesDrawer
          allowDebug={(activeWorkbenchPhase === 'development' || isTechnicalPlanningPhase) && !versionReadOnly}
          key={`${workspaceRoot}:${activeView}`}
          mode={activeView === 'externalApis' ? 'external_api' : 'database'}
          referencedExternalApiId={
            application.engineering?.type === 'frontend' ? application.engineering.backendSourceId : undefined
          }
          theme={theme}
          workspaceRoot={workspaceRoot || ''}
          onNavigationGuard={registerSourceNavigationGuard}
          onBackToFieldMapping={currentMappingJourney?.destination === 'sources' ? handleBackToFieldMapping : undefined}
          onClose={() => { if (currentMappingJourney?.destination === 'sources') handleBackToFieldMapping(); else setActiveView('chat') }}
        />
      ) : null}

      {activeView === 'runiuApis' && workspaceRoot && canOpenRuniuApis && (
        isTechnicalPlanningPhase || activeWorkbenchPhase === 'development'
      ) && (
        <RuniuApiManager
          key={workspaceRoot}
          theme={theme}
          workspace={workspaceRoot}
          onClose={handleCloseRuniuApis}
        />
      )}

      {/* 技能与应用设置共用同一个抽屉，避免切换时右侧预览按钮闪现。 */}
      {activeView === 'skills' || activeView === 'settings' ? (
        <WorkbenchDrawer
          label={activeView === 'skills' ? '技能' : '应用设置'}
          onClose={() => setActiveView('chat')}
          size="wide"
        >
          {activeView === 'skills' ? (
            <SkillsPage
              onClose={() => setActiveView('chat')}
              onSkillDisabled={handleSkillDisabled}
              theme={theme}
            />
          ) : (
            <SettingsPage
              application={application}
              onClose={() => setActiveView('chat')}
              onOpenExternalApis={() => setActiveView('externalApis')}
              phase={activeWorkbenchPhase}
            />
          )}
        </WorkbenchDrawer>
      ) : null}

      {/* 分隔条只在分栏态存在：隐藏与全宽没有可拖的边界。 */}
      {!assistantPanelEmpty && showRightPanel && rightPanelLayout === 'split' && (
        <div
          aria-label="拖动调整右侧面板宽度"
          aria-orientation="vertical"
          aria-valuenow={Math.round(assistantPanelRatio * 100)}
          className={cx('panel-split-handle', splitDragging && 'dragging')}
          aria-disabled={elementInspectionActive}
          onKeyDown={elementInspectionActive ? undefined : handlePanelSplitKeyDown}
          onMouseDown={elementInspectionActive ? undefined : handlePanelSplitDragStart}
          role="separator"
          tabIndex={elementInspectionActive ? -1 : 0}
          title="拖动调整左右面板宽度"
        />
      )}

      {/* 设计阶段的修改抽屉隐藏后，在右边缘保留原三档控件以便重新展开。 */}
      {isDesignPhase && !designArtifactView.conversationOpen ? designConversationLayoutControl : null}

      {/* 三档布局统一控制屏幕右侧内容；分栏时贴分隔条，隐藏或全屏时贴最右边线。 */}
      {workspaceOnLeft && !assistantPanelEmpty && (showRightPanel || rightPanelLayout !== 'split') ? (
        <RightPanelLayoutControl
          layoutLocked={acceptancePreviewFocus}
          onChange={handleRightPanelLayoutChange}
          value={workspaceOnLeft && rightPanelLayout !== 'split'
            ? rightPanelLayout === 'full' ? 'hidden' : 'full'
            : rightPanelLayout}
        />
      ) : null}

      {!isFrontendOnly && !workspaceOnLeft && !isApplicationPlanningPhase && workspaceRoot ? (
        <div
          className={cx('embedded-preview-pane', 'workspace-pane')}
          style={{
            display: showRightPanel && rightPanel?.type === 'field-mapping' ? undefined : 'none'
          }}
        >
          <RightPanelTabs
            tabs={displayedWorkspaceTabs}
            active="field-mapping"
            onChange={openDisplayedWorkspaceTab}
            onClose={() => {
              setRightPanel(undefined)
              setRightPanelLayout('hidden')
            }}
          />
          <RightPanelContent layoutControl={showRightPanel && rightPanel?.type === 'field-mapping' ? layoutControl : undefined}>
            <FieldMappingWorkspace key={workspaceRoot} {...fieldMappingPanelProps} />
          </RightPanelContent>
        </div>
      ) : null}

      {!workspaceOnLeft && showRightPanel && internalDebugVisible && application.workspaceRoot && (
        <div className={cx('embedded-preview-pane', 'workspace-pane')}>
          <RightPanelTabs tabs={displayedWorkspaceTabs} active={displayedWorkspaceTab}
            onChange={openDisplayedWorkspaceTab} onClose={() => {
              setRightPanel(undefined)
              setRightPanelLayout('hidden')
            }} />
          <RightPanelContent layoutControl={layoutControl}>
            <InternalApiDebugPanel key={internalDebugScope}
              workspaceRoot={application.workspaceRoot}
              selectionRequest={internalDebugSelectionRequest}
              contracts={developmentPlanningApiContracts} artifacts={applicationLifecycle?.developmentArtifacts}
              catalogLoading={planningCatalogStatus?.loading}
              catalogError={planningCatalogStatus?.error}
              onCatalogRetry={onPlanningCatalogRetry}
              control={previewRuntime.control} logsOpen={internalDebugLogsOpen}
              onLogsOpenChange={(open) => setInternalDebugLogsScope(open ? internalDebugScope : undefined)} />
          </RightPanelContent>
        </div>
      )}

      {showRightPanel && rightPanel?.type === 'outline' && (
        <div className={cx('embedded-preview-pane', 'workspace-pane')}>
          <RightPanelTabs
            serviceAction={serviceAction}
            tabs={displayedWorkspaceTabs}
            active={displayedWorkspaceTab}
            onChange={openDisplayedWorkspaceTab}
            action={activeWorkbenchPhase === 'development' ? (
              <StartTestingButton gate={applicationLifecycle?.testEntryGate}
                disabled={versionReadOnly || loading || workspaceBusy || Boolean(retryState?.running)}
                onStart={handleStartApplicationTesting} />
            ) : undefined}
            onClose={activeWorkbenchPhase === 'development' ? undefined : () => {
              setRightPanel(undefined)
              setRightPanelLayout('hidden')
            }}
          />
          <div className={cx('workspace-content')}>
            <DevelopmentArtifactsPanel
              onReturnToStage={(phase) => handleSidebarNavigation(() => switchPhase(phase))}
              documentsOnly={isTechnicalPlanningPhase}
              hideEntityGroup={workspaceOnLeft}
              frontendOnly={application.engineering?.type === 'frontend'}
              planningWorkflow={isTechnicalPlanningPhase && !enteringPlanningStage ? currentPlanningWorkflow : undefined}
              technicalPlanning={isTechnicalPlanningPhase && workspaceRoot ? <TechnicalPlanningWorkspace
                enteringStage={enteringPlanningStage}
                takeRevisionFeedback={(thread, gate, name) => {
                  const entry = contractRevisionEntry.current
                  if (!entry || entry.thread !== thread || entry.gate !== gate || entry.name !== name) return
                  contractRevisionEntry.current = undefined
                  return entry.feedback
                }}
                inventoryBaseline={contractInventoryRef.current?.root === workspaceRoot && contractInventoryRef.current.scope === iterationToken &&
                  contractInventoryRef.current.from !== currentPlanningWorkflow?.threadId
                  ? contractInventoryRef.current.baseline : undefined}
                onInventoryConfirmed={() => { contractInventoryRef.current = undefined }}
                onReviseRequirements={productConversationSendDisabled || workflowInputLocked || !currentPlanningWorkflow
                  ? undefined : (request, baseline) => handleInitialProductConversationSend(request, 'requirements', baseline)}
                onOpenSources={(type) => {
                  if (type === 'runiu') handleShowRuniuApis()
                  else setActiveView(type === 'table' ? 'dataSources' : 'externalApis')
                }}
                sourcesOpen={activeView === 'dataSources' || activeView === 'externalApis' || activeView === 'runiuApis'}
                key={workspaceRoot}
                workspaceRoot={workspaceRoot}
                applicationId={application.id}
                frontendOnly={application.engineering?.type === 'frontend'}
                workflow={currentPlanningWorkflow}
                plan={technicalPlanForDoc}
                product={productPlanForDoc}
                baseline={asWorkflowRecord(planningDocumentWorkflow?.state?.technical_plan_baseline)}
                documentsLoading={technicalPlanViewLoading}
                documentsError={planningDocumentView.error}
                readOnly={planningHistoryOnly || !currentPlanningWorkflow}
                generating={planningPhaseRunning}
                preparingTemplate={Boolean(generatingTemplate)}
                templateError={templateGenerationRecoverable || templateReconcileRetryable
                  ? planningState?.error || '应用模板准备尚未完成，请重试。' : undefined}
                onRetryTemplate={templateGenerationRecoverable ? onRetryTemplateGeneration
                  : templateReconcileRetryable ? onRetryTemplateReconcile : undefined}
                onRetryPlanning={!planningPhaseRunning && planningState?.recovery?.canContinue
                  ? async () => { await onRetryPlanning?.() } : undefined}
                onSubmit={async (answers) => {
                  if (!currentPlanningWorkflow) throw new Error('当前技术规划正在同步。')
                  if (answers.__applicationPlanningAction === 'confirm_planning_step' ||
                    answers.__applicationPlanningAction === 'edit_planning_step' ||
                    answers.__applicationPlanningAction === 'prepare_application_template' ||
                    answers.__applicationPlanningAction === 'back_to_technical_configuration') {
                    await onSubmitPlanningClarification(currentPlanningWorkflow, answers)
                    return
                  }
                  await handleSubmitWorkflowClarification(currentPlanningWorkflow, answers, undefined, true)
                }}
                onEnterDevelopment={handleEnterDevelopment}
              /> : undefined}
              layoutControl={layoutControl}
              onDevelopmentAction={handlePageDevelopment}
              onConfirmPagePlan={openPageTaskPlan}
              onShowPageTaskDetails={openPageTaskDetails}
              onModifyPage={openPageModification}
              onConfirmEndpointPlan={openEndpointTaskPlan}
              onModifyEndpoint={openEndpointModification}
              onModifyContract={workspaceOnLeft ? (target, label) => openEndpointModification(target, label, 'api-contract') : undefined}
              onShowEndpointDetails={openEndpointTaskDetails}
              onDebugEndpoint={(target) => openInternalDebugTab(JSON.stringify([target.apiContractId, target.endpointId]))}
              generationDetailsDisabledReason={generationDetailsDisabledReason}
              onUnitTestDecisionVisibilityChange={setUnitTestDecisionVisible}
              developmentDisabledReason={pageDevelopment.disabledReason}
              pageDevelopmentRuntime={pageDevelopment.runtime}
              currentBranch={application.branchName}
              outlineExecution={retryExecution || sessionDevelopment.outlineExecution}
              outlineFailure={!retryState?.running && retryState?.issue
                ? { target: retryState.target, issue: retryState.issue } : undefined}
              outlineRevision={applicationLifecycle?.revision}
              stoppingDevelopment={endingPlan || stopping || retryState?.stopping}
              onStopDevelopment={async (runId) => sessionDevelopment.executionIdentity && !(retrySelected && retryState?.running)
                ? handleEndPlan(runId, sessionDevelopment.executionIdentity) : developmentRetry.stop(runId)}
              transferDisabledReason={sessionCreationDisabledReason}
              pageDesign={pageDesign}
              planningCatalogStatus={planningCatalogStatus}
              onPlanningCatalogRetry={onPlanningCatalogRetry}
              onConfigureApi={(target) => handleOpenApiDesignConfig(target)}
              developmentArtifacts={applicationLifecycle?.developmentArtifacts}
              apiContracts={developmentPlanningApiContracts}
              entities={developmentPlanningEntities}
              detailLabel={artifactDetailLabel}
              apiTarget={apiTarget}
              apiDesignRefreshKey={apiDesignRefreshKey}
              pageArtifactWorkflow={currentWorkbenchWorkflow}
              pageArtifactRefreshKey={JSON.stringify([
                planRefreshKey,
                applicationLifecycle?.revision,
                latestWorkflowForDisplay?.runId,
                latestWorkflowForDisplay?.summary.status,
                latestWorkflowForDisplay?.summary.phase,
                latestWorkflowForDisplay?.state?.buildSummary,
                Array.isArray(latestWorkflowForDisplay?.state?.smallTaskTasks)
                  ? latestWorkflowForDisplay.state.smallTaskTasks.map((task) => [
                    asWorkflowRecord(task)?.id, asWorkflowRecord(task)?.status
                  ]) : undefined,
                apiDesignRefreshKey,
                pageDevelopment.runtime?.stage,
                pageDevelopment.runtime?.tasks
              ])}
              initialUiDesignPageId={uiDesignActivePageId}
              onPreviewArtifactPage={workspaceOnLeft ? developmentPreview.previewPage : runtimePreviewBaseUrl ? (path) => {
                const url = composePreviewUrl(runtimePreviewBaseUrl, path)
                if (url) setRightPanel({ type: 'preview', url, requestKey: url })
              } : undefined}
              previewPrompt={workspaceOnLeft && !developmentPreview.ready ? developmentPreview.status : undefined}
              onShowArtifactFiles={(filePath) => setRightPanel({ type: 'source', filePath })}
              workspaceRoot={workspaceRoot}
              outlineLocked={false}
              pages={displayedPlanningPages}
              pageTree={displayedPlanningPageTree}
              {...artifactOutlineProps}
            />
            {retryState?.stage !== 'deletion' && retryWorkflow?.summary.status === 'requires_user_input' && workflowClarification(retryWorkflow) &&
              !['unit_test_confirmation', 'build_task_plan_confirmation', 'feature_verification_confirmation',
                'feature_verification_review'].includes(workflowClarification(retryWorkflow)?.mode || '') && (
              <WorkflowRunCard workflow={retryWorkflow} workspaceRoot={workspaceRoot}
                application={application} disabled={retryState?.running}
                interactionAvailability="active"
                onOpenApiDesignConfig={(target) => handleOpenApiDesignConfig(target)}
                onSubmitClarification={async (_workflow, answers) => { await developmentRetry.submit(answers) }} />
            )}
          </div>
        </div>
      )}

      {showRightPanel && rightPanel?.type === 'doc' && (
        <div className={cx('embedded-preview-pane', 'workspace-pane')}>
          <RightPanelTabs
            serviceAction={serviceAction}
            tabs={displayedWorkspaceTabs}
            active={displayedWorkspaceTab}
            onChange={openDisplayedWorkspaceTab}
            onClose={isApplicationPlanningPhase ? undefined : () => {
              setRightPanel(undefined)
              setRightPanelLayout('hidden')
            }}
          />
          <RightPanelContent layoutControl={layoutControl}>
            {isDesignPhase && activeDesignDocKey === 'ui-design' ? (
              <UiDesignPreviewPanel
                activePageId={uiDesignActivePage?.pageId || ''}
                reading={uiDesignRead.loading}
                readError={uiDesignRead.error || uiDesignRead.pageErrors[uiDesignActivePage?.pageId || '']}
                onRetryRead={uiDesignRead.retry}
                code={uiDesignActivePageCode}
                generating={uiDesignGenerating}
                actingPageIds={uiDesignActingPageIds}
                onPageChange={setUiDesignActivePageId}
                pages={uiDesignPages}
              />
            ) : isApplicationPlanningPhase ? (
              <DocPanel
                content={requirementDocViewActive ? requirementDocContent : designDocContent}
                workspaceRoot={application.workspaceRoot}
                onPrdDirty={(dirty) => { prdDirty.current = dirty }}
                onSavePrd={!planningHistoryOnly && currentPlanningWorkflow && !planningPhaseRunning
                  ? (edit) => handleSaveRequirementSpec(currentPlanningWorkflow, edit)
                  : undefined}
                onReviseAuthorization={planningHistoryOnly ? undefined : () => {
                  // 保留尚未发送的修改意见，只补充上游目标，避免点击入口覆盖用户草稿。
                  setDraftByKey(draftKey, draft.trim()
                    ? `@需求设计 ${draft.replace(/@(技术规划|需求设计|UI设计)\s*/g, '')}`
                    : '@需求设计 请修改角色与权限：')
                  message.info('请在输入框补充修改意见，发送后将返回需求阶段重新确认。')
                }}
                docName={designDocName}
                error={planningDocumentView.error}
                onRetry={planningDocumentView.retry}
                generating={designDocGenerating}
                productPlan={
                  requirementDocViewActive ? requirementProductPlanForDoc : productPlanForDoc
                }
                requirementSpec={requirementSpecForDoc}
                requirementSpecDiff={requirementSpecDiffForDoc}
                requirementSpecBaseline={requirementSpecBaselineForDoc}
                technicalPlan={
                  requirementDocViewActive
                    ? requirementTechnicalPlanForDoc
                    : technicalPlanForDoc
                }
                technicalPlanStatus={technicalPlanBaselineStatus(currentPlanningWorkflow, technicalPlanForDoc)}
                technicalPlanBaseline={['failed', 'cancelled', 'stopped'].includes(String(currentPlanningWorkflow?.summary.status))
                  ? undefined : asWorkflowRecord(planningDocumentWorkflow?.state?.technical_plan_baseline)}
                technicalPlanUpdating={technicalPlanViewActive && planningPhaseRunning}
                frontendOnly={application.engineering?.type === 'frontend'}
                sourceBlocked={designDocUpdating}
                technicalPlanReviewKey={`${JSON.stringify(planningDocumentRefs?.technical_plan)}:${rightPanel?.type === 'doc' ? rightPanel.reviewKey || '' : ''}`}
                structuredDocument={
                  technicalPlanViewActive
                    ? 'technical-plan'
                    : requirementDocViewActive
                      ? 'requirement-doc'
                      : undefined
                }
                structuredDocumentLoading={
                  planningDocumentView.loading || (technicalPlanViewActive &&
                    (technicalPlanViewLoading || planningAccess.transitioning === true ||
                      (!technicalPlanForDoc && planningPhaseRunning)))
                }
                title={designDocTitle}
              />
            ) : (
              <DocPanel
                content={designDocContent}
                docName={designDocName}
                generating={designDocGenerating}
                title={designDocTitle}
              />
            )}
          </RightPanelContent>
        </div>
      )}

      {showRightPanel && rightPanel?.type === 'review-report' && (
        <div className={cx('embedded-preview-pane', 'workspace-pane')}>
          <RightPanelTabs
            tabs={displayedWorkspaceTabs}
            active={displayedWorkspaceTab}
            onChange={openDisplayedWorkspaceTab}
            onClose={() => {
              setRightPanel(undefined)
              setRightPanelLayout('hidden')
            }}
          />
          <RightPanelContent layoutControl={layoutControl}>
            <DocPanel
              content={reviewReportContent}
              docName="审查报告"
              error={reviewReportError}
              generating={reviewReportLoading}
              title={reviewReportPath}
            />
          </RightPanelContent>
        </div>
      )}

      {showRightPanel && rightPanel?.type === 'test-report' && (
        <div className={cx('embedded-preview-pane', 'workspace-pane')}>
          <RightPanelTabs
            tabs={displayedWorkspaceTabs}
            active={displayedWorkspaceTab}
            onChange={openDisplayedWorkspaceTab}
            onClose={() => {
              setRightPanel(undefined)
              setRightPanelLayout('hidden')
            }}
          />
          <RightPanelContent layoutControl={layoutControl}>
            <TestReportDocument
              content={testReportContent}
              error={testReportError}
              generating={testReportLoading}
              title={testReportPath}
              workspaceRoot={application.workspaceRoot}
            />
          </RightPanelContent>
        </div>
      )}

      {previewPane && (
        <div
          aria-hidden={preloadingAcceptancePreview ? true : undefined}
          className={cx(
            'embedded-preview-pane',
            preloadingAcceptancePreview && 'preview-pane-preloading'
          )}
        >
          <RightPanelTabs
            serviceAction={serviceAction}
            tabs={displayedWorkspaceTabs}
            active={displayedWorkspaceTab}
            onChange={openDisplayedWorkspaceTab}
          />
          {/* 预览及其内联抽屉仅占用剩余高度，避让会动态换行的保存提示和验收底栏。 */}
          <RightPanelContent layoutControl={preloadingAcceptancePreview ? undefined : layoutControl}>
            <BrowserPreviewPanel
              key={previewPane.acceptanceLoadKey ?? previewPane.pageRequest?.key}
              externalBrowser={externalBrowserPreview}
              inspectionDisabled={activeWorkbenchPhase === 'acceptance'}
              serviceControl={serviceControl}
              onOpenPreviewService={workspaceOnLeft ? () => developmentPreview.showService('preview') : undefined}
              application={application}
              pages={displayedPlanningPages}
              requestKey={previewPane.requestKey}
              requestedUrl={previewPane.url}
              previewBaseUrl={runtimePreviewBaseUrl}
              selectedPagePath={previewPane.pageRequest?.path ??
                (activeHeaderTarget.type === 'page' ? activeHeaderTarget.path : '/')}
              errorMessage={runtimePreviewLaunchError}
              onRequestedPageLoad={
                preloadingAcceptancePreview ? revealAcceptancePreview : undefined
              }
              onInspectingChange={setElementInspectionActive}
              onElementContextChange={handleInspectedElement}
            />
          </RightPanelContent>
          {acceptanceAwaiting && !currentAcceptancePreview && (
            <div className={cx('acceptance-footer')}>
              <div className={cx('acceptance-footer-notices')}>
                {/* 验收是质量门禁通过后的稳定边界，此时把工作区自动快照成一个独立
                  commit（与模板 baseline 同一性质），让"验收通过那一刻"有可回滚的落点。
                  结果照模板卡的做法展示出来 —— 自动提交由平台发起、用户没参与写信息，
                  不显示就成了黑盒。

                  不能自动提交时（有暂存内容、含敏感文件、读不到状态）降级为手动提醒，
                  由用户自己审阅，不替他做决定。 */}
                <AcceptanceCommitDock
                  workspaceRoot={application.workspaceRoot || ''}
                  disabled={loading || workspaceBusy || acceptanceRejecting}
                  renderManualReview={() => (
                    <MilestoneCommitReminder
                      inline
                      workspaceRoot={application.workspaceRoot || ''}
                      title="代码已通过自动检查，可先创建版本"
                      defaultCommitMessage="Z000000-0000 #comment chore: 保存当前模块代码"
                      milestoneId={`${application.id}:quality-gate-${application.branchName || ''}`}
                      disabled={loading || workspaceBusy}
                      hideWhenUnavailable
                    />
                  )}
                />
              </div>
              <AcceptanceDecisionDock
                disabled={loading || workspaceBusy || acceptanceRejecting || acceptanceSubmitting}
                submitting={acceptanceSubmitting}
                onAccept={handleAcceptanceApprove}
                onReject={() => void handleAcceptanceReject()}
              />
            </div>
          )}
        </div>
      )}

      {showRightPanel && rightPanel?.type === 'source' && (
        <div className={cx('embedded-preview-pane', 'workspace-pane')}>
          <RightPanelTabs
            serviceAction={serviceAction}
            tabs={displayedWorkspaceTabs}
            active={displayedWorkspaceTab}
            onChange={openDisplayedWorkspaceTab}
          />
          <RightPanelContent layoutControl={layoutControl}>
            <SourcePanel
              workspaceRoot={application.workspaceRoot || ''}
              initialFilePath={
                rightPanel.filePath ?? (activePageOption
                  ? `frontend/src/pages/${activePageOption.key || activePageOption.pageId}/index.tsx`
                  : undefined)
              }
            />
          </RightPanelContent>
        </div>
      )}

      {showRightPanel && rightPanel?.type === 'stage-output' && (
        <div className={cx('embedded-preview-pane', 'workspace-pane')}>
          <RightPanelTabs
            tabs={displayedWorkspaceTabs}
            active={displayedWorkspaceTab}
            onChange={openDisplayedWorkspaceTab}
            onClose={() => {
              setRightPanel(undefined)
              setRightPanelLayout('hidden')
            }}
          />
          <RightPanelContent layoutControl={layoutControl}>
            {stageOutputMatchesSession ? (
              rightPanel.view === 'confirmation' && dagConfirmationPlan ? (
                <StageOutputPanel
                  confirmationDisabled={
                    loading ||
                    workspaceBusy ||
                    !stageOutputWorkflow ||
                    !dagConfirmationHasIdentity ||
                    workflowInteractionAvailability(stageOutputWorkflow, applicationLifecycle) !==
                    'active'
                  }
                  confirmationErrors={dagConfirmationErrors}
                  confirmationPlan={dagConfirmationPlan}
                  confirmationTargetReview={dagConfirmationTargetReview}
                  onConfirmationSubmit={(action: WorkflowBuildTaskPlanConfirmation) => {
                    void handlePinnedDagConfirmation(action)
                  }}
                />
              ) : hasOwnedPendingPlan ? (
                <Alert
                  message="待确认任务内容缺失"
                  description="未能取得待确认的任务内容，请重试以重新读取当前任务状态。"
                  action={
                    <Button
                      onClick={() => {
                        void refreshExecutionRecoveryLifecycle()
                      }}
                    >
                      重试
                    </Button>
                  }
                  showIcon
                  type="error"
                />
              ) : null
            ) : null}
          </RightPanelContent>
        </div>
      )}

      {showRightPanel && codeDiffPanel && (
        <div className={cx('embedded-preview-pane', 'diff-detail-pane')}>
          <RightPanelContent layoutControl={layoutControl}>
            <CodeDiffDetailPanel
              codeChanges={codeDiffPanel.codeChanges}
              selectedPath={codeDiffPanel.selectedPath}
              onClose={() => {
                setRightPanel(undefined)
              }}
            />
          </RightPanelContent>
        </div>
      )}
      </RequirementMaterialReferencesContext.Provider>
    </section>
  )
}

/** 把授权或修复范围选择转换为 Workflow 可恢复的结构化答案文本。 */
function planInteractionAnswer(
  interactionType: string,
  decision: 'reject' | 'once' | 'always'
): string {
  if (interactionType === 'repair_scope_confirmation') {
    return decision === 'reject' ? '拒绝修复范围' : '批准修复范围'
  }
  if (decision === 'always') return '始终允许'
  if (decision === 'once') return '仅本次允许'
  return '拒绝执行'
}
