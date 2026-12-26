import { Button } from 'antd'
import { PlayCircleOutlined, ReloadOutlined } from '@ant-design/icons'
import { useState } from 'react'
import type {
  ArtifactDevelopmentTarget, PageArtifactOverview, PageDevelopmentRequest, PageDevelopmentRuntime
} from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import { developmentIssue, type DevelopmentIssue } from './PageDevelopmentIssue'

type Options = {
  overview?: Pick<PageArtifactOverview, 'flow' | 'deletion'>
  target: ArtifactDevelopmentTarget
  name?: string
  runtime?: PageDevelopmentRuntime
  disabledReason?: string
  refreshing: boolean
  error?: string
  reload: () => void
  refreshOutline?: () => void
  onAction: (request: PageDevelopmentRequest, label: string, stage?: PageDevelopmentRuntime['stage']) => Promise<boolean>
}

/** 删除复用开发概览的标题、进度、任务和错误卡，只有扩大到关联项时才暂停等待确认。 */
export function useDeletionDevelopment({
  overview, target, name, runtime, disabledReason, refreshing, error, reload, refreshOutline, onAction
}: Options) {
  const [confirmation, setConfirmation] = useState<string>()
  const [submitting, setSubmitting] = useState(false)
  const [failure, setFailure] = useState<DevelopmentIssue>()
  const preview = overview?.deletion
  const saved = overview?.flow
  if (!preview || !saved) return undefined
  const subject = target.pageId ? '页面' : '接口'
  const completed = saved.stage === 'completed'
  const related = preview.alsoDeletes ?? []
  const recheck = Boolean(error || saved.failureReason || preview.referencedBy.length || !preview.digest)
  const confirming = !completed && !recheck && related.length > 0 && confirmation === preview.digest
  const issue = completed || runtime ? undefined : recheck ? {
    stage: 'deletion' as const, message: error || saved.failureReason || preview.referencedBy.join('、') || '请重新检查删除范围。'
  } : failure
  const flow = confirming ? { ...saved, status: 'awaiting_confirmation' as const } : saved
  /** 只复查不写文件。预览摘要变化后原关联确认自动失效。 */
  const refresh = (): void => {
    setConfirmation(undefined)
    setFailure(undefined)
    reload()
    refreshOutline?.()
  }
  /** 普通删除直接按已展示的范围执行，关联项始终需要用户再次点击。 */
  const start = async (): Promise<void> => {
    if (completed || submitting || refreshing || runtime || disabledReason) return
    if (recheck || !preview.digest) return refresh()
    setFailure(undefined)
    if (related.length && !confirming) {
      setConfirmation(preview.digest)
      return
    }
    setConfirmation(undefined)
    setSubmitting(true)
    try {
      await onAction({ ...target, action: 'delete', deletionDigest: preview.digest,
        ...(confirming ? { confirmRelatedDeletion: true } : {}) }, name || subject, 'deletion')
    } catch (reason) {
      setFailure(developmentIssue(reason, 'deletion'))
    } finally {
      setSubmitting(false)
      reload()
      refreshOutline?.()
    }
  }
  const busy = submitting || refreshing
  const explanation = completed ? `本轮已清理该${subject}，并检查了残留引用。`
    : related.length ? `该${subject}涉及其他待删项，开始开发后需确认关联范围。`
    : target.pageId ? '开始开发将清理本页代码、路由和设计稿，保留其他页面。'
      : '开始开发将清理该接口的实现和专属文件，保留其他接口和业务数据。'
  return {
    header: !completed && <>
      {!issue && !confirming && <Button className={cx('page-artifact-start-development')} icon={<PlayCircleOutlined />}
        disabled={Boolean(runtime || disabledReason || busy)} title={disabledReason || explanation}
        loading={submitting} onClick={() => void start()}>开始开发</Button>}
      <Button icon={<ReloadOutlined />} aria-label={`刷新${subject}开发概览`} disabled={busy || Boolean(runtime)} onClick={refresh} />
    </>,
    summary: <section className={cx('page-artifact-summary')}><p>{explanation}</p></section>,
    flowProps: { flow, issue, submitting: busy, onAction: () => void start(),
      deletion: { confirming, related, recheck, cancel: () => setConfirmation(undefined) } }
  }
}
