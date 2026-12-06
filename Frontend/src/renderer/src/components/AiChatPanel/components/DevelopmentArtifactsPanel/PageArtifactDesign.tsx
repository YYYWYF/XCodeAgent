import { ArrowLeftOutlined, ArrowRightOutlined, CloseOutlined, EditOutlined, LayoutOutlined, LockOutlined, ReloadOutlined } from '@ant-design/icons'
import { Alert, Button, Spin } from 'antd'
import type { ReactElement } from 'react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useUiDesignPagesWithCode } from '../../../../hooks/useUiDesignPagesWithCode'
import { useUiDesignCancellation } from '../../../../hooks/useUiDesignCancellation'
import { submitUiDesignPageAction, type UiDesignPageAction } from '../../../../service/uiDesignPageAction'
import { getAvailableTemplates } from '../../../../service/templateService'
import type { DevelopmentPlanningPageOption } from '../../../../typings'
import { cx } from '../../../../utils'
import { WORKBENCH_PHASE_AGENTS } from '../../../../workbenchPhase'
import UiDesignTemplatePicker from '../../../Welcome/UiDesignTemplatePicker'
import UiDesignFeedback from '../../../Welcome/UiDesignFeedback'
import UiDesignPreviewPanel from '../UiDesignPreviewPanel'
import './PageArtifactDesign.less'

type Props = {
  workspaceRoot: string
  page: DevelopmentPlanningPageOption
  pages: DevelopmentPlanningPageOption[]
  onBack: () => void
  onTransferToProductAgent?: (instruction: string) => Promise<void>
  transferDisabledReason?: string
}
type DesignPage = { pageId: string; name: string; path: string; status: string; code?: string }

/** 在当前页面详情内复用原设计稿预览、生成池、停止及模板选择，浏览不触发生成。 */
export default function PageArtifactDesign({ workspaceRoot, page, pages, onBack, onTransferToProductAgent, transferDisabledReason = '' }: Props): ReactElement {
  const [submitting, setSubmitting] = useState(false)
  const [queued, setQueued] = useState(false)
  const [error, setError] = useState('')
  const [instruction, setInstruction] = useState('')
  const [editing, setEditing] = useState(false)
  const [templateOpen, setTemplateOpen] = useState(false)
  const [analyzing, setAnalyzing] = useState(false)
  const [transferring, setTransferring] = useState(false)
  const [transfer, setTransfer] = useState<{ instruction: string; targetLabel: string } | null>(null)
  const transferPhaseLabel = `${WORKBENCH_PHASE_AGENTS.product.label}阶段`
  // 原回执保留业务语义；这里只把处理内容显示成节点名，阶段名始终取工作台定义。
  const transferNodeLabel = (transfer?.targetLabel || '').replace(/阶段$/, '')
  const pending = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const sourcePages = useMemo<DesignPage[]>(() => pages.map((item) => ({
    pageId: item.pageId, name: item.label, path: item.path,
    status: item.pageId === page.pageId && queued ? 'queued' : 'pending'
  })), [pages, page.pageId, queued])
  const read = useUiDesignPagesWithCode(workspaceRoot, sourcePages)
  const current = read.pages.find((item) => item.pageId === page.pageId)
  const hasDesign = Boolean(current?.code)
  const status = current?.status || 'pending'
  const running = ['queued', 'generating', 'stopping'].includes(status)
  const busy = submitting || running
  const slotsFull = read.pages.filter((item) => ['queued', 'generating', 'stopping'].includes(item.status)).length >= 3
  const actionable = page.changeStatus !== 'deleted'
  const disabled = busy || analyzing || transferring || read.loading || !actionable || slotsFull
  const templatesAvailable = useMemo(() => getAvailableTemplates().length > 0, [])
  const cancellation = useUiDesignCancellation(workspaceRoot, () => { setQueued(false); read.retry() })
  const readError = read.error || read.pageErrors[page.pageId]
  // 状态文案只投影已有读取和任务状态，不改变原生成、停止或修改流程。
  const statusLabel = read.loading ? '读取中' : busy ? '生成中' : readError ? '读取失败' :
    status === 'generation_failed' ? '生成失败' : status === 'cancelled' ? '已停止' : current?.code ? '已生成' : '未生成'

  /** 先保留底部输入并识别意图；后台明确为 UI 修改后才进入原预览 loading。 */
  const submit = async (action: UiDesignPageAction, templateId?: string): Promise<void> => {
    if (pending.current || disabled) return
    pending.current = true
    const feedback = action === 'adjust_pages'
    setTransfer(null)
    setAnalyzing(feedback)
    if (!feedback) { setEditing(false); setSubmitting(true); setQueued(true) }
    setError('')
    setTemplateOpen(false)
    try {
      const result = await submitUiDesignPageAction({ workspaceRoot, pageId: page.pageId, action,
        ...(templateId ? { templateId } : {}),
        ...(feedback ? { instruction: instruction.trim() } : {}) }, undefined, () => {
          if (!mounted.current) return
          setAnalyzing(false)
          setEditing(false)
          setSubmitting(true)
          setQueued(true)
        })
      if (mounted.current) {
        if (result.transferToProduct) {
          setTransfer({ instruction: instruction.trim(), targetLabel: result.transferTargetLabel })
          return
        }
        if (action === 'adjust_pages') setInstruction('')
        // 等提交后的实际读盘完成再撤下本地 loading，避免旧终态短暂覆盖新任务。
        await read.retry()
      }
    } catch (failure) {
      if (mounted.current) {
        setQueued(false)
        if (feedback) setEditing(true)
        setError(failure instanceof Error ? failure.message : '设计稿操作失败。')
      }
    } finally {
      pending.current = false
      if (mounted.current) { setQueued(false); setSubmitting(false); setAnalyzing(false) }
    }
  }

  /** 用户明确同意且原新建对话门禁允许时，才把原文交给原正式修改流程。 */
  const confirmTransfer = async (): Promise<void> => {
    if (!transfer || transferDisabledReason || pending.current) return
    pending.current = true
    setTransferring(true)
    setError('')
    try {
      if (!onTransferToProductAgent) throw new Error('当前无法转交产品修改流程，请重试。')
      await onTransferToProductAgent(transfer.instruction)
      if (mounted.current) { setTransfer(null); setInstruction(''); setEditing(false) }
    } catch (failure) {
      if (mounted.current) setError(failure instanceof Error ? failure.message : '转交失败，请重试。')
    } finally {
      pending.current = false
      if (mounted.current) setTransferring(false)
    }
  }

  return (
    <section className={cx('page-artifact-design')} aria-label={`${page.label}设计稿`}>
      <header className={cx('page-artifact-design-header')}>
        <Button className={cx('page-artifact-design-back')} type="text" icon={<ArrowLeftOutlined />}
          onClick={onBack}>返回页面概览</Button>
        <div className={cx('page-artifact-design-identity')}>
          <strong title={page.label}>{page.label}</strong>
          <span className={cx('page-artifact-design-caption')}>设计稿</span>
          <span className={cx('page-artifact-design-status', busy && 'is-busy')}>{statusLabel}</span>
        </div>
        <div className={cx('page-artifact-design-actions')}>
          <Button icon={<LayoutOutlined />} disabled={disabled || !templatesAvailable}
            onClick={() => setTemplateOpen(true)}>选模板</Button>
          {hasDesign || (!busy && readError) ?
            <Button icon={<ReloadOutlined />} disabled={disabled}
              onClick={() => void submit('regenerate')}>
              {hasDesign ? '换一换' : '生成设计稿'}
            </Button> : null}
          {hasDesign ? <Button icon={<EditOutlined />} type="primary" disabled={disabled}
            aria-expanded={editing} onClick={() => setEditing(true)}>修改设计稿</Button> : null}
          {busy ? <Button danger disabled={submitting} loading={cancellation.stopping.includes(page.pageId)}
            onClick={() => void cancellation.cancel(page.pageId)}>停止</Button> : null}
        </div>
      </header>
      {error || cancellation.error ? <Alert type="error" showIcon message={error || cancellation.error} /> : null}
      {status === 'generation_failed' || status === 'cancelled' ?
        <Alert showIcon type="warning" message={status === 'cancelled' ? '已停止生成' : '设计稿生成失败，可重新生成。'} /> : null}
      <div className={cx('page-artifact-design-canvas')}>
        <div className={cx('page-artifact-design-artboard')}>
          <div className={cx('page-artifact-design-preview')}>
            <UiDesignPreviewPanel activePageId={page.pageId} code={current?.code || ''}
              pages={current ? [current] : []} onPageChange={() => undefined}
              reading={read.loading} readError={readError} onRetryRead={read.retry}
              actingPageIds={submitting ? [page.pageId] : []}
              showPageList={false}
              emptyContent={<div className={cx('page-artifact-design-empty')}>
                <svg className={cx('page-artifact-design-illustration')} viewBox="0 0 132 108" aria-hidden="true">
                  <g className={cx('page-artifact-design-browser-back')}>
                    <rect x="8" y="8" width="86" height="70" rx="6" />
                    <path d="M8 24h86" />
                    <circle cx="19" cy="16" r="2" /><circle cx="27" cy="16" r="2" /><circle cx="35" cy="16" r="2" />
                    <rect className={cx('page-artifact-design-placeholder')} x="20" y="34" width="62" height="30" rx="4" />
                  </g>
                  <g>
                    <rect x="38" y="34" width="86" height="66" rx="6" />
                    <path d="M38 50h86" />
                    <circle cx="49" cy="42" r="2" /><circle cx="57" cy="42" r="2" /><circle cx="65" cy="42" r="2" />
                    <rect className={cx('page-artifact-design-placeholder')} x="50" y="60" width="62" height="28" rx="4" />
                  </g>
                </svg>
                <h2>创建这个页面的设计稿</h2>
                <p>根据页面规划生成设计稿，也可以选择模板开始。</p>
                <Button className={cx('page-artifact-design-generate')} type="primary" disabled={disabled}
                  icon={<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true">
                    <path d="m8 2 1.7 4.3L14 8l-4.3 1.7L8 14l-1.7-4.3L2 8l4.3-1.7L8 2Zm7.5 9 1 2.5 2.5 1-2.5 1-1 2.5-1-2.5-2.5-1 2.5-1 1-2.5Z"
                      fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" />
                  </svg>}
                  onClick={() => void submit('regenerate')}>生成设计稿</Button>
              </div>} />
          </div>
          {editing && hasDesign && !busy ? <div className={cx('page-artifact-design-feedback')}>
            <div className={cx('page-artifact-design-feedback-header')}>
              <strong>修改设计稿</strong>
              <Button type="text" className={cx('page-artifact-design-feedback-close')}
                icon={<CloseOutlined />} aria-label="关闭修改意见" disabled={analyzing || transferring}
                onClick={() => { setEditing(false); setTransfer(null) }} />
            </div>
            <UiDesignFeedback value={instruction} onChange={(event) => { setInstruction(event.target.value); setTransfer(null) }}
              onSubmit={() => void submit('adjust_pages')}
              canSubmit={!disabled && !transfer && hasDesign && Boolean(instruction.trim())}
              inputProps={{ 'aria-label': '设计稿修改意见', autoFocus: true,
                placeholder: '描述这个页面需要调整的内容…', autoSize: { minRows: 2, maxRows: 4 },
                disabled: analyzing || transferring || !hasDesign || !actionable }}
              renderSubmit={(send) => <>
                {transfer ? <>
                  <div className={cx('page-artifact-design-feedback-result')} role="status">
                    <div className={cx('page-artifact-design-feedback-result-heading')}>
                      <span className={cx('page-artifact-design-feedback-kind')}>需求调整</span>
                      <strong>需要返回{transferPhaseLabel}</strong>
                    </div>
                    <p>这项修改涉及产品内容，确认后进入原有修改流程。</p>
                    {transferNodeLabel ? <div className={cx('page-artifact-design-feedback-route')}>
                      <span>设计稿修改</span><ArrowRightOutlined />
                      <span className={cx('page-artifact-design-feedback-destination')}>{transferNodeLabel}</span>
                    </div> : null}
                  </div>
                  <div className={cx('page-artifact-design-feedback-actions')}>
                    {transferDisabledReason ? <span role="status" className={cx('page-artifact-design-feedback-blocked')}>
                      <LockOutlined /><span>{transferDisabledReason}</span>
                    </span> : null}
                    <Button type="primary" disabled={Boolean(transferDisabledReason) || transferring}
                      loading={transferring} onClick={() => void confirmTransfer()}>同意并返回</Button>
                  </div>
                </> : <div className={cx('page-artifact-design-feedback-actions')}>
                  {analyzing ? <span role="status" className={cx('page-artifact-design-thinking')}>
                    <Spin size="small" /><span>正在理解修改意图</span>
                  </span> : null}
                  <Button type="primary" disabled={disabled || !hasDesign || !instruction.trim()}
                    onClick={send}>{analyzing ? '思考中' : '提交修改'}</Button>
                </div>}
              </>} />
          </div> : null}
        </div>
      </div>
      <UiDesignTemplatePicker open={templateOpen} onClose={() => setTemplateOpen(false)}
        onSelect={(templateId) => void submit('select_template', templateId)} />
    </section>
  )
}
