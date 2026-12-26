import { CheckOutlined, ProfileOutlined } from '@ant-design/icons'
import { Alert, Button, Form, Input, Modal, Spin } from 'antd'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import type { ApplicationDraft, WorkflowClarificationAnswers, WorkflowRunPayload } from '../../../../typings'
import { planningWorkflowClarification, planningWorkflowPhase, planningWorkflowStage } from '../../../../service/applicationPlanningWorkflowState'
import { planningViewIdentity, requestTechnicalConfiguration, technicalPlanningGate, type PlanningInputs } from '../../../../service/technicalPlanningConfiguration'
import type { SourceChoice, TechnicalPlanningConfiguration } from '../../../../service/technicalPlanningConfiguration'
import { cx } from '../../../../utils'
import TechnicalPlanReviewPanel from '../DocPanel/TechnicalPlanReviewPanel'
import TechnicalConfigurationForm, { technicalConfigurationFormValues, technicalConfigurationInput } from './TechnicalConfigurationForm'
import PlanningInventory, { type StepValue, type LocalDraft } from './PlanningInventory'
import { DEFAULT_CONTRACT_VIEW } from './planningBatch'
import { usePlanningStepIndicator } from './usePlanningStepIndicator'
import './index.less'

const STEPS = [
  { title: '技术配置', summary: '确认工程类型与配置', description: '设置工程类型和后端能力' },
  { title: '页面/API 清单', summary: '核对页面与接口需求', description: '整理各页面需要的接口' },
  { title: '数据来源', summary: '为 API 绑定数据源', description: '为所有 API 选择并确认数据来源' },
  { title: '生成规划', summary: '生成并确认 API 契约', description: '核对并确认全部契约后生成规划' },
  { title: '确认规划', summary: '审阅并确认技术规划', description: '审阅规划，确认后生成模板' }
] as const

type TransitionKind = 'advancing' | 'returning' | 'generating' | 'contract' | null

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
  onOpenSources?: (type: 'table' | 'external' | 'runiu') => void
  sourcesOpen?: boolean
  onSubmit: (answers: WorkflowClarificationAnswers) => Promise<void>
  onRetryTemplate?: () => void | Promise<unknown>
  onRetryPlanning?: () => void | Promise<unknown>
  onEnterDevelopment?: () => Promise<void>
}

/** 展示技术规划步骤，允许在明确进入开发前返回已经完成的步骤。 */
export default function TechnicalPlanningWorkspace({ workflow: liveWorkflow, workspaceRoot, applicationId, frontendOnly,
  plan, product, baseline, documentsLoading, documentsError, readOnly, generating, preparingTemplate,
  templateError, onOpenSources, sourcesOpen, onSubmit, onRetryTemplate, onRetryPlanning, onEnterDevelopment }: Props): ReactElement {
  const [form] = Form.useForm<ApplicationDraft>()
  // 确认契约时工作流会暂时清空确认门。仅在本次提交期间保留原视图，避免误切到生成规划并卸载契约面板。
  const [contractView, setContractView] = useState<{
    workspaceRoot: string; applicationId: string; workflow: WorkflowRunPayload
  }>()
  const workflow = contractView && contractView.workspaceRoot === workspaceRoot &&
    contractView.applicationId === applicationId && contractView.workflow.threadId === liveWorkflow?.threadId
    ? contractView.workflow : liveWorkflow
  const serverGate = technicalPlanningGate(workflow)
  const identity = planningViewIdentity(workflow)
  const scope = JSON.stringify([workspaceRoot, applicationId, workflow?.threadId, identity])
  const [view, setView] = useState<{ scope: string; step: number }>()
  const localDraft = useMemo<LocalDraft>(() => ({}), [scope])
  const selected = view?.scope === scope && !readOnly && workflow?.state?.planning_development_entered !== true
    ? view.step : undefined
  const inputs = serverGate?.inputs ?? (workflow?.state?.technical_planning_inputs as PlanningInputs | undefined)
  // 浏览只改变本地视图。真实确认门仍用于校验，绝不把浏览步骤写入工作流快照。
  const gate = selected !== undefined && selected < 5 ? {
    gateId: identity, step: selected, inputs,
    reachedStep: serverGate?.reachedStep ?? 5, visitedStep: serverGate?.visitedStep ?? 5
  } : selected === 5 ? undefined : serverGate
  const restoreReview = selected === 5 && !!serverGate
  const gateId = gate?.gateId
  const phase = planningWorkflowPhase(workflow)
  const waitingForEntry = !workflow || phase === 'planning_stage_entry'
  const clarification = workflow && planningWorkflowClarification(workflow)
  const mode = clarification?.mode
  const assembled = Boolean(clarification?.planningAssembly)
  const stage = planningWorkflowStage(workflow)
  const ready = !gate && stage === 'ready_for_workbench'
  const awaitingTemplate = !gate && stage === 'awaiting_application_template_generation'
  const reviewingPlan = !gate && mode === 'technical_plan_confirmation'
  const draft = reviewingPlan && plan?.confirmation_status === 'pending_user_confirmation'
  const generationError = mode === 'technical_plan_generation_error' || mode === 'project_plan_dependency_validation_error'
  const retryGeneration = !gate && generationError
  const retryTemplate = Boolean(!gate && templateError && onRetryTemplate)
  const [loadedConfig, setLoadedConfig] = useState<{ gateId: string; data: TechnicalPlanningConfiguration }>()
  const [input, setInput] = useState<StepValue>()
  // 单份或批量确认会重建清单，第四步保留接口选择，临时选源只在第三步延续。
  const inventory = useMemo(() => ({
    view: DEFAULT_CONTRACT_VIEW, sources: new Map<string, SourceChoice>()
  }), [workspaceRoot, applicationId, workflow?.threadId])
  useEffect(() => {
    if (serverGate?.step && serverGate.step !== 3) {
      inventory.sources.clear()
      if (serverGate.step !== 4) inventory.view = DEFAULT_CONTRACT_VIEW
    }
  }, [serverGate?.step, inventory])
  const [reload, setReload] = useState(0)
  const [submitting, setSubmitting] = useState(false)
  const [transitionKind, setTransitionKind] = useState<TransitionKind>(null)
  const [failure, setFailure] = useState('')
  const [revising, setRevising] = useState(false)
  const [feedback, setFeedback] = useState('')
  const locked = useRef(false)
  const currentWorkflow = useRef(liveWorkflow)
  currentWorkflow.current = liveWorkflow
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
  const step = selected ?? gate?.step
    ?? (inSetupTransition ? lastStableStepRef.current
      : (reviewingPlan || ready || awaitingTemplate || preparingTemplate || retryTemplate) ? 5
        : (transitionKind === 'generating' || generating || retryGeneration || onRetryPlanning) ? 4
          : waitingForEntry ? lastStableStepRef.current : 5)

  /** 同一确认门内复用已加载的配置，保留未提交的表单值。 */
  useEffect(() => {
    const source = currentWorkflow.current
    if (gate?.step !== 1 || !gateId || !source || loadedConfig?.gateId === gateId) return
    let cancelled = false
    setFailure('')
    void requestTechnicalConfiguration({ workflow: source, applicationId, workspaceRoot }, { action: 'read' }).then(
      (value) => { if (!cancelled) setLoadedConfig({ gateId, data: value }) },
      (error: unknown) => { if (!cancelled) setFailure(error instanceof Error ? error.message : '技术配置读取失败。') }
    )
    return () => { cancelled = true }
  }, [gate?.step, gateId, applicationId, workspaceRoot, reload, loadedConfig?.gateId])

  /** 序列化用户操作，并将当前步骤的业务错误留在产物页。 */
  const perform = async (action: () => void | Promise<unknown>, kind: TransitionKind = null): Promise<void> => {
    if (locked.current || readOnly) return
    locked.current = true
    if (kind === 'contract' && liveWorkflow) setContractView({ workspaceRoot, applicationId, workflow: liveWorkflow })
    setSubmitting(true)
    setTransitionKind(kind)
    setFailure('')
    try {
      await action()
    } catch (error) {
      // 单接口确认失败时由抽屉就地提示，保留当前编辑内容。
      if (kind !== 'contract') setFailure(error instanceof Error ? error.message : '技术规划操作失败，请重试。')
      throw error
    } finally {
      locked.current = false
      if (kind === 'contract') setContractView(undefined)
      setSubmitting(false)
      setTransitionKind(null)
    }
  }

  /** 第一步保存配置并完成模拟库注册，第四步核对配置并启动规划生成，中间步骤仅确认当前选择。 */
  const confirmStep = async (): Promise<void> => {
    if (!workflow || !gate || (gate.step > 1 && (!input?.value || input.gateId !== gate.gateId || input.step !== gate.step))) return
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

  /** 点击步骤不发起工作流请求，返回当前服务端步骤时撤销浏览状态。 */
  const editStep = (target: number): void => {
    setFailure('')
    setInput(undefined)
    setView(target === activeStep ? undefined : { scope, step: target })
  }

  const busy = submitting || generating || preparingTemplate
  const batchBusy = input?.gateId === gateId && input?.processing
  const activeStep = serverGate?.step ?? (generationError || onRetryPlanning ? 4 : 5)
  const canBrowse = Boolean(serverGate || (inputs && (assembled || generationError || templateError ||
    stage === 'awaiting_application_template_generation' || stage === 'ready_for_workbench')))
  const stepNavigationAvailable = canBrowse && !readOnly && !batchBusy && workflow?.state?.planning_development_entered !== true
  const reachableStep = serverGate?.reachedStep ?? (canBrowse ? activeStep : step)
  const showAction = Boolean(restoreReview || inSetupSteps || draft || ready || awaitingTemplate || retryTemplate || retryGeneration || onRetryPlanning)
  const label = restoreReview ? '恢复规划审阅' : awaitingTemplate ? '生成应用模板'
    : retryTemplate ? '重试模板生成' : ready ? '进入开发阶段' : draft ? '确认技术规划'
    : !gate && (retryGeneration || onRetryPlanning) ? '继续生成' : step === 4 ? '生成规划'
      : step === 3 ? '确认数据来源' : step === 2 ? '确认清单' : '确认技术配置'
  const statusTag = draft ? '待确认' : ready || awaitingTemplate ? '已确认' : undefined

  /** 主操作确认当前步骤、恢复失败动作，或按用户决定进入开发。 */
  const confirm = (): void => {
    if (restoreReview) {
      void perform(() => onSubmit({ __applicationPlanningAction: 'edit_planning_step',
        technicalPlanningEditStep: '5' }), 'returning').catch(() => undefined)
    } else if (awaitingTemplate) {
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
    } else if (!gate && onRetryPlanning) {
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
  const stepsRef = usePlanningStepIndicator(ready ? null : step)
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
            <span>{ready ? '应用模板已就绪' : awaitingTemplate ? '等待生成应用模板'
              : step === 1 && effectiveFrontendOnly ? '确认工程配置与外部接口域' : STEPS[step - 1].description}</span>
          </div>
        </div>
        <div className={cx('technical-planning-actions')}>
          {(draft || retryGeneration) && !readOnly && !assembled && <Button disabled={busy} onClick={() => setRevising(true)}>AI 对话修改</Button>}
          {showAction && !readOnly && <Button type="primary" loading={busy}
            disabled={Boolean((gate && step > 1 && (input?.gateId !== gateId || input?.step !== step || !input?.value)) ||
              (inSetupSteps && step === 1 && !config) || (draft && (!product || documentsLoading || documentsError)) ||
              (ready && !onEnterDevelopment))} onClick={confirm}>{label}</Button>}
        </div>
      </header>
      <ol ref={stepsRef} className={cx('technical-planning-steps')} aria-label="技术规划步骤">
        {STEPS.map((item, index) => {
          const number = index + 1
          const current = number === step && !ready
          const completed = number < reachableStep || ready || awaitingTemplate
          const editable = stepNavigationAvailable && number !== step && number <= reachableStep
          const needsReview = number > reachableStep && number <= (gate?.visitedStep ?? 0)
          const content = <>
            <span className={cx('technical-planning-step-icon')} aria-hidden="true">
              {completed && !current ? <CheckOutlined /> : number}
            </span>
            <span className={cx('technical-planning-step-body')}>
              <strong>{item.title}</strong>
              <span>{item.summary}</span>
              <small>{current ? busy ? '处理中' : awaitingTemplate ? '待生成模板' : retryTemplate ? '待重试模板'
                : completed ? '已确认，可修改' : step === 4 ? '待生成' : '待确认'
                : completed ? '已完成' : editable ? '可打开'
                  : needsReview ? number === 4 ? '待重新汇总' : '待重新确认' : '待开始'}</small>
            </span>
          </>
          return <li key={item.title} aria-current={current ? 'step' : undefined}
            className={cx(current && 'current', completed && 'completed')}>
            {editable ? <button className={cx('technical-planning-step')} type="button" aria-label={`打开${item.title}`} disabled={busy}
              onClick={() => editStep(number)}>{content}</button> : <span className={cx('technical-planning-step')}>{content}</span>}
          </li>
        })}
      </ol>
      {failure && <Alert type="error" showIcon message={failure}
        action={step === 1 && <Button size="small" onClick={() => {
          setLoadedConfig(undefined)
          setReload(reload + 1)
        }}>重新读取</Button>} />}
      {gate && step > 1 && !gate.inputs && <Alert type="warning" showIcon message="当前快照缺少规划清单，请刷新后重试。" />}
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
      {/* 第四步仅按应用、线程和清单重建，确认卡变更只更新契约数据。 */}
      {gate && gate.step > 1 && workflow && gate.inputs && <PlanningInventory
        autoGenerate={serverGate?.step === 4 && selected === undefined}
        key={gate.step === 4
          ? JSON.stringify([4, workspaceRoot, applicationId, workflow.threadId, gate.inputs.items, gate.inputs.builtin,
            gate.inputs.frontendOnly, gate.inputs.backendSourceId])
          : JSON.stringify([scope, gate.step])}
        localDraft={localDraft}
        initialView={inventory.view} onViewChange={view => { inventory.view = view }} manualSources={inventory.sources}
        step={gate.step} gateId={gate.gateId} inputs={gate.inputs} applicationId={applicationId}
        frontendOnly={effectiveFrontendOnly}
        workspaceRoot={workspaceRoot} workflow={workflow} disabled={busy || readOnly} onChange={setInput}
        onConfirmContract={value => perform(() => onSubmit({ __applicationPlanningAction: 'confirm_planning_step',
          technicalPlanningStep: { step: 4, ...value } }), 'contract')}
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
