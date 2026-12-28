import {
  ApiOutlined,
  AppstoreOutlined,
  LockOutlined,
  SaveOutlined,
  SettingOutlined,
  CloseOutlined
} from '@ant-design/icons'
import { Alert, Anchor, Button, Form, Typography, message } from 'antd'
import type { FormInstance } from 'antd'
import type { ReactElement } from 'react'
import { useMemo, useState } from 'react'
import { type ApplicationConfig, type ApplicationDraft } from '../../typings'
import type { WorkbenchPhase } from '../../workbenchPhase'
import { cx } from '../../utils'
import ApplicationForm from '../Welcome/ApplicationForm'
import { saveApplication } from '../Welcome/applicationService'
import { useBranchNameValidation } from '../../hooks/useBranchNameValidation'
import { useConfigSubmitting, type ConfigChanges, type ConfigOperation } from '../../service/applicationConfigOperation'
import { loadWorkspaceApplicationConfig } from '../../service/applicationStorage'
import {
  canRenameCurrentBranch,
  dispatchWorkspaceBranchRenamed,
  renameRepositoryBranch
} from '../../service/repositoryBranch'
import {
  applySettingsConfigChanges,
  configOperationFailureMessage,
  settingsApplicationForPersistence,
  settingsConfigChanges,
  settingsSaveNoticeMessages
} from './settingsConfigChanges'
import { createSettingsDraft } from './settingsDraft'
import '../Welcome/ApplicationFormModal.less'
import './SettingsPage.less'

const { Title } = Typography

type Props = {
  application: ApplicationConfig
  /** 作为抽屉展示时的关闭入口；不传则不渲染关闭按钮。 */
  onClose?: () => void
  /** 点击纯前端后端接口域中的“+ 添加接口域”时切换到左侧外部 API 面板。 */
  onOpenExternalApis?: () => void
  /** 当前工作台阶段；设计/计划阶段隐藏技术配置，统一归口至技术配置步骤。 */
  phase?: WorkbenchPhase
}

type SettingsFormValues = ApplicationDraft
type SettingsFormPatch = Parameters<FormInstance<SettingsFormValues>['setFieldsValue']>[0]

/** 组织并保存应用级基础能力与环境配置；未发布当前分支支持原地编辑并在保存时同步重命名。 */
export default function SettingsPage({ application, onClose, onOpenExternalApis, phase = 'development' }: Props): ReactElement {
  const [form] = Form.useForm<SettingsFormValues>()
  const [saving, setSaving] = useState(false)
  const [saveNotices, setSaveNotices] = useState<string[]>([])
  const submitting = useConfigSubmitting(application.workspaceRoot)
  const branchRenamePermission = useMemo(() => canRenameCurrentBranch(application), [application])
  const currentBranchName = (application.branchName || '').trim()
  const otherLocalBranchNames = useMemo(
    () => (application.branches || []).map((item) => item.name).filter((name) => Boolean(name) && name !== currentBranchName),
    [application.branches, currentBranchName]
  )
  const watchedRepoUrl = Form.useWatch('repoUrl', form) ?? application.repoUrl ?? ''
  const watchedBranchName = Form.useWatch('branchName', form) ?? currentBranchName
  const trimmedWatchedRepo = watchedRepoUrl.trim()
  const trimmedWatchedBranch = watchedBranchName.trim()
  const repoChanged = Boolean(trimmedWatchedRepo) && trimmedWatchedRepo !== (application.repoUrl || '').trim()
  const branchChanged =
    branchRenamePermission.allowed && Boolean(trimmedWatchedBranch) && trimmedWatchedBranch !== currentBranchName
  // 只要用户修改了分支名，或为未发布分支新填写/更换了仓库地址，就立刻校验远端同名分支冲突。
  const needsBranchValidation = branchChanged || (repoChanged && branchRenamePermission.allowed)
  const branchValidation = useBranchNameValidation({
    enabled: needsBranchValidation,
    repoUrl: watchedRepoUrl,
    branchName: watchedBranchName,
    localNames: otherLocalBranchNames,
    suggestionBase: currentBranchName || 'v1_0',
    includeBase: false
  })
  // 设计与计划阶段尚未定型或正在步骤 1 配置工程类型，隐藏技术配置避免双入口冲突。
  const isPlanningOrDesign = phase === 'product' || phase === 'planning'
  const isFrontendOnly = application.engineering?.type === 'frontend'
  const showBackendCapabilities = !isPlanningOrDesign && !isFrontendOnly
  const showFrontendProxy = !isPlanningOrDesign && isFrontendOnly
  const showTechnicalConfig = !isPlanningOrDesign

  const settingsDraft = useMemo(() => createSettingsDraft(application), [application])

  // 通过统一配置动作保存表单，并用最新磁盘值刷新设置。
  const handleSave = async (): Promise<void> => {
    let submittedChanges: ConfigChanges = {}
    try {
      const values = await form.validateFields()
      setSaving(true)
      setSaveNotices([])
      const nextRepoUrl = values.repoUrl.trim()
      const nextBranchName = (values.branchName ?? currentBranchName).trim()
      const shouldRenameBranch =
        branchRenamePermission.allowed && Boolean(nextBranchName) && nextBranchName !== currentBranchName
      const shouldValidateRemoteBranch =
        shouldRenameBranch ||
        (branchRenamePermission.allowed && Boolean(nextRepoUrl) && nextRepoUrl !== (application.repoUrl || '').trim())
      if (shouldValidateRemoteBranch) {
        // 换仓库或改分支名时先复检远端是否已有同名分支，防止保存后推送才撞车。
        const valid = await branchValidation.validate()
        if (!valid) {
          message.error(branchValidation.error || '当前分支名在目标仓库不可用，请先修改分支名或检查仓库地址后重试。')
          return
        }
      }
      const nextBackendSourceId = values.engineering?.backendSourceId?.trim() ?? application.engineering?.backendSourceId ?? ''
      // environment 不在表单里：环境变量板块已下线，但已有数据要原样保留——
      // 老工作区可能存了用户的环境变量，保存设置不该把它们清掉。
      const updatedApplication: ApplicationConfig = {
        ...application,
        appName: values.appName,
        appIcon: values.appIcon,
        repoUrl: nextRepoUrl,
        theme: values.theme,
        ...(showFrontendProxy
          ? {
              engineering: {
                type: 'frontend',
                backendSourceId: nextBackendSourceId,
                backendUrl: application.engineering?.backendUrl ?? ''
              }
            }
          : {}),
        auth: showBackendCapabilities ? values.auth : application.auth,
        authorization: showBackendCapabilities ? values.authorization : application.authorization,
        menus: application.menus
      }
      const changeOptions = {
        includeBackendCapabilities: showBackendCapabilities,
        includeFrontendProxy: showFrontendProxy
      }
      submittedChanges = settingsConfigChanges(application, updatedApplication, false, changeOptions)
      let persistedApplication = updatedApplication
      const applied: ConfigOperation | undefined = await applySettingsConfigChanges(application, updatedApplication, undefined, async () => {
        const disk = await loadWorkspaceApplicationConfig(application.workspaceRoot)
        persistedApplication = await saveApplication(settingsApplicationForPersistence(application, updatedApplication, disk), { settingsOnly: true })
      }, changeOptions)
      let renameNotice = ''
      if (shouldRenameBranch) {
        const renamed = await renameRepositoryBranch({
          workspaceRoot: application.workspaceRoot,
          branchName: nextBranchName
        })
        dispatchWorkspaceBranchRenamed({
          workspaceRoot: application.workspaceRoot,
          previousBranchName: renamed.previousBranchName || currentBranchName,
          branchName: renamed.branchName
        })
        const diskAfterRename = await loadWorkspaceApplicationConfig(application.workspaceRoot)
        persistedApplication = await saveApplication(
          settingsApplicationForPersistence(application, { ...persistedApplication, branchName: renamed.branchName }, diskAfterRename),
          { settingsOnly: true }
        )
        renameNotice = renamed.message
      }
      // 保存成功后以最新磁盘配置刷新表单，避免再次保存时复用提交前的开关、分支名或 revision。
      form.setFieldsValue(createSettingsDraft(persistedApplication) as SettingsFormPatch)
      // 轻量成功反馈：固定 3 秒自动消失的 message，不再用 Modal 打断操作。
      message.success({ content: '保存成功', duration: 3 })
      const notices = settingsSaveNoticeMessages(applied)
      // 工程更新提醒留在当前设置页，避免额外成功弹框打断编辑。
      const effectNotices = [
        ...(renameNotice ? [renameNotice] : []),
        ...notices.filter((notice) => notice !== '应用配置已保存。')
      ]
      setSaveNotices(effectNotices)
    } catch (error) {
      // antd validateFields 校验失败时返回 { errorFields, values }，非 Error 实例
      // errorFields 按字段注册顺序排列（静态字段先于 Form.List 动态字段），
      // 需要按 DOM 视觉位置（从上到下）找出第一个可见的错误
      if (
        typeof error === 'object' &&
        error !== null &&
        'errorFields' in error &&
        Array.isArray(error.errorFields) &&
        error.errorFields.length > 0
      ) {
        // 扫描所有带 .ant-form-item-has-error 的 DOM 元素，按 Y 坐标排序
        const errorNodes = document.querySelectorAll('.ant-form-item-has-error')
        const byPosition = Array.from(errorNodes)
          .map((el) => ({ el, top: el.getBoundingClientRect().top }))
          .filter(({ top }) => top > 0) // 过滤 hidden 面板中的元素（top≈0）
          .sort((a, b) => a.top - b.top)

        const firstVisible = byPosition[0]?.el
        if (firstVisible) {
          const errorText = firstVisible.querySelector('.ant-form-item-explain-error')?.textContent
          if (errorText) {
            message.error(errorText)
          }
          firstVisible.scrollIntoView({ behavior: 'smooth', block: 'center' })
        } else {
          // 回退：无可视错误元素时用 errorFields[0]
          const firstErr = error.errorFields[0]?.errors?.[0]
          if (firstErr) message.error(firstErr)
        }
      } else if (error instanceof Error) {
        message.error(configOperationFailureMessage(error, submittedChanges))
      }
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className={cx('settings-page')}>
      <header className={cx('settings-page-header')}>
        <div className={cx('settings-page-title-line')}>
          <SettingOutlined className={cx('settings-page-title-icon')} />
          <Title level={4} style={{ margin: 0 }}>
            应用设置
          </Title>
        </div>
        <div className={cx('settings-page-header-right')}>
          <Button
            className={cx('settings-save-btn')}
            icon={<SaveOutlined />}
            loading={saving}
            disabled={submitting}
            onClick={handleSave}
          >
            保存设置
          </Button>
          {onClose ? (
            <Button
              aria-label="关闭应用设置"
              icon={<CloseOutlined />}
              onClick={onClose}
              title="关闭应用设置"
              type="text"
            />
          ) : null}
        </div>
      </header>

      <div className={cx('settings-page-body')}>
        <aside className={cx('settings-page-anchor')}>
          <Anchor
            affix={false}
            getCurrentAnchor={(active) => active || '#settings-basic'}
            onClick={(e, link) => {
              e.preventDefault()
              const el = document.querySelector(link.href)
              if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
            }}
          >
            <Anchor.Link
              href="#settings-basic"
              title={
                <span className={cx('settings-anchor-item')}>
                  <AppstoreOutlined />
                  <span>基础信息</span>
                </span>
              }
            />
            {showTechnicalConfig ? (
              <Anchor.Link
                href="#settings-technical"
                title={
                  <span className={cx('settings-anchor-item')}>
                    <ApiOutlined />
                    <span>技术配置</span>
                  </span>
                }
              />
            ) : null}
            {showBackendCapabilities ? (
              <Anchor.Link
                href="#settings-auth"
                title={
                  <span className={cx('settings-anchor-item')}>
                    <LockOutlined />
                    <span>认证</span>
                  </span>
                }
              />
            ) : null}
          </Anchor>
        </aside>
        <div className={cx('settings-page-scroll')}>
          {saveNotices.length > 0 ? (
            <Alert
              className={cx('settings-save-notices')}
              message="工程配置更新提醒"
              description={<ul>{saveNotices.map((notice) => <li key={notice}>{notice}</li>)}</ul>}
              showIcon
              type="info"
            />
          ) : null}
          <ApplicationForm
            form={form}
            initialValues={settingsDraft}
            lockedCapabilities={{
              login: application.auth.enable,
              authorization: application.authorization.enabled
            }}
            mode="settings"
            onOpenExternalApis={onOpenExternalApis}
            branchRename={{
              allowed: branchRenamePermission.allowed,
              reason: branchRenamePermission.reason
            }}
            branchValidation={needsBranchValidation ? branchValidation : undefined}
            disabled={saving || submitting}
            showBackendCapabilities={showBackendCapabilities}
            showFrontendProxy={showFrontendProxy}
            showTechnicalConfig={showTechnicalConfig}
            workspaceRoot={application.workspaceRoot}
          >
            {isPlanningOrDesign ? (
              <Alert
                className={cx('settings-save-notices')}
                description="工程类型、页面根路由、数据库类型、一号通登录、权限控制及纯前端后端接口域请在「计划阶段 → 技术配置」中统一设置；进入开发阶段后可在此查看或按工程类型调整。"
                message="工程类型与技术配置将在计划阶段完成"
                showIcon
                type="info"
              />
            ) : null}
          </ApplicationForm>
        </div>
      </div>
    </div>
  )
}
