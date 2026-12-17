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
import { useConfigSubmitting, type ConfigChanges, type ConfigOperation } from '../../service/applicationConfigOperation'
import { loadWorkspaceApplicationConfig } from '../../service/applicationStorage'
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

/** 组织并保存应用级基础能力与环境配置；当前分支名只读。 */
export default function SettingsPage({ application, onClose, onOpenExternalApis, phase = 'development' }: Props): ReactElement {
  const [form] = Form.useForm<SettingsFormValues>()
  const [saving, setSaving] = useState(false)
  const [saveNotices, setSaveNotices] = useState<string[]>([])
  const submitting = useConfigSubmitting(application.workspaceRoot)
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
      // 保存成功后以最新磁盘配置刷新表单，避免再次保存时复用提交前的开关或 revision。
      form.setFieldsValue(createSettingsDraft(persistedApplication) as SettingsFormPatch)
      // 轻量成功反馈：固定 3 秒自动消失的 message，不再用 Modal 打断操作。
      message.success({ content: '保存成功', duration: 3 })
      const notices = settingsSaveNoticeMessages(applied)
      // 工程更新提醒留在当前设置页，避免额外成功弹框打断编辑。
      const effectNotices = notices.filter((notice) => notice !== '应用配置已保存。')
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
