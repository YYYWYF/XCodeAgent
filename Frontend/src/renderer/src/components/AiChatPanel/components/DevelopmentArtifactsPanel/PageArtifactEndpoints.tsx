import { Alert, Button } from 'antd'
import { ApiOutlined, LinkOutlined, RightOutlined } from '@ant-design/icons'
import { useId, useState, type ReactElement } from 'react'
import { PageRelationRow } from './PageArtifactSections'
import type { PageArtifactEndpoint } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import './PageArtifactEndpoints.less'

type Props = {
  endpoints: PageArtifactEndpoint[]
  error?: string
  /** 纯前端模式下仅只读展示外部 API 契约，不跳转后端接口开发页。 */
  readOnly?: boolean
  onSelect: (endpoint: PageArtifactEndpoint) => void
  onReload: () => void
}

/** 只展示技术规划声明的页面接口关系，接口开发状态仍由原开发概览管理。 */
export default function PageArtifactEndpoints({ endpoints, error, readOnly = false, onSelect, onReload }: Props): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const detailsId = useId()
  return (
    <section aria-label="关联接口">
      <PageRelationRow icon={<ApiOutlined aria-hidden="true" />}
        title={error ? '关联接口' : '关联接口 · ' + endpoints.length}>
        {!error && endpoints.length > 0 && <>
          <button type="button" className={cx('page-relation-toggle')} aria-controls={detailsId}
            aria-expanded={expanded} aria-label={expanded ? '收起关联接口' : '展开关联接口'}
            onClick={() => setExpanded(!expanded)}>
            <RightOutlined rotate={expanded ? 90 : 0} aria-hidden="true" />
          </button>
          {endpoints.length === 1 && !expanded && (
            readOnly ? (
              <span className={cx('page-artifact-endpoint-inline-readonly')}>
                {endpoints[0].name} <small>{endpoints[0].method} {endpoints[0].path}</small>
              </span>
            ) : (
              <button type="button" className={cx('page-artifact-text-link')} onClick={() => onSelect(endpoints[0])}>
                {endpoints[0].name} <small>{endpoints[0].method} {endpoints[0].path}</small>
              </button>
            )
          )}
        </>}
      </PageRelationRow>
      {error ? (
        <Alert type="warning" showIcon message="关联接口暂不可读取" description={error}
          action={<Button onClick={onReload}>重试</Button>} />
      ) : endpoints.length ? (
        <ul id={detailsId} hidden={!expanded} className={cx('page-artifact-endpoints')}>
          {endpoints.map((endpoint) => (
            <li className={cx('page-artifact-endpoint-card')}
              key={endpoint.apiContractId + ':' + endpoint.endpointId}>
              {readOnly ? (
                <div className={cx('page-artifact-endpoint', 'readonly')}>
                  <LinkOutlined aria-hidden="true" />
                  <span>
                    <strong>{endpoint.name}</strong>
                    <small>{endpoint.method} {endpoint.path}</small>
                  </span>
                </div>
              ) : (
                <button className={cx('page-artifact-endpoint')} type="button"
                  onClick={() => onSelect(endpoint)}>
                  <LinkOutlined aria-hidden="true" />
                  <span>
                    <strong>{endpoint.name}</strong>
                    <small>{endpoint.method} {endpoint.path}</small>
                  </span>
                  <RightOutlined aria-hidden="true" />
                </button>
              )}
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
