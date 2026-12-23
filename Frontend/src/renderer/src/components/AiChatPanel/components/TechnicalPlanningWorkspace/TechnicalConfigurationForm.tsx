import { DatabaseOutlined } from '@ant-design/icons'
import { Alert, Button, Form, Input, Radio } from 'antd'
import type { FormInstance, RadioChangeEvent } from 'antd'
import { useState, type ReactElement } from 'react'
import { DatasourceEnum, type ApplicationDraft, type ExternalApiDataSource } from '../../../../typings'
import type { TechnicalConfigurationValues, TechnicalPlanningConfiguration } from '../../../../service/technicalPlanningConfiguration'
import { cx } from '../../../../utils'
import ApplicationConfigEditor from '../../../Welcome/ApplicationConfigEditor'
import { LOGIN_AUTHORIZATION_DEFAULTS } from '../../../Welcome/constants'
import FrontendBackendDomainSelect, { isValidFrontendProxyUrl } from '../../../Welcome/FrontendBackendDomainSelect'
import RuniuConfigFields from '../../../Welcome/RuniuConfigFields'

/** 组装补齐默认服务地址后的登录与权限初始值，供自动开启时复用。 */
function buildAutoEnabledAuthAndAuthorization(config: TechnicalPlanningConfiguration): Pick<
  ApplicationDraft, 'auth' | 'authorization'
> {
  return {
    auth: {
      enable: true,
      yht: {
        ...config.auth.yht,
        centerUri: config.auth.yht.centerUri || LOGIN_AUTHORIZATION_DEFAULTS.centerUri,
        authorizeUri: config.auth.yht.authorizeUri || LOGIN_AUTHORIZATION_DEFAULTS.authorizeUri,
        redirectUri: config.auth.yht.redirectUri || LOGIN_AUTHORIZATION_DEFAULTS.redirectUri,
        endUrl: config.auth.yht.endUrl || LOGIN_AUTHORIZATION_DEFAULTS.endUrl,
        logoutShareJs: config.auth.yht.logoutShareJs || LOGIN_AUTHORIZATION_DEFAULTS.logoutShareJs,
        privateKey: ''
      }
    },
    authorization: {
      ...config.authorization,
      enabled: true,
      api: {
        baseUrl: config.authorization.api?.baseUrl || LOGIN_AUTHORIZATION_DEFAULTS.baseUrl,
        viewId: config.authorization.api?.viewId || LOGIN_AUTHORIZATION_DEFAULTS.viewId
      }
    }
  }
}

/** 用已保存的脱敏配置初始化与新建应用共用的能力控件；前后端工程且需求含权限规则时自动开启登录与权限控制。 */
export function technicalConfigurationFormValues(config: TechnicalPlanningConfiguration): Pick<
  ApplicationDraft, 'engineering' | 'menus' | 'auth' | 'runiu' | 'authorization' | 'datasource'
> {
  const frontendOnly = config.engineering?.type === 'frontend'
  const autoEnableAuthorization =
    !frontendOnly && Boolean(config.requirementCapabilities?.authorizationRequired)
  const autoAuth = autoEnableAuthorization ? buildAutoEnabledAuthAndAuthorization(config) : undefined
  return {
    engineering: frontendOnly
      ? {
          type: 'frontend',
          backendSourceId: config.engineering?.backendSourceId,
          backendUrl: config.engineering?.backendUrl
        }
      : { type: '', backendSourceId: '', backendUrl: '' },
    menus: {
      enable: true,
      rootPath: config.menuRootPath || '/page'
    },
    auth: autoAuth ? autoAuth.auth : { ...config.auth, yht: { ...config.auth.yht, privateKey: '' } },
    runiu: config.runiu,
    authorization: autoAuth
      ? autoAuth.authorization
      : {
          ...config.authorization,
          api: {
            baseUrl: config.authorization.api?.baseUrl || LOGIN_AUTHORIZATION_DEFAULTS.baseUrl,
            viewId: config.authorization.api?.viewId || LOGIN_AUTHORIZATION_DEFAULTS.viewId
          }
        },
    datasource: { db: { useBuiltin: config.useBuiltin }, type: DatasourceEnum.DB }
  }
}

/** 仅按 engineering.type === 'frontend' 区分纯前端与默认前后端，只提交当前模式可用字段。 */
export function technicalConfigurationInput(values: ApplicationDraft): TechnicalConfigurationValues {
  const frontendOnly = values.engineering?.type === 'frontend'
  const loginEnabled = !frontendOnly && values.auth.enable
  const authorizationEnabled = !frontendOnly && values.authorization.enabled
  return {
    ...(frontendOnly ? { projectType: 'frontend' as const } : {}),
    backendSourceId: frontendOnly ? values.engineering?.backendSourceId?.trim() || '' : '',
    menuRootPath: values.menus?.rootPath?.trim() || '/page',
    useBuiltin: !frontendOnly && values.datasource.db?.useBuiltin === true,
    loginEnabled,
    runiuEnabled: !frontendOnly && values.runiu?.enabled === true,
    authorizationEnabled,
    ...(loginEnabled && { yht: values.auth.yht }),
    ...(authorizationEnabled && {
      administratorSubjects: values.authorization.initialAdministratorSubjects,
      authorizationApi: values.authorization.api
    })
  }
}

/** 校验页面根路由格式，与后端 validate_menu_root_path 规则保持一致。 */
function validateMenuRootPathValue(value: string, rejectRootSlash: boolean): string | undefined {
  const trimmed = (value || '').trim()
  if (!trimmed) return '请输入页面根路由。'
  if (trimmed.length > 128) return '页面根路由不能超过 128 个字符。'
  if (!trimmed.startsWith('/') || trimmed.includes('//') || /\s/u.test(trimmed)) {
    return '页面根路由必须以 / 开头，且不能包含空白字符或连续斜杠。'
  }
  const normalized = trimmed.length > 1 ? trimmed.replace(/\/+$/u, '') || '/' : '/'
  if (rejectRootSlash && normalized === '/') {
    return '启用默认菜单或认证时，页面根路由不能为 /。'
  }
  return undefined
}

/** 根据当前输入的根路由生成首页示例路径。 */
function formatHomePathPreview(rootPath?: string): string {
  const trimmed = (rootPath || '').trim()
  if (!trimmed || trimmed === '/') return '/home'
  const normalized = trimmed.replace(/\/+$/u, '')
  return `${normalized || ''}/home`
}

/** 展示工程类型单选卡片、前后端共用页面根路由、纯前端后端接口域下拉及双端后端能力。 */
export default function TechnicalConfigurationForm({
  config,
  form,
  busy,
  workspaceRoot,
  sourcesOpen,
  onOpenExternalApis,
  onFinish
}: {
  config: TechnicalPlanningConfiguration
  form: FormInstance<ApplicationDraft>
  busy: boolean
  workspaceRoot: string
  sourcesOpen?: boolean
  onOpenExternalApis?: () => void
  onFinish: () => void
}): ReactElement {
  // 仅判断 engineering.type === 'frontend'；用空字符串占位避免切回默认模式时回退到初始 config。
  const watchedType = Form.useWatch(['engineering', 'type'], form)
  const watchedRootPath = Form.useWatch(['menus', 'rootPath'], form)
  const watchedAuthEnabled = Form.useWatch(['auth', 'enable'], form)
  const frontendOnly = (watchedType ?? config.engineering?.type) === 'frontend'
  const databaseLocked = Boolean(config.lockedCapabilities.database)
  // 切为纯前端会隐式关闭模拟库，已绑定时同步禁用该入口。
  const backendRequired = databaseLocked && config.useBuiltin
  const [resolvedDomain, setResolvedDomain] = useState<ExternalApiDataSource | undefined>()
  const engineeringLocked = Boolean(
    config.lockedCapabilities.engineering ||
    config.lockedCapabilities.login ||
    config.lockedCapabilities.authorization
  )
  const requirementCapabilities = config.requirementCapabilities
  const authorizationRequired = Boolean(requirementCapabilities?.authorizationRequired)
  const pageRuleCount = requirementCapabilities?.pageRuleCount ?? 0
  const operationRuleCount = requirementCapabilities?.operationRuleCount ?? 0
  const homePathPreview = formatHomePathPreview(watchedRootPath ?? config.menuRootPath)

  /** 切回前后端工程时，若需求包含权限规则则自动开启一号通登录与权限控制并补齐默认地址。 */
  const handleEngineeringTypeChange = (event: RadioChangeEvent): void => {
    if (event.target.value === 'frontend' || !authorizationRequired) return
    const currentAuth = form.getFieldValue('auth') as ApplicationDraft['auth'] | undefined
    const currentAuthorization = form.getFieldValue('authorization') as ApplicationDraft['authorization'] | undefined
    const defaults = buildAutoEnabledAuthAndAuthorization(config)
    if (!currentAuth?.enable || !currentAuthorization?.enabled) {
      form.setFieldsValue({
        auth: {
          enable: true,
          yht: {
            ...defaults.auth.yht,
            ...(currentAuth?.yht ?? {}),
            centerUri: currentAuth?.yht?.centerUri || defaults.auth.yht.centerUri,
            authorizeUri: currentAuth?.yht?.authorizeUri || defaults.auth.yht.authorizeUri,
            redirectUri: currentAuth?.yht?.redirectUri || defaults.auth.yht.redirectUri,
            endUrl: currentAuth?.yht?.endUrl || defaults.auth.yht.endUrl,
            logoutShareJs: currentAuth?.yht?.logoutShareJs || defaults.auth.yht.logoutShareJs
          }
        },
        authorization: {
          ...defaults.authorization,
          ...(currentAuthorization ?? {}),
          enabled: true,
          api: {
            baseUrl: currentAuthorization?.api?.baseUrl || defaults.authorization.api?.baseUrl || LOGIN_AUTHORIZATION_DEFAULTS.baseUrl,
            viewId: currentAuthorization?.api?.viewId || defaults.authorization.api?.viewId || LOGIN_AUTHORIZATION_DEFAULTS.viewId
          }
        }
      })
    }
  }

  return (
    <Form
      form={form}
      name="technical-configuration"
      layout="vertical"
      disabled={busy}
      initialValues={technicalConfigurationFormValues(config)}
      onFinish={onFinish}
      className={cx('application-form', 'technical-configuration-form')}
    >
      <section className={cx('application-form-section', 'application-form-section--full')}>
        <div className={cx('technical-configuration-section-head')}>
          <span className={cx('technical-configuration-section-title')}>工程类型</span>
          <span className={cx('technical-configuration-section-hint')}>
            {backendRequired ? '模拟数据库依赖后端，不能切换为纯前端工程。' : engineeringLocked
              ? '已生成技术规划或进入后续迭代，工程类型与页面根路由已锁定，不可再修改。'
              : '确认后将初始化工程模板，工程类型不可更改。'}
          </span>
        </div>
        <Form.Item name={['engineering', 'type']} noStyle>
          <Radio.Group
            className={cx('technical-configuration-type-cards')}
            disabled={busy || engineeringLocked || backendRequired}
            onChange={handleEngineeringTypeChange}
          >
            <Radio
              className={cx(
                'technical-configuration-type-card',
                !frontendOnly && 'is-selected',
                engineeringLocked && 'is-locked'
              )}
              value=""
            >
              <span className={cx('technical-configuration-type-card-body')}>
                <strong>前后端工程</strong>
                <small>生成前端与后端，页面通过应用后端访问数据。</small>
              </span>
            </Radio>
            <Radio
              className={cx(
                'technical-configuration-type-card',
                frontendOnly && 'is-selected',
                engineeringLocked && 'is-locked'
              )}
              value="frontend"
            >
              <span className={cx('technical-configuration-type-card-body')}>
                <strong>纯前端工程</strong>
                <small>只生成前端，页面直接调用所选接口域的外部 API。</small>
              </span>
            </Radio>
          </Radio.Group>
        </Form.Item>
      </section>

      <section className={cx('application-form-section', 'application-form-section--full', 'technical-configuration-group')}>
        <div className={cx('technical-configuration-group-title')}>前端配置</div>
        <Form.Item
          className={cx('technical-configuration-inline-field')}
          extra={`所有页面路径的公共前缀。首页路径为 ${homePathPreview}`}
          label="页面根路由"
          name={['menus', 'rootPath']}
          rules={[
            {
              /** 校验根路由前缀格式及与菜单/认证的冲突。 */
              validator: async (_rule, value: string) => {
                const rejectRoot = true || (!frontendOnly && Boolean(watchedAuthEnabled))
                const error = validateMenuRootPathValue(value, rejectRoot)
                if (error) throw new Error(error)
              }
            }
          ]}
        >
          <Input
            aria-label="页面根路由"
            disabled={busy || engineeringLocked}
            maxLength={128}
            placeholder="/page"
          />
        </Form.Item>
        {frontendOnly && (
          <Form.Item
            className={cx('technical-configuration-inline-field')}
            extra={
              <span className={cx('technical-configuration-domain-extra')}>
                <span>页面通过所选域的地址直接调用外部 API。</span>
                {onOpenExternalApis && (
                  <Button
                    className={cx('technical-configuration-domain-link')}
                    disabled={busy}
                    onClick={onOpenExternalApis}
                    size="small"
                    type="link"
                  >
                    维护接口域
                  </Button>
                )}
              </span>
            }
            label="后端接口域"
            name={['engineering', 'backendSourceId']}
            required
            rules={[
              { required: true, whitespace: true, message: '请选择后端接口域。' },
              {
                /** 校验所选外部 API 接口域的 Base URL 是否满足前端代理地址格式要求。 */
                validator: async (_rule, value: string) => {
                  if (!value?.trim()) return
                  if (resolvedDomain && resolvedDomain.id === value && !isValidFrontendProxyUrl(resolvedDomain.baseUrl)) {
                    throw new Error('所选外部 API 接口域的域名地址无效，请先在外部 API 中修正为 HTTP 或 HTTPS 地址。')
                  }
                }
              }
            ]}
          >
            <FrontendBackendDomainSelect
              disabled={busy}
              onDomainResolved={setResolvedDomain}
              onOpenExternalApis={onOpenExternalApis}
              sourcesOpen={sourcesOpen}
              workspaceRoot={workspaceRoot}
            />
          </Form.Item>
        )}
      </section>

      {!frontendOnly && (
        <>
          <section className={cx('application-form-section', 'application-form-section--full', 'technical-configuration-group')}>
            <div className={cx('technical-configuration-group-title')}>
              <span className={cx('application-form-section-icon')}><DatabaseOutlined /></span>
              <span>后端配置</span>
            </div>
            <Form.Item
              label="待新建数据表的数据库环境"
              name={['datasource', 'db', 'useBuiltin']}
              extra={databaseLocked ? '数据库类型已锁定。' : '确认后将锁定数据库类型，选择模拟数据库时会自动注册。'}
            >
              <Radio.Group disabled={busy || databaseLocked}>
                <Radio value={false}>自备数据库</Radio>
                <Radio value={true}>模拟数据库</Radio>
              </Radio.Group>
            </Form.Item>
          </section>
          {authorizationRequired && (
            <Alert
              className={cx('technical-configuration-auth-notice')}
              type="info"
              showIcon
              message="已根据需求文档自动开启一号通登录与权限控制"
              description={`已确认的需求文档包含 ${pageRuleCount} 条页面访问权限与 ${operationRuleCount} 条功能操作权限。前后端工程需补全一号通认证参数及初始管理员后确认配置。`}
            />
          )}
          <ApplicationConfigEditor
            form={form}
            hasSavedPrivateKey={config.hasPrivateKey}
            lockedCapabilities={config.lockedCapabilities}
            requiredByRequirement={{ login: authorizationRequired, authorization: authorizationRequired }}
            visiblePaths={[
              'auth.enable', 'auth.yht.clientId', 'auth.yht.privateKey', 'auth.yht.publicKey',
              'auth.yht.centerPublicKey', 'auth.yht.centerUri', 'auth.yht.authorizeUri', 'auth.yht.redirectUri',
              'auth.yht.endUrl', 'auth.yht.logoutShareJs'
            ]}
          />
          <RuniuConfigFields form={form} />
          <ApplicationConfigEditor
            form={form}
            lockedCapabilities={config.lockedCapabilities}
            requiredByRequirement={{ login: authorizationRequired, authorization: authorizationRequired }}
            administratorBaseline={config.authorization.initialAdministratorSubjects}
            visiblePaths={[
              'authorization.enabled', 'authorization.initialAdministratorSubjects',
              'authorization.api.baseUrl', 'authorization.api.viewId'
            ]}
          />
        </>
      )}
    </Form>
  )
}
