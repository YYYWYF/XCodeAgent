import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  LoadingOutlined
} from '@ant-design/icons'
import { Tag, Typography } from 'antd'
import type { ReactElement } from 'react'
import { useEffect, useState } from 'react'
import type { WorkflowRunPayload } from '../../../../typings'
import {
  summarizeModelUsageSources,
  type ModelUsageSources
} from '../../../../../../shared/workflowPresentation'
import { cx } from '../../../../utils'
import { planningWorkflowActivity } from '../../../Welcome/planningWorkflowState'
import { planningWorkflowPhase } from '../../../../service/applicationPlanningWorkflowState'
import TechnicalPlanningOutput from './TechnicalPlanningOutput'

const { Text } = Typography

/** 读取后端展示开关，并在窗口重新聚焦时校准，保证关闭后隐藏历史统计。 */
// eslint-disable-next-line react-refresh/only-export-components
export function useModelUsageDisplayEnabled(): boolean {
  const [enabled, setEnabled] = useState(false)
  useEffect(() => {
    let active = true
    const load = async (): Promise<void> => {
      try {
        const baseUrl = window.devAgentStudio?.agentBaseUrl?.replace(/\/$/, '') || '/api/agent'
        const response = await fetch(`${baseUrl}/health`, { method: 'GET', cache: 'no-store' })
        const health = response.ok ? await response.json() as {
          observability?: { modelUsageDisplayEnabled?: unknown }
        } : undefined
        if (active) setEnabled(health?.observability?.modelUsageDisplayEnabled === true)
      } catch {
        if (active) setEnabled(false)
      }
    }
    void load()
    window.addEventListener('focus', load)
    return () => {
      active = false
      window.removeEventListener('focus', load)
    }
  }, [])
  return enabled
}

/** 把毫秒格式化为紧凑的中英文混排时长。 */
function formatModelUsageDuration(durationMs: number): string {
  if (durationMs < 1000) return `${durationMs}ms`
  if (durationMs < 60_000) return `${(durationMs / 1000).toFixed(1)}s`
  const minutes = Math.floor(durationMs / 60_000)
  const seconds = Math.floor((durationMs % 60_000) / 1000)
  return `${minutes}m ${seconds}s`
}

/** 在 assistant 卡片底部展示真实模型调用汇总，开关关闭时不渲染。 */
export function ModelUsageFooter({
  enabled,
  sources
}: {
  enabled: boolean
  sources?: ModelUsageSources
}): ReactElement | null {
  const usage = enabled ? summarizeModelUsageSources(sources) : undefined
  if (!usage) return null
  const number = new Intl.NumberFormat('zh-CN')
  const totalTokens = usage.totalTokens === null ? '未上报' : number.format(usage.totalTokens)
  const inputTokens = usage.inputTokens === null ? '—' : number.format(usage.inputTokens)
  const outputTokens = usage.outputTokens === null ? '—' : number.format(usage.outputTokens)
  const partial = usage.tokenCoverage === 'partial'
  return (
    <div
      className={cx('ai-message-model-usage')}
      data-testid="model-usage-footer"
      title="累计耗时是此卡片已结束模型调用的耗时之和；并发调用的累计值不等于界面等待时长。Token 仅统计模型服务实际返回的用量。"
    >
      <Text type="secondary">
        模型调用 {usage.callCount} 次 · 累计耗时 {formatModelUsageDuration(usage.durationMs)} · Token {totalTokens}
        （输入 {inputTokens} / 输出 {outputTokens}）
        {partial ? ` · ${usage.tokenCallCount}/${usage.callCount} 次有 Token 数据` : ''}
      </Text>
    </div>
  )
}

type Props = {
  workflow?: WorkflowRunPayload
  outputEnded?: boolean
}

/** 展示设计变更意图识别和正式产物生成的实时 AG-UI 状态。 */
export default function PlanningWorkflowActivity({ workflow, outputEnded = false }: Props): ReactElement | null {
  const activity = outputEnded && workflow?.technicalPlanningOutput?.entries.length
    ? {
        status: workflow.summary.status === 'failed' ? 'failed' as const : 'completed' as const,
        title: '技术规划输出已结束',
        detail: '本轮实际收到的输出已保留。',
        intentLabel: undefined
      }
    : planningWorkflowActivity(workflow)
  if (!activity) return null
  const technical = outputEnded || planningWorkflowPhase(workflow) === 'technical_planning'

  return (
    <section
      aria-live="polite"
      className={cx('planning-workflow-activity', activity.status, technical && 'has-output')}
    >
      <span className={cx('planning-workflow-activity-icon')} aria-hidden="true">
        {activity.status === 'running' ? (
          <LoadingOutlined spin />
        ) : activity.status === 'failed' ? (
          <CloseCircleOutlined />
        ) : (
          <CheckCircleOutlined />
        )}
      </span>
      <div className={cx('planning-workflow-activity-copy')}>
        {activity.intentLabel ? (
          <Tag className={cx('planning-workflow-activity-intent')}>
            意图识别：{activity.intentLabel}
          </Tag>
        ) : null}
        <Text strong>{activity.title}</Text>
        <Text type="secondary">{activity.detail}</Text>
      </div>
      {technical && workflow ? <TechnicalPlanningOutput key={workflow.runId} runId={workflow.runId}
        output={workflow.technicalPlanningOutput} running={activity.status === 'running'} /> : null}
    </section>
  )
}
