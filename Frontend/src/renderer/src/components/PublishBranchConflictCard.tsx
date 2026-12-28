import { BranchesOutlined, DeleteOutlined, ExclamationCircleOutlined } from '@ant-design/icons'
import { Button, Input, message } from 'antd'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import { useBranchNameValidation } from '../hooks/useBranchNameValidation'
import {
  dispatchWorkspaceBranchRenamed,
  renameRepositoryBranch,
  validateBranchName,
  type RepositoryBranchRenameResult
} from '../service/repositoryBranch'
import { cx } from '../utils'
import BranchNameFeedback from './BranchNameFeedback'

type Props = {
  workspaceRoot: string
  repoUrl?: string
  branchName: string
  localBranchNames: string[]
  canRenameBranch: boolean
  deletingRemoteBranch: boolean
  onDeleteRemoteBranch: () => void
  onBranchRenamed: (result: RepositoryBranchRenameResult) => void | Promise<void>
}

/** 推送分叉冲突行内处理卡：支持直接在弹窗内改用新分支名（含远端已有列表与推荐），或删除远端旧分支。 */
export default function PublishBranchConflictCard({
  workspaceRoot,
  repoUrl = '',
  branchName,
  localBranchNames,
  canRenameBranch,
  deletingRemoteBranch,
  onDeleteRemoteBranch,
  onBranchRenamed
}: Props): ReactElement {
  const [nextBranch, setNextBranch] = useState('')
  const [renaming, setRenaming] = useState(false)
  const [renameError, setRenameError] = useState('')
  const editedRef = useRef(false)

  const occupiedLocalNames = useMemo(
    () => [...new Set([...localBranchNames, branchName].map((item) => item.trim()).filter(Boolean))],
    [localBranchNames, branchName]
  )

  const validation = useBranchNameValidation({
    enabled: canRenameBranch,
    repoUrl,
    branchName: nextBranch,
    localNames: occupiedLocalNames,
    suggestionBase: branchName || 'v1_0',
    includeBase: false
  })

  // 冲突卡首次挂载或分支变化时清空本地草稿，拿到推荐分支且未手动编辑时自动填入。
  useEffect(() => {
    editedRef.current = false
    setNextBranch('')
    setRenameError('')
  }, [branchName])

  useEffect(() => {
    if (!canRenameBranch || editedRef.current) return
    if (validation.suggestion && !nextBranch) {
      setNextBranch(validation.suggestion)
    }
  }, [canRenameBranch, validation.suggestion, nextBranch])

  const trimmed = nextBranch.trim()
  const formatError = trimmed ? validateBranchName(trimmed) : undefined
  const sameAsCurrent = Boolean(trimmed && trimmed === branchName.trim())
  const canSubmitRename =
    canRenameBranch &&
    !renaming &&
    !deletingRemoteBranch &&
    !validation.checking &&
    Boolean(trimmed) &&
    !sameAsCurrent &&
    !validation.error

  /** 复检远端冲突后直接完成当前分支改名，并通知发布弹窗解除冲突态。 */
  const handleRename = async (): Promise<void> => {
    if (!canSubmitRename) return
    setRenaming(true)
    setRenameError('')
    try {
      const valid = await validation.validate()
      if (!valid) return
      const result = await renameRepositoryBranch({ workspaceRoot, branchName: trimmed })
      dispatchWorkspaceBranchRenamed({
        workspaceRoot,
        previousBranchName: result.previousBranchName || branchName,
        branchName: result.branchName
      })
      await onBranchRenamed(result)
      message.success({ content: `分支已切换为 ${result.branchName}，请重新点击确认提交`, duration: 3 })
    } catch (error) {
      setRenameError(error instanceof Error ? error.message : '修改分支名失败，请重试。')
    } finally {
      setRenaming(false)
    }
  }

  return (
    <section
      aria-label="远端分支冲突处理"
      className={cx('workbench-branch-conflict-card')}
      role="alert"
    >
      <div className={cx('workbench-branch-conflict-head')}>
        <div className={cx('workbench-branch-conflict-title-wrap')}>
          <span className={cx('workbench-branch-conflict-badge')} aria-hidden="true">
            <ExclamationCircleOutlined />
          </span>
          <strong className={cx('workbench-branch-conflict-title')}>
            远端分支 {branchName} 已有冲突提交
          </strong>
        </div>
        <Button
          className={cx('workbench-branch-conflict-delete')}
          danger
          disabled={renaming}
          icon={<DeleteOutlined aria-hidden="true" />}
          loading={deletingRemoteBranch}
          onClick={onDeleteRemoteBranch}
          size="small"
          type="text"
        >
          删除远端分支
        </Button>
      </div>

      <p className={cx('workbench-branch-conflict-desc')}>
        {canRenameBranch
          ? '本地提交已保留，建议改用新分支推送以免覆盖远端代码。'
          : '本地提交已保留，确认无须保留远端旧分支后可删除并重试。'}
      </p>

      {canRenameBranch ? (
        <div className={cx('workbench-branch-conflict-rename')}>
          <div className={cx('workbench-branch-conflict-input-row')}>
            <Input
              aria-label="新分支名"
              className={cx('workbench-branch-conflict-input')}
              disabled={renaming || deletingRemoteBranch}
              placeholder="输入新分支名，例如 v1_1"
              prefix={<BranchesOutlined aria-hidden="true" />}
              status={formatError || sameAsCurrent || validation.error ? 'error' : undefined}
              value={nextBranch}
              onChange={(event) => {
                editedRef.current = true
                setNextBranch(event.target.value)
                setRenameError('')
              }}
              onPressEnter={() => { void handleRename() }}
            />
            <Button
              className={cx('workbench-branch-conflict-confirm')}
              disabled={!canSubmitRename}
              loading={renaming}
              onClick={() => { void handleRename() }}
              type="primary"
            >
              确认改名
            </Button>
          </div>
          {formatError ? (
            <div className={cx('workbench-iteration-branch-hint', 'is-error')}>{formatError}</div>
          ) : sameAsCurrent ? (
            <div className={cx('workbench-iteration-branch-hint', 'is-error')}>
              新分支名不能与当前分支 {branchName} 相同。
            </div>
          ) : (
            <BranchNameFeedback
              validation={validation}
              branchName={nextBranch}
              onUseSuggestion={(name) => {
                editedRef.current = true
                setNextBranch(name)
                setRenameError('')
              }}
            />
          )}
          {renameError ? (
            <div className={cx('workbench-iteration-branch-hint', 'is-error')}>{renameError}</div>
          ) : null}
        </div>
      ) : null}
    </section>
  )
}
