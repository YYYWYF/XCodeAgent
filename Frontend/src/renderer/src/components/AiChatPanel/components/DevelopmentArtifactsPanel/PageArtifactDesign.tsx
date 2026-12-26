import { EditOutlined, LayoutOutlined, ReloadOutlined } from '@ant-design/icons'
import { Alert, Button } from 'antd'
import type { ReactElement } from 'react'
import { useMemo, useState } from 'react'
import { getAvailableTemplates } from '../../../../service/templateService'
import { cx } from '../../../../utils'
import UiDesignTemplatePicker from '../../../Welcome/UiDesignTemplatePicker'
import UiDesignPreviewPanel from '../UiDesignPreviewPanel'
import PageArtifactDetailHeader from './PageArtifactDetailHeader'
import type { PageDesign } from './usePageDesign'
import './PageArtifactDesign.less'

/** 左侧只展示设计稿和生成工具，修改意见由同一页面的右侧对话处理。 */
export default function PageArtifactDesign({ design }: { design: PageDesign }): ReactElement | null {
  const [templateOpen, setTemplateOpen] = useState(false)
  const templatesAvailable = useMemo(() => getAvailableTemplates().length > 0, [])
  const { page, busy, submitting, disabled, cancellation, current, status, read, readError, record, submit } = design
  if (!page) return null
  const hasDesign = Boolean(current?.code)
  const error = record.error
  const statusLabel = read.loading ? '读取中' : busy ? '生成中' : readError ? '读取失败' :
    status === 'generation_failed' ? '生成失败' : status === 'cancelled' ? '已停止' : current?.code ? '已生成' : '未生成'

  return (
    <section className={cx('page-artifact-design')} aria-label={`${page.label}设计稿`}>
      <PageArtifactDetailHeader name={page.label} caption="设计稿" onBack={design.back}
        status={<span className={cx('page-artifact-design-status', busy && 'is-busy')}>{statusLabel}</span>}>
        <div className={cx('page-artifact-design-actions')}>
          <Button icon={<LayoutOutlined />} disabled={disabled || !templatesAvailable}
            onClick={() => setTemplateOpen(true)}>选模板</Button>
          {hasDesign || (!busy && readError) ?
            <Button icon={<ReloadOutlined />} disabled={disabled}
              onClick={() => void submit('regenerate')}>
              {hasDesign ? '换一换' : '生成设计稿'}
            </Button> : null}
          {hasDesign ? <Button icon={<EditOutlined />} type="primary" disabled={disabled}
            aria-expanded={design.editing} onClick={design.open}>修改设计稿</Button> : null}
          {busy ? <Button danger disabled={submitting} loading={cancellation.stopping.includes(page.pageId)}
            onClick={() => void cancellation.cancel(page.pageId)}>停止</Button> : null}
        </div>
      </PageArtifactDetailHeader>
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
        </div>
      </div>
      <UiDesignTemplatePicker open={templateOpen} onClose={() => setTemplateOpen(false)}
        onSelect={(templateId) => { setTemplateOpen(false); void submit('select_template', templateId) }} />
    </section>
  )
}
