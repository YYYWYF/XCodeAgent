import { Alert, Button, Modal, Spin } from 'antd'
import { FileTextOutlined } from '@ant-design/icons'
import { useEffect, useState, type ReactElement } from 'react'
import { WORKSPACE_ARTIFACT_DIR_NAME } from '../../../../constants/branding'
import { readWorkspaceFile } from '../../../../service/workspaceTools'
import { cx } from '../../../../utils'
import MarkdownContent from '../../../MarkdownContent/MarkdownContent'
import { frontendDesignPreview } from './frontendDesignPreviewContent'
import './FrontendDesignPreview.less'

/** 按需预览当前阶段的详细设计文档，不影响任务计划的确认或执行。 */
export default function FrontendDesignPreview({ workspaceRoot, pending, designDigest }: {
  workspaceRoot: string
  pending: boolean
  designDigest?: string
}): ReactElement {
  const [open, setOpen] = useState(false)
  const [content, setContent] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const pendingPath = designDigest && /^[0-9a-f]{64}$/.test(designDigest)
    ? `drafts/plans/frontend-design/${designDigest}.md`
    : 'drafts/plans/frontend-design.pending.md'
  const path = `${WORKSPACE_ARTIFACT_DIR_NAME}/${pending ? pendingPath : 'plans/frontend-design.md'}`

  useEffect(() => {
    if (!open) return
    let cancelled = false
    setLoading(true)
    setContent('')
    setError('')
    void readWorkspaceFile({ workspace_root: workspaceRoot, path, max_lines: 5000, max_chars: 200000 })
      .then((result) => {
        if (cancelled) return
        if (result.truncated) setError('设计文档超过预览上限，请在工作区查看原文件。')
        else setContent(frontendDesignPreview(result.content))
      })
      .catch(() => {
        if (!cancelled) setError('未能读取详细设计。文档可能尚未生成，请刷新后重试。')
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [open, path, workspaceRoot])

  /** 打开时先清除上次读取的正文，避免短暂展示上一轮结果。 */
  const show = (): void => {
    setContent('')
    setError('')
    setLoading(true)
    setOpen(true)
  }

  return <>
    <Button icon={<FileTextOutlined />} onClick={show}>查看详细设计</Button>
    <Modal open={open} title={pending ? '前端详细设计 · 待确认' : '前端详细设计'} footer={null}
      width={880} onCancel={() => setOpen(false)} wrapClassName={cx('frontend-design-preview')}>
      {loading ? <Spin tip="正在读取详细设计…" /> : error ? <Alert type="warning" showIcon message={error} /> :
        content ? <MarkdownContent content={content} /> : <p>当前没有可预览的详细设计内容。</p>}
    </Modal>
  </>
}
