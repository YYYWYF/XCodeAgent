import {
  AppstoreOutlined,
  DatabaseOutlined,
  FolderOpenOutlined,
  GithubOutlined,
  MenuOutlined
} from '@ant-design/icons'
import { Button, Form, Input, Radio, Tooltip, Typography } from 'antd'
import type { FormInstance } from 'antd'
import type { ReactElement, ReactNode } from 'react'
import type { ApplicationDraft } from '../../typings'
import RequirementDescriptionEditor from '../RequirementDescriptionEditor'
import type { BranchNameValidation } from '../../hooks/useBranchNameValidation'
import BranchNameFeedback from '../BranchNameFeedback'
import { validateBranchName, validateRepoUrl } from '../../service/repositoryBranch'
import { cx } from '../../utils'
import {
  defaultRepoUrl,
  initialApplicationDraft,
  terminalLabels
} from './constants'
import { TabHintInput } from './components/TabHintInput'
import DatasourceConfigFields from './DatasourceConfigFields'
import ApplicationConfigEditor from './ApplicationConfigEditor'
import RequirementMaterialInputs from '../RequirementDescriptionEditor/MaterialInputs'

const { Text } = Typography

type ApplicationFormPatch = Parameters<FormInstance<ApplicationDraft>['setFieldsValue']>[0]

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

/** 渲染应用创建配置与项目目录提示。 */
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
  children
}: Props): ReactElement {
  const isSettingsMode = mode === 'settings'
  // 只读字段没有注册为 Form.Item 时，直接回退到 application.json 对应的初始配置。
  const persistedValues = initialValues ?? initialApplicationDraft
  const menusEnabled = Form.useWatch(['menus', 'enable'], form) ?? true
  const authEnabled = Form.useWatch(['auth', 'enable'], form) ?? persistedValues.auth.enable
  const authorizationEnabled = Form.useWatch(['authorization', 'enabled'], form) ?? persistedValues.authorization.enabled
  const projectPath = Form.useWatch('projectPath', form) ?? persistedValues.projectPath
  const terminal = Form.useWatch('terminal', form) ?? persistedValues.terminal
  const branchName = Form.useWatch('branchName', form) ?? persistedValues.branchName
  const branchNameInvalid = Boolean(validateBranchName(branchName))
  const rootPath = Form.useWatch(['menus', 'rootPath'], form) ?? persistedValues.menus.rootPath
  const requirementFiles = Form.useWatch('requirementFiles', form) ?? []
  const requirementDescription = Form.useWatch('senario', form) ?? ''
  const recognitionContext = `用户补充需求：${requirementDescription}\n权限控制：${authorizationEnabled ? '启用' : '不启用'}`

  /** Ant Design 的递归补丁类型不接受外部 JSON unknown；这里仍按完整草稿字段限制调用方。 */
  const updateDraftFields = (values: Partial<ApplicationDraft>): void => {
    form.setFieldsValue(values as ApplicationFormPatch)
  }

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
              : '请输入一个新的项目目录，或选择一个空目录；已有 DevAgent Studio 应用目录不能复用。'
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
        {!isSettingsMode && (
          <Form.Item
            className={cx('requirement-material-item')}
            label="需求材料"
            name="requirementImages"
            dependencies={['requirementFiles', 'requirementMaterialsMerged']}
            rules={[{
              /** 失败、待识别和未合并的材料都必须由用户显式处理，不能静默略过。 */
              validator: (_rule, images?: ApplicationDraft['requirementImages']) => {
                const files = form.getFieldValue('requirementFiles') as ApplicationDraft['requirementFiles'] ?? []
                if (images?.some((image) => image.status !== 'recognized' || !image.evidence) ||
                    files.some((file) => file.status !== 'recognized' || !file.evidence?.entries.length)) {
                  return Promise.reject(new Error('请等待材料识别完成，并重试或移除失败材料。'))
                }
                if ((images?.length || files.length) && !form.getFieldValue('requirementMaterialsMerged')) {
                  return Promise.reject(new Error('请点击“合并到需求描述”，预览并应用合并结果后再创建。'))
                }
                return Promise.resolve()
              }
            }]}
          >
            <RequirementMaterialInputs
              disabled={disabled}
              files={requirementFiles}
              onFilesChange={(files) => updateDraftFields({ requirementFiles: files })}
              description={requirementDescription}
              recognitionContext={recognitionContext}
              onDescriptionChange={(senario) => updateDraftFields({ senario })}
              onMergedChange={(requirementMaterialsMerged) => updateDraftFields({ requirementMaterialsMerged })}
            />
          </Form.Item>
        )}
        <Form.Item
          className={cx('application-form-scenario')}
          label="应用需求描述"
          name="senario"
          rules={isSettingsMode ? undefined : [{
            /** 材料最终也必须合并成文字需求，不能只凭附件绕过需求确认。 */
            validator: (_rule, value?: string) => value?.trim() || form.getFieldValue('requirementImages')?.length ||
              form.getFieldValue('requirementFiles')?.length
              ? Promise.resolve() : Promise.reject(new Error('请输入应用需求描述，或添加需求材料。'))
          }]}
          dependencies={isSettingsMode ? undefined : ['requirementImages', 'requirementFiles']}
        >
          <RequirementDescriptionEditor readOnly={isSettingsMode} rows={18} />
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
          extra={isSettingsMode ? '当前版本固定对应此分支，此处不允许修改。' : undefined}
          label="版本号（对应码云仓库中的分支名）"
        >
          {isSettingsMode ? (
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

      <section
        id={isSettingsMode ? 'settings-menu' : undefined}
        className={cx('application-form-section', 'application-form-section--full')}
      >
        <SectionTitle className="application-form-section-title--with-content" icon={<MenuOutlined />}>
          菜单根路由
        </SectionTitle>
        <div className={cx('application-form-section-description')}>
          用于确定应用菜单页面的统一访问路径前缀。
        </div>
        <Form.Item>
          {isSettingsMode ? (
            <Text className={cx('application-form-readonly-value')}>{rootPath || '—'}</Text>
          ) : (
            <Form.Item
              name={['menus', 'rootPath']}
              noStyle
              rules={[
                { required: true, message: '请输入页面根路由' },
                {
                  validator: (_rule, value: string) => {
                    if ((menusEnabled || authEnabled) && value === '/') {
                      return Promise.reject(new Error('启用默认菜单或认证时，根路由不能为 /'))
                    }
                    return Promise.resolve()
                  }
                }
              ]}
            >
              <TabHintInput
                aria-label="页面根路由"
                form={form}
                fieldName={['menus', 'rootPath']}
                placeholder="请输入页面根路由"
              />
            </Form.Item>
          )}
        </Form.Item>
      </section>

      <ApplicationConfigEditor form={form} mode={mode} visiblePaths={['theme.primaryColor']} />

      {isSettingsMode ? <DatasourceConfigFields datasource={persistedValues.datasource} /> : (
        <section className={cx('application-form-section', 'application-form-section--full')}>
          <SectionTitle icon={<DatabaseOutlined />}>模拟数据库</SectionTitle>
          <Form.Item
            label="是否使用模拟数据库"
            name={['datasource', 'db', 'useBuiltin']}
            extra="选择不使用时，可在创建应用后通过工具栏的「数据源」添加连接。"
          >
            <Radio.Group buttonStyle="solid">
              <Radio.Button value={false}>不使用</Radio.Button>
              <Radio.Button value={true}>使用</Radio.Button>
            </Radio.Group>
          </Form.Item>
        </section>
      )}

      <ApplicationConfigEditor
        form={form}
        lockedCapabilities={lockedCapabilities}
        administratorBaseline={mode !== 'create' && persistedValues.authorization.enabled ? persistedValues.authorization.initialAdministratorSubjects : []}
        mode={mode}
        visiblePaths={[
          'auth.enable', 'auth.yht.clientId', 'auth.yht.privateKey', 'auth.yht.publicKey',
          'auth.yht.centerPublicKey', 'auth.yht.centerUri', 'auth.yht.authorizeUri', 'auth.yht.redirectUri',
          'auth.yht.endUrl', 'auth.yht.logoutShareJs', 'authorization.enabled',
          'authorization.initialAdministratorSubjects', 'authorization.api.baseUrl', 'authorization.api.viewId'
        ]}
      />

      {children}

    </Form>
  )
}
