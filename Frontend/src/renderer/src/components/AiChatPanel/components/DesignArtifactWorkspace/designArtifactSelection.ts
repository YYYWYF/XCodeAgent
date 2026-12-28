import { useCallback, useEffect, useRef, useState } from 'react'
import type { WorkflowRunPayload } from '../../../../typings'
import {
  planningWorkflowClarification, planningWorkflowPhase, planningWorkflowRequiresUserInput
} from '../../../../service/applicationPlanningWorkflowState'
import { planningReviewIdentity } from '../MessageList/productConversationPresentation'
import type { AgentChatMessage, RightPanelLayout } from '../../types'

export type DesignArtifactSelection =
  | { type: 'document'; key: 'requirement-spec' }
  | { type: 'ui-design'; pageId?: string }
  | { type: 'material'; materialId: string }

/** 产物身份只划分浏览与修改上下文，不参与会话、检查点或确认资格。 */
export function designArtifactKey(selection: DesignArtifactSelection): string {
  return selection.type === 'material' ? `material:${selection.materialId}`
    : selection.type === 'ui-design' ? `ui-design:${selection.pageId || ''}` : 'requirement-spec'
}

/** 未指定页面的工作流消息只归属节点对应的文档或设计清单，不借用当前选中页。 */
export function designConversationArtifactKey(workflow?: WorkflowRunPayload): string | undefined {
  const phase = planningWorkflowPhase(workflow)
  if (['requirements', 'product_planning'].includes(phase)) return 'requirement-spec'
  if (['ui_confirmation', 'planning_stage_entry'].includes(phase)) return 'ui-design:'
  return undefined
}

/** 从原会话投影当前产物的修改记录；材料只读，未归属消息不猜测为单页修改。 */
export function designConversationMessages(messages: AgentChatMessage[], selection: DesignArtifactSelection): AgentChatMessage[] {
  if (selection.type === 'material') return []
  const key = designArtifactKey(selection)
  let roundKey: string | undefined
  return messages.filter((message) => {
    if (message.role === 'user') roundKey = message.designArtifactKey
    const owner = message.designArtifactKey || (message.role === 'assistant'
      ? roundKey || designConversationArtifactKey(message.workflow) : undefined)
    return owner === key
  })
}

/** 当前加载反馈跟随实际提交的产物，不把其他产物的运行显示为本产物正在回复。 */
export function designConversationRunningHere(messages: AgentChatMessage[], selection: DesignArtifactSelection,
  workflow?: WorkflowRunPayload): boolean {
  if (selection.type === 'material') return false
  const latest = messages[messages.length - 1]
  const owner = latest?.designArtifactKey || designConversationArtifactKey(workflow)
  return owner === designArtifactKey(selection)
}

/** 判断当前正式确认或阶段推进属于哪个产物，不从历史消息推断可操作状态。 */
export function designConfirmationArtifact(workflow?: WorkflowRunPayload): 'document' | 'ui-design' | undefined {
  const mode = workflow ? planningWorkflowClarification(workflow)?.mode : undefined
  if (mode === 'requirement_document_confirmation') return 'document'
  const phase = planningWorkflowPhase(workflow)
  if (mode === 'ui_design_confirmation' || mode === 'planning_stage_entry_confirmation' ||
    ['ui_confirmation', 'planning_stage_entry'].includes(phase)) return 'ui-design'
  return undefined
}

/** 全量 UI 确认与计划入口同属设计产物，浏览具体页面时也保留右侧推进卡。 */
export function designConfirmationVisibleForSelection(
  workflow: WorkflowRunPayload | undefined,
  selection: DesignArtifactSelection
): boolean {
  const target = designConfirmationArtifact(workflow)
  if (target === 'document') return selection.type === 'document'
  if (target === 'ui-design') return selection.type === 'ui-design'
  return false
}

/** 汇总右侧推进卡与原 UI 确认共用的在途条件，失败、取消和未生成页面不阻塞推进。 */
export function designStageAdvanceBlocked(input: {
  pages: Array<{ status?: string }>
  actingPageIds: string[]
  savingReference: boolean
  workflowRunning: boolean
}): boolean {
  return input.workflowRunning || input.savingReference || input.actingPageIds.length > 0 ||
    input.pages.some((page) => ['queued', 'generating', 'stopping'].includes(page.status || ''))
}

/** 只为当前确认门的实际澄清表单或能力阻断提示自动展开右侧抽屉。 */
export function designClarificationRequiresDrawer(workflow?: WorkflowRunPayload): boolean {
  if (!workflow || !planningWorkflowRequiresUserInput(workflow)) return false
  const clarification = planningWorkflowClarification(workflow)
  if (clarification?.status !== 'requires_user_input') return false
  switch (clarification.mode) {
    case 'ask_user_question':
    case 'authorization_operation_action_resolution':
      return Array.isArray(clarification.questions) && clarification.questions.length > 0
    case 'authorization_capability_not_supported':
      return true
    default:
      // 文档与 UI 的确认提示也在 questions 中，但不展示填写表单；直接使用中央确认按钮。
      return false
  }
}

/** 保持产物浏览独立于执行，只在新阶段首次到达时定位产物，仅在有待澄清事项时自动展开右侧抽屉。 */
export function useDesignArtifactSelection(scope: string, enabled: boolean, workflow?: WorkflowRunPayload) {
  const [selection, setSelection] = useState<DesignArtifactSelection>({ type: 'document', key: 'requirement-spec' })
  const [conversationKey, setConversationKey] = useState<string>()
  const [layout, setLayout] = useState<'split' | 'full'>('split')
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const draftKey = `${scope}:${designArtifactKey(selection)}`
  /** 每个产物独立保留未发送内容，切换产物不把修改意见带到另一产物。 */
  const setDraft = useCallback((value: string | ((previous: string) => string)): void => {
    setDrafts((current) => ({ ...current, [draftKey]: typeof value === 'function' ? value(current[draftKey] || '') : value }))
  }, [draftKey])
  const synchronized = useRef<{ scope: string; stage?: string; conversationGate?: string }>({ scope })
  const mode = workflow ? planningWorkflowClarification(workflow)?.mode : undefined
  const phase = planningWorkflowPhase(workflow)
  const gateId = planningReviewIdentity(workflow) || workflow?.runId || ''

  useEffect(() => {
    if (synchronized.current.scope === scope) return
    synchronized.current = { scope }
    setSelection({ type: 'document', key: 'requirement-spec' })
    setConversationKey(undefined)
    setLayout('split')
  }, [scope])

  useEffect(() => {
    if (!enabled) return
    const target = designConfirmationArtifact(workflow)
    const stage = target || (['requirements', 'requirement_document', 'product_planning'].includes(phase) ? 'document' : undefined)
    if (stage && synchronized.current.stage !== stage) {
      synchronized.current.stage = stage
      setSelection(stage === 'ui-design' ? { type: 'ui-design' } : { type: 'document', key: 'requirement-spec' })
      setConversationKey(undefined)
    }
    // 只有存在真实待澄清问题/表单项时才自动弹起右侧抽屉；纯文档/UI/阶段确认已在中央提供按钮，不自动弹起。
    // 离开澄清门后重置去重标记，确保下一次出现新的澄清事项时能够再次自动弹起。
    const requiresDrawer = designClarificationRequiresDrawer(workflow)
    const conversationGate = requiresDrawer ? `${gateId}:${mode || 'clarification'}` : undefined
    if (conversationGate) {
      if (synchronized.current.conversationGate !== conversationGate) {
        synchronized.current.conversationGate = conversationGate
        const next: DesignArtifactSelection = { type: 'document', key: 'requirement-spec' }
        setSelection(next)
        setConversationKey(designArtifactKey(next))
      }
    } else if (workflow) {
      synchronized.current.conversationGate = undefined
    }
  }, [enabled, gateId, mode, phase, workflow])

  /** 切换产物只改变展示，收起上一个产物的对话，不清空草稿或停止任务。 */
  const select = useCallback((next: DesignArtifactSelection): void => {
    setSelection(next)
    setConversationKey(undefined)
  }, [])

  /** 修改面板只能关联可修改产物，材料永远保持只读。 */
  const openConversation = useCallback((): void => {
    if (selection.type !== 'material') setConversationKey(designArtifactKey(selection))
  }, [selection])

  /** 收起修改区保留运行和已输入内容，不提交任何产品动作。 */
  const closeConversation = useCallback((): void => setConversationKey(undefined), [])
  /** 三档布局共用原展开状态；隐藏只收起抽屉，重新打开时恢复上次分栏或全屏。 */
  const setConversationLayout = useCallback((next: RightPanelLayout): void => {
    if (next === 'hidden') {
      setConversationKey(undefined)
      return
    }
    setLayout(next)
    if (selection.type !== 'material') setConversationKey(designArtifactKey(selection))
  }, [selection])
  const conversationOpen = selection.type !== 'material' && conversationKey === designArtifactKey(selection)
  const conversationLayout: RightPanelLayout = conversationOpen ? layout : 'hidden'

  return { selection, select, openConversation, closeConversation, setConversationLayout,
    conversationLayout, draft: drafts[draftKey] || '', setDraft, conversationOpen }
}
