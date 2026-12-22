import {
  CheckCircleFilled, ClockCircleOutlined, CloseCircleFilled, LoadingOutlined,
  MinusCircleOutlined, QuestionCircleFilled
} from '@ant-design/icons'
import type { PageArtifactOverview, PageDevelopmentFlow, VerificationRow } from '../../../../service/pageArtifacts'

export const verificationStatus = {
  pending: { icon: ClockCircleOutlined, label: '待验收' },
  deferred: { icon: ClockCircleOutlined, label: '暂缓验收' },
  running: { icon: LoadingOutlined, label: '验收中' },
  repairing: { icon: LoadingOutlined, label: '修复中' },
  rechecking: { icon: LoadingOutlined, label: '复验中' },
  passed: { icon: CheckCircleFilled, label: '已通过' },
  failed: { icon: CloseCircleFilled, label: '未通过' },
  conflict: { icon: QuestionCircleFilled, label: '待确认' },
  review: { icon: QuestionCircleFilled, label: '待验证' },
  skipped: { icon: MinusCircleOutlined, label: '已跳过' }
}

/** 两处清单使用同一进度口径，待验证已有核验结论，但不计入通过数。 */
export function hasVerificationResult(status: VerificationRow['status'] | 'skipped' | 'deferred'): boolean {
  return status === 'passed' || status === 'failed' || status === 'conflict' || status === 'review'
}

/** 进入后续步骤后优先展示本次验收结果。跨页等待只影响明细，不撤销已完成的本页步骤。 */
export function verificationStepResult(
  flow: PageDevelopmentFlow, criteria: PageArtifactOverview['page']['acceptanceCriteria']
): { marker: 'check' | 'minus' | 'empty'; label: string } {
  if (flow.verificationSkipped) return { marker: 'minus', label: '已跳过' }
  const shared = criteria.filter((row) => row.waitingFor?.length || row.verificationPage)
  if (flow.verification?.reviewed) return { marker: 'check', label: '已人工核对' }
  if (flow.verification) return { marker: 'check', label: shared.length ? '本次已通过' : '已通过' }

  // 本次没有分配到验收项时，用横线和具体原因区分暂缓、跳过，不能把尚未验收的项算作通过。
  if (!shared.length || shared.length !== criteria.length) return { marker: 'empty', label: '无有效记录' }
  if (shared.some((row) => row.waitingFor?.length)) return { marker: 'minus', label: '暂缓验收' }
  if (shared.some((row) => !row.result)) return { marker: 'minus', label: '等待关联页验收' }
  if (shared.some((row) => row.result === 'failed' || row.result === 'review' || row.result === 'conflict'))
    return { marker: 'minus', label: '关联页有待核对项' }
  if (shared.some((row) => row.result === 'skipped')) return { marker: 'minus', label: '关联页已跳过' }
  return { marker: 'check', label: '已通过' }
}
