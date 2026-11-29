import { LoadingOutlined } from '@ant-design/icons'
import { Typography } from 'antd'
import type { ReactElement } from 'react'
import type { ApplicationPlanningCurrentState } from '../../../service/activeApplicationPlanning'
import { cx } from '../../../utils'
import './SessionExecutionLockDock.less'

/** 停止请求及其完成后的现场同步仍在等待时，不展示失败或继续入口。 */
export function planningStopInProgress(
  state: Pick<ApplicationPlanningCurrentState, 'endRequested' | 'transportState'> | undefined,
  locallyStopping = false
): boolean {
  return locallyStopping || Boolean(state?.endRequested &&
    (state.transportState === 'running' || state.transportState === 'reconciling'))
}

/** 复用工作台明暗主题底栏，等待后端真正排空 AI 任务。 */
export default function PlanningStopNotice(): ReactElement {
  return (
    <section aria-label="正在停止生成" aria-busy="true" aria-live="polite" role="status"
      className={cx('session-execution-lock-dock')}>
      <span aria-hidden="true" className={cx('session-execution-lock-dock-icon')}>
        <LoadingOutlined spin />
      </span>
      <div className={cx('session-execution-lock-dock-copy')}>
        <Typography.Text strong>正在停止生成</Typography.Text>
        <Typography.Text type="secondary">正在等待 AI 任务退出，请稍候。</Typography.Text>
      </div>
    </section>
  )
}
