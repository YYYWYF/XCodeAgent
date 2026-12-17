import { Fragment, useContext, useEffect, useState } from 'react'
import { flushSync } from 'react-dom'
import { message } from 'antd'
import {
  LeftOutlined,
  LoadingOutlined,
  FolderOutlined,
  MoonOutlined,
  SunOutlined
} from '@ant-design/icons'
import BrandLogo from './BrandLogo'
import AppVersionBadge from './AppVersionBadge'
import DesktopWindowControls from './DesktopWindowControls'
import WorkbenchSettings from './BackendLogDrawer'
import PhaseSwitchConfirmModal from './PhaseSwitchConfirmModal'
import VersionActions from './VersionActions'
import { useWorkbenchPhase } from '../context'
import { UiReadVisibility } from '../hooks/uiReadVisibility'
import type { ApplicationConfig, ApplicationLifecycle, WorkflowRunPayload } from '../typings'
import { cx } from '../utils'
import { developmentArtifactTotals, testEntryGateReason } from '../developmentArtifacts'
import { WORKBENCH_PHASE_ORDER as PHASE_ORDER } from '../workbenchPhaseNavigation'
import { planningWorkflowStage } from '../service/applicationPlanningWorkflowState'
import {
  markApplicationEnteredDevelopment,
  hasApplicationEnteredDevelopment,
  WORKBENCH_PHASE_AGENTS,
  type WorkbenchPhase
} from '../workbenchPhase'
import './WorkbenchTopBar.less'

type Props = {
  application: Pick<ApplicationConfig, 'id' | 'name' | 'branches' | 'branchName' | 'engineering'>
  workspaceRoot: string
  onReturnWelcome: () => void
  /** 轻量检查及确认期间禁用应用卡的返回按钮。 */
  returningWelcome?: boolean
  lifecycle?: ApplicationLifecycle
  planningWorkflow?: WorkflowRunPayload
  developmentTotals?: { completed: number; total: number }
  /** 当前主题：驱动右侧快捷区里月亮/太阳图标按钮的形态。 */
  theme: 'light' | 'dark'
  /** 切换主题：由顶栏的快捷按钮触发。 */
  onThemeChange: (theme: 'light' | 'dark') => void
  /** 提交并推送：打开提交弹框。 */
  onPublishBranch?: () => void
  /** 发起新迭代：打开迭代弹框。 */
  onStartIteration?: () => void
  /** 切换查看分支。 */
  onBranchSelect?: (branchName: string) => void
  /** 「基于此版本迭代」：以历史分支为起点新建分支继续开发。 */
  onStartHistoricalIteration?: (sourceBranchName: string) => void
  /** 当前查看的分支名。 */
  viewingBranchName?: string
}

/**
 * 工作台顶部单条：左 = Logo(DevAgent Studio)，分隔线后 = 应用卡 + 阶段横排 stepper，
 * 右侧依次显示主题切换、设置和桌面窗口控制。
 */
export default function WorkbenchTopBar({
  application,
  lifecycle,
  planningWorkflow,
  developmentTotals: providedDevelopmentTotals,
  workspaceRoot,
  onReturnWelcome,
  returningWelcome = false,
  theme,
  onThemeChange,
  onPublishBranch,
  onStartIteration,
  onBranchSelect,
  onStartHistoricalIteration,
  viewingBranchName
}: Props): JSX.Element {
  const { phase, derivedPhase, reachedPhase, manualOverride, switchPhase, testEntryGate, locked } =
    useWorkbenchPhase()
  const visible = useContext(UiReadVisibility)
  const showPreviewHint =
    visible && phase === 'development' && (Boolean(lifecycle) || manualOverride !== null)
  const developmentTotals =
    providedDevelopmentTotals ||
    (lifecycle?.developmentArtifacts
      ? developmentArtifactTotals(lifecycle.developmentArtifacts, {
          frontendOnly: application.engineering?.type === 'frontend'
        })
      : testEntryGate)

  // 等待权威阶段；工作台隐藏或离开开发阶段时，只关闭这条全局提示。
  useEffect(() => {
    if (!showPreviewHint) return
    let active = true
    let closeHint: (() => void) | undefined
    // 等本次渲染提交完毕，再同步挂载 Ant Design 的全局提示，确保取得可用的关闭句柄。
    queueMicrotask(() => {
      if (!active) return
      flushSync(() => {
        closeHint = message.info('可在「页面预览」的「服务状态」中启动服务。')
      })
    })
    return () => {
      active = false
      closeHint?.()
    }
  }, [showPreviewHint])

  // 回看需求/计划仅改变浏览位置，不进入增量修改，也不展示允许编辑上游的确认文案。
  const [confirmPhase, setConfirmPhase] = useState<WorkbenchPhase | null>(null)
  /** 阶段浏览沿原入口处理，首次进入开发须等待后端保存确认成功。 */
  const handlePhaseClick = async (phaseKey: WorkbenchPhase): Promise<void> => {
    if (locked) return
    if (!['product', 'planning'].includes(phaseKey) &&
      PHASE_ORDER.indexOf(phaseKey) < PHASE_ORDER.indexOf(derivedPhase)) {
      setConfirmPhase(phaseKey)
      return
    }
    // 用户主动切到开发阶段时，标记已确认进入开发（与对话区"进入开发"按钮一致），
    // 避免重挂载后自动阶段推导再次回到 product。作用域为当前分支。
    if (phaseKey === 'development' && planningWorkflow &&
      planningWorkflowStage(planningWorkflow) === 'ready_for_workbench' && !hasApplicationEnteredDevelopment(planningWorkflow)) {
      try {
        await markApplicationEnteredDevelopment({ id: application.id, workspaceRoot }, planningWorkflow.threadId)
      } catch (reason) {
        message.error(reason instanceof Error ? reason.message : '保存进入开发状态失败')
        return
      }
    }
    switchPhase(phaseKey)
  }

  return (
    <div className={cx('workbench-topbar', 'desktop-titlebar')}>
      <div className={cx('workbench-topbar-logo', 'app-version-brand')}>
        <BrandLogo size={22} />
        <AppVersionBadge />
      </div>

      <span className={cx('workbench-topbar-divider')} aria-hidden="true" />

      <div className={cx('workbench-topbar-navigation')}>
        <button
          className={cx('workbench-topbar-app')}
          onClick={onReturnWelcome}
          disabled={returningWelcome}
          aria-busy={returningWelcome}
          title={`返回欢迎页 · ${workspaceRoot}`}
          aria-label={`${application.name}，返回欢迎页`}
          type="button"
        >
          {returningWelcome ? (
            <LoadingOutlined spin aria-hidden="true" />
          ) : (
            <LeftOutlined aria-hidden="true" />
          )}
          <FolderOutlined />
          <span className={cx('workbench-topbar-app-name')}>{application.name}</span>
        </button>

        {application.branches && application.branches.length > 0 ? (
          <VersionActions
            application={application as ApplicationConfig}
            lifecycle={lifecycle}
            viewingBranchName={viewingBranchName}
            onPublish={onPublishBranch || (() => {})}
            onStartIteration={onStartIteration || (() => {})}
            onBranchSelect={onBranchSelect || (() => {})}
            part="selector"
          />
        ) : null}

        <div className={cx('workbench-topbar-phase', locked && 'locked')}>
          <div className={cx('workbench-topbar-stepper')} role="tablist" aria-label="阶段">
            {PHASE_ORDER.map((phaseKey, idx) => {
              // 只读分支也要高亮当前阶段：它只读、不可点，但仍要指明这条分支
              // 停在哪个阶段（历史分支冻结在验收），否则阶段条上没有任何位置提示。
              const isActive = phase === phaseKey
              const blockedByTestGate =
                idx >= PHASE_ORDER.indexOf('test') && testEntryGate?.allowed !== true
              // 到达记录不会授予门禁权限；阻断的后续阶段也不显示可回访强调色。
              const reached = PHASE_ORDER.indexOf(reachedPhase) >= idx && !blockedByTestGate
              return (
                <Fragment key={phaseKey}>
                  {idx > 0 ? (
                    <span className={cx('workbench-topbar-arrow')} aria-hidden="true">
                      →
                    </span>
                  ) : null}
                  <button
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    className={cx(
                      'workbench-topbar-phase-item',
                      isActive && 'active',
                      reached && !isActive && 'reached'
                    )}
                    disabled={locked || blockedByTestGate || (phaseKey !== 'test' && !reached)}
                    title={
                      locked
                        ? '该版本为只读历史，阶段和 Agent 调度均已锁定'
                        : phaseKey === 'test'
                          ? testEntryGateReason(testEntryGate)
                          : undefined
                    }
                    onClick={() => handlePhaseClick(phaseKey)}
                  >
                    <span className={cx('workbench-topbar-phase-dot')} aria-hidden="true" />
                    {WORKBENCH_PHASE_AGENTS[phaseKey].label}阶段
                    {phaseKey === 'development' && developmentTotals ? (
                      <span>
                        {developmentTotals.completed}/{developmentTotals.total}
                      </span>
                    ) : null}
                  </button>
                </Fragment>
              )
            })}
          </div>
        </div>

        {application.branches && application.branches.length > 0 ? (
          <>
            <span
              aria-hidden="true"
              className={cx('workbench-topbar-arrow', 'workbench-topbar-terminal-arrow')}
            >
              →
            </span>
            <VersionActions
              application={application as ApplicationConfig}
              lifecycle={lifecycle}
              viewingBranchName={viewingBranchName}
              onPublish={onPublishBranch || (() => {})}
              onStartIteration={onStartIteration || (() => {})}
              onBranchSelect={onBranchSelect || (() => {})}
              onStartHistoricalIteration={onStartHistoricalIteration}
              part="terminal"
            />
          </>
        ) : null}
      </div>

      <div className={cx('workbench-topbar-actions')}>
        <button
          aria-label={`切换为${theme === 'dark' ? '浅色' : '深色'}主题`}
          className={cx('workbench-topbar-theme-toggle')}
          onClick={() => onThemeChange(theme === 'dark' ? 'light' : 'dark')}
          title={`切换为${theme === 'dark' ? '浅色' : '深色'}主题`}
          type="button"
        >
          {theme === 'dark' ? <SunOutlined /> : <MoonOutlined />}
        </button>
        <WorkbenchSettings />
        <DesktopWindowControls />
      </div>

      <PhaseSwitchConfirmModal
        fromPhase={derivedPhase}
        onCancel={() => setConfirmPhase(null)}
        onConfirm={(next) => {
          switchPhase(next)
          setConfirmPhase(null)
        }}
        open={confirmPhase !== null}
        toPhase={confirmPhase}
      />
    </div>
  )
}
