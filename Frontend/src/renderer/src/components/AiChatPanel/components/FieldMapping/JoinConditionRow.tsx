import { Button, Select } from 'antd'
import { DeleteOutlined } from '@ant-design/icons'
import type { ReactElement } from 'react'
import type { WorkflowApiDesignDraft } from '../../../../typings'
import type { ApiDesignDatabaseMetadata } from '../../../../service/dataSources'
import { mappingFieldOption } from './MappingFieldLabel'

type Pair = NonNullable<WorkflowApiDesignDraft['databaseJoins']>[number]['keys'][number]
type Props = {
  pair: Pair; main: string; table: string; metadata?: ApiDesignDatabaseMetadata; related?: ApiDesignDatabaseMetadata
  disabled: boolean; readOnly: boolean; onChange: (pair: Pair) => void; onRemove?: () => void
}

/** 编辑主表与关联表之间的一对连接字段。 */
export default function JoinConditionRow({ pair, main, table, metadata, related, disabled, readOnly, onChange, onRemove }: Props): ReactElement {
  const { mainColumn, right } = pair
  if (readOnly) {
    return <code>{main}.{mainColumn || '待配置'} = {table}.{right.column || '待配置'}</code>
  }
  return <div className="database-join-keys">
    <div className="join-key"><span className="join-field-label">主表字段<span>{main}</span></span>
      <Select showSearch aria-label={`${main}关联字段`} value={mainColumn || undefined} disabled={disabled}
        placeholder="选择关联字段" optionLabelProp="selectedLabel" optionFilterProp="title" options={metadata?.columns?.map((item) => mappingFieldOption(item))}
        onChange={(name: string) => onChange({ ...pair, mainColumn: name })} /></div>
    <span className="join-equals">=</span>
    <div className="join-key"><span className="join-field-label">关联表字段<span>{table}</span></span>
      <Select showSearch aria-label={`${table}关联字段`} disabled={disabled} value={right.column || undefined}
        placeholder="选择关联字段" optionLabelProp="selectedLabel" optionFilterProp="title" options={related?.columns?.map((item) => mappingFieldOption(item))}
        onChange={(column: string) => onChange({ mainColumn, right: { kind: 'column', column } })} /></div>
    {onRemove && <Button type="text" danger disabled={disabled} icon={<DeleteOutlined />} aria-label="删除关联条件" onClick={onRemove} />}
  </div>
}
