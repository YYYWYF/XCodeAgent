import {
  CheckCircleOutlined,
  ExclamationCircleOutlined,
  GitlabOutlined,
  ReloadOutlined
} from '@ant-design/icons'
import { Button, Progress, Typography } from 'antd'
import type { ReactElement } from 'react'
import type {
  WorkflowTemplatePreparation
} from '../../../../typings'
import { cx } from '../../../../utils'
import MilestoneCommitModal from '../MilestoneCommitReminder/MilestoneCommitModal'
import { useMilestoneCommit } from '../MilestoneCommitReminder/useMilestoneCommit'
import { resolveTemplateCommitRow } from './templateCommitRow'
import { planningWorkflowStage } from '../../../../service/applicationPlanningWorkflowState'
import { dispatchOpenSettings } from '../../../../utils/openSettingsEvent'

const { Text } = Typography

type Props = {
  /** 当前 Thread 的 Workflow：按真实模板节点驱动加载/就绪/失败/中断态。 */
  workflow?: import('../../../../typings').WorkflowRunPayload
  /** V2 durable Attempt 的 AG-UI 投影；优先展示增量更新的精确阶段。 */
  templatePreparation?: WorkflowTemplatePreparation
  /** 模板就绪后点击进入开发阶段。 */
  onEnterDevelopment?: () => void
  /** 模板失败或任务中断后只重试受控 Bootstrap。 */
  onRetry?: () => void
  /** 重试请求正在等待后端 Bootstrap 结果。 */
  retrying?: boolean
  /** lifecycle 仍在模板阶段但当前 renderer 没有对应生成任务。 */
  orphaned?: boolean
  /** 工作区根目录；就绪态用于驱动初始化提交。 */
  workspaceRoot?: string
  /** 提交操作是否被禁用（Agent 运行中等）。 */
  commitDisabled?: boolean
  /** 已进入开发后切回计划时，只展示就绪状态并禁用卡片操作。 */
  actionsDisabled?: boolean
  /** 当前是迭代：模板沿用已有工程，未重新拉取远端模板。 */
  reusedExistingTemplate?: boolean
  /** 当前分支名：自动提交的落点，展示给用户看提交去了哪里。 */
  branchName?: string
}

const TEMPLATE_STAGES = new Set([
  'generating_application_template_files',
  'ready_for_workbench',
  'application_template_generation_failed'
])

/** 判断当前 Workflow 是否已进入模板准备阶段（TechnicalPlan 确认后）。 */
export function isTemplatePreparing(workflow?: import('../../../../typings').WorkflowRunPayload): boolean {
  const stage = planningWorkflowStage(workflow)
  return Boolean(stage && TEMPLATE_STAGES.has(stage))
}

/** TechnicalPlan 确认后"产品 Agent 正在准备模板"卡片。
 *  由对应 Thread 的 Workflow 与本地实时任务驱动四态：
 *  - generating_application_template_files：加载态（拉取模板工程 + 生成应用骨架）
 *  - generating_application_template_files 且无本地任务：中断态，可继续生成
 *  - ready_for_workbench：就绪态，出现"进入开发阶段"按钮
 *  - application_template_generation_failed：失败态，展示错误信息 */
export default function TemplatePreparingCard({
  workflow,
  templatePreparation,
  onEnterDevelopment,
  onRetry,
  retrying = false,
  orphaned = false,
  workspaceRoot,
  commitDisabled = false,
  actionsDisabled = false,
  reusedExistingTemplate = false,
  branchName
}: Props): ReactElement {
  const stage = planningWorkflowStage(workflow)
  const preparationFailed = templatePreparation?.status === 'FAILED'
  const failed = stage === 'application_template_generation_failed'
  const reconcilingTemplate = Boolean(templatePreparation)
  const interrupted = orphaned && !retrying
  const ready = stage === 'ready_for_workbench'

  if ((failed || preparationFailed) && !retrying) {
    const errorMessage =
      templatePreparation?.errorMessage ||
      String((workflow?.state?.template_bootstrap as { error?: string } | undefined)?.error || '') ||
      '应用模板文件生成失败，请查看错误信息。'
    const branchConflictError = /(已存在于码云仓库|修改分支名|分支.*冲突|已存在.*分支)/.test(errorMessage)
    return (
      <div className={cx('template-preparing-card', 'template-preparing-error')}>
        <div className={cx('template-preparing-head')}>
          <ExclamationCircleOutlined className={cx('template-preparing-icon', 'is-error')} />
          <Text strong>{reconcilingTemplate ? '模板能力更新失败' : '应用模板生成失败'}</Text>
        </div>
        <Text type="secondary" className={cx('template-preparing-desc')}>
          {errorMessage}
        </Text>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          {branchConflictError ? (
            <Button onClick={() => dispatchOpenSettings()}>
              去设置修改分支名
            </Button>
          ) : null}
          <Button
            className={cx('template-preparing-retry-btn')}
            disabled={!onRetry}
            loading={retrying}
            onClick={onRetry}
            type="primary"
          >
            {retrying
              ? reconcilingTemplate
                ? '正在重试模板更新'
                : '正在重新生成模板'
              : reconcilingTemplate
                ? '重试模板更新'
                : '重新生成模板'}
          </Button>
        </div>
      </div>
    )
  }

  if (interrupted) {
    return (
      <div className={cx('template-preparing-card', 'template-preparing-error')}>
        <div className={cx('template-preparing-head')}>
          <ExclamationCircleOutlined className={cx('template-preparing-icon', 'is-error')} />
          <Text strong>应用模板准备已中断</Text>
        </div>
        <Text type="secondary" className={cx('template-preparing-desc')}>
          上一次 Workspace Bootstrap 已停止；已确认的需求和 TechnicalPlan
          不受影响，可以继续执行模板准备。
        </Text>
        <Button
          className={cx('template-preparing-retry-btn')}
          disabled={!onRetry}
          loading={retrying}
          onClick={onRetry}
          type="primary"
        >
          继续准备模板
        </Button>
      </div>
    )
  }

  if (ready) {
    return (
      <ReadyCard
        onEnterDevelopment={onEnterDevelopment}
        reusedExistingTemplate={reusedExistingTemplate}
        branchName={branchName}
        workspaceRoot={workspaceRoot}
        commitDisabled={commitDisabled}
        actionsDisabled={actionsDisabled}
      />
    )
  }

  const completed = templatePreparation?.completedOperations || 0
  const total = templatePreparation?.totalOperations || 0
  const progress = total > 0 ? Math.round((completed / total) * 100) : 0

  // generating_application_template_files 或 lifecycle 未加载但已进入准备态
  return (
    <div className={cx('template-preparing-card', 'template-preparing-loading')}>
      <div className={cx('template-preparing-head')}>
        {/* <Spin size="small" /> */}
        <Text strong>
          {retrying ? '产品 Agent 正在重试应用模板生成' : '产品 Agent 正在准备应用模板'}
        </Text>
      </div>
      <Text type="secondary" className={cx('template-preparing-desc')}>
        {templatePreparation
          ? `正在执行模板增量更新：${templatePreparation.phase}（${completed}/${total}）`
          : retrying
            ? '正在重新执行 Workspace Bootstrap 并生成应用骨架，请稍候…'
            : '正在执行 Workspace Bootstrap 并生成应用骨架，请稍候…'}
      </Text>
      {templatePreparation ? <Progress percent={progress} showInfo={false} size="small" /> : null}
      {templatePreparation?.logs?.length ? (
        <Text type="secondary" className={cx('template-preparing-desc')}>
          {templatePreparation.logs[templatePreparation.logs.length - 1]?.message}
        </Text>
      ) : null}
    </div>
  )
}

/** 就绪态卡片：模板就绪 + 初始化提交区 + 进入开发阶段按钮。
 *  提交成功后只关闭弹窗并在卡片留痕，不自动进入开发；用户需点"进入开发阶段"。 */
function ReadyCard({
  onEnterDevelopment,
  reusedExistingTemplate = false,
  branchName,
  workspaceRoot,
  commitDisabled,
  actionsDisabled = false
}: {
  onEnterDevelopment?: () => void
  reusedExistingTemplate?: boolean
  branchName?: string
  workspaceRoot?: string
  commitDisabled: boolean
  actionsDisabled?: boolean
}): ReactElement {
  // 无 workspaceRoot 时跳过提交区，仅展示就绪态与进入开发按钮。
  const commit = useMilestoneCommit(workspaceRoot ?? '', 'template-init', 'Z000000-0000 #comment chore: 初始化应用工程')
  const {
    snapshot,
    commitResult,
    eligiblePaths,
    inspectError,
    inspecting,
    dismissed,
    handleDefer,
    handleOpenCommit,
    loadSnapshot
  } = commit

  // HEAD 的提交描述与短 commitId。自动提交由平台发起、用户没参与写信息，
  // 必须显示出来，否则这个 commit 对用户是黑盒；未建立基线时用占位符兜底。
  const headDescription = snapshot?.headMessage || '—'
  const headShortSha = snapshot?.head.slice(0, 8) || '—'

  // 提交区该显示哪一行：见 templateCommitRow 的说明（这里最容易写出"建议一个做不到的动作"）。
  const commitRow = resolveTemplateCommitRow({
    showCommitArea: Boolean(workspaceRoot && !dismissed && !commitResult),
    inspectError,
    inspecting,
    hasSnapshot: Boolean(snapshot),
    eligibleCount: eligiblePaths.length
  })

  return (
    <div className={cx('template-preparing-card', 'template-preparing-ready')}>
      <div className={cx('template-preparing-head')}>
        <CheckCircleOutlined className={cx('template-preparing-icon', 'is-ready')} />
        <Text strong>应用模板已就绪</Text>
      </div>
      <Text type="secondary" className={cx('template-preparing-desc')}>
        {reusedExistingTemplate
          ? '技术规划已确认，沿用本应用已有工程（未重新拉取模板）。'
          : '技术规划已确认，应用模板已生成。'}
      </Text>

      {/* 读不到 Git 状态：模板已生成，仓库本该存在，值得报出来并允许重试。 */}
      {commitRow === 'error' ? (
        <div className={cx('template-preparing-commit-row')}>
          <span className={cx('template-preparing-commit-icon')}>
            <ReloadOutlined />
          </span>
          <div className={cx('template-preparing-commit-copy')}>
            <Text strong>暂时无法准备提交</Text>
            <Text type="secondary">{inspectError}</Text>
          </div>
          <div className={cx('template-preparing-commit-actions')}>
            <Button
              disabled={commitDisabled || actionsDisabled || inspecting}
              icon={<ReloadOutlined />}
              onClick={() => void loadSnapshot()}
              size="small"
            >
              重试
            </Button>
          </div>
        </div>
      ) : null}

      {/* 有业务代码变更才给提交入口。 */}
      {commitRow === 'reminder' ? (
        <div className={cx('template-preparing-commit-row')}>
          <span className={cx('template-preparing-commit-icon')}>
            <GitlabOutlined />
          </span>
          <div className={cx('template-preparing-commit-copy')}>
            <Text strong>建议创建初始化提交</Text>
            <Text type="secondary">{`当前 ${eligiblePaths.length} 个文件可提交。`}</Text>
          </div>
          <div className={cx('template-preparing-commit-actions')}>
            <Button
              disabled={commitDisabled || actionsDisabled || inspecting}
              onClick={handleDefer}
              size="small"
            >
              稍后
            </Button>
            <Button
              disabled={commitDisabled || actionsDisabled || inspecting}
              onClick={() => void handleOpenCommit()}
              size="small"
              type="primary"
            >
              审阅并提交
            </Button>
          </div>
        </div>
      ) : null}

      {/* 没有待提交的业务代码：报告代码已存好、无需操作，而不是建议一个做不到的动作。
          早先这里固定显示"建议创建初始化提交 / 当前 0 个文件可提交"加一个灰按钮，
          因为 bootstrap 早就把模板提交了，那块区域实际是个空壳。 */}
      {commitRow === 'baseline' ? (
        <div className={cx('template-preparing-commit-row')}>
          <span className={cx('template-preparing-commit-icon')}>
            <CheckCircleOutlined />
          </span>
          <div className={cx('template-preparing-commit-copy')}>
            <Text strong>
              {reusedExistingTemplate ? '工程代码已保存' : '模板代码已保存'}
            </Text>
            <Text type="secondary">
              {reusedExistingTemplate
                ? '沿用已有工程，无需重新提交'
                : branchName
                  ? `已自动提交到版本 ${branchName}，无需手动操作`
                  : '已自动提交，无需手动操作'}
            </Text>
            {/* 提交描述与 commitId 单独占一行：和上面的状态文案挤在同一行时既拥挤、
                又让提交标识难以辨认。 */}
            <Text type="secondary">
              {`提交描述：[${headDescription}]，commitId：${headShortSha}`}
            </Text>
          </div>
        </div>
      ) : null}

      {commitResult && (
        <div className={cx('template-preparing-committed-mark')}>
          <CheckCircleOutlined className={cx('template-preparing-committed-icon')} />
          <Text type="secondary">
            已提交 · {commitResult.commitSha.slice(0, 8)} · {commitResult.committedPaths.length}{' '}
            个文件
          </Text>
        </div>
      )}

      <Button
        className={cx('template-preparing-enter-btn')}
        disabled={actionsDisabled}
        onClick={() => onEnterDevelopment?.()}
        size="large"
        type="primary"
      >
        进入开发阶段
      </Button>

      {workspaceRoot && (
        <MilestoneCommitModal
          title="应用模板已就绪，建议创建初始化提交"
          disabled={commitDisabled || actionsDisabled}
          commit={commit}
        />
      )}
    </div>
  )
}
