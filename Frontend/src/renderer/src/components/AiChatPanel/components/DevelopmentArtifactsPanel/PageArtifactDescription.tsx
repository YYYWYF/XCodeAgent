import { FileTextOutlined } from '@ant-design/icons'
import type { ReactElement } from 'react'
import type { PageArtifactOverview } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import './PageArtifactDescription.less'

/** 从产品规划的页面目标与信息项展示用途和主要功能，功能行不添加图标或推断内容。 */
export default function PageArtifactDescription({ page }: {
  page: Pick<PageArtifactOverview['page'], 'goal' | 'informationItems'>
}): ReactElement {
  return (
    <section className={cx('page-artifact-description')} aria-label="页面说明">
      <h3 className={cx('page-artifact-description-heading')}>
        <FileTextOutlined aria-hidden="true" />页面说明
      </h3>
      <div className={cx('page-artifact-description-card')}>
        <div className={cx('page-artifact-description-row')}>
          <strong className={cx('page-artifact-description-label')}>页面用途</strong>
          <p className={cx('page-artifact-purpose', !page.goal && 'page-artifact-description-empty')}>
            {page.goal || '暂未记录页面用途。'}
          </p>
        </div>
        <div className={cx('page-artifact-description-row')}>
          <strong className={cx('page-artifact-description-label')}>主要功能</strong>
          {page.informationItems.length ? (
            <dl className={cx('page-artifact-functions')}>
              {page.informationItems.map((item) => (
                <div className={cx('page-artifact-function')} key={item.id}>
                  <dt>{item.label}</dt>
                  <dd className={cx(!item.description && 'page-artifact-description-empty')}>
                    {item.description || '暂未记录功能说明。'}
                  </dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className={cx('page-artifact-purpose', 'page-artifact-description-empty')}>
              暂未记录主要功能。
            </p>
          )}
        </div>
      </div>
    </section>
  )
}
