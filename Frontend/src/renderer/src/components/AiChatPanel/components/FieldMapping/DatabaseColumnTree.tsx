import { TreeSelect } from 'antd'
import type { ApiDesignDatabaseMetadata } from '../../../../service/dataSources'
import { MappingFieldLabel } from './MappingFieldLabel'
import { mappingFieldTitle } from './model'
import type { RelatedMetadata } from './DatabaseJoins'

/** 按实际表名组织列，中文表名仅用于展示和搜索。 */
export function databaseColumnTree(main: string, columns: NonNullable<ApiDesignDatabaseMetadata['columns']>,
  related?: RelatedMetadata, tableLabels?: ReadonlyMap<string, string>, qualifyColumns?: boolean) {
  const groups = [{ table: main, columns }, ...Object.entries(related || {}).map(([table, meta]) => ({ table, columns: meta.columns || [] }))]
  return groups.map(({ table, columns: items }) => {
    const label = tableLabels?.get(table) || table
    return { value: `table:${table}`, selectable: false, title: <span title={table}>{label}</span>,
      children: items.map(({ name, type, description }) => ({
        value: JSON.stringify([table, name]), table, name, type, description,
        label: qualifyColumns ? `${label}.${name}` : name,
        title: <MappingFieldLabel name={name} description={description} title={mappingFieldTitle(name, type, description)} />,
        searchText: `${label} ${table}.${name} ${type} ${description || ''}`
      })) }
  })
}

/** 将浮层挂在当前映射区内，随面板滚动并避开字段行的裁剪。 */
function columnPopupContainer(trigger: HTMLElement): HTMLElement {
  return trigger.closest<HTMLElement>('.binding-section') || trigger.ownerDocument.body
}

/** 查询条件和返回映射共用同一字段选择器。 */
export function DatabaseColumnSelect({ tree, label, value, disabled, allowClear, onChange }: {
  tree: ReturnType<typeof databaseColumnTree>; label: string; value?: string; disabled: boolean; allowClear?: boolean
  onChange: (value: string) => void
}) {
  return <TreeSelect<string> className="database-query-column-select" popupClassName="field-parameter-tree query-column-tree"
    getPopupContainer={columnPopupContainer} placement="topLeft" allowClear={allowClear}
    showSearch treeDefaultExpandAll treeLine treeNodeLabelProp="label" treeNodeFilterProp="searchText"
    aria-label={label} placeholder="选择字段" disabled={disabled} value={value} treeData={tree} onChange={onChange} />
}
