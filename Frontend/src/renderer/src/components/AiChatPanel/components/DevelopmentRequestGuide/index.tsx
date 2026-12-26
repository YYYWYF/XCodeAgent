import { CommentOutlined } from '@ant-design/icons'
import type { ReactElement } from 'react'
import type { ModificationArtifact } from '../../../../../../shared/modificationSession'
import { cx } from '../../../../utils'
import './DevelopmentRequestGuide.less'

type Props = {
  /** 当前应用是否处于纯前端模式，隐藏后端 API 引导文案。 */
  frontendOnly?: boolean
  artifactFeedback?: ModificationArtifact
}

/** 按当前修改对象引导用户描述页面、API 或设计稿的调整。 */
export default function DevelopmentRequestGuide({ frontendOnly, artifactFeedback }: Props): ReactElement {
  const designFeedback = artifactFeedback === 'ui-design'
  const contractFeedback = artifactFeedback === 'api-contract'
  return (
    <section
      className={cx('development-request-guide')}
      aria-label={contractFeedback ? '契约修改引导' : designFeedback ? '设计稿修改引导' : frontendOnly ? '页面需求引导' : '页面或 API 需求引导'}
    >
      <span className={cx('development-request-guide-icon')} aria-hidden="true">
        <CommentOutlined />
      </span>
      {contractFeedback ? (
        <>
          <h2>想怎么调整这个接口的契约？</h2>
          <p>可以调整请求参数、响应字段或错误码。<br />比如“把备注字段改为选填”。</p>
        </>
      ) : designFeedback ? (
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
