import { ExclamationCircleOutlined } from '@ant-design/icons'
import { Alert, Checkbox, Modal, Spin } from 'antd'
import type { ReactElement } from 'react'
import { cx } from '../../../../utils'
import EntitySqlBlock from '../EntitySqlBlock'
import type useEntityTable from './useEntityTable'

/** 展示待执行 SQL，并等待用户独立确认写操作。 */
export default function EntityTableConfirmation({ state }: {
  state: ReturnType<typeof useEntityTable>
}): ReactElement {
  const rebuilding = state.confirming === 'rebuild'
  const upgrading = state.confirming === 'execute_upgrade'
  const upgradeSql = state.data?.upgradePreview?.sql
  const removingColumns = upgrading && state.removeColumns.length > 0
  const choosingColumns = upgrading && state.removableColumns.length > 0
  const needsUpgradePreview = choosingColumns && !upgradeSql
  const generatingUpgrade = state.busyAction === 'preview_upgrade'
  const action = state.confirming
  const title = upgrading ? '保留数据更新表结构' : rebuilding ? '清空数据并重建表' : '创建数据表？'
  const confirmText = needsUpgradePreview ? '生成变更语句'
    : upgrading ? '确认执行变更' : rebuilding ? '确认清空并重建' : '确认创建'
  return (
    <Modal
      open={Boolean(state.confirming)}
      className={cx('entity-table-confirmation')}
      getContainer={false}
      title={rebuilding ? <div className={cx('entity-table-rebuild-title')}>
        <strong>{title}</strong><span>使用已确认的目标建表语句重新创建数据表</span>
      </div> : <span className={cx('entity-table-confirm-title')}>
        <ExclamationCircleOutlined />{title}
      </span>}
      width={upgrading || rebuilding ? 620 : 440}
      maskClosable={false}
      onCancel={state.cancelConfirmation}
      onOk={() => { if (action) void state.runAction(needsUpgradePreview ? 'preview_upgrade' : action) }}
      cancelText="取消"
      okText={confirmText}
      okButtonProps={{ danger: rebuilding || (removingColumns && !needsUpgradePreview), disabled: state.loading || state.mustRefresh
        || (rebuilding && !state.allowDataLoss) || (upgrading && !needsUpgradePreview && !upgradeSql?.trim()) }}
    >
      {rebuilding ? <>
        <div className={cx('entity-table-rebuild-warning')}>
          <ExclamationCircleOutlined />
          <div><strong>此操作将清空表中全部数据</strong><div>重建后无法撤销，请确认已做好数据备份。</div></div>
        </div>
        <div className={cx('entity-table-rebuild-name')}><span>数据表</span><code>{state.data?.preview?.tableName}</code></div>
        <div className={cx('entity-table-rebuild-sql-title')}>目标建表语句</div>
        <div className={cx('entity-table-rebuild-sql')}><EntitySqlBlock text={state.data?.preview?.sql || ''} title="重建 SQL" /></div>
        <Checkbox checked={state.allowDataLoss} disabled={state.loading}
          onChange={(event) => state.setAllowDataLoss(event.target.checked)}>
          我确认清空该表全部数据并重建
        </Checkbox>
      </> : upgrading ? <>
        <div className={cx('entity-table-confirm-name')}>{state.data?.preview?.tableName}</div>
        {choosingColumns ? <div className={cx('entity-table-remove-columns')}>
          <strong>移除多余字段</strong>
          <Checkbox.Group options={state.removableColumns} value={state.removeColumns} disabled={state.loading}
            aria-label="移除多余字段" onChange={(values) => state.chooseColumnsToRemove(values.map(String))} />
        </div> : null}
        {removingColumns ? <p>确认执行后，所选字段及其中的数据将永久删除。</p> : null}
        {generatingUpgrade ? <div className={cx('entity-table-loading')} role="status">
          <Spin size="small" />正在生成变更语句…
        </div> : state.upgradePreviewError ? <Alert className={cx('entity-table-upgrade-error')} showIcon type="error"
          message="未能生成变更语句" description={state.upgradePreviewError}
        /> : upgradeSql?.trim() ? <>
          <p>请核对以下变更语句，确认后提交执行。</p>
          <div className={cx('entity-table-operation-sql')}>
            <EntitySqlBlock text={upgradeSql} title="待执行变更语句" />
          </div>
        </> : null}
      </> : <>
        <p>将按当前已确认的字段设计创建数据表。</p>
        <div className={cx('entity-table-confirm-name')}>{state.data?.preview?.tableName}</div>
        <p>若已有表与当前设计不一致，系统会拒绝创建并提示结构差异。</p>
      </>}
    </Modal>
  )
}
