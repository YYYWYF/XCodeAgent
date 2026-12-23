import { CloudServerOutlined, LoadingOutlined } from '@ant-design/icons'
import { Button } from 'antd'
import type { ReactElement } from 'react'
import { cx } from '../../../utils'
import type { DevelopmentServiceStatus } from '../hooks/useDevelopmentPreview'

const labels: Record<DevelopmentServiceStatus, string> = {
  idle: '启动服务', starting: '启动中…', running: '服务运行中', partial: '部分服务运行中',
  failed: '启动失败', checking: '检查中…', unavailable: '状态不可用'
}

/** 服务启动期间仍可点击查看进度和日志。 */
export default function DevelopmentServiceButton({ status, onOpen }: {
  status: DevelopmentServiceStatus
  onOpen: () => void
}): ReactElement {
  return <Button className={cx('development-service-button', `service-${status}`)}
    title="查看服务状态、启动服务或诊断问题" onClick={onOpen}>
    {status === 'idle' ? <CloudServerOutlined /> :
      status === 'starting' || status === 'checking' ? <LoadingOutlined spin /> :
        <span aria-hidden="true" className={cx('service-dot')} />}
    <span>{labels[status]}</span>
  </Button>
}
