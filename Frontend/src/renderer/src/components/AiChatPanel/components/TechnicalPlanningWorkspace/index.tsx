import { CheckOutlined, ProfileOutlined } from '@ant-design/icons'
import { Alert, Button, Form, Input, Modal, Spin } from 'antd'
import { useEffect, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import type { ApplicationDraft, WorkflowClarificationAnswers, WorkflowRunPayload } from '../../../../typings'
import { planningWorkflowClarification, planningWorkflowPhase, planningWorkflowStage } from '../../../../service/applicationPlanningWorkflowState'
import { requestTechnicalConfiguration, technicalPlanningGate } from '../../../../service/technicalPlanningConfiguration'
import type { TechnicalPlanningConfiguration } from '../../../../service/technicalPlanningConfiguration'
import { cx } from '../../../../utils'
import TechnicalPlanReviewPanel from '../DocPanel/TechnicalPlanReviewPanel'
import TechnicalConfigurationForm, { technicalConfigurationFormValues, technicalConfigurationInput } from './TechnicalConfigurationForm'
import PlanningInventory, { type StepValue } from './PlanningInventory'
import './index.less'

const STEPS = [
  { title: '技术配置', description: '确认工程配置与后端能力' },
  { title: '页面/API 清单', description: '核对页面与应用 API' },
  { title: 'API 契约', description: '选择来源并逐个确认契约' },
  { title: '生成规划', description: '汇总已确认契约与页面绑定' },
  { title: '确认规划', description: '审阅后进入开发阶段' }
] as const

type TransitionKind = 'advancing' | 'returning' | 'generating' | null

type Props = {
  workflow?: WorkflowRunPayload
  applicationId: string
  workspaceRoot: string
  /** 当前应用是否处于纯前端模式，用于收敛步骤 3 的数据来源选项。 */
  frontendOnly?: boolean
  plan?: Record<string, unknown>
  product?: Record<string, unknown>
  baseline?: Record<string, unknown>
  documentsLoading?: boolean
  documentsError?: string
  readOnly: boolean
  generating: boolean
  preparingTemplate: boolean
  templateError?: string
  onOpenSources?: (type: 'table' | 'external') => void
  sourcesOpen?: boolean
  onSubmit: (answers: WorkflowClarificationAnswers) => Promise<void>
  onRetryTemplate?: () => void | Promise<unknown>
  onRetryPlanning?: () => void | Promise<unknown>
  onEnterDevelopment?: () => Promise<void>
}

/** 展示技术规划步骤，允许在明确进入开发前返回已经完成的步骤。 */
export default function TechnicalPlanningWorkspace({ workflow, workspaceRoot, applicationId, frontendOnly,
  plan, product, baseline, documentsLoading, documentsError, readOnly, generating, preparingTemplate,
  templateError, onOpenSources, sourcesOpen, onSubmit, onRetryTemplate, onRetryPlanning, onEnterDevelopment }: Props): ReactElement {
  const [form] = Form.useForm<ApplicationDraft>()
  const gate = technicalPlanningGate(workflow)
  const gateId = gate?.gateId
  const phase = planningWorkflowPhase(workflow)
  const waitingForEntry = !workflow || phase === 'planning_stage_entry'
  const clarification = workflow && planningWorkflowClarification(workflow)
  const mode = clarification?.mode
  const assembled = Boolean(clarification?.planningAssembly)
  const stage = planningWorkflowStage(workflow)
  const ready = stage === 'ready_for_workbench'
  const awaitingTemplate = stage === 'awaiting_application_template_generation'
  const reviewingPlan = mode === 'technical_plan_confirmation'
  const draft = reviewingPlan && plan?.confirmation_status === 'pending_user_confirmation'
  const retryGeneration = mode === 'technical_plan_generation_error' || mode === 'project_plan_dependency_validation_error'
  const retryTemplate = Boolean(!gate && templateError && onRetryTemplate)
  const [loadedConfig, setLoadedConfig] = useState<{ gateId: string; data: TechnicalPlanningConfiguration }>()
  const [input, setInput] = useState<StepValue>()
  const [reload, setReload] = useState(0)
  const [submitting, setSubmitting] = useState(false)
  const [transitionKind, setTransitionKind] = useState<TransitionKind>(null)
  const [failure, setFailure] = useState('')
  const [revising, setRevising] = useState(false)
  const [feedback, setFeedback] = useState('')
  const locked = useRef(false)
  const currentWorkflow = useRef(workflow)
  currentWorkflow.current = workflow
  // 缓存最近一次服务端确认的步骤号和第一步 gateId，避免 AG-UI 切换瞬间 interrupt 短暂清空导致页面闪烁。
  const lastStableStepRef = useRef<number>(1)
  const stepOneGateIdRef = useRef<string>('initial')
  if (gate?.step) {
    lastStableStepRef.current = gate.step
    if (gate.step === 1 && gate.gateId) stepOneGateIdRef.current = gate.gateId
  } else if (reviewingPlan || ready || awaitingTemplate || preparingTemplate || retryTemplate) {
    lastStableStepRef.current = 5
  } else if (retryGeneration) {
    lastStableStepRef.current = 4
  }

  const inSetupTransition = transitionKind === 'advancing' || transitionKind === 'returning'
  const inSetupSteps = Boolean(gate) || inSetupTransition
  // 新第一步门禁必须等待对应 gateId 的最新配置返回，避免回到第一步时短暂展示旧缓存的未锁定状态；
  // 从第一步向前推进的过渡帧保留刚提交的配置快照以防闪烁。
  const config = gate?.step === 1 && gateId
    ? (loadedConfig?.gateId === gateId ? loadedConfig.data : undefined)
    : (inSetupTransition ? loadedConfig?.data : undefined)
  const step = gate?.step
    ?? (inSetupTransition ? lastStableStepRef.current
      : (reviewingPlan || ready || awaitingTemplate || preparingTemplate || retryTemplate) ? 5
        : (transitionKind === 'generating' || generating || retryGeneration || onRetryPlanning) ? 4
          : waitingForEntry ? lastStableStepRef.current : 5)

  /** 仅在服务端明确处于第一步门禁时读取该版本配置，切换步骤期间保留已有表单避免闪烁。 */
  useEffect(() => {
    const source = currentWorkflow.current
    if (gate?.step !== 1 || !gateId || !source) return
    let cancelled = false
    setFailure('')
    void requestTechnicalConfiguration({ workflow: source, applicationId, workspaceRoot }, { action: 'read' }).then(
      (value) => { if (!cancelled) setLoadedConfig({ gateId, data: value }) },
      (error: unknown) => { if (!cancelled) setFailure(error instanceof Error ? error.message : '技术配置读取失败。') }
    )
    return () => { cancelled = true }
  }, [gate?.step, gateId, applicationId, workspaceRoot, reload])

  /** 序列化用户操作，并将当前步骤的业务错误留在产物页。 */
  const perform = async (action: () => void | Promise<unknown>, kind: TransitionKind = null): Promise<void> => {
    if (locked.current || readOnly) return
    locked.current = true
    setSubmitting(true)
    setTransitionKind(kind)
    setFailure('')
    try {
      await action()
    } catch (error) {
      setFailure(error instanceof Error ? error.message : '技术规划操作失败，请重试。')
      throw error
    } finally {
      locked.current = false
      setSubmitting(false)
      setTransitionKind(null)
    }
  }

  /** 第一步保存配置并完成模拟库注册，第四步核对配置并启动规划生成，中间步骤仅确认当前选择。 */
  const confirmStep = async (): Promise<void> => {
    if (!workflow || !gate || (gate.step > 1 && (!input?.value || input.gateId !== gate.gateId))) return
    const kind: TransitionKind = gate.step === 4 ? 'generating' : 'advancing'
    await perform(async () => {
      const context = { workflow, applicationId, workspaceRoot }
      let configurationChanged = false
      if (gate.step === 1 && config) {
        const values = technicalConfigurationInput(form.getFieldsValue(true) as ApplicationDraft)
        const saved = await requestTechnicalConfiguration(context, {
          action: 'save', values, configRevision: config.configRevision
        }).catch(async (error: unknown) => {
          // 注册在途和失败都会更新配置版本，同步最新配置和锁定状态，避免用旧表单覆盖并发修改。
          if (values.useBuiltin) {
            const latest = await requestTechnicalConfiguration(context, { action: 'read' }).catch(() => undefined)
            if (latest && latest.configRevision !== config.configRevision) {
              form.setFieldsValue(technicalConfigurationFormValues(latest) as Parameters<typeof form.setFieldsValue>[0])
              setLoadedConfig({ gateId: gate.gateId, data: latest })
            }
          }
          throw error
        })
        configurationChanged = saved.configRevision !== config.configRevision
        setLoadedConfig({ gateId: gate.gateId, data: saved })
      } else if (gate.step === 4) {
        await requestTechnicalConfiguration(context, { action: 'prepare' })
      }
      await onSubmit({ __applicationPlanningAction: 'confirm_planning_step',
        technicalPlanningStep: { ...(gate.step > 1 && input?.value), step: gate.step,
          ...(gate.step === 1 && { configurationChanged }) } })
    }, kind).catch(() => undefined)
  }

  /** 点击已到达的步骤，使用新的服务端确认门重新打开对应表单。 */
  const editStep = (target: number): void => {
    void perform(() => onSubmit({ __applicationPlanningAction: 'edit_planning_step',
      technicalPlanningEditStep: String(target) }), 'returning')
      .catch(() => undefined)
  }

  const busy = submitting || generating || preparingTemplate
  const stepNavigationAvailable = !readOnly && workflow?.state?.planning_development_entered !== true &&
    Boolean(gate || assembled || retryGeneration || retryTemplate || awaitingTemplate)
  const reachableStep = gate?.reachedStep ?? (retryGeneration ? 4 : step)
  const showAction = Boolean(inSetupSteps || draft || ready || awaitingTemplate || retryTemplate || retryGeneration || onRetryPlanning)
  const label = awaitingTemplate ? '生成应用模板'
    : retryTemplate ? '重试模板生成' : ready ? '进入开发阶段' : draft ? '确认技术规划'
    : (retryGeneration || onRetryPlanning) ? '继续生成' : step === 4 ? '生成规划' : step === 1 ? '确认技术配置' : '确认'
  const statusTag = draft ? '待确认' : ready || awaitingTemplate ? '已确认' : undefined

  /** 主操作确认当前步骤、恢复失败动作，或按用户决定进入开发。 */
  const confirm = (): void => {
    if (awaitingTemplate) {
      void perform(() => onSubmit({ __applicationPlanningAction: 'prepare_application_template' }))
        .catch(() => undefined)
    } else if (retryTemplate && onRetryTemplate) {
      void perform(onRetryTemplate).catch(() => undefined)
    } else if (ready && onEnterDevelopment) {
      void perform(onEnterDevelopment).catch(() => undefined)
    } else if (draft) {
      void perform(
        () => onSubmit({ __applicationPlanningAction: 'confirm', technical_plan_confirmation: '正确，继续' })
      ).catch(() => undefined)
    } else if (retryGeneration) {
      void perform(
        () => onSubmit({ __applicationPlanningAction: 'revise', planning_recovery: '重新生成技术规划' }),
        'generating'
      ).catch(() => undefined)
    } else if (onRetryPlanning) {
      void perform(onRetryPlanning, 'generating').catch(() => undefined)
    } else if (step === 1) {
      form.submit()
    } else {
      void confirmStep()
    }
  }

  const effectiveFrontendOnly =
    typeof gate?.inputs?.frontendOnly === 'boolean'
      ? gate.inputs.frontendOnly
      : loadedConfig?.data
        ? loadedConfig.data.engineering?.type === 'frontend'
        : Boolean(frontendOnly)
  const showConfigLoading = inSetupSteps && step === 1 && !config && !failure
  const showGenerationProgress = !inSetupSteps && !failure && (
    preparingTemplate || generating || transitionKind === 'generating' || (documentsLoading && !plan)
  )

  return (
    <article className={cx('technical-planning-workspace')}>
      <header className={cx('technical-planning-header')}>
        <div className={cx('technical-planning-title')}>
          <span className={cx('technical-planning-icon')}><ProfileOutlined /></span>
          <div>
            <div className={cx('technical-planning-heading')}>
              <h2>技术规划</h2>
              {statusTag && (
                <span className={cx('technical-planning-status', ready && 'is-confirmed')}>{statusTag}</span>
              )}
            </div>
            <span>{!inSetupSteps && (draft || ready || plan) ? 'technical-plan.json' : STEPS[step - 1].title}</span>
          </div>
        </div>
        <div className={cx('technical-planning-actions')}>
          {(draft || retryGeneration) && !readOnly && !assembled && <Button disabled={busy} onClick={() => setRevising(true)}>AI 对话修改</Button>}
          {showAction && !readOnly && <Button type="primary" loading={busy}
            disabled={Boolean((gate && step > 1 && (input?.gateId !== gateId || !input?.value)) ||
              (inSetupSteps && step === 1 && !config) || (draft && (!product || documentsLoading || documentsError)) ||
              (ready && !onEnterDevelopment))} onClick={confirm}>{label}</Button>}
        </div>
      </header>
      <ol className={cx('technical-planning-steps')} aria-label="技术规划步骤">
        {STEPS.map((item, index) => {
          const number = index + 1
          const current = number === step && !ready
          const completed = number < reachableStep || ready
          const editable = stepNavigationAvailable && number !== step && number <= reachableStep
          const needsReview = number > reachableStep && number <= (gate?.visitedStep ?? 0)
          const content = <>
            <span className={cx('technical-planning-step-icon')}>{completed ? <CheckOutlined /> : number}</span>
            <span className={cx('technical-planning-step-body')}>
              <strong>{item.title}</strong>
              <span className={cx('technical-planning-step-desc')}>
                {number === 1 && effectiveFrontendOnly ? '确认工程配置与外部接口域' : item.description}
              </span>
              <small>{current ? busy ? '处理中' : completed ? '已确认，可修改' : '待确认'
                : completed ? '已完成' : editable ? '可打开'
                  : needsReview ? number === 4 ? '待重新汇总' : '待重新确认' : '待开始'}</small>
            </span>
          </>
          return <li key={item.title} aria-current={current ? 'step' : undefined}
            className={cx(current && 'current', completed && 'completed')}>
            {editable ? <button type="button" aria-label={`打开${item.title}`} disabled={busy}
              onClick={() => editStep(number)}>{content}</button> : content}
          </li>
        })}
      </ol>
      {failure && <Alert type="error" showIcon message={failure}
        action={step === 1 && <Button size="small" onClick={() => setReload(reload + 1)}>重新读取</Button>} />}
      {awaitingTemplate && <Alert type="info" showIcon message="技术规划已确认。点击「生成应用模板」后开始准备模板。" />}
      {!inSetupSteps && !awaitingTemplate && templateError && <Alert type="error" showIcon message={templateError} />}
      {documentsError && !inSetupSteps && <Alert type="error" showIcon message={documentsError} />}
      {inSetupSteps && step === 1 && config ? (
        <TechnicalConfigurationForm
          key={stepOneGateIdRef.current}
          form={form}
          config={config}
          busy={busy || readOnly}
          workspaceRoot={workspaceRoot}
          sourcesOpen={sourcesOpen}
          onOpenExternalApis={onOpenSources ? () => onOpenSources('external') : undefined}
          onFinish={() => { void confirmStep() }}
        />
      ) : null}
      {gate && gate.step > 1 && workflow && gate.inputs && <PlanningInventory key={gate.gateId}
        step={gate.step} gateId={gate.gateId} inputs={gate.inputs} applicationId={applicationId}
        frontendOnly={effectiveFrontendOnly}
        workspaceRoot={workspaceRoot} workflow={workflow} disabled={busy || readOnly} onChange={setInput}
        onConfirmContract={value => perform(() => onSubmit({ __applicationPlanningAction: 'confirm_planning_step',
          technicalPlanningStep: { step: 3, ...value } }))}
        sourcesOpen={sourcesOpen} onOpenSources={onOpenSources} />}
      {showConfigLoading && <div className={cx('technical-planning-progress')}><Spin />正在读取技术配置</div>}
      {showGenerationProgress && (
        <div className={cx('technical-planning-progress')}>
          <Spin />
          {preparingTemplate
            ? '正在准备应用模板，完成后将自动进入开发阶段'
            : generating || transitionKind === 'generating'
              ? '正在生成技术规划'
              : '正在读取技术规划'}
        </div>
      )}
      {!inSetupSteps && plan && product && <TechnicalPlanReviewPanel plan={plan} productPlan={product} baseline={baseline}
        frontendOnly={effectiveFrontendOnly}
        resourceReview={clarification?.planningResourceReview} />}
      {retryGeneration && !failure && !inSetupSteps && <Alert type="error" showIcon
        message={workflow && planningWorkflowClarification(workflow)?.message || '技术规划生成失败。'} />}
      <Modal open={revising} title="AI 对话修改" okText="提交修改意见" cancelText="取消"
        confirmLoading={submitting} okButtonProps={{ disabled: !feedback.trim() || readOnly }} onCancel={() => setRevising(false)}
        onOk={() => void perform(async () => {
          await onSubmit({ __applicationPlanningAction: 'revise', technical_plan_confirmation: feedback.trim() })
          setFeedback('')
          setRevising(false)
        }, 'generating').catch(() => undefined)}>
        <Input.TextArea aria-label="技术规划修改意见" value={feedback} maxLength={20000}
          onChange={(event) => setFeedback(event.target.value)} autoSize={{ minRows: 4, maxRows: 10 }} />
      </Modal>
    </article>
  )
}
