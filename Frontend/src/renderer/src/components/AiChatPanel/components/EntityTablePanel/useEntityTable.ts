import { useEffect, useRef, useState } from 'react'
import { EntityTableActionError, requestEntityTable } from '../../../../service/entityTables'
import type { EntityTableAction, EntityTableIssue, EntityTablePayload } from '../../../../service/entityTables'
import { requestApiDesignDatabaseColumns } from '../../../../service/dataSources'
import type { ApiDesignDatabaseMetadata } from '../../../../service/dataSources'
import { notifyDataSourcesChanged } from '../../../../service/dataSourceEvents'

export type EntityTableColumn = NonNullable<ApiDesignDatabaseMetadata['columns']>[number]
type Confirmation = 'execute' | 'rebuild' | 'execute_upgrade'

/** 管理实体建表、明确确认与只读检查，字段仅来自已存在表的实时元数据。 */
export default function useEntityTable(
  workspaceRoot: string, entityId: string, visible: boolean, entityDesign: string, confirmedDraftId?: string
) {
  const [data, setData] = useState<EntityTablePayload>()
  const [columns, setColumns] = useState<EntityTableColumn[]>([])
  const [columnsError, setColumnsError] = useState('')
  const [busyAction, setBusyAction] = useState<EntityTableAction | undefined>('refresh')
  const [error, setError] = useState('')
  const [upgradePreviewError, setUpgradePreviewError] = useState('')
  const [issue, setIssue] = useState<EntityTableIssue>()
  const [confirming, setConfirming] = useState<Confirmation>()
  const [removeColumns, setRemoveColumns] = useState<string[]>([])
  const [allowDataLoss, setAllowDataLoss] = useState(false)
  const [mustRefresh, setMustRefresh] = useState(false)
  const [autoRefreshScheduled, setAutoRefreshScheduled] = useState(false)
  const active = useRef(false)
  const pending = useRef(false)
  const generation = useRef(0)
  const autoRefreshTimer = useRef<number>()
  const notifiedOperation = useRef<string>()
  const checkedDraftId = useRef(confirmedDraftId)
  const checkedDesign = useRef(entityDesign)
  const previewTableName = data?.preview?.tableName
  const removableColumns = data?.readiness?.tables.find((table) => table.tableName === previewTableName)?.differences
    .filter(({ category, target, expected, actual }) => category === 'COLUMN' && expected === '不存在' && actual === '存在'
      && /^[a-zA-Z0-9_]{1,64}$/.test(target))
    .map(({ target }) => target) ?? []

  useEffect(() => {
    active.current = true
    // 首次打开直接刷新，先读取真实表，再由后端校验目标语句。
    void runAction('refresh')
    return () => {
      active.current = false
      generation.current += 1
      pending.current = false
      cancelAutoRefresh()
    }
  }, [])

  // 正式实体更新或新版 DDL 保存后，数据表页签重新核验当前设计及实际结构。
  useEffect(() => {
    if (!visible || busyAction || (checkedDraftId.current === confirmedDraftId && checkedDesign.current === entityDesign)) return
    checkedDraftId.current = confirmedDraftId
    checkedDesign.current = entityDesign
    void runAction('refresh')
  }, [visible, busyAction, confirmedDraftId, entityDesign])

  /** 清理单次查询定时器，切换页签保留组件，切换实体或卸载后停止更新。 */
  function cancelAutoRefresh(): void {
    if (autoRefreshTimer.current !== undefined) {
      window.clearTimeout(autoRefreshTimer.current)
      autoRefreshTimer.current = undefined
    }
    if (active.current) setAutoRefreshScheduled(false)
  }

  /** 运行现有 AG-UI 动作，受理不视为成功，运行中及未知结果禁止再次提交。 */
  async function runAction(action: EntityTableAction): Promise<void> {
    const submitting = action === 'execute' || action === 'rebuild' || action === 'execute_upgrade'
    if (pending.current || (submitting && (mustRefresh || confirming !== action))
      || ((submitting || action === 'preview_upgrade') && (!data?.preview?.previewHash || data.preview.ddlIssue))
      || (action === 'rebuild' && !allowDataLoss)
      || (action === 'execute_upgrade' && !data?.upgradePreview?.sql.trim())) return
    cancelAutoRefresh()
    const requestId = ++generation.current
    const previewingUpgrade = action === 'preview_upgrade'
    pending.current = true
    setBusyAction(action)
    if (!previewingUpgrade) {
      setError('')
      setIssue(undefined)
      setColumns([])
      setColumnsError('')
    }
    // 先打开弹窗再生成，生成回执不重新打开已取消的弹窗。
    setConfirming(previewingUpgrade ? 'execute_upgrade' : undefined)
    setUpgradePreviewError('')
    setAllowDataLoss(false)
    // 每次查询或提交都撤销旧结构证据，失败后不把上次字段当成本次真实结构。
    setData((current) => current ? {
      ...current, upgradePreview: undefined,
      actualCreateSql: previewingUpgrade ? current.actualCreateSql : undefined,
      actualCreateSqlWarning: previewingUpgrade ? current.actualCreateSqlWarning : undefined,
      readiness: previewingUpgrade ? current.readiness : undefined,
      tablePresence: previewingUpgrade ? current.tablePresence : undefined
    } : current)
    if (submitting) setMustRefresh(true)
    try {
      const result = await requestEntityTable(
        workspaceRoot, entityId, action, data?.preview?.previewHash, allowDataLoss, data?.upgradePreview?.sql,
        previewingUpgrade ? (removeColumns.length ? removeColumns : undefined) : data?.upgradePreview?.removeColumns
      )
      if (!active.current || requestId !== generation.current) return
      if (previewingUpgrade) {
        if (!result.upgradePreview?.sql.trim()) throw new Error('未生成可供确认的变更语句。')
        if (data?.preview?.previewHash !== result.preview?.previewHash) {
          setColumns([])
          setColumnsError('')
        }
        setData((current) => current?.preview?.previewHash === result.preview?.previewHash
          ? { ...current, ...result } : result)
        return
      }
      setData(result)
      if (submitting && result.receipt?.status === 'RUNNING') {
        setAutoRefreshScheduled(true)
        autoRefreshTimer.current = window.setTimeout(() => {
          autoRefreshTimer.current = undefined
          if (!active.current) return
          setAutoRefreshScheduled(false)
          void runAction('refresh')
        }, 10_000)
      }
      if (!submitting) {
        const unsettled = ['RUNNING', 'UNKNOWN'].includes(result.readiness?.operationStatus || '')
          || ['RUNNING', 'UNKNOWN'].includes(result.operation?.status || '')
        setMustRefresh(unsettled)
        const operation = result.operation
        if (operation && ['SUCCEEDED', 'FAILED'].includes(operation.status)
          && notifiedOperation.current !== operation.operationId) {
          notifiedOperation.current = operation.operationId
          notifyDataSourcesChanged(workspaceRoot)
        }
        const preview = result.preview
        const table = result.readiness?.tables.find((item) => item.tableName === preview?.tableName)
        // 表目录确认存在时可读取实际字段，无需等待当前版本 DDL。
        const exists = result.tablePresence === 'PRESENT' || table?.status === 'SYNCED' || table?.status === 'STRUCTURE_MISMATCH'
        if (preview && !unsettled && exists) {
          try {
            const metadata = await requestApiDesignDatabaseColumns(
              workspaceRoot, 'application-database', preview.tableName
            )
            if (!active.current || requestId !== generation.current) return
            if (metadata.table !== preview.tableName || metadata.managedDatasourceKey !== preview.datasourceKey
              || !metadata.columns?.length) throw new Error('未读取到当前模拟数据表的有效字段。')
            setColumns(metadata.columns)
          } catch (caught) {
            if (active.current && requestId === generation.current) {
              setColumnsError(caught instanceof Error ? caught.message : '读取数据表字段失败。')
            }
          }
        }
      }
    } catch (caught) {
      if (active.current && requestId === generation.current) {
        const message = caught instanceof Error ? caught.message : '实体建表操作失败。'
        if (previewingUpgrade) setUpgradePreviewError(message)
        else setError(message)
        if (caught instanceof EntityTableActionError) {
          setIssue(caught.issue)
          if (caught.issue.action === 'review_ddl') {
            setData(undefined)
            setMustRefresh(false)
          }
          if (caught.issue.code === 'RESOURCE_BUSY') {
            setMustRefresh(true)
          }
        }
      }
    } finally {
      if (requestId === generation.current) {
        pending.current = false
        if (active.current) setBusyAction(undefined)
      }
    }
  }

  /** 每次重新确认都清空丢弃数据授权，避免上次勾选被复用。 */
  function beginConfirmation(action: 'execute' | 'rebuild'): void {
    setAllowDataLoss(false)
    setConfirming(action)
  }

  /** 根据数据库当前建表语句生成待审阅 ALTER。 */
  function beginUpgrade(): void {
    setRemoveColumns([])
    setUpgradePreviewError('')
    if (removableColumns.length) {
      setData((current) => current ? { ...current, upgradePreview: undefined } : current)
      setConfirming('execute_upgrade')
      return
    }
    void runAction('preview_upgrade')
  }

  /** 选中项变化后撤销旧预览，提交前须重新生成和确认。 */
  function chooseColumnsToRemove(columnsToRemove: string[]): void {
    setRemoveColumns(columnsToRemove)
    setData((current) => current ? { ...current, upgradePreview: undefined } : current)
    setUpgradePreviewError('')
  }

  /** 取消确认时同时撤销本次的数据清空授权。 */
  function cancelConfirmation(): void {
    setConfirming(undefined)
    setAllowDataLoss(false)
    setRemoveColumns([])
  }

  return {
    data, columns, columnsError, error, issue, busyAction, upgradePreviewError,
    loading: busyAction !== undefined,
    tableLoading: busyAction !== undefined && busyAction !== 'preview_upgrade',
    confirming, allowDataLoss, mustRefresh, autoRefreshScheduled, removableColumns, removeColumns, chooseColumnsToRemove,
    setAllowDataLoss, beginConfirmation, beginUpgrade, cancelConfirmation, runAction
  }
}
