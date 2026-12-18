import type { ProcessStepRecord, ToolCallRecord } from '../../service/agUiAgent'
import type {
  ChatSessionRevisionHandoff
} from '../../service/chatSessions'
import type {
  ChatMessageSkill,
  EditorMode,
  WorkflowRunPayload,
  WorkspaceCodeChangeSet
} from '../../typings'

export type AgentChatMessage = {
  id: number
  role: 'user' | 'assistant'
  content: string
  skills?: ChatMessageSkill[]
  workflow?: WorkflowRunPayload
  /** 工作流卡片已提交的最终操作结果，用于恢复历史状态。 */
  workflowCardResult?: 'confirmed' | 'cancelled' | 'submitted'
  /** 当前 assistant 轮次的模型或 Workflow 错误，统一交给错误卡片渲染。 */
  error?: string
  codeChanges?: WorkspaceCodeChangeSet
  toolCalls?: ToolCallRecord[]
  processSteps?: ProcessStepRecord[]
  /** 来源会话中的正式二次修改跳转回执。 */
  revisionHandoff?: ChatSessionRevisionHandoff
  createdAt: number
  /** 设计阶段规划占位标记：用户提交操作后追加的 assistant 占位消息，
   *  流式 chunk 到达前显示 loading 态；chunk 到达后清除。 */
  planningLoading?: boolean
  /** 产物修改对话的展示归属，不参与工作流执行、确认资格或会话身份。 */
  designArtifactKey?: string
}

/** 设计阶段右侧「文档」的产物 key，作为工作区 tab 使用。 */
export type WorkspaceDocKey =
  | 'requirement-spec'
  | 'product-plan'
  | 'technical-plan'
  | 'build-task-plan'
  | 'ui-design'

export type DebugSelectionRequest = {
  scope: string
  optionKey: string
  requestKey: string
}

export type RightPanelState =
  | { type: 'field-mapping' }
  | { type: 'internal-api-debug'; selectionRequest?: DebugSelectionRequest }
  | {
      type: 'preview'
      requestKey?: string
      url?: string
      acceptanceLoadKey?: string
      pageRequest?: { path: string; key: string }
    }
  | {
      type: 'diff'
      sessionKey: string
      codeChanges: WorkspaceCodeChangeSet
      selectedPath?: string
    }
  | { type: 'doc'; docKey?: WorkspaceDocKey; reviewKey?: string }
  | { type: 'test-report' }
  | { type: 'review-report' }
  | { type: 'source'; filePath?: string }
  | { type: 'outline' }
  | { type: 'process' }
  | {
      type: 'stage-output'
      sessionKey: string
      view?: 'stage' | 'confirmation'
    }

/**
 * 右侧工作区的三档布局：隐藏、分栏、全宽。
 *
 * 取代了原先布尔式的"右侧面板是否打开"——那只能表达开/关，无法表达"全宽覆盖"，
 * 也无法让分隔线上的三档控件有稳定的状态源。
 */
export type RightPanelLayout = 'hidden' | 'split' | 'full'

export type ChatCopy = Record<
  EditorMode,
  { title: string; description: string; placeholder: string; label: string }
>
