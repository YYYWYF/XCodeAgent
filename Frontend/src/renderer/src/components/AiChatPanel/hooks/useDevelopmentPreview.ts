import { useEffect, useState } from 'react'
import type { ServiceStatusControl } from '../../BrowserPreviewPanel/ServiceStatusDrawer'
import { previewServiceState, readyPreviewOrigin } from '../../BrowserPreviewPanel/serviceStatusPolicy'

export type DevelopmentServiceStatus = 'idle' | 'starting' | 'running' | 'partial' | 'failed' | 'checking' | 'unavailable'

/** 用两端的真实状态区分部分运行和无需后端，避免把单独启动的调试后端当成页面可预览。 */
export function developmentServiceStatus(control: ServiceStatusControl): DevelopmentServiceStatus {
  const runtime = control.snapshot?.runtime
  if (control.busyLaunchLabel || runtime?.maintenance?.action === 'restart') return 'starting'
  if (!control.snapshot) return control.error ? 'unavailable' : 'checking'
  const status = previewServiceState(runtime)
  if (!runtime || status !== 'running') return status
  if (control.busyStopLayer || runtime.maintenance?.action.startsWith('stop')) return 'checking'
  return readyPreviewOrigin(runtime, false) && ['running', 'skipped'].includes(runtime.backend.status)
    ? 'running' : 'partial'
}

type Destination = 'manage' | 'preview' | { path: string }
type Request = { scope: string; destination: Destination; started: boolean }

/** 记录这次抽屉的打开来源，只在原工作区和原页面仍然可见时接续预览。 */
export function useDevelopmentPreview(
  control: ServiceStatusControl,
  scope: string,
  openPage: (path: string) => void,
  notifyReady: () => void
) {
  const [request, setRequest] = useState<Request>()
  const status = developmentServiceStatus(control)
  const { setOpen, open } = control
  const ready = status === 'running' ||
    (status === 'partial' && Boolean(readyPreviewOrigin(control.snapshot?.runtime, false)))

  useEffect(() => {
    if (!request) return
    if (request.scope !== scope) {
      setRequest(undefined)
      setOpen(false)
      return
    }
    if (!ready) return
    if (request.destination === 'manage') {
      if (request.started) {
        setRequest({ ...request, started: false })
        notifyReady()
      }
      return
    }
    // 预览面板已有选中路由，只有从产物概览进入时需要主动导航。
    if (request.destination === 'preview' && !request.started) return
    setRequest(undefined)
    setOpen(false)
    if (typeof request.destination === 'object') openPage(request.destination.path)
  }, [request, scope, ready, setOpen, openPage, notifyReady])

  /** 只打开抽屉，启动仍由用户在原维护区明确触发。 */
  const showService = (destination: Destination): void => {
    setRequest({ scope, destination, started: status === 'starting' })
    setOpen(true)
  }
  /** 已就绪时直接查看，否则先由抽屉完成启动或修复。 */
  const previewPage = (path: string): void => {
    if (ready) openPage(path)
    else showService({ path })
  }
  const drawer: ServiceStatusControl = {
    ...control,
    setOpen: (visible) => {
      // 启动中收起抽屉不终止请求，未启动就关闭则放弃本次定位。
      if (!visible && status !== 'starting') setRequest(undefined)
      setOpen(visible)
    },
    onRestart: () => {
      if (open && request) setRequest({ ...request, started: true })
      control.onRestart()
    }
  }
  return { status, ready, showService, previewPage, drawer }
}
