import {
  CheckOutlined,
  CodeOutlined,
  CopyOutlined,
  DownOutlined,
  EditOutlined,
  FileTextOutlined,
  LockOutlined
} from '@ant-design/icons'
import { Alert, Button, Dropdown, Input, Spin, Tag } from 'antd'
import { useEffect, useRef, useState } from 'react'
import type { ReactElement, ReactNode } from 'react'
import { requestEntityDdl } from '../../../../service/entityTables'
import type { EntityDdlCommand, EntityDdlPreview as DdlPreview } from '../../../../service/entityTables'
import { cx } from '../../../../utils'
import EntityFieldDifferences from '../EntityFieldDifferences'
import EntitySqlBlock from '../EntitySqlBlock'
import './EntityDdlPreview.less'

type Props = { workspaceRoot?: string; entityId: string; useBuiltinDatabase: boolean; onConfirmed?: (draftId: string) => void }
type ReviewAction = Exclude<EntityDdlCommand['action'], 'read_ddl'>
type SqlSection = 'previous' | 'create'

/** 显示单条 SQL 的原文、高亮和独立复制入口。 */
function DdlCode({ title, text, label, copied, disabled, onCopy, headerAction, collapsible = false }: {
  title: string
  text: string
  label?: string
  copied: boolean
  disabled: boolean
  onCopy: () => void
  headerAction?: ReactNode
  collapsible?: boolean
}): ReactElement {
  const code = <EntitySqlBlock text={text} title={title} action={(
    <Button size="small" icon={copied ? <CheckOutlined /> : <CopyOutlined />}
      aria-label={`复制${title}`} title={copied ? '已复制' : '复制 SQL'} disabled={disabled} onClick={onCopy} />
  )} />

  if (collapsible) {
    return (
      <details className={cx('entity-ddl-previous')}>
        <summary>{title}</summary>
        {code}
      </details>
    )
  }

  return (
    <section className={cx('entity-ddl-section')} aria-label={title}>
      <div className={cx('entity-ddl-toolbar')}>
        <div className={cx('entity-ddl-file')}>
          <FileTextOutlined />
          <strong>{title}</strong>
          {label ? <Tag>{label}</Tag> : null}
        </div>
        {headerAction}
      </div>
      {code}
    </section>
  )
}

/** 审阅、修订和确认当前实体的建表语句，并提供原生复制。 */
export default function EntityDdlPreview({ workspaceRoot, entityId, useBuiltinDatabase, onConfirmed }: Props): ReactElement {
  const [preview, setPreview] = useState<DdlPreview>()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [retryKey, setRetryKey] = useState(0)
  const [copied, setCopied] = useState<SqlSection>()
  const [copyError, setCopyError] = useState('')
  const [feedback, setFeedback] = useState('')
  const [showCurrentFeedback, setShowCurrentFeedback] = useState(false)
  const [pending, setPending] = useState<ReviewAction>()
  const [actionError, setActionError] = useState('')
  const inFlight = useRef(false)
  const mounted = useRef(false)
  const canSyncEntityFields = preview?.fieldDifferences.some(({ kind }) => kind === 'missing') ?? false

  // 切换实体、工作区或重试时清空旧结果，迟到的响应不能覆盖新实体。
  useEffect(() => {
    let active = true
    setPreview(undefined)
    setCopied(undefined)
    setCopyError('')
    setError('')
    setActionError('')
    setFeedback('')
    setShowCurrentFeedback(false)
    if (!workspaceRoot) {
      setLoading(false)
      setError('请先打开当前应用工作区，再查看建表 DDL。')
      return undefined
    }
    setLoading(true)
    requestEntityDdl(workspaceRoot, entityId)
      .then((result) => {
        if (active) setPreview(result)
      })
      .catch((caught: unknown) => {
        if (active) setError(caught instanceof Error ? caught.message : '读取建表 DDL 失败。')
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [workspaceRoot, entityId, retryKey])

  // 切换页签或实体后忽略旧组件的修订和确认回执。
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  // 成功提示短暂显示，组件卸载或切换实体后清理计时器。
  useEffect(() => {
    if (!copied) return undefined
    const timer = window.setTimeout(() => setCopied(undefined), 2000)
    return () => window.clearTimeout(timer)
  }, [copied])

  /** 将完整原始 DDL 写入 Electron 剪贴板，只有成功后才显示已复制。 */
  async function copyDdl(section: SqlSection, sql: string): Promise<void> {
    try {
      const clipboard = window.devAgentStudio?.clipboard
      if (!clipboard) throw new Error('Native clipboard is unavailable')
      await clipboard.writeText(sql)
      setCopyError('')
      setCopied(section)
    } catch {
      setCopied(undefined)
      setCopyError('复制失败，请重试或选中 DDL 文本手动复制。')
    }
  }

  /** 提交当前审批动作，失败时保留用户意见。 */
  async function reviewDdl(action: ReviewAction, modification = feedback): Promise<void> {
    if (!workspaceRoot || !preview || inFlight.current) return
    const note = modification.trim()
    let command: EntityDdlCommand
    if (action === 'revise_ddl' || action === 'confirm_ddl') {
      if (preview.confirmationStatus !== 'draft' || (action === 'revise_ddl' ? !note : Boolean(note))) return
      command = action === 'revise_ddl' ? { action, draftId: preview.draftId, feedback: note }
        : { action, draftId: preview.draftId, confirmed: true }
    } else if (action === 'generate_ddl_from_current') {
      if (preview.confirmationStatus === 'empty' || (!note && !canSyncEntityFields)) return
      command = { action, feedback: note || undefined,
        draftId: preview.confirmationStatus === 'draft' ? preview.draftId : undefined }
    } else {
      command = { action }
    }
    inFlight.current = true
    setPending(action)
    setActionError('')
    try {
      const result = await requestEntityDdl(workspaceRoot, entityId, command)
      if (!mounted.current) return
      setPreview(result)
      if (result.confirmationStatus === 'confirmed') onConfirmed?.(result.draftId)
      setFeedback('')
      setShowCurrentFeedback(false)
      setCopied(undefined)
      setCopyError('')
    } catch (caught: unknown) {
      if (mounted.current) setActionError(caught instanceof Error ? caught.message : 'DDL 操作失败。')
    } finally {
      inFlight.current = false
      if (mounted.current) setPending(undefined)
    }
  }

  /** 以正在展示的 SQL 同步实体要求，关闭修改意见面板。 */
  function syncEntityFields(): void {
    setShowCurrentFeedback(false)
    setFeedback('')
    void reviewDdl('generate_ddl_from_current', '')
  }

  const previous = preview?.previous
  const currentSql = preview?.sql
  const importButton = useBuiltinDatabase ? (
    <Button loading={pending === 'import_ddl_from_database'}
      disabled={Boolean(pending && pending !== 'import_ddl_from_database')}
      onClick={() => void reviewDdl('import_ddl_from_database')}>
      从模拟数据表导入
    </Button>
  ) : null
  return (
    <section className={cx('entity-ddl-preview')} aria-label="建表 DDL">
      {loading ? (
        <div className={cx('entity-ddl-loading')} role="status">
          <Spin size="small" />
          <span>正在加载建表 DDL…</span>
        </div>
      ) : error ? (
        <Alert
          showIcon
          type="error"
          message="DDL 加载失败"
          description={error}
          action={
            <Button
              size="small"
              disabled={!workspaceRoot}
              onClick={() => setRetryKey((key) => key + 1)}
            >
              重试
            </Button>
          }
        />
      ) : preview ? (
        <>
          {preview.fieldDifferences.length > 0 ? <EntityFieldDifferences differences={preview.fieldDifferences}
            description="目标建表语句与实体字段设计的差异。" /> : null}
          {currentSql ? <DdlCode title="目标建表语句"
            label={preview.confirmationStatus === 'confirmed' ? '已保存' : '待确认'} text={currentSql}
            copied={copied === 'create'} disabled={Boolean(pending)}
            onCopy={() => void copyDdl('create', currentSql)} headerAction={importButton} /> : null}
          {previous ? <DdlCode key={preview.draftId} title="上一版建表语句" text={previous.sql} collapsible
            copied={copied === 'previous'} disabled={Boolean(pending)}
            onCopy={() => void copyDdl('previous', previous.sql)} /> : null}
          {preview.confirmationStatus === 'empty' ? (
            <div className={cx('entity-ddl-empty')} aria-busy={Boolean(pending)}>
              <div className={cx('entity-ddl-empty-info')}>
                <span className={cx('entity-ddl-empty-icon')} aria-hidden="true"><CodeOutlined /></span>
                <div className={cx('entity-ddl-empty-copy')}>
                  <strong>尚未生成建表语句</strong>
                  <p>根据已确认的字段设计生成 SQL，审阅后即可保存。</p>
                  <p>目标表 <code>{preview.tableName}</code></p>
                </div>
              </div>
              <div className={cx('entity-ddl-actions')}>
                {importButton}
                <Button type="primary" loading={pending === 'generate_ddl'} disabled={pending === 'import_ddl_from_database'}
                  onClick={() => void reviewDdl('generate_ddl')}>
                  {pending === 'generate_ddl' ? '正在生成…' : '生成建表 DDL'}
                </Button>
              </div>
            </div>
          ) : (
            <div className={cx('entity-ddl-review')} aria-busy={Boolean(pending)}>
              <div className={cx('entity-ddl-actions')}>
                <span className={cx('entity-ddl-current-trigger')} data-expanded={showCurrentFeedback}>
                  {/* 使用 Ant Design 默认的页面浮层，避免菜单撑高实体面板。 */}
                  <Dropdown trigger={['click']} placement="bottomRight" disabled={Boolean(pending)}
                    menu={{ className: cx('entity-ddl-current-menu'), items: [
                      { key: 'entity', label: '同步实体字段', disabled: !canSyncEntityFields, onClick: syncEntityFields },
                      { key: 'feedback', label: '按意见调整', onClick: () => setShowCurrentFeedback(true) }
                    ] }}>
                    <Button loading={!showCurrentFeedback && pending === 'generate_ddl_from_current'}
                      disabled={Boolean(pending)} aria-haspopup="menu">
                      基于现有语句生成 <DownOutlined />
                    </Button>
                  </Dropdown>
                </span>
                <Button loading={pending === 'generate_ddl'} disabled={Boolean(pending)}
                  onClick={() => void reviewDdl('generate_ddl')}>
                  按实体重新生成
                </Button>
                {preview.confirmationStatus === 'draft' ? (
                  <Button type="primary" disabled={Boolean(pending) || Boolean(feedback.trim())}
                    loading={pending === 'confirm_ddl'} icon={<LockOutlined />}
                    onClick={() => void reviewDdl('confirm_ddl')}>
                    确认并保存
                  </Button>
                ) : null}
              </div>
              {showCurrentFeedback ? (
                <section className={cx('entity-ddl-feedback-panel')} aria-label="修改意见">
                  <div className={cx('entity-ddl-feedback-heading')}>
                    <EditOutlined aria-hidden="true" />
                    <strong>修改意见</strong>
                    <span>基于当前建表语句补充你的调整要求</span>
                  </div>
                  <div className={cx('entity-ddl-feedback-body')}>
                    <Input.TextArea value={feedback} autoFocus maxLength={2000}
                      autoSize={{ minRows: 2, maxRows: 5 }} readOnly={Boolean(pending)}
                      aria-label="修改意见" placeholder="例如：将商品名称的长度调整为 128 个字符"
                      onChange={(event) => setFeedback(event.target.value)} />
                    <div className={cx('entity-ddl-actions')}>
                      <Button disabled={Boolean(pending)} onClick={() => {
                        setShowCurrentFeedback(false)
                        setFeedback('')
                      }}>取消</Button>
                      <Button type="primary" loading={pending === 'generate_ddl_from_current' || pending === 'revise_ddl'}
                        disabled={!feedback.trim() || Boolean(pending && pending !== 'generate_ddl_from_current' && pending !== 'revise_ddl')}
                        onClick={() => void reviewDdl(preview.confirmationStatus === 'draft' ? 'revise_ddl' : 'generate_ddl_from_current')}>
                        {pending === 'generate_ddl_from_current' || pending === 'revise_ddl' ? '生成中' : '确定'}
                      </Button>
                    </div>
                  </div>
                </section>
              ) : null}
            </div>
          )}
          {actionError ? <Alert showIcon type="error" message={actionError} /> : null}
          {copyError ? <Alert showIcon type="error" message={copyError} /> : null}
          <span className={cx('entity-ddl-copy-status')} role="status" aria-live="polite">
            {copied ? 'SQL 已复制' : ''}
          </span>
        </>
      ) : null}
    </section>
  )
}
