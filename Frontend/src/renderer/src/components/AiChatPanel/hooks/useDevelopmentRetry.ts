import { useRef, useState } from 'react'
import { AgUiChatSession, AgUiRunError, type SendWorkflowMessageOptions } from '../../../service/agUiAgent'
import type { ApplicationConfig, ApplicationLifecycle, EditorMode, WorkflowClarificationAnswers, WorkflowRunPayload } from '../../../typings'
import type { ArtifactDevelopmentTarget, PageDevelopmentRequest, PageDevelopmentRuntime } from '../../../service/pageArtifacts'
import { buildClarificationContinuationMessage } from '../components/WorkflowRunCard'
import { pageDevelopmentEntryPhase } from '../pageDevelopmentPresentation'
import { deletionStep, developmentIssue, type DevelopmentIssue } from '../components/DevelopmentArtifactsPanel/PageDevelopmentIssue'
import { notifyWorkflow } from '../../../service/desktopNotification'

/** 重试只使用工程事实与请求级 AG-UI 流；不创建、读取或保存聊天会话。 */
export function useDevelopmentRetry(
  application: ApplicationConfig, editorMode: EditorMode,
  onLifecycle: (lifecycle: ApplicationLifecycle) => void,
  refreshLifecycle?: () => Promise<boolean>
) {
  const lock = useRef(false)
  const execution = useRef<{ session: AgUiChatSession; settled: Promise<void> }>()
  const workflowRef = useRef<WorkflowRunPayload>()
  const stoppingRef = useRef(false)
  const [state, setState] = useState<{
    workspaceRoot: string; target: ArtifactDevelopmentTarget; running: boolean
    stopping?: boolean
    planConfirmation?: PageDevelopmentRuntime['planConfirmation']
    deletionStep?: PageDevelopmentRuntime['deletionStep']
    stage: PageDevelopmentRuntime['stage']; workflow?: WorkflowRunPayload; issue?: DevelopmentIssue
  }>()
  /** 接收当前流的权威投影，不把消息正文或任务状态写入聊天存储。 */
  const execute = async (
    target: ArtifactDevelopmentTarget, stage: PageDevelopmentRuntime['stage'],
    message: string, options: Partial<SendWorkflowMessageOptions>, threadId?: string,
    onPlanConfirmed?: () => void, targetLabel?: string
  ): Promise<boolean> => {
    if (lock.current) throw new Error('当前应用正在执行，请等待本次任务结束。')
    lock.current = true
    const workspaceRoot = application.workspaceRoot || ''
    const session = new AgUiChatSession(threadId)
    let settle!: () => void
    execution.current = { session, settled: new Promise<void>((resolve) => { settle = resolve }) }
    workflowRef.current = undefined
    const confirmingPlan = options.pageDevelopment?.action === 'confirm'
    setState({ workspaceRoot, target, running: true, stage: confirmingPlan ? 'planning' : stage,
      planConfirmation: confirmingPlan ? 'pending' : undefined })
    let planConfirmed = false
    /** 产物入口没有聊天会话，保留实际页面或接口身份供点击时打开概览。 */
    const notifyResult = (workflow: WorkflowRunPayload, failed = false): void => {
      if (stoppingRef.current) return
      notifyWorkflow({
        application, phase: 'development', failed,
        developmentStage: options.pageDevelopment?.action === 'retry_task' ? 'build' : stage,
        unitTestDecision: options.pageDevelopment?.unitTestDecision || options.clarificationAnswers?.unit_test_confirmation,
        label: targetLabel,
        artifact: target.pageId !== undefined ? { type: 'page', pageId: target.pageId }
          : { type: 'endpoint', apiContractId: target.apiContractId, endpointId: target.endpointId }
      }, workflow)
    }
    /** 流中更新只保存在当前工作台内存，失败快照同样保留供定位。 */
    const receive = (workflow: WorkflowRunPayload): void => {
      workflowRef.current = workflow
      const phase = workflow.summary.phase || ''
      // 摘要中的入口阶段不代表确认成功；只以本请求的 Build 开始事件解除等待。
      const confirmationStarted = confirmingPlan && workflow.events.some((event) =>
        event.type === 'workflow.node.started' && event.nodeName === 'build' && event.status === 'running')
      const newlyConfirmed = !planConfirmed && confirmationStarted
      if (confirmationStarted) planConfirmed = true
      const currentStage = stage === 'deletion' ? 'deletion' : confirmingPlan && !planConfirmed ? 'planning'
        : phase === 'feature_verification' ? 'feature_verification'
        : phase.startsWith('unit_test') || phase === 'test_phase_confirmation'
        ? 'unit_test' : phase === 'build' ? 'build'
          : confirmingPlan ? 'build'
            : phase === 'prepare_build_tasks' || phase === 'inspect_workspace' ? 'planning' : stage
      setState((current) => current && ({ ...current, workflow, stage: currentStage,
        deletionStep: stage === 'deletion' ? deletionStep(workflow) : undefined,
        planConfirmation: confirmingPlan ? planConfirmed ? 'confirmed' : 'pending' : undefined }))
      // 确认请求只有提交正式计划后才发出 Build 开始事件；收到即关闭视图，不等待开发结束。
      if (newlyConfirmed) onPlanConfirmed?.()
    }
    try {
      // 新线程先登记清理身份，后续澄清沿用同一线程，不写入聊天列表。
      const sessions = window.devAgentStudio?.sessions
      if (options.pageDevelopment && sessions) {
        await sessions.trackDevelopmentThread({ workspaceRoot, editorMode, threadId: session.threadId })
      }
      const result = await session.sendMessage(message, {
        workspaceRoot, application, editorMode, conversation: false,
        ...options, onWorkflow: receive, onApplicationLifecycle: onLifecycle
      })
      if (result.workflow) receive(result.workflow)
      if (result.workflow?.summary.status === 'failed')
        throw new AgUiRunError(result.workflow.summary.message || '执行失败，请查看当前任务。', { workflow: result.workflow })
      if (result.workflow) notifyResult(result.workflow)
      return true
    } catch (reason) {
      if (reason instanceof AgUiRunError && reason.workflow) {
        receive(reason.workflow)
        notifyResult(reason.workflow, true)
      }
      if (!stoppingRef.current) {
        const error = reason instanceof Error ? reason : new Error('开发操作失败。')
        const issue = developmentIssue(error, stage, options.pageDevelopment?.action === 'restart')
        setState((current) => current && ({ ...current, issue }))
        // 文件入口把具体错误交回所属步骤或任务行，不能再由宿主追加通用横幅。
        if (options.pageDevelopment) throw error
      }
      return false
    } finally {
      // 主流程结束后再读取已提交的进度，遗漏最后一帧也不会锁住测试入口。
      if (workspaceRoot && !stoppingRef.current) await refreshLifecycle?.()
      lock.current = stoppingRef.current
      setState((current) => current && ({ ...current, running: stoppingRef.current }))
      settle()
    }
  }
  /** 复用原结束任务合同：先排空当前客户端，再由 Backend 结束精确 Run 并释放占用。 */
  const stop = async (runId?: string): Promise<boolean> => {
    const current = execution.current
    const targetRunId = runId || workflowRef.current?.runId
    if (!targetRunId || stoppingRef.current) return false
    const session = current?.session || new AgUiChatSession()
    const workspaceRoot = state?.workspaceRoot || application.workspaceRoot || ''
    stoppingRef.current = true
    lock.current = true
    setState((value) => value && ({ ...value, stopping: true, issue: undefined }))
    try {
      if (current) {
        await session.stop()
        await current.settled
      }
      const result = await session.sendMessage('结束当前计划。', {
        workspaceRoot, application, editorMode, conversation: false,
        planControlAction: 'end', planControlRunId: targetRunId, onApplicationLifecycle: onLifecycle
      })
      if (result.workflow?.summary.status !== 'completed')
        throw new Error(result.workflow?.summary.message || '尚未确认任务结束，请重试。')
      setState((value) => value && ({ ...value, workflow: result.workflow, running: false }))
      return true
    } finally {
      stoppingRef.current = false
      lock.current = session.hasActiveRun()
      setState((value) => value && ({ ...value, stopping: false, running: lock.current }))
    }
  }
  /** 每次从当前文件创建独立执行，不携带 sessionId 或原聊天消息身份。 */
  const retry = (request: PageDevelopmentRequest, label: string, stage?: PageDevelopmentRuntime['stage'],
    onPlanConfirmed?: () => void): Promise<boolean> => {
    const target: ArtifactDevelopmentTarget = request.pageId === undefined
      ? { apiContractId: request.apiContractId, endpointId: request.endpointId } : { pageId: request.pageId }
    if (request.action === 'delete') {
      return execute(target, 'deletion', `确认删除${request.pageId ? '页面' : '接口'}「${label}」。`,
        { pageDevelopment: request }, undefined, undefined, label)
    }
    const phase = pageDevelopmentEntryPhase(request, stage)
    const entryStage = phase === 'feature_verification' ? 'feature_verification' : phase === 'unit_test' ? 'unit_test' : phase === 'build' ? 'build'
      : phase === 'inspect_workspace' ? 'planning' : 'prerequisites'
    return execute(target, entryStage,
      `继续开发：${label}`, { pageDevelopment: request }, undefined, onPlanConfirmed, label)
  }
  /** 重试遇到新的确认仍等待用户，回答沿该执行上下文提交，不保存聊天。 */
  const submit = (answers: WorkflowClarificationAnswers): Promise<boolean> => {
    const workflow = state?.workflow
    if (!state || !workflow) return Promise.resolve(false)
    return execute(state.target, state.stage, buildClarificationContinuationMessage(workflow, answers), {
      clarificationAnswers: answers,
      resumeReference: { runId: workflow.runId, threadId: workflow.threadId },
      resumeExecutionRunId: workflow.runId
    }, workflow.threadId)
  }
  return { state: state?.workspaceRoot === application.workspaceRoot ? state : undefined, retry, submit, stop }
}
