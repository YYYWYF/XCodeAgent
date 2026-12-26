import { confirmWorkspaceAction } from '../../../workspaceDialogs'
import { DownOutlined, EditOutlined, NodeIndexOutlined, UpOutlined } from '@ant-design/icons'
import { Alert, Button, Empty, Radio, Select, Space, Spin, Tag } from 'antd'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import type { DevelopmentPlanningApiContract, DevelopmentPlanningEntityOption, EndpointDesignSaveResult, WorkflowApiDesignDraft } from '../../../../typings'
import type { BindingSelection } from '../../../../typings/endpointDesign'
import type { ApiDesignConfigTarget } from '../WorkflowRunCard/ApiDesignConfigModal'
import { apiDesignFieldKey, createUnconfiguredFieldMapping, defaultDatabaseOperation, validateApiDesignDraft } from '../WorkflowRunCard/apiDesignSerialization'
import CompositionBinding, { compositionSource } from './CompositionBinding'
import CompositionDetail from './CompositionDetail'
import ExternalMapping from './ExternalMapping'
import { JoinPlan, JoinSourceSummary, JoinTablePicker, JoinLoadError, selectJoinTables, useJoinMetadata } from './DatabaseJoins'
import DatabaseMapping from './DatabaseMapping'
import StaticMapping, { StaticDataCard } from './StaticMapping'
import { mappingCandidates, resetDraftForDatabaseOperation, selectionKey, tableIsSelected } from './model'
import { useBindingWorkspace } from './useBindingWorkspace'
import { RuleEditingContext } from './RuleEditor'
import './index.less'
import { endpointRecoveryScope, useEndpointDesignRecovery } from '../../hooks/useEndpointDesignRecovery'
import { RuleAssistContext, useMappingAssist } from './useMappingAssist'
import MappingAssistPanel from './MappingAssistPanel'
import MappingModePicker from './MappingModePicker'
import MappingAssistResult from './MappingAssistResult'
import { MappingReviewContext } from './MappingAssistReview'
import type { MappingAssistRequest } from '../../../../typings/endpointDesignAssist'
import { staticFields } from './staticData'
import { useMockDataAssist } from './useMockDataAssist'
import { resolveDatabaseGuideEntities, resolveDatabasePrerequisite, type DatabaseModeHint } from './databasePrerequisite'

type SourceChoice = BindingSelection['sourceType'] | 'database_join' | 'runiu' | 'compose'

type Props = {
  runiuEnabled?: boolean
  workspaceRoot: string; target?: ApiDesignConfigTarget; contracts: DevelopmentPlanningApiContract[]
  onSaved: (target: ApiDesignConfigTarget, result: EndpointDesignSaveResult) => void | Promise<void>
  databaseMode?: DatabaseModeHint
  entities?: DevelopmentPlanningEntityOption[]
  onOpenDatabaseSources?: (intent: 'configure_connection' | 'add_tables') => void
  onOpenBuiltinEntityTable?: (entityId?: string) => void
  sourceRefreshKey?: number
}

/** 在常驻页签内编辑直接映射，复杂映射仍交给原有编辑器。 */
export default function FieldMappingWorkspace({ runiuEnabled, workspaceRoot, target, contracts, onSaved, databaseMode, entities = [], onOpenDatabaseSources, onOpenBuiltinEntityTable, sourceRefreshKey }: Props): ReactElement {
  // 映射失败只归属当前工作台，不参与主工作流的错误与恢复投影。
  const recovery = useEndpointDesignRecovery(workspaceRoot, [endpointRecoveryScope(workspaceRoot), endpointRecoveryScope(workspaceRoot, target)], ['binding'])
  const state = useBindingWorkspace(workspaceRoot, target, onSaved, recovery.report)
  const { entry, catalog, tables, metadata, busy: workspaceBusy, loading, error, metadataLoading } = state
  const [editingRules, setEditingRules] = useState(0)
  /** 汇总尚未应用的规则编辑器，防止确认旧值。 */
  const trackRuleEditing = useCallback((delta: number) => setEditingRules((count) => count + delta), [])
  const [sourceChoice, setSourceChoice] = useState<SourceChoice>()
  const kind = sourceChoice === 'database_join' ? 'database' : sourceChoice === 'compose' ? undefined : sourceChoice
  const [guideEntityId, setGuideEntityId] = useState<string>()
  const [sourceChanging, setSourceChanging] = useState(false)
  const [pendingSelection, setPendingSelection] = useState<BindingSelection | null>(null)
  const [pendingComposition, setPendingComposition] = useState<ReturnType<typeof compositionSource>>()
  const [sourceCollapsed, setSourceCollapsed] = useState(false)
  const [validation, setValidation] = useState<{ draft: WorkflowApiDesignDraft; errors: Record<string, string> }>()
  const selection = entry?.value.selection
  const composing = sourceChoice === 'compose'
  const composition = entry && composing ? (sourceChanging && pendingComposition) || compositionSource(entry) : undefined
  const selectedRuniu = selection?.sourceType === 'external_api' && catalog.sources.some((s) => s.id === selection.sourceId && s.type === 'external_api' && s.runiuRelatedKey)
  const fields = entry?.preparation.payload.endpointFields || []
  const validationErrors = entry ? validateApiDesignDraft(entry.value.draft) : {}
  // 校验仅属于本次提交的草稿；清空、切换或继续编辑后不沿用旧提示。
  const errors = !entry?.readOnly && validation?.draft === entry?.value.draft ? validation?.errors || {} : {}
  const databaseSelection = selection?.sourceType === 'database' ? selection : undefined
  const joins = entry?.value.draft.databaseJoins
  const isMultiTable = Boolean(databaseSelection && joins !== undefined)
  const tableLabels = new Map(tables.filter((item) => databaseSelection && item.sourceId === databaseSelection.sourceId
    && item.schema === databaseSelection.schema).map((item) => [item.table, item.description || item.table]))
  // 从普通来源切换并暂存编排后，退出更换态。
  useEffect(() => {
    if (entry?.value.draft.composition && !entry.dirty) { setSourceChanging(false); setPendingComposition(undefined) }
  }, [entry?.value.draft, entry?.dirty])
  const activeSourceChoice: SourceChoice | undefined = isMultiTable ? 'database_join' : selectedRuniu ? 'runiu'
    : selection?.sourceType || (entry?.complex || entry?.value.draft.composition ? 'compose' : undefined)
  const related = useJoinMetadata(workspaceRoot, entry?.readOnly ? undefined : databaseSelection, entry?.readOnly ? undefined : joins, metadata)
  const unavailableTable = Boolean(selection && !tableIsSelected(selection, tables) || databaseSelection
    && joins?.some((join) => !tableIsSelected({ ...databaseSelection, table: join.table }, tables)))
  const missingFields = Boolean(entry && selection && metadata && fields.some((field) => {
    const mapping = entry.value.draft.fieldMappings.find((item) => apiDesignFieldKey(item.endpointField) === apiDesignFieldKey(field))
    if (mapping?.mappingType !== 'source_mapping') return false
    return mapping.sourceFields.some((source) => source.sourceType === 'database' && !mappingCandidates(field, selection, metadata, related.tables).some((candidate) =>
      candidate.sourceType === 'database' && candidate.sourceId === source.sourceId && candidate.schema === source.schema
      && candidate.table === source.table && candidate.column === source.column && candidate.type === source.type))
  }))
  const missingQueryColumns = Boolean(!related.loading && !related.error && selection?.sourceType === 'database' && metadata && 'columns' in metadata && entry?.value.draft.databaseQuery?.items.some((item) =>
    (item.kind === 'group' ? item.items : [item]).some((condition) => {
      // 空列表示刚添加的未完成条件行，不应当作失效的历史列提示。
      if (!condition.column) return false
      const columns = condition.table === selection.table ? metadata.columns : related.tables?.[condition.table]?.columns
      return condition.sourceId !== selection.sourceId || condition.schema !== selection.schema
        || !(columns || []).some((column) => column.name === condition.column && column.type === condition.type)
    })))
  const missingRequiredExternal = Boolean(entry && selection?.sourceType === 'external_api' && metadata && (metadata as { fields?: Array<{ section: string; path: string; required?: boolean }> }).fields?.some((field) => {
    if (!field.required || field.section === 'response_body') return false
    return !entry.value.draft.externalApiBindings?.some((item) => item.externalField.section === field.section && item.externalField.path === field.path && item.right)
  }))
  const missingWriteColumns = Boolean(selection?.sourceType === 'database' && metadata && 'columns' in metadata
    && entry?.value.draft.databaseWrites?.some((write) => write.column && (
      write.sourceId !== selection.sourceId || write.schema !== selection.schema || write.table !== selection.table
      || !(metadata.columns || []).some((column) => column.name === write.column && column.type === write.type))))
  const editable = Boolean(entry && !entry.readOnly && !entry.complex && !entry.conflict)
  // 静态来源只枚举已应用内容；无效或未配置数据仍允许独立生成 Mock。
  const staticSources = useMemo(() => { try { return selection?.sourceType === 'static' ? staticFields(entry?.value.draft.staticData) : [] } catch { return [] } }, [selection?.sourceType, entry?.value.draft.staticData])
  // 保留字段标识和来源顺序，显示层按实际空间省略尾部字段。
  const evidenceFields = useMemo(() => ({
    apiFieldRows: [
      { label: '请求参数', fields: fields.filter((field) => field.side === 'request').map((field) => field.path) },
      { label: '返回字段', fields: fields.filter((field) => field.side === 'response').map((field) => field.path) }
    ],
    sourceFieldRow: selection?.sourceType === 'static'
      ? { label: '静态字段', fields: staticSources.flatMap((field) => field.sourceType === 'static' ? [field.path] : []) }
      : selection?.sourceType === 'external_api'
        ? { label: '外部字段', fields: metadata && 'fields' in metadata ? metadata.fields?.map((field) => `${field.section}.${field.path}`) ?? [] : [] }
        : { label: '表字段', fields: metadata && 'columns' in metadata ? [
          ...(metadata.columns || []).map((column) => joins?.length ? `${databaseSelection?.table}.${column.name}` : column.name),
          ...Object.entries(related.tables || {}).flatMap(([table, meta]) => (meta.columns || []).map((column) => `${table}.${column.name}`))
        ] : [] }
  }), [fields, metadata, selection?.sourceType, staticSources, databaseSelection?.table, joins?.length, related.tables])
  const assistAvailable = editable && !sourceChanging && !metadataLoading && !related.loading && !related.error && !unavailableTable && (
    selection?.sourceType === 'static' ? staticSources.length > 0 : metadata && (
      selection?.sourceType === 'database' && 'columns' in metadata && Boolean(metadata.columns?.length)
      || selection?.sourceType === 'external_api' && 'fields' in metadata))
  const baseAssistRequest: MappingAssistRequest | undefined = editable && !sourceChanging && entry && selection ? {
    workspaceRoot, apiContractId: entry.value.draft.apiContractId, endpointId: entry.value.draft.endpointId,
    draft: entry.value.draft, selection, baseRevision: entry.value.baseRevision, technicalPlanHash: entry.value.technicalPlanHash
  } : undefined
  const tableRecommendationRequest = assistAvailable ? baseAssistRequest : undefined
  const assistRequest = isMultiTable && !joins?.length ? undefined : tableRecommendationRequest
  /** AI 结果采纳后沿用原草稿表单，撤销时也留在手动配置中。 */
  const editFromAssist = (draft: WorkflowApiDesignDraft): void => state.edit(draft, undefined, true)
  const assist = useMappingAssist(assistRequest, selection?.sourceType === 'static' ? staticSources : joins?.length ? [metadata, related.tables] : metadata, editFromAssist)
  const mappingReview = useRef<HTMLElement>(null)
  // 候选只覆盖原映射区域的显示，保存、校验和撤销始终使用实际草稿。
  const previewDraft = assist.open ? assist.previewDraft : undefined
  const previewing = Boolean(previewDraft)
  const manualActive = Boolean(entry?.manualMapping && !assist.open)
  const showMappingCards = manualActive || previewing || Boolean(entry?.readOnly || entry?.conflict)
  const displayedDraft = previewDraft ?? entry?.value.draft
  const displayedReadOnly = previewing || Boolean(entry?.readOnly)
  const displayedErrors = previewing ? {} : errors
  const appliedMapping = !previewing && assist.receipt ? { ...assist.receipt.value, serial: assist.receipt.serial } : undefined
  const mockDisabled = workspaceBusy || editingRules > 0 || assist.phase !== 'idle' || previewing || !editable || sourceChanging
  const mock = useMockDataAssist(selection?.sourceType === 'static' ? baseAssistRequest : undefined, mockDisabled,
    (draft) => { assist.invalidate(); state.edit(draft) })
  const busy = workspaceBusy || assist.phase === 'applying' || mock.phase === 'applying'
  const reviewDisabled = !assistRequest || workspaceBusy || editingRules > 0 || mock.blocking
  const assistDisabled = reviewDisabled || assist.phase !== 'idle'
  const ruleContext = assistRequest && (selection?.sourceType !== 'database' || entry?.value.draft.databaseOperation) ? { request: assistRequest, fields,
    sources: selection?.sourceType === 'static' ? staticSources : metadata ? fields.filter((field) => field.side === 'response').slice(0, 1).flatMap((field) => mappingCandidates(field, assistRequest.selection, metadata, related.tables)) : [] } : undefined
  /** 用户编辑使 AI 建议与撤销权限失效，再交给原有草稿逻辑。 */
  const editMapping: typeof state.edit = (draft, nextSelection) => { assist.invalidate(); mock.invalidate(); state.edit(draft, nextSelection) }
  /** 保存前清除建议及一次撤销，复用原草稿与正式确认链路。 */
  const saveMapping = (confirm: boolean): void => { assist.invalidate(); mock.invalidate(); void state.save(confirm, composition) }
  useEffect(() => { if (editingRules > 0) { assist.invalidate(); mock.invalidate() } }, [editingRules, assist.invalidate, mock.invalidate])
  // 映射应用是后续修改，不能在撤销映射后恢复旧 Mock 数据的撤销资格。
  useEffect(() => { if (assist.phase === 'applying') mock.invalidate() }, [assist.phase, mock.invalidate])
  const withoutSource = fields.length === 0 && !selection && entry?.value.draft.fieldMappings.length === 0 && !entry?.value.draft.externalApiBindings?.length
  const canConfirm = !composing && !assist.open && (!selection || manualActive) && !mock.blocking && (!assist.receipt || Object.keys(validationErrors).length === 0) && editable && !sourceChanging && editingRules === 0 && assist.phase === 'idle' && mock.phase === 'idle'
    && (selection?.sourceType !== 'database' || !state.sourcesRefreshing && !state.sourcesError)
    && (withoutSource || fields.length > 0 && Boolean(selection && (selection.sourceType === 'static' || metadata)) && !metadataLoading && !unavailableTable && !missingFields && !missingQueryColumns && !missingWriteColumns && !missingRequiredExternal && !related.loading && !related.error)
  const prerequisite = resolveDatabasePrerequisite({ kind, mode: databaseMode, catalog, tables, loading: state.sourcesLoading, error: state.sourcesError })

  // 返回时仅刷新候选与真实元数据；保持当前 Endpoint、来源选择及全部内存输入。
  useEffect(() => { if (sourceRefreshKey) state.refreshSourceCandidates() }, [sourceRefreshKey])
  useEffect(() => { setGuideEntityId(undefined); setPendingComposition(undefined) }, [state.key])

  useEffect(() => { setSourceChoice(undefined); setSourceChanging(false); setPendingSelection(null); setSourceCollapsed(false); setValidation(undefined) }, [state.key, entry?.readOnly])
  useEffect(() => { setSourceChoice(activeSourceChoice) }, [state.key, entry?.readOnly, activeSourceChoice])

  const candidates: Array<{ value: string; label: string; selection: BindingSelection }> = kind === 'database'
    ? tables.map((table) => ({ value: selectionKey({ ...table, sourceType: 'database' }), label: `${catalog.sources.find((source) => source.id === table.sourceId)?.name || table.sourceId} · ${table.table}${table.description ? `（${table.description}）` : ''}`, selection: { sourceType: 'database', sourceId: table.sourceId, schema: table.schema, table: table.table } }))
    : catalog.sources.flatMap((source) => source.type === 'external_api' && Boolean(source.runiuRelatedKey) === (kind === 'runiu') ? source.directories.flatMap((directory) => directory.operations.map((operation) => {
      const next: BindingSelection = { sourceType: 'external_api', sourceId: source.id, directoryId: directory.id, operationId: operation.id }
      return { value: selectionKey(next), label: source.runiuRelatedKey ? operation.name : `${source.name} / ${directory.name} / ${operation.name} · ${operation.method} ${operation.path}`, selection: next }
    })) : [])
  const sourceLabel = selection?.sourceType === 'static' ? '自定义静态数据' : candidates.find((item) => item.value === selectionKey(selection))?.label || (selection?.sourceType === 'database' ? selection.table : selection?.operationId) || '尚未选择'
  const activeContract = target ? contracts.find((contract) => contract.id === target.apiContractId || contract.endpoints.some((endpoint) => endpoint.id === target.endpointId && (endpoint.apiContractId || contract.id) === target.apiContractId)) : undefined
  const activeEndpoint = activeContract?.endpoints.find((endpoint) => endpoint.id === target?.endpointId)
  const { relatedEntities, targetEntityId } = resolveDatabaseGuideEntities(activeContract?.entityIds, entities, guideEntityId)
  const activeContractName = activeContract?.name || '未命名接口分组'
  const activeEndpointName = activeEndpoint?.name || String(entry?.preparation.payload.endpoint.name || '') || target?.label || target?.endpointId || '未命名接口'
  const activeEndpointPath = String(entry?.preparation.payload.endpoint.path || activeEndpoint?.path || target?.endpointId || '/')

  /** 确认来源或类型变更；保留同一主表仍可用的字段配置。 */
  const changeSelection = (next: BindingSelection, choice: SourceChoice | undefined): void => {
    if (!entry || next.sourceType === 'static') return
    const sameSource = selectionKey(next) === selectionKey(selection)
    if (sameSource && choice === activeSourceChoice) return
    const multiTable = choice === 'database_join'
    const current = entry.value.draft.composition && !selection
      ? { ...entry.value.draft, composition: undefined, implementationDescription: '' } : entry.value.draft
    const apply = (): void => {
      assist.close()
      setSourceChoice(choice)
      setSourceChanging(false)
      setPendingSelection(null)
      setValidation(undefined)
      if (sameSource && next.sourceType === 'database') {
        const draft = multiTable ? resetDraftForDatabaseOperation(current, 'select') : selectJoinTables(current, [])
        editMapping({ ...draft, sourceBinding: next, databaseJoins: multiTable ? [] : undefined }, next)
        return
      }
      const operation = next.sourceType === 'database'
        ? multiTable ? 'select' : defaultDatabaseOperation(String(entry.preparation.payload.endpoint.method || ''))
        : undefined
      editMapping({ ...current, sourceBinding: next, staticData: undefined, databaseOperation: operation,
        databaseQuery: undefined, databaseJoins: multiTable ? [] : undefined, databaseWrites: [],
        externalApiBindings: [], fieldMappings: fields.map(createUnconfiguredFieldMapping) }, next)
    }
    const configured = current.fieldMappings.some((item) => item.mappingType !== 'unconfigured')
      || current.databaseQuery?.items.length || current.databaseWrites?.length
      || current.externalApiBindings?.length || joins?.length
    if (sameSource && (multiTable ? current.databaseWrites?.length : joins?.length)) {
      confirmWorkspaceAction({ title: '切换数据来源类型？',
        content: multiTable ? '多表联查使用查询操作，切换后将清除当前写入字段。' : '切换后将移除关联表，并将引用这些表的返回字段标为未配置。',
        okText: '确认切换', cancelText: '取消', onOk: apply })
    } else if (!sameSource && configured) {
      confirmWorkspaceAction({ title: '更换数据来源？', content: '当前字段映射、联查方案、写入字段、外部接口取值规则和数据库查询条件将清空。',
        okText: '更换并清空', cancelText: '取消', onOk: apply })
    } else apply()
  }

  /** 进入数据来源更换态，保留当前来源直至用户明确确认。 */
  const beginSourceChange = (): void => {
    setPendingComposition(undefined)
    setPendingSelection(selection || null)
    setSourceChoice(activeSourceChoice)
    setSourceChanging(true)
  }

  /** 取消数据来源更换并恢复当前正式选择。 */
  const cancelSourceChange = (): void => {
    setPendingComposition(undefined)
    setPendingSelection(null)
    setSourceChoice(activeSourceChoice)
    setSourceChanging(false)
  }

  /** 只在用户尝试确认时显示未完成字段的错误，并阻止无效提交。 */
  const confirmMapping = (): void => {
    if (!entry) return
    if (composition) { saveMapping(true); return }
    // 每次提交生成独立校验结果，手动收起后再次提交仍能定位错误。
    setValidation({ draft: entry.value.draft, errors: validationErrors })
    if (Object.keys(validationErrors).length) return
    saveMapping(true)
  }

  /** 暂存新的来源类型，等待用户选择具体来源并确认。 */
  const stageSourceKind = (choice: SourceChoice): void => {
    setSourceChoice(choice)
    if (!selection) return
    // 单表与联查可复用主表，普通外部 API 与孺牛 API 各自选择候选。
    const sameDatabase = selection.sourceType === 'database' && (choice === 'database' || choice === 'database_join')
    setPendingSelection(sameDatabase || choice === activeSourceChoice ? selection : null)
    setSourceChanging(true)
  }

  /** 暂存来源候选；已有来源时不立即清空当前映射。 */
  const stageSourceSelection = (next: BindingSelection | null): void => {
    if (!selection && !sourceChanging) {
      if (next) changeSelection(next, sourceChoice)
      return
    }
    setPendingSelection(next)
    setSourceChanging(true)
  }

  const pendingSelectionChanged = Boolean(sourceChanging && pendingSelection
    && (sourceChoice !== activeSourceChoice || selectionKey(pendingSelection) !== selectionKey(selection)))
  const displayedSelection = sourceChanging ? pendingSelection : selection
  /** 打开已有映射表单，保留切到 AI 前的草稿。 */
  const enterManualMapping = (): void => {
    if (!entry) return
    assist.close()
    state.update({ ...entry, readOnly: false, manualMapping: true })
  }

  /** 从预览状态直接定位下方采纳选项，保留当前工作台导航。 */
  const showMappingReview = (): void => {
    mappingReview.current?.focus({ preventScroll: true })
    mappingReview.current?.scrollIntoView({ block: 'start' })
  }

  return <RuleEditingContext.Provider value={trackRuleEditing}><RuleAssistContext.Provider value={ruleContext}><div className="binding-workspace">
    <main className="binding-editor">
      {!target ? <Empty description="请从当前 API 的入口打开字段映射" /> : loading && !entry ? <Spin tip="正在读取 API 契约…" /> : null}
      {(recovery.issue || error) ? <Alert type="error" showIcon message={recovery.issue ? (recovery.issue.reason instanceof Error ? recovery.issue.reason.message : String(recovery.issue.reason)) : error} action={<Space><Button loading={recovery.retrying} disabled={busy} onClick={() => { if (recovery.issue) void recovery.retry(); else state.refreshSources() }}>同步状态</Button>{entry && <Button disabled={busy} onClick={() => confirmWorkspaceAction({ title: '放弃草稿并重新加载？', content: '未确认的修改将被清除，正式映射不变。', okText: '放弃并加载', cancelText: '继续编辑', onOk: state.discard })}>重新加载</Button>}</Space>} /> : null}
      {entry && displayedDraft && <>
        <header className="binding-heading"><div className="binding-heading-copy"><span className="binding-heading-contract">{activeContractName}</span><strong className="binding-heading-name">{activeEndpointName}</strong><div className="binding-heading-endpoint"><Tag>{String(entry.preparation.payload.endpoint.method || 'API')}</Tag><code>{activeEndpointPath}</code></div></div><Space className="binding-heading-actions">{entry.readOnly ? <Button className="binding-edit-button" icon={<EditOutlined />} onClick={enterManualMapping}>{composing ? '修改编排' : '修改映射'}</Button> : composing || !entry.complex ? <>
          <Button className="binding-stash-button" loading={busy} disabled={composing ? entry.conflict : assist.open || mock.blocking || mock.phase !== 'idle' || entry.conflict || sourceChanging || editingRules > 0 || assist.phase !== 'idle'} onClick={() => saveMapping(false)}>暂存</Button><Button className="binding-confirm-button" type="primary" loading={busy} disabled={composing ? entry.conflict || !composition?.rules?.trim() : !canConfirm} onClick={confirmMapping}>保存并确认</Button></> : null}</Space></header>
        {entry.conflict ? <Alert type="warning" message="草稿基于的契约或正式映射已变化，当前草稿已保留。" description="请核对当前内容后，明确放弃旧草稿并重新加载。" action={<Button disabled={busy} onClick={() => confirmWorkspaceAction({ title: '放弃旧草稿并重新加载？', okText: '放弃并加载', cancelText: '保留草稿', onOk: state.discard })}>重新加载</Button>} /> : null}
          {entry.readOnly && selection && <section className="binding-section database-source-section">
            <div className="database-section-heading"><div className="database-section-title is-card"><h4>数据来源</h4></div></div>
            <div className="database-section-content">{databaseSelection && joins
              ? <JoinSourceSummary selection={databaseSelection} tables={tables} joins={joins}
                  databaseName={catalog.sources.find((source) => source.id === databaseSelection.sourceId)?.name || databaseSelection.sourceId} />
              : <div className="database-source-summary"><div><Tag>{selection.sourceType === 'database' ? '数据表' : selection.sourceType === 'static' ? '静态数据' : selectedRuniu ? '孺牛 API' : '外部 API'}</Tag><strong>{sourceLabel}</strong></div></div>}</div>
          </section>}
          {entry.readOnly && composition && <CompositionDetail source={composition} catalog={catalog} loading={state.sourcesLoading} />}
          {!entry.readOnly && <section className={`binding-section database-source-section${sourceCollapsed ? ' is-collapsed' : ''}`}>
            <div className="database-section-heading">
              <div className="database-section-title is-card"><h4>数据来源</h4></div>
              <Button className="database-section-toggle" type="text" aria-expanded={!sourceCollapsed} aria-label={`${sourceCollapsed ? '展开' : '收起'}数据来源`} icon={sourceCollapsed ? <DownOutlined /> : <UpOutlined />} onClick={() => setSourceCollapsed((collapsed) => !collapsed)} />
            </div>
            {!sourceCollapsed ? <div className="database-section-content">
              {selection && !sourceChanging ? <div className="database-source-summary">
                <div><Tag>{selection.sourceType === 'database' ? (isMultiTable ? '多表联查' : '数据表') : selection.sourceType === 'static' ? '静态数据' : selectedRuniu ? '孺牛 API' : '外部 API'}</Tag><strong>{sourceLabel}</strong></div>
                <Button disabled={busy || previewing || entry.conflict || editingRules > 0} onClick={beginSourceChange}>更换数据源</Button>
              </div> : <>
                <Radio.Group className="database-source-choices" disabled={entry.readOnly || busy || entry.conflict} aria-label="数据来源类型" value={sourceChoice} onChange={(event) => stageSourceKind(event.target.value)}>
                  <Radio.Button value="database">数据表</Radio.Button>
                  <Radio.Button value="database_join">多表联查</Radio.Button>
                  <Radio.Button value="external_api">外部 API</Radio.Button>
                  <Radio.Button value="compose">业务编排</Radio.Button>
                  {runiuEnabled && <Radio.Button value="runiu">孺牛 API</Radio.Button>}
                </Radio.Group>
                {kind && kind !== 'static' && <Select className="binding-target" showSearch optionFilterProp="label" placeholder={kind === 'database' ? (sourceChoice === 'database_join' ? '选择主表' : '选择已添加的数据表') : kind === 'runiu' ? '搜索或选择孺牛 API' : '选择域名 / 目录 / 接口'} disabled={busy || entry.conflict || kind === 'database' && prerequisite !== 'ready'} value={candidates.find((item) => item.value === selectionKey(displayedSelection))?.value} options={candidates} onDropdownVisibleChange={(open) => { if (open) state.refreshSourceCandidates() }} onChange={(value) => stageSourceSelection(candidates.find((item) => item.value === value)?.selection || null)} />}
                {sourceChanging ? <div className="database-source-toolbar"><Space><Button disabled={busy} onClick={cancelSourceChange}>取消</Button>{!composing && <Button type="primary" disabled={busy || entry.conflict || !pendingSelectionChanged} onClick={() => { if (pendingSelection) changeSelection(pendingSelection, sourceChoice) }}>确认更换</Button>}</Space></div> : null}
                {kind === 'runiu' && !candidates.length && <p>暂无孺牛 API，请先在孺牛 API 开发中新增接口。</p>}
                {kind === 'external_api' && !candidates.length ? <p>暂无可绑定来源，请先配置外部 API 接口。</p> : null}
                {prerequisite !== 'hidden' && prerequisite !== 'ready' && <div className="binding-database-guide" role="status" aria-live="polite">
                  <strong>{prerequisite === 'loading' ? '正在读取可绑定数据表' : prerequisite === 'load_error' ? '无法读取数据源信息' : prerequisite === 'builtin_create_table' ? '尚未创建模拟数据表' : prerequisite === 'external_config_connection' ? '尚未配置数据库连接' : '尚未添加数据表'}</strong>
                  <p>{prerequisite === 'load_error' ? state.sourcesError || '数据源状态无法确认，请检查应用配置并重新读取。' : prerequisite === 'builtin_create_table' ? '请先在“开发产物 → 实体 → 模拟数据表”中创建数据表，完成真实结构核验后即可进行字段映射。运行中或结果未知时，请在原面板刷新结果。' : prerequisite === 'external_config_connection' ? '请先配置数据库连接，连接成功后再添加需要绑定的数据表。' : prerequisite === 'external_add_table' ? '请从已配置数据库中选择需要参与当前应用字段映射的数据表。添加候选不会创建物理表。' : '请稍候，正在读取当前数据库目录。'}</p>
                  {prerequisite === 'loading' ? <Spin size="small" /> : prerequisite === 'load_error' ? <Button onClick={state.refreshSourceCandidates}>重试读取</Button> : prerequisite === 'builtin_create_table' ? <>
                    {relatedEntities.length > 1 && <Select aria-label="选择关联实体" placeholder="请选择关联实体" value={targetEntityId} options={relatedEntities.map((entity) => ({ value: entity.id, label: entity.label }))} onChange={setGuideEntityId} />}
                    {!relatedEntities.length && <p>未能确定关联实体，请先核对技术规划，或到开发产物列表选择实体。</p>}
                    <Button disabled={busy || !onOpenBuiltinEntityTable || relatedEntities.length > 1 && !targetEntityId} onClick={() => onOpenBuiltinEntityTable?.(targetEntityId)}>{relatedEntities.length ? '前往实体建表' : '前往开发产物'}</Button>
                  </> : <Button disabled={busy || !onOpenDatabaseSources} onClick={() => onOpenDatabaseSources?.(prerequisite === 'external_config_connection' ? 'configure_connection' : 'add_tables')}>{prerequisite === 'external_config_connection' ? '去配置连接' : '去添加数据表'}</Button>}
                </div>}
              </>}
              {!composing && <>
              {databaseSelection && !sourceChanging && isMultiTable && <JoinTablePicker selection={databaseSelection}
                tables={tables} draft={displayedDraft} request={tableRecommendationRequest} disabled={busy || previewing || !editable || assist.phase !== 'idle' || editingRules > 0} onChange={editMapping} />}
              {isMultiTable && !sourceChanging && !joins?.length && <p className="database-join-selection-hint" role="status">至少选择一张关联表，再生成或确认联查方案。</p>}
              {related.error && <JoinLoadError error={related.error} retry={related.retry} />}
              {unavailableTable ? <Alert type="warning" message="所选表已不在当前应用的可用表清单中，请刷新数据源并重新选择。" /> : null}
              {!previewing && !related.loading && !related.error && missingFields ? <Alert type="warning" message="映射引用的数据库字段已发生变化，请重新配置并确认 API 映射。" /> : null}
              {!previewing && missingQueryColumns ? <Alert type="warning" message="查询条件中的字段已失效，请从参与查询的数据表重新选择。" /> : null}
              {!previewing && missingWriteColumns ? <Alert type="warning" message="写入字段已发生变化，请重新配置并确认 API 映射。" /> : null}
              </>}
            </div> : null}
          </section>}
          {!entry.readOnly && composition && <CompositionBinding source={composition} catalog={catalog} tables={tables} loading={state.sourcesLoading}
            disabled={busy || entry.conflict}
            onChange={next => sourceChanging ? setPendingComposition(next) : state.update({ ...entry, composition: next, dirty: true })} />}
          {!composing && <>
          {editable && selection && !sourceChanging && !previewing && <MappingModePicker aiActive={assist.open} manualActive={manualActive}
            aiDisabled={assistDisabled} manualDisabled={busy || editingRules > 0 || mock.blocking || assist.phase !== 'idle'}
            needsStaticData={selection.sourceType === 'static' && !staticSources.length} onAi={assist.show} onManual={enterManualMapping} />}
          {assist.open && assist.result?.joinPreview && databaseSelection && !assist.stale && <JoinPlan
            main={databaseSelection.table} tableLabels={tableLabels} draft={{ ...displayedDraft, databaseJoins: assist.result.joinPreview }}
            readOnly disabled onChange={editMapping} />}
          <MappingAssistPanel multiTable={isMultiTable} assist={assist} disabled={reviewDisabled} onShowReview={showMappingReview}
            context={{ sourceName: joins?.length ? [databaseSelection?.table, ...joins.map((row) => row.table)].join('、') : databaseSelection?.table || sourceLabel, ...evidenceFields }} />
          {manualActive && assist.receipt && <div className="mapping-assist-receipt" aria-live="polite"><div><strong>已采纳到草稿 · 尚未保存</strong><p className="mapping-assist-secondary">请审阅并补全未配置项，再保存并确认。继续编辑、暂存、确认或切换接口后，撤销失效。</p></div>{assist.canUndo && <Button disabled={busy || assist.phase !== 'idle'} onClick={assist.undoApply}>撤销本次采纳</Button>}</div>}
          {/* 更换来源时隐藏旧表单但保持挂载，取消后恢复未应用的 JSON 和映射输入。 */}
          <div hidden={sourceChanging}>
          {selection?.sourceType === 'static' && <StaticDataCard key={`data:${state.key}`} draft={entry.value.draft} readOnly={entry.readOnly} disabled={!editable || busy || sourceChanging || previewing} errors={errors} onChange={editMapping} mock={mock} mockDisabled={mockDisabled} />}
          {/* 手动表单在进入 AI 面板时只隐藏，保留折叠状态，预览继续使用原卡片。 */}
          <div hidden={!showMappingCards}>
          <MappingReviewContext.Provider value={previewing ? assist.result?.reviews || [] : []}>
          {selection?.sourceType === 'static' && <StaticMapping key={state.key} draft={displayedDraft} fields={fields} readOnly={displayedReadOnly} disabled={!editable || busy || previewing} previewDisabled={editingRules > 0 || mock.blocking || previewing} errors={displayedErrors} onChange={editMapping} applied={appliedMapping} />}
          {selection && <Spin spinning={metadataLoading}>{selection.sourceType === 'external_api' && metadata && 'fields' in metadata ? <ExternalMapping key={`${state.key}:${selectionKey(selection)}`} busy={busy} draft={displayedDraft} editable={editable && !previewing} readOnly={displayedReadOnly} errors={displayedErrors} fields={fields} metadata={metadata} onChange={editMapping} selection={selection} applied={appliedMapping} /> : databaseSelection && (entry.readOnly || metadata && 'columns' in metadata) ? <DatabaseMapping key={`${state.key}:${selectionKey(selection)}:${entry.value.draft.databaseOperation}`} busy={busy} draft={displayedDraft} editable={editable && !previewing} readOnly={displayedReadOnly} errors={displayedErrors} fields={fields} metadata={metadata && 'columns' in metadata ? metadata : undefined} operation={displayedDraft.databaseOperation} selection={databaseSelection} related={related.tables}
            applied={appliedMapping} tableLabels={tableLabels}
            onChange={editMapping} onOperationChange={(operation) => confirmWorkspaceAction({ title: '切换数据库操作？', content: '切换后将清除不适用的查询条件、写入字段或联查关系及其返回映射。', okText: '切换并更新', cancelText: '取消', onOk: () => editMapping(resetDraftForDatabaseOperation(entry.value.draft, operation)) })} /> : null}</Spin>}
          </MappingReviewContext.Provider>
          </div>
          </div>
          {previewing && assist.result && <section className="mapping-assist-panel mapping-assist-decision" ref={mappingReview} tabIndex={-1} aria-label={joins?.length ? 'AI 联查方案采纳选项' : 'AI 映射采纳选项'}>
            <MappingAssistResult assist={assist} result={assist.result} disabled={reviewDisabled} />
          </section>}
          </>}
          {entry.readOnly && !composing && <p className="binding-readonly"><NodeIndexOutlined /> 映射已确认</p>}
      </>}
    </main>
  </div></RuleAssistContext.Provider></RuleEditingContext.Provider>
}
