import { CommentOutlined } from '@ant-design/icons'
import type { ReactElement } from 'react'
import { cx } from '../../../../utils'
import './DevelopmentRequestGuide.less'

type Props = {
  /** 当前应用是否处于纯前端模式，隐藏后端 API 引导文案。 */
  frontendOnly?: boolean
}

/** 在开发空会话中引导用户描述单个页面或 API 的需求。 */
export default function DevelopmentRequestGuide({ frontendOnly }: Props): ReactElement {
  return (
    <section
      className={cx('development-request-guide')}
      aria-label={frontendOnly ? '页面需求引导' : '页面或 API 需求引导'}
    >
      <span className={cx('development-request-guide-icon')} aria-hidden="true">
        <CommentOutlined />
      </span>
      <h2>{frontendOnly ? '描述这个页面的需求' : '描述这个页面或 API 的需求'}</h2>
      <p>可以说说要实现什么，<br />或者哪里需要调整。</p>
    </section>
  )
}
