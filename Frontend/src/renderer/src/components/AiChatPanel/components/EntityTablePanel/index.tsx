import {
  CheckOutlined,
  CopyOutlined,
  DatabaseOutlined,
  DownOutlined,
  EditOutlined,
  InfoCircleOutlined,
  ReloadOutlined,
  RetweetOutlined
} from '@ant-design/icons'
import { Alert, Button, Dropdown, Menu, Spin, Tooltip, Typography } from 'antd'
import { useEffect, useState } from 'react'
import type { ReactElement } from 'react'
import type { DevelopmentPlanningEntityOption } from '../../../../typings'
import { cx } from '../../../../utils'
import EntitySqlBlock from '../EntitySqlBlock'
import EntityTableConfirmation from './EntityTableConfirmation'
import EntityTableFields from './EntityTableFields'
import EntityTableStatus from './EntityTableStatus'
import useEntityTable from './useEntityTable'
import './EntityTablePanel.less'

type Props = {
  workspaceRoot: string
  entityId: string
  entityDesign: string
  entityFields: NonNullable<DevelopmentPlanningEntityOption['fields']>
  active: boolean
  confirmedDraftId?: string
  onReviewDdl: () => void
}
const { Text } = Typography

/** 在模拟数据表页签内展示真实结构、受控建表与结果，未建表时不展示字段。 */
export default function EntityTablePanel({
  workspaceRoot, entityId, entityDesign, entityFields, active, confirmedDraftId, onReviewDdl
}: Props): ReactElement {
  const state = useEntityTable(workspaceRoot, entityId, active, entityDesign, confirmedDraftId)
  const { data, columns, columnsError, loading, tableLoading, error, issue } = state
  const [copied, setCopied] = useState(false)
  const [copyError, setCopyError] = useState('')
  const preview = data?.preview
  const table = data?.readiness?.tables.find((item) => item.tableName === preview?.tableName)
  const running = [data?.operation?.status, data?.receipt?.status, data?.readiness?.operationStatus].includes('RUNNING')
  const knownTable = table && ['SYNCED', 'STRUCTURE_MISMATCH'].includes(table.status)
  const requiresDdl = Boolean(preview?.ddlIssue || issue?.action === 'review_ddl')

  // 复制成功提示短暂显示，组件卸载后清理计时器。
  useEffect(() => {
    if (!copied) return undefined
    const timer = window.setTimeout(() => setCopied(false), 2000)
    return () => window.clearTimeout(timer)
  }, [copied])

  /** 使用 Electron 原生剪贴板复制实际表名，只在写入成功后提示完成。 */
  async function copyTableName(): Promise<void> {
    if (!preview) return
    try {
      const clipboard = window.devAgentStudio?.clipboard
      if (!clipboard) throw new Error('Native clipboard is unavailable')
      await clipboard.writeText(preview.tableName)
      setCopied(true)
      setCopyError('')
    } catch {
      setCopied(false)
      setCopyError('复制失败，请重试或选中表名手动复制。')
    }
  }

  return (
    <div className={cx('entity-table-panel')} aria-label="模拟数据表">
      <div className={cx('entity-table-toolbar')}>
        <div className={cx('entity-table-meta')}>
          <Text type="secondary">表名</Text>
          <span className={cx('entity-table-name')}>{preview?.tableName || '待读取'}</span>
          <Tooltip title={copied ? '已复制' : '复制表名'} getPopupContainer={(trigger) => trigger.parentElement || trigger}>
            <Button type="text" size="small" aria-label={copied ? '表名已复制' : '复制表名'}
              disabled={!preview} icon={copied ? <CheckOutlined /> : <CopyOutlined />}
              onClick={() => void copyTableName()} />
          </Tooltip>
          <span className={cx('entity-table-source')}><DatabaseOutlined />平台内置数据库</span>
        </div>
        <div className={cx('entity-table-toolbar-actions')}>
          <Button disabled={loading} icon={<ReloadOutlined />} onClick={() => void state.runAction('refresh')}>刷新结果</Button>
          {!requiresDdl && knownTable ? <Dropdown trigger={['click']} placement="bottomRight"
            disabled={loading || state.mustRefresh || running}
            getPopupContainer={(trigger) => trigger.parentElement || trigger}
            overlay={<Menu className={cx('entity-table-operation-menu')}>
              <Menu.Item key="rebuild" icon={<RetweetOutlined />} onClick={() => state.beginConfirmation('rebuild')}>清空数据并重建表</Menu.Item>
              <Menu.Item key="alter" icon={<EditOutlined />} disabled={table.status !== 'STRUCTURE_MISMATCH'}
                onClick={state.beginUpgrade}>保留数据更新表结构</Menu.Item>
            </Menu>}>
            <Button disabled={loading || state.mustRefresh || running}>数据表操作 <DownOutlined /></Button>
          </Dropdown> : null}
        </div>
      </div>
      {error && issue?.action !== 'review_ddl' ? <Alert showIcon type={issue ? 'warning' : 'error'}
        message={issue?.title || '操作未完成'} description={error} /> : null}
      {copyError ? <Alert showIcon type="error" message={copyError} /> : null}
      <EntityTableStatus state={state} entityFields={entityFields} onReviewDdl={onReviewDdl} />
      {tableLoading ? <div className={cx('entity-table-loading')} role="status"><Spin size="small" /><Text type="secondary">正在同步模拟数据表…</Text></div> : null}
      {!tableLoading && columnsError ? <Alert showIcon type="error" message="数据表字段读取失败" description={columnsError} /> : null}
      {!tableLoading && columns.length > 0 ? <EntityTableFields columns={columns} /> : null}
      {!tableLoading && data?.actualCreateSql ? <details className={cx('entity-table-current-sql')}>
        <summary>当前建表语句</summary>
        <EntitySqlBlock text={data.actualCreateSql} title="当前建表语句" />
      </details> : null}
      {!tableLoading && !data?.actualCreateSql && data?.actualCreateSqlWarning
        ? <Alert showIcon type="warning" message={data.actualCreateSqlWarning} /> : null}
      <p className={cx('entity-table-hint')}><InfoCircleOutlined />字段和建表语句来自模拟数据库，已确认的目标建表语句用于建表和生成变更。</p>
      <EntityTableConfirmation state={state} />
    </div>
  )
}
