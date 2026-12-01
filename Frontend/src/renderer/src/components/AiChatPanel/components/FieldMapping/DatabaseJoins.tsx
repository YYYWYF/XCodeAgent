import { useEffect, useRef, useState, type ReactElement } from 'react'
import { Alert, Button, Checkbox, Radio, Select, Tooltip } from 'antd'
import { BulbOutlined, DownOutlined, ExclamationCircleOutlined, PlusOutlined, UpOutlined } from '@ant-design/icons'
import type { WorkflowApiDesignDraft } from '../../../../typings'
import { requestApiDesignDatabaseColumns, type ApiDesignDatabaseMetadata, type SelectedDataTable } from '../../../../service/dataSources'
import { requestMappingAssist } from '../../../../service/endpointDesigns'
import type { MappingAssistRequest } from '../../../../typings/endpointDesignAssist'
import type { BindingSelection } from '../../../../typings/endpointDesign'
import JoinConditionRow from './JoinConditionRow'
import './DatabaseJoins.less'

type Selection = Extract<BindingSelection, { sourceType: 'database' }>
type Join = NonNullable<WorkflowApiDesignDraft['databaseJoins']>[number]
export type RelatedMetadata = Record<string, ApiDesignDatabaseMetadata>

/** 在已确认的来源摘要中按角色展示同库表，并保留可复制的物理表名。 */
export function JoinSourceSummary({ selection, tables, joins, databaseName }: {
  selection: Selection; tables: SelectedDataTable[]; joins: Join[]; databaseName: string
}): ReactElement {
  const catalog = tables.filter((row) => row.sourceId === selection.sourceId && row.schema === selection.schema)
  const names = [selection.table, ...joins.map((row) => row.table)]
  return <div className="join-source-overview">
    <div className="join-source-context"><span>多表联查</span><strong>{databaseName}</strong><small>{names.length} 张表</small></div>
    <ul aria-label="参与联查的数据表">{names.map((name, index) => {
      const label = catalog.find((row) => row.table === name)?.description
      return <li key={name}><span className="join-source-role">{index === 0 ? '主表' : '关联表'}</span>
        <div>{label && label !== name && <strong>{label}</strong>}<code>{name}</code></div></li>
    })}</ul>
  </div>
}

/** 按选表身份读取同库结构，切换工作区或选表后忽略旧请求。 */
export function useJoinMetadata(workspace: string, selection: Selection | undefined, joins: Join[] | undefined, revision: unknown) {
  const key = JSON.stringify([workspace, selection?.sourceId, selection?.schema, selection?.table, joins?.map((row) => row.table) || []])
  const [attempt, retry] = useState(0)
  const [result, setResult] = useState<{ key: string; tables: RelatedMetadata; error?: string }>()
  useEffect(() => {
    if (!joins?.length || !selection) return
    let active = true
    setResult(undefined)
    Promise.all(joins.map(async ({ table }) => {
      const meta = await requestApiDesignDatabaseColumns(workspace, selection.sourceId, table)
      if (meta.schema !== selection.schema || !meta.columns?.length) throw new Error(`关联表结构不可用：${table}`)
      return [table, meta] as const
    })).then((entries) => { if (active) setResult({ key, tables: Object.fromEntries(entries) }) })
      .catch((error) => { if (active) setResult({ key, tables: {}, error: String(error?.message || error) }) })
    return () => { active = false }
  }, [key, attempt, revision])
  const current = result?.key === key ? result : undefined
  /** 重读当前已选表结构。 */
  const reload = (): void => { retry((value) => value + 1) }
  return { tables: current?.tables, loading: Boolean(joins?.length && !current), error: current?.error, retry: reload }
}

/** 移除关联表时同步清空依赖它的映射，保留接口目标和其他已配置规则。 */
export function selectJoinTables(draft: WorkflowApiDesignDraft, tables: string[]): WorkflowApiDesignDraft {
  const previous = draft.databaseJoins || []
  const removed = new Set(previous.map((join) => join.table).filter((table) => !tables.includes(table)))
  return { ...draft, databaseJoins: tables.map((table) => previous.find((join) => join.table === table)
    || { table, keys: [{ mainColumn: '', right: { kind: 'column', column: '' } }], kind: null }),
    fieldMappings: draft.fieldMappings.map((mapping) => mapping.mappingType === 'source_mapping'
      && mapping.sourceFields.some((source) => source.sourceType === 'database' && removed.has(source.table))
      ? { mappingType: 'unconfigured', endpointField: mapping.endpointField } : mapping) }
}

/** 在主表摘要下多选当前连接与 Schema 中已添加的其他表。 */
export function JoinTablePicker({ selection, tables, draft, disabled, request, onChange }: {
  selection: Selection; tables: SelectedDataTable[]; draft: WorkflowApiDesignDraft; disabled: boolean; request?: MappingAssistRequest; onChange: (draft: WorkflowApiDesignDraft) => void
}): ReactElement {
  const candidates = tables.filter((row) => row.sourceId === selection.sourceId && row.schema === selection.schema && row.table !== selection.table)
  const selected = (draft.databaseJoins || []).map((row) => row.table)
  const identity = JSON.stringify([request?.workspaceRoot, request?.endpointId, request?.apiContractId,
    request?.technicalPlanHash, request?.baseRevision, selection.sourceId, selection.schema, selection.table, candidates])
  const run = useRef<AbortController>()
  const [loading, setLoading] = useState(false)
  const [suggestions, setSuggestions] = useState<Array<{ table: string; fields: string[] }>>()
  const [suggestionChoices, setSuggestionChoices] = useState<Record<string, boolean>>({})
  const [error, setError] = useState('')
  const confirmedSelection = [
    ...selected.filter((table) => suggestionChoices[table] !== false),
    ...(suggestions || []).map(({ table }) => table).filter((table) => suggestionChoices[table] === true && !selected.includes(table))
  ]
  // 接口或候选表变化时取消旧推荐，避免建议落在其他绑定上。
  useEffect(() => {
    setLoading(false)
    setSuggestions(undefined)
    setSuggestionChoices({})
    setError('')
    return () => run.current?.abort()
  }, [identity])

  /** 请求同库选表建议，等用户确认后再应用勾选结果。 */
  const recommend = async (): Promise<void> => {
    if (!request || loading) return
    const controller = new AbortController()
    run.current = controller
    setLoading(true)
    setError('')
    try {
      const result = await requestMappingAssist('recommend_join_tables', request, {}, { signal: controller.signal })
      if (!controller.signal.aborted) {
        setSuggestions(result.joinTables || [])
        setSuggestionChoices({})
      }
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '关联表推荐失败。')
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }

  /** 应用推荐勾选结果并收起列表，未修改时只收起。 */
  const confirmSuggestions = (): void => {
    if (disabled || loading || confirmedSelection.length > 32) return
    if (confirmedSelection.length !== selected.length || confirmedSelection.some((table) => !selected.includes(table))) {
      onChange(selectJoinTables(draft, confirmedSelection))
    }
    setSuggestions(undefined)
    setSuggestionChoices({})
  }

  return <div className="database-join-picker"><strong className="join-picker-label">关联表</strong>
    <Select<string[]> className="join-picker-select" popupClassName="join-picker-dropdown"
      mode="multiple" maxTagCount="responsive" allowClear showSearch optionLabelProp="selectedLabel" optionFilterProp="searchText"
      aria-label="选择关联表" disabled={disabled} placeholder="搜索并选择关联表" value={selected}
      notFoundContent={candidates.length ? '未找到匹配的关联表' : '当前库没有其他已添加的数据表'}
      options={candidates.map((row) => {
        const name = row.description?.trim() || row.table
        return {
          value: row.table, selectedLabel: name, searchText: `${name} ${row.table}`, title: row.table,
          label: <span className="join-picker-option">
            <span className="join-picker-option-name">{name}</span>
            {name !== row.table && <code>{row.table}</code>}
          </span>,
          disabled: selected.length >= 32 && !selected.includes(row.table)
        }
      })}
      onChange={(values: string[]) => onChange(selectJoinTables(draft, values))} />
    <Button className="join-picker-recommend" icon={<BulbOutlined />} disabled={disabled || !request || !candidates.length}
      loading={loading} onClick={() => void recommend()}>AI 推荐关联表</Button>
    {error && <Alert className="database-join-suggestions" type="error" message={error} />}
    {suggestions && <div className="database-join-suggestions">
      {suggestions.length ? suggestions.map(({ table, fields }) => {
        const candidate = candidates.find((row) => row.table === table)
        if (!candidate) return null
        return <div className="database-join-suggestion" key={table}>
          <Checkbox aria-label={`选择关联表 ${table}`} checked={confirmedSelection.includes(table)}
            disabled={disabled || loading || confirmedSelection.length >= 32 && !confirmedSelection.includes(table)}
            onChange={({ target }) => setSuggestionChoices((choices) => ({ ...choices, [table]: target.checked }))} />
          <span><strong>{candidate.description || table}</strong>{candidate.description && <> <code>{table}</code></>}
            <small>可补充 {fields.join('、')}</small></span>
        </div>
      }) : <span>暂无推荐，可从上方选择关联表。</span>}
      <div className="join-suggestion-actions">
        {confirmedSelection.length > 32 && <span role="status">最多可选择 32 张关联表</span>}
        <Button className="join-suggestion-confirm" type="primary" disabled={disabled || loading || confirmedSelection.length > 32}
          onClick={confirmSuggestions}>确定</Button>
      </div>
    </div>}
  </div>
}

/** 将每条等值关联显示为主表的分支，可在采纳后逐项调整。 */
export function JoinPlan({ main, metadata, related, tableLabels, draft, readOnly, disabled, error, onChange }: {
  tableLabels?: ReadonlyMap<string, string>
  main: string; metadata?: ApiDesignDatabaseMetadata; related?: RelatedMetadata; draft: WorkflowApiDesignDraft
  readOnly: boolean; disabled: boolean; error?: string; onChange: (draft: WorkflowApiDesignDraft) => void
}): ReactElement | null {
  const joins = draft.databaseJoins || []
  const [expanded, setExpanded] = useState(readOnly)
  // 仅在切换展示与编辑模式时恢复默认展开状态。
  useEffect(() => {
    setExpanded(readOnly)
  }, [readOnly])
  if (!joins.length) return null
  const mainLabel = tableLabels?.get(main) || main
  /** 更新一条关系，保留其他关联条件和字段映射。 */
  const edit = (table: string, patch: Partial<Join>): void => onChange({ ...draft, databaseJoins: joins.map((row) => row.table === table ? { ...row, ...patch } : row) })
  return <section className={`binding-section database-join-plan${expanded ? '' : ' is-collapsed'}`}><header className="database-section-heading">
    <div className="database-section-title is-card"><h4>联查方案</h4>
      <Tooltip placement="right" align={{ offset: [4, 8] }} overlayClassName="join-plan-help-tooltip" trigger={['hover', 'focus', 'click']} overlayStyle={{ maxWidth: 'none', whiteSpace: 'nowrap' }} title={<>
        <div><strong>左连接：</strong>保留主表的全部数据；当关联表没有匹配项时，相关字段为空</div>
        <div><strong>内连接：</strong>只保留主表与关联表按关联条件匹配的数据</div>
      </>}>
        <Button className="join-kind-help" type="text" size="small" aria-label="查看连接方式说明" icon={<ExclamationCircleOutlined />} />
      </Tooltip>
    </div>
    <Button className="database-section-toggle" type="text" aria-expanded={expanded} aria-label={expanded ? '收起联查方案' : '展开联查方案'}
      icon={expanded ? <UpOutlined /> : <DownOutlined />} onClick={() => setExpanded(!expanded)} />
  </header>
    {expanded && <>
    <div className="join-origin" title={main}><strong>{mainLabel}</strong><small>主表</small></div>
    <ul className="join-tree">{joins.map((row) => <li key={row.table}><div className={readOnly ? 'database-join-branch' : 'database-join-branch join-editor'}>
      <div className="join-heading"><strong title={row.table}>{tableLabels?.get(row.table) || row.table}</strong>
        <div className="join-kind">{readOnly ? <span className="join-kind-label">{!row.kind ? '待明确' : row.kind === 'left' ? '左连接' : '内连接'}</span>
          : <Radio.Group className="join-kind-switch" size="small" aria-label={`${row.table}连接方式`}
              value={row.kind} disabled={disabled} onChange={(event) => edit(row.table, { kind: event.target.value })}>
              <Radio.Button value="left">左连接</Radio.Button>
              <Radio.Button value="inner">内连接</Radio.Button>
            </Radio.Group>}
        </div>
        {!readOnly && <Button className="join-add-key" size="small" icon={<PlusOutlined />} disabled={disabled}
          onClick={() => edit(row.table, { keys: [...row.keys, { mainColumn: '', right: { kind: 'column', column: '' } }] })}>添加连接键</Button>}
      </div>
      {row.keys.map((pair, index) => <div key={index} className="join-condition">
        {index > 0 && <small>AND</small>}
        <JoinConditionRow pair={pair} main={mainLabel} table={tableLabels?.get(row.table) || row.table}
          metadata={metadata} related={related?.[row.table]} readOnly={readOnly} disabled={disabled}
          onChange={(next) => edit(row.table, { keys: row.keys.map((key, i) => i === index ? next : key) })}
          onRemove={row.keys.length > 1 ? () => edit(row.table, { keys: row.keys.filter((_, i) => i !== index) }) : undefined} />
      </div>)}
    </div></li>)}</ul></>}
    {error && <Alert type="warning" message={error} />}
  </section>
}

/** 展示关联表结构读取失败并允许原地重试。 */
export function JoinLoadError({ error, retry }: { error: string; retry: () => void }): ReactElement {
  return <Alert type="error" message={error} action={<Button size="small" onClick={retry}>重新读取</Button>} />
}
