import { DatasourceEnum } from '../../typings'
import type { ApplicationDraft, ApplicationTerminal } from '../../typings'

/** 可选应用图标。value 为图标组件名，用于持久化与还原；label 为中文说明。 */
export const applicationIconOptions: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'AppstoreOutlined', label: '应用商店' },
  { value: 'DesktopOutlined', label: '桌面' },
  { value: 'DashboardOutlined', label: '仪表盘' },
  { value: 'ShopOutlined', label: '商城' },
  { value: 'ShoppingOutlined', label: '购物' },
  { value: 'TeamOutlined', label: '团队' },
  { value: 'UserOutlined', label: '用户' },
  { value: 'ToolOutlined', label: '工具' },
  { value: 'CloudOutlined', label: '云服务' },
  { value: 'MessageOutlined', label: '消息' },
  { value: 'BankOutlined', label: '机构' },
  { value: 'FundOutlined', label: '数据' }
]

/** 默认应用图标：列表中的第一个。 */
export const defaultApplicationIcon = applicationIconOptions[0].value

/** 默认码云地址：平台提供的应用仓库；用户可在表单里改成自己的仓库地址。 */
export const defaultRepoUrl = 'https://github.com/VergilCheng/devagent_test_runiu'

/** 与模板 1016 契约一致的登录和权限服务默认地址。 */
export const LOGIN_AUTHORIZATION_DEFAULTS = {
  centerUri: 'http://one-account-gateway.paasuat.cmbchina.cn/auth-server',
  authorizeUri: 'https://one-account-gateway.paasuat.cmbchina.cn/auth-server/auth',
  redirectUri: 'http://localhost/login',
  endUrl: 'https://one-account-gateway.paasuat.cmbchina.cn/auth-server/endsession',
  logoutShareJs: 'https://one-account-gateway.paasuat.cmbchina.cn/logout-share/js/logoutShare.js',
  baseUrl: 'http://one-account-gateway.paasuat.cmbchina.cn/api-server',
  viewId: '2c9f50c875c0dfce0175de6a4df1057e'
} as const

export const initialApplicationDraft: ApplicationDraft = {
  appName: '',
  appIcon: defaultApplicationIcon,
  senario: '',
  projectPath: '',
  repoUrl: defaultRepoUrl,
  branchName: 'v1_0',
  terminal: 'PC',
  layout: { type: 'side', useHeader: true, useFooter: false },
  theme: { primaryColor: '#6b3cf0' },
  datasource: {
    type: DatasourceEnum.DB,
    db: {
      useBuiltin: false
    }
  },
  runiu: {
    enabled: false
  },
  envText: '',
  auth: {
    enable: false,
    yht: {
      clientId: '',
      privateKey: '',
      publicKey: '',
      centerPublicKey: '',
      centerUri: LOGIN_AUTHORIZATION_DEFAULTS.centerUri,
      authorizeUri: LOGIN_AUTHORIZATION_DEFAULTS.authorizeUri,
      redirectUri: LOGIN_AUTHORIZATION_DEFAULTS.redirectUri,
      endUrl: LOGIN_AUTHORIZATION_DEFAULTS.endUrl,
      logoutShareJs: LOGIN_AUTHORIZATION_DEFAULTS.logoutShareJs
    }
  },
  authorization: {
    enabled: false,
    initialAdministratorSubjects: [],
    api: {
      baseUrl: LOGIN_AUTHORIZATION_DEFAULTS.baseUrl,
      viewId: LOGIN_AUTHORIZATION_DEFAULTS.viewId
    }
  },
  track: { enable: false, uploadId: '', apiHost: '', method: 'post' },
  apiTrack: { enable: false, businessId: '', traceBaggage: '', apiTrackHost: '' },
  menus: { enable: true, rootPath: '/page' },
  environment: { dev: [], prod: [] },
  database: {
    connectionMode: 'dbid',
    schema: '',
    devDbid: '',
    prodDbid: '',
    host: '',
    port: '',
    username: '',
    password: ''
  }
}

export const terminalLabels: Record<ApplicationTerminal, string> = {
  PC: 'PC 端',
  Mobile: '移动端'
}

/** 请求方式下拉建议项（用户也可自由输入其他值）。 */
export const trackMethodOptions: Array<{ value: string; label: string }> = [
  { value: 'post', label: 'post' },
  { value: 'get', label: 'get' },
  { value: 'put', label: 'put' }
]
