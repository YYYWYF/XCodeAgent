import { CloudServerOutlined, ExclamationCircleOutlined, ExportOutlined } from '@ant-design/icons'
import { Button, Popconfirm } from 'antd'
import type { ReactElement } from 'react'
import { cx } from '../../../../utils'
import type { DevelopmentServiceStatus } from '../../hooks/useDevelopmentPreview'
import './PagePreviewButton.less'

/** 预览未就绪时说明下一步，确认只进入服务抽屉，不直接启动进程。 */
export default function PagePreviewButton({ path, name, prompt, onPreview }: {
  path: string
  name: string
  prompt?: DevelopmentServiceStatus
  onPreview?: (path: string) => void
}): ReactElement {
  const disabled = !path || !onPreview
  const direct = !prompt || prompt === 'starting'
  const button = <Button icon={<ExportOutlined />} disabled={disabled}
    title={!path ? '页面路径尚未记录。' : !onPreview ? '前端服务尚未就绪，可在「页面预览」中启动服务。' : undefined}
    onClick={direct ? () => onPreview?.(path) : undefined}>打开预览</Button>
  if (disabled || direct) return button
  const failed = prompt === 'failed'
  const needsStart = prompt === 'idle' || prompt === 'partial'
  const heading = failed ? '预览服务启动失败' : prompt === 'idle' ? '预览服务尚未启动' : '预览服务尚未就绪'
  const action = prompt === 'partial' ? '去重启服务' : needsStart ? '去启动服务' : '查看服务状态'
  return <Popconfirm placement="bottomRight" icon={null} cancelText="取消" cancelButtonProps={{ type: 'text' }}
    okText={action}
    overlayClassName={cx('page-preview-prompt')}
    title={<div className={cx('page-preview-summary')}>
      <span className={cx('page-preview-icon', failed && 'is-failed')} aria-hidden="true">
        {failed ? <ExclamationCircleOutlined /> : <CloudServerOutlined />}
      </span>
      <div>
        <strong>{heading}</strong>
        <p>{failed ? '恢复' : '启动'}后将自动打开「{name}」</p>
      </div>
    </div>}
    onConfirm={() => onPreview(path)}>
    {button}
  </Popconfirm>
}
