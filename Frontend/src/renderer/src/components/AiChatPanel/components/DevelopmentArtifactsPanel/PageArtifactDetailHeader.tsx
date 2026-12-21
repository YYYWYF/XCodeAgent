import { ArrowLeftOutlined } from '@ant-design/icons'
import { Button } from 'antd'
import type { ReactElement, ReactNode } from 'react'
import { cx } from '../../../../utils'
import './PageArtifactDetailHeader.less'

/** 设计稿和完整说明在同一栏下钻，共用页面标识与返回入口。 */
export default function PageArtifactDetailHeader({ name, caption, onBack, status, children }: {
  name: string
  caption: string
  onBack: () => void
  status?: ReactNode
  children?: ReactNode
}): ReactElement {
  return (
    <header className={cx('page-artifact-detail-header')}>
      <Button className={cx('page-artifact-detail-back')} type="text" icon={<ArrowLeftOutlined />}
        onClick={onBack}>返回页面概览</Button>
      <div className={cx('page-artifact-detail-identity')}>
        <strong title={name}>{name}</strong>
        <span className={cx('page-artifact-detail-caption')}>{caption}</span>
        {status}
      </div>
      {children}
    </header>
  )
}
