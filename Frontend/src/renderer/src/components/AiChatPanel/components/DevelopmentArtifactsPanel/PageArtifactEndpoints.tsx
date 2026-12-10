import { Alert, Button } from 'antd'
import { ApiOutlined, LinkOutlined, RightOutlined } from '@ant-design/icons'
import type { ReactElement } from 'react'
import type { PageArtifactEndpoint } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import './PageArtifactEndpoints.less'

type Props = {
  endpoints: PageArtifactEndpoint[]
  error?: string
  onSelect: (endpoint: PageArtifactEndpoint) => void
  onReload: () => void
}

/** 只展示技术规划声明的页面接口关系，接口开发状态仍由原开发概览管理。 */
export default function PageArtifactEndpoints({ endpoints, error, onSelect, onReload }: Props): ReactElement {
  return (
    <section aria-label="关联接口">
      <div className={cx('page-artifact-section-heading')}>
        <h3>
          <ApiOutlined className={cx('page-artifact-section-icon')} aria-hidden="true" />
          关联接口{!error && endpoints.length ? ' · ' + endpoints.length : ''}
        </h3>
      </div>
      {error ? (
        <Alert type="warning" showIcon message="关联接口暂不可读取" description={error}
          action={<Button onClick={onReload}>重试</Button>} />
      ) : endpoints.length ? (
        <ul className={cx('page-artifact-endpoints')}>
          {endpoints.map((endpoint) => (
            <li className={cx('page-artifact-endpoint-card')}
              key={endpoint.apiContractId + ':' + endpoint.endpointId}>
              <button className={cx('page-artifact-endpoint')} type="button"
                onClick={() => onSelect(endpoint)}>
                <LinkOutlined aria-hidden="true" />
                <span>
                  <strong>{endpoint.name}</strong>
                  <small>{endpoint.method} {endpoint.path}</small>
                </span>
                <RightOutlined aria-hidden="true" />
              </button>
              <dl className={cx('page-artifact-endpoint-relationship')}>
                <dt>关联用途</dt>
                <dd>{endpoint.usage || '技术规划未记录关联用途。'}</dd>
                <dt>调用时机</dt>
                <dd>{endpoint.trigger || '技术规划未记录调用时机。'}</dd>
              </dl>
            </li>
          ))}
        </ul>
      ) : (
        <p className={cx('page-artifact-empty')}>
          <LinkOutlined />技术规划未声明此页面的关联接口。
        </p>
      )}
    </section>
  )
}
