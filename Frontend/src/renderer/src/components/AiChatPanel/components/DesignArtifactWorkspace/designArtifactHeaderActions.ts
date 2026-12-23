import type { WorkflowRunPayload } from '../../../../typings'
import { planningWorkflowClarification, planningWorkflowPhase } from '../../../../service/applicationPlanningWorkflowState'
import type { DesignArtifactSelection } from './designArtifactSelection'

export type DesignHeaderActionKind =
  | 'back-to-document'
  | 'continue-clarification'
  | 'ai-edit'
  | 'confirm-requirements'
  | 'skip-ui-design'
  | 'configure-ui-design'
  | 'confirm-ui-designs'
  | 'enter-planning'

export type DesignHeaderAction = {
  kind: DesignHeaderActionKind
  label: string
  variant: 'default' | 'conversation' | 'primary'
  disabled?: boolean
  targetPageId?: string
}

export type DesignHeaderActionsInput = {
  selection: DesignArtifactSelection
  workflow?: WorkflowRunPayload
  pages: Array<{ pageId?: string; status?: string }>
  requirementsConfirmed: boolean
  designsConfirmed: boolean
  conversationOpen: boolean
  readOnly?: boolean
  hasConfirmRequirements?: boolean
  confirmRequirementsDisabled?: boolean
  hasSkipUiDesign?: boolean
  skipUiDesignDisabled?: boolean
  hasConfirmUiDesigns?: boolean
  confirmUiDesignsDisabled?: boolean
  hasEnterPlanning?: boolean
  enterPlanningDisabled?: boolean
}

/** 计算需求文档当前的待澄清问题数量，仅在需求未确认且处于提问模式时生效。 */
export function pendingRequirementClarificationCount(
  workflow: WorkflowRunPayload | undefined,
  requirementsConfirmed: boolean
): number {
  if (requirementsConfirmed || !workflow) return 0
  const clarification = planningWorkflowClarification(workflow)
  if (clarification?.mode !== 'ask_user_question') return 0
  return Array.isArray(clarification.questions) ? clarification.questions.length : 0
}

/** 结合原型语义计算需求文档或只读材料标题旁的状态标签。 */
export function resolveDesignHeaderTag(
  selection: DesignArtifactSelection,
  workflow: WorkflowRunPayload | undefined,
  requirementsConfirmed: boolean,
  readOnly = false
): string {
  if (selection.type === 'material') return '只读材料'
  if (readOnly) return '只读'
  if (requirementsConfirmed) return '已确认'
  const mode = workflow ? planningWorkflowClarification(workflow)?.mode : undefined
  if (mode === 'ask_user_question') {
    const count = pendingRequirementClarificationCount(workflow, requirementsConfirmed)
    return count > 0 ? `待澄清 ${count}` : '待澄清'
  }
  if (mode === 'requirement_document_confirmation') return '草稿待确认'
  return '待审阅'
}

/**
 * 按 Prototype 设计阶段规则推导中央产物标题区右上角按钮：
 * - 右侧抽屉展开时由抽屉承接当前产物的澄清、AI 修改与确认卡，标题区不重复堆叠同类按钮；
 * - 右侧抽屉收起后在标题区突出当前可执行动作（继续澄清、AI 对话修改、确认需求文档等）。
 */
export function resolveDesignHeaderActions(input: DesignHeaderActionsInput): DesignHeaderAction[] {
  const {
    selection, workflow, pages, requirementsConfirmed, designsConfirmed,
    conversationOpen, readOnly = false
  } = input
  if (selection.type === 'material') {
    return [{ kind: 'back-to-document', label: '返回需求文档', variant: 'default' }]
  }

  const phase = planningWorkflowPhase(workflow)
  const clarification = workflow ? planningWorkflowClarification(workflow) : undefined
  const mode = clarification?.mode
  const activePages = pages.filter((page) => page.status !== 'deleted')
  const pendingPage = activePages.find((page) => !['confirmed', 'skipped'].includes(page.status || ''))
  const skipUiDesignVisible = Boolean(
    !readOnly && input.hasSkipUiDesign && phase === 'ui_confirmation' && Boolean(pendingPage)
  )
  const skipUiDesignLabel = activePages.some((page) => ['confirmed', 'skipped'].includes(page.status || ''))
    ? '跳过剩余页面' : '跳过 UI 设计'
  const confirmUiDesignsVisible = Boolean(
    !readOnly && input.hasConfirmUiDesigns && !skipUiDesignVisible &&
    (mode === 'ui_design_confirmation' || phase === 'ui_confirmation')
  )
  const enterPlanningVisible = Boolean(
    !readOnly && input.hasEnterPlanning && mode === 'planning_stage_entry_confirmation'
  )

  if (selection.type === 'document') {
    if (readOnly) return []
    if (!requirementsConfirmed) {
      // 草稿期间展开右侧抽屉后，澄清问题、AI 修改与确认卡由抽屉接管，避免双份操作区。
      if (conversationOpen) return []
      if (mode === 'ask_user_question') {
        const count = pendingRequirementClarificationCount(workflow, requirementsConfirmed)
        return [{
          kind: 'continue-clarification',
          label: count > 0 ? `继续澄清（${count}）` : '继续澄清',
          variant: 'primary'
        }]
      }
      const actions: DesignHeaderAction[] = [
        { kind: 'ai-edit', label: 'AI 对话修改', variant: 'conversation' }
      ]
      if (mode === 'requirement_document_confirmation' && input.hasConfirmRequirements) {
        actions.push({
          kind: 'confirm-requirements',
          label: '确认需求文档',
          variant: 'primary',
          disabled: input.confirmRequirementsDisabled
        })
      }
      return actions
    }

    const actions: DesignHeaderAction[] = []
    if (!conversationOpen) {
      actions.push({ kind: 'ai-edit', label: 'AI 对话修改', variant: 'conversation' })
    }
    if (skipUiDesignVisible) {
      actions.push({
        kind: 'skip-ui-design',
        label: skipUiDesignLabel,
        variant: 'default',
        disabled: input.skipUiDesignDisabled
      })
    }
    if (enterPlanningVisible) {
      actions.push({
        kind: 'enter-planning',
        label: '进入计划阶段',
        variant: 'primary',
        disabled: input.enterPlanningDisabled
      })
    } else if (confirmUiDesignsVisible) {
      actions.push({
        kind: 'confirm-ui-designs',
        label: '确认全部设计稿',
        variant: 'primary',
        disabled: input.confirmUiDesignsDisabled
      })
    } else if (!designsConfirmed && pendingPage) {
      actions.push({
        kind: 'configure-ui-design',
        label: '配置设计稿',
        variant: 'primary',
        targetPageId: pendingPage.pageId
      })
    }
    return actions
  }

  const uiActions: DesignHeaderAction[] = [
    { kind: 'back-to-document', label: '返回需求文档', variant: 'default' }
  ]
  if (readOnly) return uiActions
  if (skipUiDesignVisible) {
    uiActions.push({
      kind: 'skip-ui-design',
      label: skipUiDesignLabel,
      variant: 'default',
      disabled: input.skipUiDesignDisabled
    })
  }
  if (!conversationOpen) {
    uiActions.push({ kind: 'ai-edit', label: 'AI 对话修改', variant: 'conversation' })
    if (enterPlanningVisible) {
      uiActions.push({
        kind: 'enter-planning',
        label: '进入计划阶段',
        variant: 'primary',
        disabled: input.enterPlanningDisabled
      })
    } else if (confirmUiDesignsVisible) {
      uiActions.push({
        kind: 'confirm-ui-designs',
        label: '确认全部设计稿',
        variant: 'primary',
        disabled: input.confirmUiDesignsDisabled
      })
    }
  }
  return uiActions
}
