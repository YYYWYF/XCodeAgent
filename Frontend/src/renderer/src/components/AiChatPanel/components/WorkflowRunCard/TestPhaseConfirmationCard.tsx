import { CheckCircleOutlined, RightOutlined } from '@ant-design/icons'
import { Button, Typography } from 'antd'
import type { ReactElement } from 'react'
import type { WorkflowTestTarget } from '../../../../typings'
import { cx } from '../../../../utils'
import { useTestEntryGate } from '../../../../context'
import { testEntryGateReason } from '../../../../developmentArtifacts'
import MilestoneCommitReminder from '../MilestoneCommitReminder'
import './TestPhaseConfirmationCard.less'

const { Text } = Typography

type Props = {
  disabled?: boolean
  /** 纯前端工程模式：隐藏后端单元测试相关默认描述。 */
  frontendOnly?: boolean
  message?: string
  target?: WorkflowTestTarget
  onSubmit: () => void
  /** 工作区根目录：驱动卡内的提交提醒。 */
  workspaceRoot?: string
}

const TEST_PHASE_CONFIRMATION_DESCRIPTION =
  '代码生成、Build 与单元测试门禁已完成，确认后将进入测试阶段，执行测试与失败修复'

const FRONTEND_ONLY_TEST_PHASE_CONFIRMATION_DESCRIPTION =
  '前端代码生成与构建已完成，确认后将进入测试阶段，执行前端测试与失败修复'

/** 渲染 Build 完成后的测试阶段进入确认卡。 */
export default function TestPhaseConfirmationCard({
  disabled,
  frontendOnly = false,
  message,
  target,
  onSubmit,
  workspaceRoot
}: Props): ReactElement {
  const gate = useTestEntryGate()
  const entityTarget = target?.type === 'data_source'
  return (
    <div className={cx('workflow-test-phase-confirmation')}>
      <div className={cx('workflow-test-phase-confirmation-title')}>
        <span className={cx('workflow-test-phase-confirmation-icon')} aria-hidden="true">
          <CheckCircleOutlined />
        </span>
        <div>
          <Text strong>{entityTarget ? '全部开发产物已完成' : '当前产物初次开发已完成'}</Text>
          <Text type="secondary">
            {gate?.allowed
              ? entityTarget
                ? '实体设计已确认，确认后将进入测试阶段，执行测试与失败修复'
                : message ||
                  (frontendOnly
                    ? FRONTEND_ONLY_TEST_PHASE_CONFIRMATION_DESCRIPTION
                    : TEST_PHASE_CONFIRMATION_DESCRIPTION)
              : testEntryGateReason(gate)}
          </Text>
        </div>
      </div>
      {gate?.allowed && target?.label ? (
        <div className={cx('workflow-test-phase-confirmation-target')}>
          <Text type="secondary">测试目标</Text>
          <Text>{target.label}</Text>
        </div>
      ) : null}
      {!gate?.allowed && gate?.blockers.length ? (
        <section
          className={cx('workflow-test-phase-confirmation-remaining')}
          aria-label="未完成产物"
        >
          <div className={cx('workflow-test-phase-confirmation-remaining-heading')}>
            <Text strong>未完成产物</Text>
            <span>{gate.blockers.length} 项</span>
          </div>
          <ul>
            {gate.blockers.map((item) => (
              <li key={JSON.stringify(item)}>
                <span className={cx('workflow-test-phase-confirmation-kind')}>
                  {item.type === 'page' ? '页面' : item.type === 'entity' ? '实体' : '接口'}
                </span>
                <span className={cx('workflow-test-phase-confirmation-name')}>
                  {item.type === 'page'
                    ? item.pageId
                    : item.type === 'entity'
                      ? item.entityId
                      : `${item.apiContractId}/${item.endpointId}`}
                </span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {/* 转换前的最后一步：提醒用户先把本轮开发提交掉。
          无 workspaceRoot、或没有可提交变更时组件自己不渲染（见 shouldRenderCommitReminder）。 */}
      {gate?.allowed && workspaceRoot ? (
        <MilestoneCommitReminder
          defaultCommitMessage="Z000000-0000 #comment feat: 完成开发阶段代码"
          disabled={Boolean(disabled)}
          inline
          milestoneId={`${workspaceRoot}:test-gate`}
          title="开发已完成，建议提交本次开发代码"
          workspaceRoot={workspaceRoot}
        />
      ) : null}
      {gate?.allowed ? (
        <Button
          block
          disabled={disabled}
          icon={<RightOutlined />}
          onClick={onSubmit}
          type="primary"
        >
          进入测试阶段
        </Button>
      ) : null}
    </div>
  )
}
