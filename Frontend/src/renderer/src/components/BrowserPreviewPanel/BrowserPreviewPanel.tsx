import {
  ArrowLeftOutlined,
  ArrowRightOutlined,
  AimOutlined,
  CloudServerOutlined,
  ExpandOutlined,
  ReloadOutlined
} from '@ant-design/icons'
import { Button, Input, Select, Tooltip, Typography } from 'antd'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import type {
  ApplicationConfig,
  ApplicationMenuItem,
  DevelopmentPlanningPageOption,
  InspectedElementContext
} from '../../typings'
import {
  composePreviewUrl,
  cx,
  navigatePreviewHistory,
  navigatePreviewToStartedProject,
  normalizePreviewUrl,
  openExternalPreviewUrl
} from '../../utils'
import './BrowserPreviewPanel.less'
import ExternalBrowserPreview from './ExternalBrowserPreview'
import { useElementInspector } from './useElementInspector'
import ServiceStatusDrawer from './ServiceStatusDrawer'
import type { ServiceStatusControl } from './ServiceStatusDrawer'
import type { PreviewServiceState } from './serviceStatusPolicy'
import {
  externalBrowserPreviewUrl,
  previewServiceBadge,
  previewServiceState,
  readyPreviewOrigin,
  shouldShowPreviewServiceEmptyState
} from './serviceStatusPolicy'

const { Text } = Typography

type Props = {
  externalBrowser?: boolean
  inspectionDisabled?: boolean
  serviceControl?: ServiceStatusControl
  /** 开发工作台统一挂载抽屉，预览入口只负责发出打开请求。 */
  onOpenPreviewService?: () => void
  /**
   * 外部托管预览的服务状态（历史版本预览用）。
   *
   * 传入时状态角标以它为准，且不接工作台预览运行时的重启/诊断 —— 那些操作都指向工作区
   * 那套进程，对另一个 dev server 不成立。不传则完全沿用原有行为。
   */
  externalServiceStatus?: PreviewServiceState
  application: ApplicationConfig
  requestKey?: string
  requestedUrl?: string
  errorMessage?: string
  pages?: DevelopmentPlanningPageOption[]
  previewBaseUrl?: string
  selectedPagePath?: string
  onRequestedPageLoad?: () => void
  onInspectingChange?: (active: boolean) => void
  onElementContextChange?: (context: InspectedElementContext | undefined) => void
}

type PreviewPageOption = {
  label: string
  value: string
}

/** 递归提取应用菜单中的页面名称和路由，用于没有 ProjectPlan 页面清单的预览入口。 */
function menuPreviewPages(items: ApplicationMenuItem[]): PreviewPageOption[] {
  return items.flatMap((item) => [
    ...(item.type === 'page' ? [{ label: item.label, value: item.path }] : []),
    ...menuPreviewPages(item.children || [])
  ])
}

/** 展示由 Workflow 目标地址驱动的内嵌预览或系统浏览器入口。 */
export default function BrowserPreviewPanel({
  externalBrowser = false,
  inspectionDisabled = false,
  serviceControl,
  onOpenPreviewService,
  externalServiceStatus,
  application,
  requestKey,
  requestedUrl,
  errorMessage: externalError,
  pages = [],
  previewBaseUrl = '',
  selectedPagePath = '',
  onElementContextChange,
  onInspectingChange,
  onRequestedPageLoad
}: Props): ReactElement {
  const pageOptions = useMemo<PreviewPageOption[]>(() => {
    if (pages.length > 0) {
      return pages.map((page) => ({ label: page.label, value: page.path }))
    }
    const menuPages = menuPreviewPages(application.menus.items)
    if (menuPages.length > 0) return menuPages
    return application.pages.map((page) => ({ label: page, value: '/' }))
  }, [application.menus.items, application.pages, pages])
  const serviceRuntime = serviceControl?.snapshot?.runtime
  const runtimeServiceState = previewServiceState(serviceRuntime)
  const initialPagePath = selectedPagePath || pageOptions[0]?.value || '/'
  const frontendChanging =
    Boolean(serviceControl?.busyLaunchLabel) ||
    serviceControl?.busyStopLayer === 'frontend' ||
    ['restart', 'stop', 'stop_frontend'].includes(serviceRuntime?.maintenance?.action || '')
  const managedByWorkspace = Boolean(onOpenPreviewService)
  const currentBaseUrl = managedByWorkspace ? readyPreviewOrigin(serviceRuntime, frontendChanging) : previewBaseUrl
  const showServiceEmptyState = shouldShowPreviewServiceEmptyState({
    hasSnapshot: Boolean(serviceControl?.snapshot),
    status: runtimeServiceState,
    externalStatus: externalServiceStatus,
    frontendStopped: serviceRuntime?.frontend.stoppedByUser
  }) || (managedByWorkspace && !currentBaseUrl)
  const externalUrl = externalBrowser
    ? externalBrowserPreviewUrl({
        runtime: serviceRuntime,
        frontendChanging,
        requestedUrl,
        pagePath: initialPagePath
      })
    : ''
  const initialUrl =
    (showServiceEmptyState
      ? 'about:blank'
      : normalizePreviewUrl(requestedUrl || '') ||
        composePreviewUrl(currentBaseUrl, initialPagePath)) || 'about:blank'
  const [navigation, setNavigation] = useState(() => ({ history: [initialUrl], index: 0 }))
  const [draftUrl, setDraftUrl] = useState(initialUrl)
  const [selectedPage, setSelectedPage] = useState(initialPagePath)
  const [refreshKey, setRefreshKey] = useState(0)
  const previousRequestKey = useRef(requestKey)
  const [openError, setOpenError] = useState('')
  const [launchError, setLaunchError] = useState(externalError || '')
  const previewUrl = navigation.history[navigation.index]
  const frameKey = externalBrowser ? 'external-browser' : `${previewUrl}-${refreshKey}`
  const elementInspector = useElementInspector({
    disabled: externalBrowser || inspectionDisabled,
    frameKey,
    onElementContextChange,
    onInspectingChange,
    previewUrl
  })
  const isFrontendOnly = application.engineering?.type === 'frontend'
  const serviceBadge = previewServiceBadge({
    hasServiceControl: Boolean(serviceControl),
    runtimeStatus: runtimeServiceState,
    externalStatus: externalServiceStatus,
    frontendOnly: isFrontendOnly
  })

  useEffect(() => {
    setDraftUrl(previewUrl)
    setOpenError('')
    // 用户手动导航或刷新时，之前的启动错误已无关，一并清除
    setLaunchError('')
  }, [previewUrl])

  useEffect(() => {
    if (externalBrowser) return
    // 首次挂载已使用目标地址，只有后续新请求需要重载当前 iframe。
    if (requestKey && requestKey !== previousRequestKey.current) setRefreshKey((key) => key + 1)
    previousRequestKey.current = requestKey
    if (!requestedUrl || showServiceEmptyState) return
    // 从外部收到新的 preview 地址（如 launch 成功返回），清除此前可能的启动错误
    setLaunchError('')
    setNavigation((current) => navigatePreviewHistory(current, requestedUrl))
  }, [externalBrowser, requestKey, requestedUrl, showServiceEmptyState])

  useEffect(() => {
    if (externalBrowser) return
    if (showServiceEmptyState) {
      // 服务退出后必须丢弃旧 localhost 历史，避免地址栏和 iframe 假装仍可访问。
      setNavigation({ history: ['about:blank'], index: 0 })
      setOpenError('')
      setLaunchError('')
      return
    }
    const readyUrl =
      serviceRuntime?.status === 'running' && !managedByWorkspace
        ? serviceRuntime.previewUrl || serviceRuntime.frontend.url || currentBaseUrl
        : currentBaseUrl
    if (!readyUrl) return
    // 运行状态也参与依赖：停服后即使仍使用相同端口，重新启动也必须恢复当前页面。
    setLaunchError('')
    setNavigation((current) =>
      navigatePreviewToStartedProject(current, readyUrl, selectedPage)
    )
  }, [
    externalBrowser,
    currentBaseUrl,
    managedByWorkspace,
    selectedPage,
    serviceRuntime?.frontend.url,
    serviceRuntime?.previewUrl,
    serviceRuntime?.status,
    showServiceEmptyState
  ])

  useEffect(() => {
    setLaunchError(externalError || '')
  }, [externalError])

  useEffect(() => {
    if (!selectedPagePath) return
    setSelectedPage(selectedPagePath)
  }, [selectedPagePath])

  /** 将手动输入的地址加入预览导航历史。 */
  const navigateTo = (rawUrl: string): void => {
    if (externalBrowser) return
    if (showServiceEmptyState) {
      setDraftUrl('about:blank')
      return
    }
    const nextUrl = normalizePreviewUrl(rawUrl)
    if (!nextUrl || nextUrl === previewUrl) {
      setDraftUrl(previewUrl)
      return
    }

    setNavigation((current) => navigatePreviewHistory(current, nextUrl))
  }

  /** 使用当前前端端口和用户选择的页面路由切换内嵌预览。 */
  const handlePageChange = (pagePath: string): void => {
    if (externalBrowser) return
    setSelectedPage(pagePath)
    const targetUrl = composePreviewUrl(currentBaseUrl, pagePath)
    if (!targetUrl) {
      setLaunchError(externalError || '前端服务尚未启动完成，暂时无法预览页面')
      return
    }
    setLaunchError('')
    setNavigation((current) => navigatePreviewHistory(current, targetUrl))
  }

  /** 在系统浏览器中打开当前地址栏指向的预览页面。 */
  const openInBrowser = async (): Promise<void> => {
    if (externalBrowser) return
    const targetUrl = normalizePreviewUrl(draftUrl) || previewUrl
    if (!targetUrl) return

    setOpenError('')

    try {
      await openExternalPreviewUrl(targetUrl)
    } catch (error) {
      setOpenError(error instanceof Error ? error.message : '无法打开浏览器')
    }
  }

  const showEmptyState = externalBrowser ? !externalUrl : showServiceEmptyState
  const waiting = frontendChanging || runtimeServiceState === 'starting'
  const failed = runtimeServiceState === 'failed' || Boolean(!serviceControl?.snapshot && serviceControl?.error)
  const checking = !serviceControl?.snapshot && !failed
  const emptyTitle = waiting ? '预览服务正在更新' : checking ? '正在读取服务状态'
    : failed ? '预览服务暂不可用' : '预览服务尚未启动'
  const emptyMessage = waiting || checking ? '服务就绪后会自动加载当前页面。'
    : failed ? '请查看服务状态和启动日志。' : '启动应用服务后即可查看当前页面。'
  /** 开发工作台与顶部入口共用抽屉，其他阶段仍使用面板内的服务控件。 */
  const openService = onOpenPreviewService ?? (() => serviceControl?.setOpen(true))

  return (
    <section
      className={cx('browser-preview-panel', externalBrowser && 'browser-preview-panel--external')}
    >
      {serviceControl && !onOpenPreviewService && (
        <ServiceStatusDrawer
          {...serviceControl}
          frontendOnly={serviceControl.frontendOnly ?? isFrontendOnly}
        />
      )}
      <div className={cx('browser-preview-toolbar-scroll')}>
        <header className={cx('browser-preview-toolbar')}>
          <Tooltip title={serviceBadge.tooltip}>
            <span className={cx('browser-service-status-shell')}>
              <Button
                aria-label="打开服务状态"
                className={cx('browser-service-status-button', `is-${serviceBadge.status}`)}
                disabled={!serviceBadge.interactive}
                onClick={openService}
              >
                <span className={cx('browser-service-status-button__icon')}>
                  <CloudServerOutlined />
                </span>
                <span className={cx('browser-service-status-button__label')}>服务状态</span>
                <span className={cx('browser-service-status-button__state')}>
                  <span />
                  {serviceBadge.label}
                </span>
              </Button>
            </span>
          </Tooltip>
          <div className={cx('browser-navigation')}>
            <Tooltip title="后退">
              <Button
                aria-label="后退"
                disabled={externalBrowser || navigation.index === 0}
                icon={<ArrowLeftOutlined />}
                onClick={() =>
                  setNavigation((current) => ({
                    ...current,
                    index: Math.max(0, current.index - 1)
                  }))
                }
                type="text"
              />
            </Tooltip>
            <Tooltip title="前进">
              <Button
                aria-label="前进"
                disabled={externalBrowser || navigation.index >= navigation.history.length - 1}
                icon={<ArrowRightOutlined />}
                onClick={() =>
                  setNavigation((current) => ({
                    ...current,
                    index: Math.min(current.history.length - 1, current.index + 1)
                  }))
                }
                type="text"
              />
            </Tooltip>
            <Tooltip title="刷新">
              <Button
                aria-label="刷新"
                disabled={externalBrowser}
                icon={<ReloadOutlined />}
                onClick={() => setRefreshKey((key) => key + 1)}
                type="text"
              />
            </Tooltip>
          </div>
          <Input.Search
            aria-label="预览地址"
            className={cx('browser-address-input')}
            disabled={externalBrowser || showServiceEmptyState}
            enterButton="访问"
            onChange={(event) => setDraftUrl(event.target.value)}
            onSearch={navigateTo}
            value={externalBrowser ? externalUrl || 'about:blank' : draftUrl}
          />
          <Tooltip
            title={
              externalBrowser
                ? '浏览器预览模式不支持元素审查'
                : inspectionDisabled
                ? '验收阶段不支持元素审查'
                  : elementInspector.active
                    ? '退出元素审查'
                    : elementInspector.ready
                      ? '审查预览页面中的元素'
                      : '当前预览页面尚未准备好元素审查'
            }
          >
            <span className={cx('browser-inspector-button-shell')}>
              <Button
                aria-label={elementInspector.active ? '退出审查' : '审查元素'}
                aria-pressed={elementInspector.active}
                className={cx('browser-inspector-button')}
                disabled={
                  externalBrowser ||
                  inspectionDisabled ||
                  (!elementInspector.ready && !elementInspector.active)
                }
                icon={<AimOutlined />}
                onClick={elementInspector.toggle}
                type="primary"
              >
                {elementInspector.active ? '退出审查' : '审查元素'}
              </Button>
            </span>
          </Tooltip>
          <Select
            aria-label="页面"
            className={cx('browser-page-select')}
            disabled={externalBrowser}
            options={pageOptions}
            value={externalBrowser ? initialPagePath : selectedPage}
            onChange={handlePageChange}
          />
          <Tooltip title="在系统浏览器打开">
            <Button
              aria-label="在系统浏览器打开"
              disabled={externalBrowser}
              icon={<ExpandOutlined />}
              onClick={openInBrowser}
              type="primary"
            />
          </Tooltip>
        </header>
      </div>

      <div className={cx('browser-preview-stage')}>
        <div className={cx('browser-preview-viewport')}>
          {externalUrl ? (
            <ExternalBrowserPreview
              key={`${serviceRuntime?.attemptId}:${externalUrl}`}
              url={externalUrl}
            />
          ) : showEmptyState ? (
            <div className={cx('browser-preview-service-empty')} role="status">
              <span className={cx('browser-preview-service-empty__icon')} aria-hidden="true">
                <CloudServerOutlined />
              </span>
              <strong>{emptyTitle}</strong>
              <p>{emptyMessage}</p>
              {serviceBadge.interactive && <Button type="primary" onClick={openService}>
                {waiting || checking || failed ? '查看服务状态' : '启动服务'}
              </Button>}
            </div>
          ) : (
            <iframe
              key={frameKey}
              ref={elementInspector.iframeRef}
              className={cx('browser-preview-frame')}
              src={previewUrl}
              onLoad={requestedUrl === previewUrl ? onRequestedPageLoad : undefined}
              title={`${application.name} 网页预览`}
              sandbox="allow-forms allow-modals allow-popups allow-popups-to-escape-sandbox allow-same-origin allow-scripts"
            />
          )}
        </div>
      </div>

      {!externalBrowser && openError && (
        <Text className={cx('browser-preview-error')} type="danger">
          {openError}
        </Text>
      )}

      {!externalBrowser && launchError && !openError && (
        <Text className={cx('browser-preview-error')} type="warning">
          {launchError}
        </Text>
      )}
    </section>
  )
}
