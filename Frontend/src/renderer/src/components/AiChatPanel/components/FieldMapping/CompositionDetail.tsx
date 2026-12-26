import { CheckCircleOutlined } from '@ant-design/icons'
import { Tag } from 'antd'
import type { ReactElement } from 'react'
import type { DataSourceCatalog } from '../../../../typings'
import type { SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import { CompositionSection } from './CompositionBinding'
import './CompositionDetail.less'

/** 已确认的编排以资源摘要和规则正文展示，目录暂不可用时保留操作标识。 */
export default function CompositionDetail({ source, catalog, loading }: {
  source: SourceChoice; catalog: DataSourceCatalog; loading: boolean
}): ReactElement {
  const tables = source.tables || []
  const operations = source.operations || []
  return <div className="binding-composition-detail">
    <CompositionSection title="数据来源">
      <div className="database-source-summary">
        <div><Tag>业务编排</Tag></div>
        <span className="composition-status"><CheckCircleOutlined /> 已确认</span>
      </div>
    </CompositionSection>
    <CompositionSection title="数据表选择">
      <div className="composition-resource">
        {tables.length ? tables.map(ref =>
          <div key={JSON.stringify([ref.sourceId, ref.table])}>{ref.table}</div>) : <span>未选择数据表</span>}
      </div>
    </CompositionSection>
    <CompositionSection title="外部 API 选择">
      <div className="composition-resource">
        {operations.length ? operations.map(ref => {
          const api = catalog.sources.find(item => item.id === ref.sourceId)
          const directory = api?.type === 'external_api' ? api.directories.find(item => item.id === ref.directoryId) : undefined
          const operation = directory?.operations.find(item => item.id === ref.operationId)
          return <div className="composition-operation" key={JSON.stringify([ref.sourceId, ref.directoryId, ref.operationId])}>
            <span title={[api?.name, directory?.name].filter(Boolean).join(' / ')}>{operation?.name || ref.operationId}</span>
            {operation ? <code>{operation.method} {operation.path}</code>
              : <small>{loading ? '读取中…' : '目录中未找到该接口'}</small>}
          </div>
        }) : <span>未选择外部 API</span>}
      </div>
    </CompositionSection>
    <CompositionSection title="编排规则">
      <p>{source.rules}</p>
    </CompositionSection>
  </div>
}
