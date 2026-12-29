import {
  ApiOutlined,
  AppstoreOutlined,
  FolderOpenOutlined,
  GithubOutlined
} from '@ant-design/icons'
import { Button, Form, Input, Radio, Tooltip, Typography } from 'antd'
import type { FormInstance } from 'antd'
import { useState, type ReactElement, type ReactNode } from 'react'
import type { ApplicationDraft, ExternalApiDataSource } from '../../typings'
import RequirementDescriptionEditor from '../RequirementDescriptionEditor'
import type { BranchNameValidation } from '../../hooks/useBranchNameValidation'
import BranchNameFeedback from '../BranchNameFeedback'
import { validateBranchName, validateRepoUrl } from '../../service/repositoryBranch'
import { MAX_REQUIREMENT_DESCRIPTION_LENGTH } from '../../constants/applicationRequirements'
import { cx } from '../../utils'
import {
  defaultRepoUrl,
  initialApplicationDraft,
  terminalLabels
} from './constants'
import DatasourceConfigFields from './DatasourceConfigFields'
import ApplicationConfigEditor from './ApplicationConfigEditor'
import RuniuConfigFields from './RuniuConfigFields'
import ApplicationRequirementMaterialsFields, {
  validateRequirementMaterialsError
} from './ApplicationRequirementMaterialsFields'
import FrontendBackendDomainSelect, { isValidFrontendProxyUrl } from './FrontendBackendDomainSelect'

const { Text } = Typography

type Props = {
  form: FormInstance<ApplicationDraft>
  branchValidation?: BranchNameValidation
  onBranchNameEdited?: () => void
  disabled?: boolean
  /** 设置页复用新建表单时，项目目录等创建期字段仅展示。 */
  mode?: 'create' | 'settings'
  /** 设置页传入已持久化配置转换出的初始草稿。 */
  initialValues?: ApplicationDraft
  /** 设置页传入已经落盘并注入工程的能力，用于禁止关闭。 */
  lockedCapabilities?: { login?: boolean; authorization?: boolean }
  /** 设置页是否展示技术配置区块（工程类型、页面根路由及按模式区分的代理/后端能力）。 */
  showTechnicalConfig?: boolean
  /** 设置页是否展示数据库、登录与权限等后端能力配置（默认展示以兼容旧调用）。 */
  showBackendCapabilities?: boolean
  /** 设置页是否展示纯前端工程代理（后端接口域）配置。 */
  showFrontendProxy?: boolean
  /** 当前工作区根目录，用于设置页加载外部 API 接口域列表。 */
  workspaceRoot?: string
  /** 点击“+ 添加接口域”或“维护接口域”时打开左侧外部 API 抽屉。 */
  onOpenExternalApis?: () => void
  /** 设置页当前分支是否允许在输入框直接改名；不传或 allowed=false 时保持只读展示。 */
  branchRename?: {
    allowed: boolean
    reason?: string
  }
  onSelectProjectParent?: () => void
  selectingParent?: boolean
  children?: ReactNode
}

/** 渲染应用创建表单的分组标题。 */
function SectionTitle({
  icon,
  children,
  className
}: {
  icon: ReactNode
  children: ReactNode
  className?: string
}): ReactElement {
  return (
    <div className={cx('application-form-section-title', className)}>
      <span className={cx('application-form-section-icon')}>{icon}</span>
      <span className={cx('application-form-section-text')}>{children}</span>
    </div>
  )
}

/** 渲染应用创建配置与设置页技术配置。 */
export default function ApplicationForm({
  form,
  branchValidation,
  onBranchNameEdited,
  disabled,
  onSelectProjectParent,
  selectingParent = false,
  mode = 'create',
  initialValues,
  lockedCapabilities,
  showTechnicalConfig,
  showBackendCapabilities = true,
  showFrontendProxy = false,
  workspaceRoot = '',
  onOpenExternalApis,
  branchRename,
  children
}: Props): ReactElement {
  const isSettingsMode = mode === 'settings'
  const renderTechnicalConfig = showTechnicalConfig ?? (isSettingsMode && (showFrontendProxy || showBackendCapabilities))
  // 只读字段没有注册为 Form.Item 时，直接回退到 application.json 对应的初始配置。
  const persistedValues = initialValues ?? initialApplicationDraft
  const [resolvedBackendDomain, setResolvedBackendDomain] = useState<ExternalApiDataSource | undefined>()
  const projectPath = Form.useWatch('projectPath', form) ?? persistedValues.projectPath
  const terminal = Form.useWatch('terminal', form) ?? persistedValues.terminal
  const branchName = Form.useWatch('branchName', form) ?? persistedValues.branchName
  const branchNameInvalid = Boolean(validateBranchName(branchName))
  const rootPath = Form.useWatch(['menus', 'rootPath'], form) ?? persistedValues.menus.rootPath
  const watchedBackendSourceId = Form.useWatch(['engineering', 'backendSourceId'], form)
  const previewBackendUrl =
    resolvedBackendDomain && resolvedBackendDomain.id === (watchedBackendSourceId ?? persistedValues.engineering?.backendSourceId)
      ? resolvedBackendDomain.baseUrl
      : persistedValues.engineering?.backendUrl || ''

  return (
    <Form
      className={cx('application-form')}
      form={form}
      disabled={disabled}
      initialValues={initialValues ?? initialApplicationDraft}
      layout="vertical"
    >
      <section
        id={isSettingsMode ? 'settings-project' : undefined}
        className={cx('application-form-section', 'application-form-section--full')}
      >
        <SectionTitle className="application-form-section-title--with-content" icon={<FolderOpenOutlined />}>
          项目目录
        </SectionTitle>
        <div className={cx('application-form-section-description')}>
          在创建应用时选择，保存后无法修改。
        </div>
        <Form.Item
          extra={
            isSettingsMode
              ? undefined
              : '请输入一个新的项目目录，或选择一个空目录；已有 DevAgent Studio 应用目录不能复用；项目目录与客户端安装目录不能位于同一目录下。'
          }
        >
          {isSettingsMode ? (
            <Text className={cx('application-form-readonly-value')}>{projectPath || '—'}</Text>
          ) : (
            <Input.Group compact>
              <Form.Item
                name="projectPath"
                noStyle
                rules={[{ required: true, message: '请选择项目创建位置' }]}
              >
                <Input aria-label="项目目录" style={{ width: 'calc(100% - 132px)' }} />
              </Form.Item>
              <Button
                icon={<FolderOpenOutlined />}
                loading={selectingParent}
                onClick={onSelectProjectParent}
                style={{ width: 132 }}
              >
                选择文件夹
              </Button>
            </Input.Group>
          )}
        </Form.Item>
      </section>

      <section
        id={isSettingsMode ? 'settings-basic' : undefined}
        className={cx('application-form-section', 'application-form-section--full')}
      >
        <SectionTitle icon={<AppstoreOutlined />}>基础信息</SectionTitle>
        <div className={cx('application-form-grid')}>
          <ApplicationConfigEditor form={form} mode={mode} visiblePaths={['appName']} />
          <Form.Item label="终端类型">
            {isSettingsMode ? (
              <Text className={cx('application-form-readonly-value')}>
                {terminalLabels[terminal] ?? terminal}
              </Text>
            ) : (
              <Form.Item name="terminal" noStyle>
                <Radio.Group>
                  {Object.entries(terminalLabels).map(([value, label]) => {
                    // 移动端尚未支持：禁用并以 tooltip 引导。注意 Radio.Button 的 disabled 会让
                    // antd 自动给按钮加 pointer-events: none，导致 Tooltip 直接挂上去时鼠标事件
                    // 透不过去 —— 必须在外层套一个 span 接收 hover。
                    const disabled = value === 'Mobile'
                    const button = (
                      <Radio.Button key={value} value={value} disabled={disabled}>
                        {label}
                      </Radio.Button>
                    )
                    return disabled ? (
                      <Tooltip
                        key={value}
                        title="建设中..."
                        placement="top"
                        overlayClassName={cx('application-form-terminal-tooltip')}
                      >
                        <span style={{ display: 'inline-block', cursor: 'not-allowed' }}>
                          {button}
                        </span>
                      </Tooltip>
                    ) : (
                      button
                    )
                  })}
                </Radio.Group>
              </Form.Item>
            )}
          </Form.Item>
        </div>
        <ApplicationConfigEditor form={form} mode={mode} visiblePaths={['appIcon']} />
        <Form.Item
          className={cx('application-form-scenario')}
          label="应用需求描述"
          name="senario"
          required={!isSettingsMode}
          rules={isSettingsMode ? undefined : [{
            /** 统一在可见需求项上展示材料未识别/未合并与需求描述必填/超长提示，避免错误仅落在隐藏字段上不可见。 */
            validator: (_rule, value?: string) => {
              const currentImages = (form.getFieldValue('requirementImages') as ApplicationDraft['requirementImages']) ?? []
              const currentFiles = (form.getFieldValue('requirementFiles') as ApplicationDraft['requirementFiles']) ?? []
              const merged = Boolean(form.getFieldValue('requirementMaterialsMerged'))
              const materialError = validateRequirementMaterialsError(currentImages, currentFiles, merged)
              if (materialError) return Promise.reject(new Error(materialError))
              if ((value?.length ?? 0) > MAX_REQUIREMENT_DESCRIPTION_LENGTH) {
                return Promise.reject(
                  new Error(`应用需求描述最多支持 ${MAX_REQUIREMENT_DESCRIPTION_LENGTH.toLocaleString('en-US')} 字，请精简后再创建。`)
                )
              }
              if (!value?.trim()) {
                return Promise.reject(new Error('请输入应用需求描述。'))
              }
              return Promise.resolve()
            }
          }]}
          dependencies={isSettingsMode ? undefined : ['requirementImages', 'requirementFiles', 'requirementMaterialsMerged']}
        >
          {isSettingsMode ? <RequirementDescriptionEditor readOnly rows={18} /> :
            <ApplicationRequirementMaterialsFields form={form} disabled={disabled} />}
        </Form.Item>
        <Form.Item
          label="码云地址"
          name="repoUrl"
          rules={[
            {
              validator: (_rule, value: string) => {
                const invalidReason = validateRepoUrl(value)
                return invalidReason ? Promise.reject(new Error(invalidReason)) : Promise.resolve()
              }
            }
          ]}
        >
          <Input aria-label="码云地址" prefix={<GithubOutlined />} placeholder={defaultRepoUrl} />
        </Form.Item>
        <Form.Item
          extra={
            isSettingsMode
              ? branchRename?.allowed
                ? '当前分支尚未推送发布，可直接修改后点击右上角「保存设置」同步更名；不会删除或覆盖远端已有分支。'
                : branchRename?.reason || '当前版本固定对应此分支，此处不允许修改。'
              : undefined
          }
          label="版本号（对应码云仓库中的分支名）"
        >
          {isSettingsMode && !branchRename?.allowed ? (
            <Text className={cx('application-form-readonly-value')}>{branchName || '—'}</Text>
          ) : (
            <>
              <Form.Item
                name="branchName"
                noStyle
                rules={[
                  { required: true, whitespace: true, message: '请输入版本号' },
                  {
                    validator: (_rule, value: string) => {
                      // 空值只由 required 提示，避免两条规则同时生成相同错误。
                      if (!value?.trim()) return Promise.resolve()
                      const invalidReason = validateBranchName(value)
                      return invalidReason ? Promise.reject(new Error(invalidReason)) : Promise.resolve()
                    }
                  }
                ]}
              >
                <Input placeholder="v1_0" aria-label="分支名" status={branchValidation?.error ? 'error' : undefined} onChange={onBranchNameEdited} />
              </Form.Item>
              {/* 本地格式错误由字段规则展示，反馈区只保留远端冲突与查询状态。 */}
              {branchValidation && !branchNameInvalid ? (
                <BranchNameFeedback validation={branchValidation} branchName={branchName} onUseSuggestion={(name) => {
                  onBranchNameEdited?.()
                  form.setFieldsValue({ branchName: name })
                }} />
              ) : null}
            </>
          )}
        </Form.Item>
      </section>

      <ApplicationConfigEditor form={form} mode={mode} visiblePaths={['theme.primaryColor']} />

      {isSettingsMode && renderTechnicalConfig && (
        <section
          id="settings-technical"
          className={cx('application-form-section', 'application-form-section--full')}
        >
          <SectionTitle className="application-form-section-title--with-content" icon={<ApiOutlined />}>
            技术配置
          </SectionTitle>
          <div className={cx('settings-technical-inline-row')}>
            <span className={cx('settings-technical-field-label')}>工程类型</span>
            <Text className={cx('application-form-readonly-value')}>
              {showFrontendProxy ? '纯前端工程' : '前后端工程'}
            </Text>
          </div>
          <div className={cx('settings-technical-frontend-card')}>
            <div className={cx('settings-technical-card-title')}>前端配置</div>
            <div className={cx('settings-technical-inline-row')}>
              <span className={cx('settings-technical-field-label')}>页面根路由</span>
              <Text className={cx('application-form-readonly-value')}>{rootPath || '/page'}</Text>
            </div>
            {showFrontendProxy && (
              <>
                <Form.Item
                  className={cx('settings-technical-domain-item')}
                  label="后端接口域"
                  name={['engineering', 'backendSourceId']}
                  rules={[
                    { required: true, whitespace: true, message: '请选择后端接口域。' },
                    {
                      /** 校验所选接口域的域名地址格式是否满足纯前端代理要求。 */
                      validator: async (_rule, value: string) => {
                        if (!value?.trim()) return
                        if (
                          resolvedBackendDomain &&
                          resolvedBackendDomain.id === value &&
                          !isValidFrontendProxyUrl(resolvedBackendDomain.baseUrl)
                        ) {
                          throw new Error('所选外部 API 接口域的域名地址无效，请先在外部 API 中修正为 HTTP 或 HTTPS 地址。')
                        }
                      }
                    }
                  ]}
                >
                  <FrontendBackendDomainSelect
                    disabled={disabled}
                    onDomainResolved={setResolvedBackendDomain}
                    onOpenExternalApis={onOpenExternalApis}
                    workspaceRoot={workspaceRoot || projectPath || ''}
                  />
                </Form.Item>
                <div className={cx('settings-technical-inline-row')}>
                  <span className={cx('settings-technical-field-label')}>域名地址</span>
                  <Text className={cx('application-form-readonly-value')}>
                    {previewBackendUrl || '—'}
                  </Text>
                </div>
                <div className={cx('settings-technical-domain-hint')}>
                  保存后，前端会访问新域。请确认新域支持现有 API 契约。
                </div>
              </>
            )}
          </div>
        </section>
      )}

      {isSettingsMode && showBackendCapabilities && <>
        <DatasourceConfigFields datasource={persistedValues.datasource} />
        <ApplicationConfigEditor
          form={form}
          lockedCapabilities={lockedCapabilities}
          mode={mode}
          visiblePaths={[
            'auth.enable', 'auth.yht.clientId', 'auth.yht.privateKey', 'auth.yht.publicKey',
            'auth.yht.centerPublicKey', 'auth.yht.centerUri', 'auth.yht.authorizeUri', 'auth.yht.redirectUri',
            'auth.yht.endUrl', 'auth.yht.logoutShareJs'
          ]}
        />

        <RuniuConfigFields form={form} savedEnabled={persistedValues.runiu?.enabled === true} />
        <ApplicationConfigEditor
          form={form}
          lockedCapabilities={lockedCapabilities}
          administratorBaseline={persistedValues.authorization.initialAdministratorSubjects}
          mode={mode}
          visiblePaths={[
            'authorization.enabled',
            'authorization.initialAdministratorSubjects', 'authorization.api.baseUrl', 'authorization.api.viewId'
          ]}
        />

      </>}

      {children}

    </Form>
  )
}
