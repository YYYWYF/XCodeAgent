import { Alert, Button, Input, Modal, Spin, Typography } from 'antd'
import { useState } from 'react'
import type { ReactElement } from 'react'
import type { PageDevelopmentRequest } from '../../../../service/pageArtifacts'
import type { WorkflowBuildTaskPlanConfirmation } from '../../../../typings'
import { useDevelopmentArtifactOverview } from '../../hooks/usePageArtifactOverview'
import StageOutputPanel from '../StageOutputPanel'
import { cx } from '../../../../utils'
import './PageTaskPlanPanel.less'

/** 右侧独立计划视图直接读取磁盘草稿，关闭不等于放弃，确认沿原任务计划门禁执行。 */
export default function PageTaskPlanPanel({
  workspaceRoot,
  pageId,
  apiContractId,
  label,
  disabledReason,
  onExit,
  onAction,
  onAbandon
}: {
  workspaceRoot: string
  pageId: string
  apiContractId?: string
  label: string
  disabledReason?: string
  onExit: () => void
  onAction: (request: PageDevelopmentRequest, label: string, onPlanConfirmed?: () => void) => Promise<boolean>
  onAbandon: (identity: { planningRunId: string; draftDigest: string }) => Promise<void>
}): ReactElement {
  const target = apiContractId ? { apiContractId, endpointId: pageId } : { pageId }
  const subject = apiContractId ? '接口' : '页面'
  const { overview, loading, refreshing, error, reload } = useDevelopmentArtifactOverview(workspaceRoot, target)
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const [editing, setEditing] = useState(false)
  const [instruction, setInstruction] = useState('')
  const [revisionError, setRevisionError] = useState('')
  const [revising, setRevising] = useState(false)
  const confirmation = overview?.flow?.confirmation
  /** 在当前计划标签中刷新，失败时恢复用户上一次输入。 */
  const revise = async (): Promise<void> => {
    if (!confirmation || !instruction.trim() || disabledReason || refreshing || submitting || revising) return
    setEditing(false)
    setRevising(true)
    setRevisionError('')
    setSubmitError('')
    try {
      const done = await onAction({ ...target, ...confirmation.draftIdentity,
        action: 'revise', revisionInstruction: instruction.trim() }, label)
      if (!done) throw new Error('已停止调整，请核对当前计划。')
      setInstruction('')
    } catch (reason) {
      setRevisionError(reason instanceof Error ? reason.message : '请检查网络或稍后重试。')
      setEditing(true)
    } finally {
      setRevising(false)
      reload()
    }
  }
  /** 只提交当前文件的精确草稿身份，服务端成功前不标记已确认。 */
  const submit = async (action: WorkflowBuildTaskPlanConfirmation): Promise<void> => {
    if (!confirmation || submitting || revising) return
    setSubmitting(true)
    setSubmitError('')
    let exited = false
    /** 确认回执只关闭本次计划一次，流收尾不能再次关闭后来打开的标签。 */
    const exit = (): void => {
      if (exited) return
      exited = true
      onExit()
    }
    try {
      if (action.action === 'abandon') {
        await onAbandon(confirmation.draftIdentity)
        exit()
      } else {
        // 确认从当前草稿新建执行；失败留在计划视图，不依赖原聊天承接错误。
        if (
          !(await onAction({ ...target, action: action.action, ...confirmation.draftIdentity }, label,
            action.action === 'confirm' ? exit : undefined))
        ) {
          return
        }
        // 确认仅由后端 Build 开始回执关闭，不能把请求收尾当作确认成功。
        if (action.action !== 'confirm') exit()
      }
    } catch (reason) {
      const detail = reason instanceof Error ? reason.message : '任务计划操作失败。'
      setSubmitError(detail)
    } finally {
      setSubmitting(false)
      reload()
    }
  }
  return (
    <section className={cx('page-task-plan-panel')} aria-label={`${label}任务计划确认`}>
      {editing && <Modal title="修改任务计划" open width={600} centered
        okText="调整" cancelText="取消" onOk={() => void revise()}
        onCancel={() => { setEditing(false); setInstruction(''); setRevisionError('') }}
        okButtonProps={{ disabled: !instruction.trim() || submitting || revising || refreshing ||
          Boolean(disabledReason || error) || overview?.flow?.status !== 'awaiting_confirmation' }}>
        {revisionError && <Alert showIcon type="error" message="任务计划未能调整" description={revisionError} />}
        <Typography.Paragraph>请描述希望调整的内容，AI 将基于当前任务计划进行修改。</Typography.Paragraph>
        <label htmlFor="plan-revision-instruction">修改要求</label>
        <Input.TextArea id="plan-revision-instruction" autoFocus rows={7} maxLength={3000} showCount
          value={instruction} onChange={event => setInstruction(event.target.value)}
          placeholder="例如：将查询任务拆分为列表查询和详情查询两个子任务，并补充异常处理和空数据状态的验收要求。" />
        <Typography.Text type="secondary">调整完成后仍需确认任务计划，才会开始开发。</Typography.Text>
      </Modal>}
      {revising && <Alert type="info" showIcon icon={<Spin size="small" />} message="正在调整任务计划，请稍候…" />}
      {error || submitError ? (
        <Alert
          showIcon
          type="error"
          message={error || submitError}
          action={<Button onClick={reload}>重新读取</Button>}
        />
      ) : null}
      {loading ? (
        <p role="status">正在读取待确认任务…</p>
      ) : confirmation && overview?.flow?.status === 'needs_regeneration' ? (
        <Alert
          showIcon
          type="warning"
          message={`${subject}要求已更新，需要重新生成任务`}
          description={`原任务已不适用于当前${subject}，重新生成并确认新计划后再开始开发。`}
          action={
            <Button
              disabled={Boolean(disabledReason) || submitting}
              loading={submitting}
              onClick={() => {
                void submit({ mode: 'build_task_plan_confirmation', action: 'regenerate' })
              }}
            >
              重新生成任务
            </Button>
          }
        />
      ) : confirmation ? (
        <StageOutputPanel
          confirmationPlan={confirmation.taskPlan}
          confirmationTargetReview={confirmation.targetReview}
          confirmationErrors={confirmation.errors}
          confirmationDisabled={Boolean(disabledReason || error) || submitting || revising || refreshing}
          onRevise={() => setEditing(true)}
          onConfirmationSubmit={(action) => {
            void submit(action)
          }}
        />
      ) : (
        <p role="status">当前{subject}没有待确认任务，请刷新概览。</p>
      )}
    </section>
  )
}
