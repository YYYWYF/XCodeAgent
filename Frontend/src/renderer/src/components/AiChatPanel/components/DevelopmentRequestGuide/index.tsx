import { CommentOutlined } from '@ant-design/icons'
import type { ReactElement } from 'react'
import { cx } from '../../../../utils'
import './DevelopmentRequestGuide.less'

type Props = {
  /** 当前应用是否处于纯前端模式，隐藏后端 API 引导文案。 */
  frontendOnly?: boolean
  /** 修改设计稿时只提示当前页面的视觉调整。 */
  designFeedback?: boolean
}

/** 按当前修改对象引导用户描述页面、API 或设计稿的调整。 */
export default function DevelopmentRequestGuide({ frontendOnly, designFeedback }: Props): ReactElement {
  return (
    <section
      className={cx('development-request-guide')}
      aria-label={designFeedback ? '设计稿修改引导' : frontendOnly ? '页面需求引导' : '页面或 API 需求引导'}
    >
      <span className={cx('development-request-guide-icon')} aria-hidden="true">
        <CommentOutlined />
      </span>
      {designFeedback ? (
        <>
          <h2>想怎么调整这张设计稿？</h2>
          <p>可以调整布局、配色或间距。<br />比如“放大标题，缩小卡片间距”。</p>
        </>
      ) : (
        <>
          <h2>{frontendOnly ? '描述这个页面的需求' : '描述这个页面或 API 的需求'}</h2>
          <p>可以说说要实现什么，<br />或者哪里需要调整。</p>
        </>
      )}
    </section>
  )
}
