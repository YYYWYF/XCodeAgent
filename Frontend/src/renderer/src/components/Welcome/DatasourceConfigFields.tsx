import { DatabaseOutlined, InfoCircleOutlined } from '@ant-design/icons'
import { Tag } from 'antd'
import { DatasourceEnum, type ApplicationDatasourceDraft } from '../../typings'
import { cx } from '../../utils'

/** 展示创建时确定的数据源类型，并指引外部数据库连接的配置入口。 */
export default function DatasourceConfigFields({
  datasource
}: {
  datasource: ApplicationDatasourceDraft
}): JSX.Element {
  const isDatabase = datasource.type === DatasourceEnum.DB
  const externalDatabase = isDatabase && !datasource.db.useBuiltin
  const label = isDatabase
    ? externalDatabase ? '外部数据库' : '模拟数据库'
    : datasource.type === DatasourceEnum.STATIC ? '静态数据' : '外部 API'

  return (
    <section className={cx('application-form-section', 'application-form-section--full', 'datasource-config-card')}>
      <header className={cx('application-form-section-title', 'datasource-config-title')}>
        <span className={cx('application-form-section-icon')} aria-hidden="true">
          <DatabaseOutlined />
        </span>
        <h2 className={cx('application-form-section-text')}>数据库类型</h2>
      </header>
      <div className={cx('datasource-config-readonly')}>
        <Tag>{label}</Tag>
        {externalDatabase && (
          <div className={cx('datasource-config-note')}>
            <InfoCircleOutlined aria-hidden="true" />
            <span>请在工具栏的「<strong>数据源</strong>」中添加或管理连接。</span>
          </div>
        )}
      </div>
    </section>
  )
}
