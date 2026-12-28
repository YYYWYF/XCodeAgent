import { CloudUploadOutlined, LoadingOutlined, SettingOutlined } from '@ant-design/icons'
import { Alert, Input, Modal, Progress, Steps, message } from 'antd'
import { useEffect, useRef, useState } from 'react'
import { VersionPublishActionError, type VersionEffortDraft, type VersionEffortErrors } from '../service/versionPublish'
import { cx } from '../utils'
import { dispatchOpenSettings } from '../utils/openSettingsEvent'
import { deleteRepositoryBranch, type RepositoryBranchRenameResult } from '../service/repositoryBranch'
import DatabaseDeliveryPreview from './DatabaseDeliveryPreview'
import PublishBranchConflictCard from './PublishBranchConflictCard'
import PublishEffortFields from './PublishEffortFields'
import './WorkbenchVersionModals.less'

type VersionGenerateState = { stepIndex: number } | null

type PublishModalProps = {
  workspaceRoot: string
  isBuiltinDatabase: boolean
  /** 当前正在开发的分支名：提交与推送的落点。 */
  branchName: string
  /** 变更说明草稿。 */
  description: string
  /** 是否正在按本次改动生成变更说明（生成期间输入框仍可编辑）。 */
  descriptionGenerating?: boolean
  /** 停止生成变更说明，保留当前草稿供用户手动填写。 */
  onStopDescriptionGeneration: () => void
  onDescriptionChange: (value: string) => void
  /** 提交前缀（看板编号 + #comment + 提交类型），由用户编辑。 */
  prefix: string
  onPrefixChange: (value: string) => void
  /** 仓库地址：提交与推送的远程落点，弹框内回显。 */
  repoUrl?: string
  /** 普通推送已因远端历史分叉被拒绝，可由用户显式改名或删除远端当前分支。 */
  branchConflict?: boolean
  /** 当前应用内全部已有本地分支名，用于冲突时改名查重。 */
  localBranchNames?: string[]
  /** 当前分支尚未成功发布且未被派生，允许在冲突提示里直接重命名当前分支。 */
  canRenameBranch?: boolean
  /** 远端分支删除或当前分支改名成功后解除冲突阻断，等待用户重新确认提交。 */
  onBranchConflictResolved: () => void
  onBranchRenamed?: (result: RepositoryBranchRenameResult) => void | Promise<void>
  generating: VersionGenerateState
  onCancel: () => void
  onGenerate: (effort?: VersionEffortDraft) => Promise<Error | undefined>
}

/** 提交推送弹框：先确认变更说明，确认后以三步进度（打包/提交/推送分支）推进。 */
export default function PublishBranchModal({
  workspaceRoot,
  isBuiltinDatabase,
  branchName,
  description,
  descriptionGenerating = false,
  onStopDescriptionGeneration,
  onDescriptionChange,
  prefix,
  onPrefixChange,
  repoUrl,
  branchConflict = false,
  localBranchNames = [],
  canRenameBranch = false,
  onBranchConflictResolved,
  onBranchRenamed,
  generating,
  onCancel,
  onGenerate
}: PublishModalProps): JSX.Element {
  const [deletingRemoteBranch, setDeletingRemoteBranch] = useState(false)
  const [draft, setDraft] = useState<VersionEffortDraft>({ studioPersonDays: '', baselinePersonDays: '' })
  const [fieldErrors, setFieldErrors] = useState<VersionEffortErrors>({})
  const [submitError, setSubmitError] = useState('')
  const effortSection = useRef<HTMLDivElement>(null)

  // 等错误提示挂载后再滚动，避免小窗口里的提示藏在滚动区域下方。
  useEffect(() => {
    if (Object.values(fieldErrors).some(Boolean) || submitError) {
      effortSection.current?.scrollIntoView({ block: 'nearest' })
    }
  }, [fieldErrors, submitError])

  /** 更新本地草稿，只清除正在修改的字段提示。 */
  const handleEffortChange = (value: VersionEffortDraft, field: keyof VersionEffortDraft): void => {
    setDraft(value)
    if (fieldErrors[field]) setFieldErrors((errors) => ({ ...errors, [field]: undefined }))
  }

  /** 提交时由后端判断是否首次发布，失败时保留弹窗和草稿。 */
  const handleSubmit = async (): Promise<void> => {
    if (!canSubmit) return
    setFieldErrors({})
    setSubmitError('')
    const hasEffort = draft.studioPersonDays || draft.baselinePersonDays || draft.baselineMethod
    const error = await onGenerate(hasEffort ? draft : undefined)
    if (!error) return
    if (error instanceof VersionPublishActionError) {
      if (error.branchConflict) return
      if (error.effortDraft) setDraft(error.effortDraft)
      if (error.effortErrors) {
        setFieldErrors(error.effortErrors)
        return
      }
    }
    setSubmitError(error.message)
  }

  /** 删除远端当前分支并保留本地提交；成功后只解除阻断，不自动重新推送。 */
  const handleDeleteRemoteBranch = async (): Promise<void> => {
    if (!repoUrl || deletingRemoteBranch) return
    setDeletingRemoteBranch(true)
    try {
      await deleteRepositoryBranch({ repoUrl, branchName })
      onBranchConflictResolved()
      message.success({ content: '远端分支已删除，本地分支和提交仍保留，请重新点击确认提交。', duration: 4 })
    } catch (error) {
      message.error(error instanceof Error ? error.message : '删除远端分支失败，请重试。')
    } finally {
      setDeletingRemoteBranch(false)
    }
  }

  /** 对不可恢复的远端删除进行二次确认，明确影响范围。 */
  const confirmDeleteRemoteBranch = (): void => {
    Modal.confirm({
      title: `确认删除远端分支 ${branchName}？`,
      content: '远端该分支及其独有提交将被删除，其他协作者推送的改动也可能丢失。本地分支和本地提交不会删除；删除成功后需重新点击确认提交。',
      okText: '确认删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: handleDeleteRemoteBranch
    })
  }

  // 未配置仓库地址时不允许提交：后端 VersionPublishRequest.repoUrl 是 min_length=1 的必填字段，
  // 直接放行只会让 Pydantic 抛 string_too_short，对用户没有指导意义。这里在弹窗内直接阻断，
  // 并提供「去设置」入口跳转到左侧菜单的设置面板。
  const repoUrlMissing = !repoUrl
  // 前缀与描述必填其一：前缀通常带看板编号是必填项，描述可以稍短，但完全空就不让提。
  // 通常提交规范要求看板编号 + 描述齐全，这里用「前缀非空 AND 描述非空」做强校验。
  //
  // `descriptionGenerating` 时禁止直接提交，避免模型晚返回后改变用户刚确认的说明。
  // 用户可以停止生成、手动填写后再提交，不必等待模型结束。
  const canSubmit =
    !generating &&
    !deletingRemoteBranch &&
    !descriptionGenerating &&
    !repoUrlMissing &&
    !branchConflict &&
    !!prefix.trim() &&
    !!description.trim()
  // 只有提交推送或删除远端分支不允许关闭；说明生成会随弹窗关闭一起中断。
  const blockClose = !!generating || deletingRemoteBranch
  return (
    <Modal
      centered
      className={cx(
        'workbench-publish-modal',
        'is-generate',
        'has-version-effort',
        isBuiltinDatabase && 'has-database-delivery'
      )}
      closable={!blockClose}
      footer={null}
      keyboard={!blockClose}
      maskClosable={!blockClose}
      onCancel={() => {
        if (!blockClose) onCancel()
      }}
      open
      width={isBuiltinDatabase ? 680 : 460}
    >
      <div className={cx('workbench-publish-modal-inner')}>
        <header className={cx('workbench-publish-modal-header')}>
          <span className={cx('workbench-publish-modal-icon')} aria-hidden="true">
            <CloudUploadOutlined />
          </span>
          <span className={cx('workbench-publish-modal-title')}>
            <strong>提交并推送</strong>
            <small>提交本次改动 · 推送到版本 {branchName}</small>
          </span>
        </header>
        <div className={cx('workbench-publish-modal-body')}>
          {repoUrl ? (
            <div className={cx('workbench-generate-repo')} title={repoUrl}>
              <CloudUploadOutlined aria-hidden="true" />
              <span className={cx('workbench-generate-repo-url')}>{repoUrl}</span>
            </div>
          ) : (
            <Alert
              className={cx('workbench-generate-repo-missing')}
              type="warning"
              showIcon
              message="未配置仓库地址"
              description={
                <span>
                  提交并推送需要目标仓库地址。需先配置<strong>码云地址</strong>后再回来提交。
                </span>
              }
              action={
                <button
                  className={cx('workbench-publish-modal-settings-btn')}
                  type="button"
                  onClick={() => {
                    dispatchOpenSettings()
                    onCancel()
                  }}
                >
                  <SettingOutlined aria-hidden="true" /> 去设置
                </button>
              }
            />
          )}
          {branchConflict && !generating ? (
            <PublishBranchConflictCard
              workspaceRoot={workspaceRoot}
              repoUrl={repoUrl}
              branchName={branchName}
              localBranchNames={localBranchNames}
              canRenameBranch={canRenameBranch}
              deletingRemoteBranch={deletingRemoteBranch}
              onDeleteRemoteBranch={confirmDeleteRemoteBranch}
              onBranchRenamed={async (result) => {
                onBranchConflictResolved()
                await onBranchRenamed?.(result)
              }}
            />
          ) : null}
          {generating ? (
            <div className={cx('workbench-generate-progress')}>
              <Progress
                percent={Math.round(((generating.stepIndex + 1) / 3) * 100)}
                showInfo={false}
                strokeColor={{ from: '#6b3cf0', to: '#3f6cf5' }}
              />
              <Steps current={generating.stepIndex} direction="vertical" size="small">
                <Steps.Step title="打包本次改动" description="页面 / 接口 / 数据源 / 配置" />
                <Steps.Step title="创建提交" description="写入本地仓库" />
                <Steps.Step title={`推送到版本 ${branchName}`} description="同步到远端仓库" />
              </Steps>
            </div>
          ) : (
            <>
              <div className={cx('workbench-generate-reminder')}>
                <p className={cx('workbench-generate-reminder-title')}>提交并推送将执行以下操作:</p>
                <ul>
                  <li>
                    打包本次
                    <span className={cx('workbench-generate-emphasis')}>全部改动</span>
                    (页面 / 接口 / 数据源 / 配置)
                  </li>
                  <li>
                    提交到本地仓库并推送到版本{' '}
                    <span className={cx('workbench-generate-emphasis')}>{branchName}</span>
                  </li>
                  <li>
                    版本号对应远端仓库中的一个分支名，
                    <span className={cx('workbench-generate-emphasis')}>
                      每个版本各自占一个分支
                    </span>
                  </li>
                  <li>
                    推送后该版本
                    <span className={cx('workbench-generate-emphasis')}>仍可继续开发</span>
                    ，再次提交
                  </li>
                  <li>
                    下方填写的变更说明会作为本次的
                    <span className={cx('workbench-generate-emphasis')}>业务变更记录</span>
                    写入提交历史，后续可在该版本内追溯
                  </li>
                </ul>
              </div>
              {isBuiltinDatabase && (
                <DatabaseDeliveryPreview
                  key={branchName}
                  workspaceRoot={workspaceRoot}
                  branchName={branchName}
                />
              )}
              <div className={cx('workbench-generate-field')}>
                <label className={cx('workbench-generate-field-label')}>
                  <span className={cx('workbench-generate-required')}>*</span>
                  提交前缀
                  <span className={cx('workbench-generate-field-hint')}>
                    将拼在变更说明前面
                  </span>
                </label>
                <Input
                  value={prefix}
                  onChange={(e) => onPrefixChange(e.target.value)}
                  maxLength={80}
                  placeholder="例如：Z000000-0000 #comment chore:"
                />
              </div>
              <div className={cx('workbench-generate-field')}>
                <label className={cx('workbench-generate-field-label')}>
                  <span className={cx('workbench-generate-required')}>*</span>
                  变更说明
                  {/* 生成中给出进行时提示，但不禁用输入框：用户可以先写自己的。 */}
                  {descriptionGenerating ? (
                    <span className={cx('workbench-generate-field-hint')}>
                      <LoadingOutlined aria-hidden="true" /> 正在根据本次改动生成…
                      <button
                        aria-label="停止生成变更说明"
                        className={cx('workbench-generate-stop')}
                        type="button"
                        onClick={onStopDescriptionGeneration}
                      >
                        停止生成
                      </button>
                    </span>
                  ) : null}
                </label>
                <Input.TextArea
                  value={description}
                  onChange={(e) => onDescriptionChange(e.target.value)}
                  rows={3}
                  maxLength={200}
                  showCount
                  placeholder="请简要描述本次的主要变更内容，例如：新增问卷填报与提交功能"
                />
              </div>
            </>
          )}
          <div ref={effortSection}>
            <PublishEffortFields
              draft={draft}
              disabled={!!generating}
              errors={fieldErrors}
              onChange={handleEffortChange}
            />
            {submitError && <p className={cx('publish-effort-error')} role="alert">{submitError}</p>}
          </div>
        </div>
        <footer className={cx('workbench-publish-modal-footer')}>
          <button
            className={cx('workbench-publish-modal-cancel')}
            type="button"
            disabled={blockClose}
            onClick={onCancel}
          >
            取消
          </button>
          <button
            className={cx('workbench-publish-modal-confirm')}
            type="button"
            disabled={!canSubmit}
            onClick={() => void handleSubmit()}
          >
            {generating ? '提交中…' : '确认提交'}
          </button>
        </footer>
      </div>
    </Modal>
  )
}
