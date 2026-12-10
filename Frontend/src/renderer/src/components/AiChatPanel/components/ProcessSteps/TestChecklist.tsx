import { CheckCircleOutlined, CloseCircleOutlined, LoadingOutlined, MinusCircleOutlined, SafetyCertificateOutlined } from '@ant-design/icons'
import { Button, Typography, message } from 'antd'
import type { ReactElement } from 'react'
import type { IntegrationTestCheckRecord } from '../../../../service/agUiAgent'
import { cx } from '../../../../utils'
import { openLocalReportFile } from '../../../../utils/reportFile'
import WorkspaceToolActivity from '../WorkflowRunCard/WorkspaceToolActivity'
import { integrationTestCheckReportPath } from './reportAction'
import TestErrorLogButton from './TestErrorLogButton'
import './ProcessSteps.less'

const { Text } = Typography

/** 共用单元测试和集成测试的实时检查清单、统计、工具活动及错误日志入口。 */
export default function TestChecklist({
  checks,
  workspaceRoot
}: {
  checks: IntegrationTestCheckRecord[]
  workspaceRoot?: string
}): ReactElement {
  const summary = testCheckSummary(checks)
  const counts = testCheckCounts(checks)
  const metrics: Array<{
    label: string
    status: IntegrationTestCheckRecord['status']
    value: number
  }> = [
    { label: '通过', status: 'passed', value: counts.passed },
    { label: '跳过', status: 'skipped', value: counts.skipped },
    { label: '失败', status: 'failed', value: counts.failed },
    { label: '运行', status: 'running', value: counts.running }
  ]

  /** 使用既有 Electron 安全能力在系统浏览器打开完整 Lighthouse HTML。 */
  const handleOpenReport = async (reportPath: string): Promise<void> => {
    try {
      await openLocalReportFile(reportPath)
    } catch (error) {
      message.error(error instanceof Error ? error.message : '打开完整报告失败')
    }
  }

  return (
    <section
      aria-label={summary}
      aria-live="polite"
      aria-busy={counts.running > 0}
      className={cx('integration-test-checklist', counts.running > 0 ? 'running' : 'settled')}
    >
      <div className={cx('integration-test-checklist-header')}>
        <div className={cx('integration-test-checklist-identity')}>
          <span className={cx('integration-test-checklist-mark')}>
            <SafetyCertificateOutlined />
          </span>
          <span>
            <Text className={cx('integration-test-checklist-title')} strong>
              测试检查步骤
            </Text>
          </span>
        </div>
        <div className={cx('integration-test-checklist-metrics')}>
          {metrics.map((metric) => (
            <span
              className={cx('integration-test-checklist-metric', metric.status)}
              key={metric.status}
            >
              <strong>{metric.value}</strong>
              <small>{metric.label}</small>
            </span>
          ))}
        </div>
      </div>
      <div className={cx('integration-test-checklist-progress')} aria-hidden="true">
        {metrics
          .filter((metric) => metric.value > 0)
          .map((metric) => (
            <i
              className={cx(metric.status)}
              key={metric.status}
              style={{ flexGrow: metric.value }}
            />
          ))}
      </div>
      <ul>
        {checks.map((check, index) => {
          const reportPath = integrationTestCheckReportPath(check)
          return (
            <li className={cx('integration-test-check', check.status)} key={check.id}>
              <span className={cx('integration-test-check-index')}>
                {String(index + 1).padStart(2, '0')}
              </span>
              <span className={cx('integration-test-check-icon')}>
                {testCheckIcon(check.status)}
              </span>
              <div className={cx('integration-test-check-content')}>
                <span className={cx('integration-test-check-heading')}>
                  <Text>{check.name}</Text>
                </span>
                {testCheckCountLabel(check) && (
                  <Text type="secondary">{testCheckCountLabel(check)}</Text>
                )}
                {(check.status === 'running' ||
                  check.status === 'failed' ||
                  check.status === 'skipped') &&
                  check.evidence && <Text type="secondary">{check.evidence}</Text>}
                {check.status === 'running' && check.activeToolActivity && (
                  <WorkspaceToolActivity activity={check.activeToolActivity} />
                )}
              </div>
              <span className={cx('integration-test-check-actions')}>
                {reportPath && (
                  <Button
                    size="small"
                    className={cx('integration-test-check-report-button')}
                    onClick={() => void handleOpenReport(reportPath)}
                  >
                    打开完整报告
                  </Button>
                )}
                <Text className={cx('integration-test-check-status')}>
                  {testCheckStatusLabel(check.status)}
                </Text>
              </span>
              {check.status === 'failed' && (
                <TestErrorLogButton
                  evidence={check.evidence}
                  references={check.errorLogReferences}
                  workspaceRoot={workspaceRoot}
                />
              )}
            </li>
          )
        })}
      </ul>
    </section>
  )
}

/** 汇总已完成、通过、跳过和失败的集成测试检查数量。 */
function testCheckSummary(checks: IntegrationTestCheckRecord[]): string {
  const { passed, skipped, failed, running } = testCheckCounts(checks)
  const parts = [`已完成 ${checks.length - running}/${checks.length} 项`]
  if (passed) parts.push(`通过 ${passed} 项`)
  if (skipped) parts.push(`跳过 ${skipped} 项`)
  if (failed) parts.push(`失败 ${failed} 项`)
  if (running) parts.push(`进行中 ${running} 项`)
  return parts.join('，')
}

/** 按状态统计检查数量，供摘要、进度条和指标卡共同使用。 */
function testCheckCounts(
  checks: IntegrationTestCheckRecord[]
): Record<IntegrationTestCheckRecord['status'], number> {
  return checks.reduce<Record<IntegrationTestCheckRecord['status'], number>>(
    (counts, check) => ({ ...counts, [check.status]: counts[check.status] + 1 }),
    { running: 0, passed: 0, skipped: 0, failed: 0 }
  )
}

/** 根据检查状态返回与主题匹配的状态图标。 */
function testCheckIcon(status: IntegrationTestCheckRecord['status']): ReactElement {
  if (status === 'running') return <LoadingOutlined spin />
  if (status === 'passed') return <CheckCircleOutlined />
  if (status === 'skipped') return <MinusCircleOutlined />
  return <CloseCircleOutlined />
}

/** 返回检查状态对应的中文可见标签。 */
function testCheckStatusLabel(status: IntegrationTestCheckRecord['status']): string {
  if (status === 'running') return '检查中'
  if (status === 'passed') return '已通过'
  if (status === 'skipped') return '已跳过'
  return '未通过'
}

/** 返回单元测试检查项的通过数与总数，缺少结构化统计时不显示占位数字。 */
function testCheckCountLabel(check: IntegrationTestCheckRecord): string | undefined {
  if (
    check.passedTests === undefined ||
    check.totalTests === undefined ||
    check.totalTests < 0 ||
    check.passedTests < 0
  ) {
    return undefined
  }
  return `通过 ${Math.min(check.passedTests, check.totalTests)}/${check.totalTests} 个测试`
}

