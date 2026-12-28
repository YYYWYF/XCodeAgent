import { BranchesOutlined } from '@ant-design/icons'
import { Alert, Button, Input, Modal, message } from 'antd'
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
import './WorkbenchVersionModals.less'

type Props = {
  open: boolean
  workspaceRoot: string
  repoUrl?: string
  currentBranchName: string
  localBranchNames: string[]
  onCancel: () => void
  onRenamed?: (result: RepositoryBranchRenameResult) => void | Promise<void>
}

/** 修改当前未发布分支名弹窗：带实时格式与码云远端冲突检查，改名不触碰远端已有分支。 */
export default function RenameBranchModal({
  open,
  workspaceRoot,
  repoUrl = '',
  currentBranchName,
  localBranchNames,
  onCancel,
  onRenamed
}: Props): ReactElement | null {
  const [branchName, setBranchName] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const editedRef = useRef(false)

  // 包含当前分支名在本地列表内，确保不能重命名为当前名或其他本地已有分支。
  const occupiedLocalNames = useMemo(
    () => [...new Set([...localBranchNames, currentBranchName].map((item) => item.trim()).filter(Boolean))],
    [localBranchNames, currentBranchName]
  )

  const validation = useBranchNameValidation({
    enabled: open,
    repoUrl,
    branchName,
    localNames: occupiedLocalNames,
    suggestionBase: currentBranchName || 'v1_0',
    includeBase: false
  })

  // 打开弹窗时重置草稿与错误态；拿到首个推荐名称且用户尚未手动输入时自动填入。
  useEffect(() => {
    if (!open) return
    editedRef.current = false
    setBranchName('')
    setSubmitError('')
  }, [open, currentBranchName])

  useEffect(() => {
    if (!open || editedRef.current) return
    if (validation.suggestion && !branchName) {
      setBranchName(validation.suggestion)
    }
  }, [open, validation.suggestion, branchName])

  if (!open) return null

  const trimmed = branchName.trim()
  const formatError = validateBranchName(trimmed)
  const sameAsCurrent = Boolean(trimmed && trimmed === currentBranchName.trim())
  const canConfirm = !submitting && !validation.checking && Boolean(trimmed) && !sameAsCurrent && !validation.error

  /** 提交前先复检远端冲突，再通过独立 AG-UI 动作完成原子改名并广播刷新。 */
  const handleConfirm = async (): Promise<void> => {
    if (!canConfirm) return
    setSubmitting(true)
    setSubmitError('')
    try {
      const valid = await validation.validate()
      if (!valid) return
      const result = await renameRepositoryBranch({ workspaceRoot, branchName: trimmed })
      dispatchWorkspaceBranchRenamed({
        workspaceRoot,
        previousBranchName: result.previousBranchName || currentBranchName,
        branchName: result.branchName
      })
      await onRenamed?.(result)
      message.success({ content: `分支已修改为 ${result.branchName}`, duration: 3 })
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : '修改分支名失败，请重试。')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      centered
      className={cx('workbench-publish-modal', 'is-generate')}
      closable={!submitting}
      footer={null}
      keyboard={!submitting}
      maskClosable={!submitting}
      onCancel={() => { if (!submitting) onCancel() }}
      open={open}
      width={460}
    >
      <div className={cx('workbench-publish-modal-inner')}>
        <header className={cx('workbench-publish-modal-header')}>
          <span className={cx('workbench-publish-modal-icon')} aria-hidden="true">
            <BranchesOutlined />
          </span>
          <span className={cx('workbench-publish-modal-title')}>
            <strong>修改当前分支名</strong>
            <small>当前分支：{currentBranchName}</small>
          </span>
        </header>
        <div className={cx('workbench-publish-modal-body')}>
          <Alert
            type="info"
            showIcon
            message="仅重命名本地当前未发布分支及配置"
            description="不会删除或覆盖码云远端已有分支。若当前工作区已生成本地 Git 分支或内置数据库脚本，将自动同步更名。"
          />
          <div className={cx('workbench-generate-field')}>
            <label className={cx('workbench-generate-field-label')} htmlFor="rename-branch-input">
              新版本号（对应远端分支名）
            </label>
            <Input
              id="rename-branch-input"
              aria-label="新分支名"
              disabled={submitting}
              placeholder="例如：v1_1"
              status={validation.error || sameAsCurrent ? 'error' : undefined}
              value={branchName}
              onChange={(event) => {
                editedRef.current = true
                setBranchName(event.target.value)
                setSubmitError('')
              }}
              onPressEnter={() => { void handleConfirm() }}
            />
            {formatError ? (
              <div className={cx('workbench-iteration-branch-hint', 'is-error')}>{formatError}</div>
            ) : sameAsCurrent ? (
              <div className={cx('workbench-iteration-branch-hint', 'is-error')}>
                新分支名与当前分支名相同，请输入其他名称。
              </div>
            ) : (
              <BranchNameFeedback
                validation={validation}
                branchName={branchName}
                onUseSuggestion={(name) => {
                  editedRef.current = true
                  setBranchName(name)
                  setSubmitError('')
                }}
              />
            )}
          </div>
          {submitError ? <Alert type="error" showIcon message={submitError} /> : null}
        </div>
        <footer className={cx('workbench-publish-modal-footer')}>
          <Button disabled={submitting} onClick={onCancel}>取消</Button>
          <Button disabled={!canConfirm} loading={submitting} onClick={() => { void handleConfirm() }} type="primary">
            确认修改
          </Button>
        </footer>
      </div>
    </Modal>
  )
}
