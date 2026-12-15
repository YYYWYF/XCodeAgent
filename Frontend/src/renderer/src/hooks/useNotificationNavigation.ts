import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { message } from 'antd'
import type { NotificationDestination } from '../../../shared/desktopNotification'
import type { ApplicationConfig } from '../typings'
import { sameApplicationWorkspace } from '../service/applicationWorkspace'
import { loadStoredApplications } from '../service/applicationStorage'
import { registerNotificationView } from '../service/desktopNotification'
import { UiReadVisibility } from './uiReadVisibility'

/** 首页保留的隐藏工作台不参与匹配。布局提交时同步用户实际看到的阶段。 */
export function useNotificationView(
  application: Pick<ApplicationConfig, 'id' | 'workspaceRoot'> | undefined,
  phase: NotificationDestination['phase']
): void {
  const visible = useContext(UiReadVisibility)
  const id = application?.id
  const workspaceRoot = application?.workspaceRoot
  useLayoutEffect(() => {
    if (!visible || !id || !workspaceRoot) return
    return registerNotificationView({ id, workspaceRoot, phase })
  }, [visible, id, workspaceRoot, phase])
}

type PendingNavigation = {
  target: NotificationDestination
  consume: () => void
}
export const NotificationNavigation = createContext<PendingNavigation | undefined>(undefined)

/** 在应用入口定位真实工作区，跨项目沿用原有离开检查，不从通知载荷读取工程文件。 */
export function useNotificationNavigation(
  active: ApplicationConfig | null,
  visible: boolean,
  showCurrent: () => void,
  open: (application: ApplicationConfig) => Promise<void>,
  beforeLeave: (proceed: () => void) => Promise<void>
): PendingNavigation | undefined {
  const [pending, setPending] = useState<NotificationDestination>()
  const generation = useRef(0)
  useEffect(() => {
    return window.devAgentStudio?.desktopNotification?.onOpen((target) => {
      const request = ++generation.current
      setPending(undefined)
      if (active && sameApplicationWorkspace(active, target) && visible) {
        showCurrent()
        setPending(target)
        return
      }
      /** 异步加载期间连续点击时，只允许最后一次点击定位会话。 */
      const navigate = async (): Promise<void> => {
        try {
          const apps = await loadStoredApplications()
          if (generation.current !== request) return
          const app = apps.find((item) => sameApplicationWorkspace(item, target))
          if (!app) {
            message.info('未找到通知对应的本地项目。')
            return
          }
          showCurrent()
          await open(app)
          if (generation.current === request) setPending(target)
        } catch {
          message.warning('无法打开通知对应的项目。')
        }
      }
      if (visible && active) void beforeLeave(() => void navigate())
      else void navigate()
    })
  }, [active, visible, showCurrent, open, beforeLeave])

  if (!pending || !visible || !sameApplicationWorkspace(active || undefined, pending))
    return undefined
  return {
    target: pending,
    consume: () => setPending((value) => (value === pending ? undefined : value))
  }
}

/** 只在工作台完成首次加载后消费一次，避免重复渲染、隐藏窗口或切换阶段重入。 */
export function useNotificationDestination(
  ready: boolean,
  navigate: (target: NotificationDestination) => void
): void {
  const pending = useContext(NotificationNavigation)
  const handled = useRef<NotificationDestination>()
  useEffect(() => {
    if (!pending || !ready || handled.current === pending.target) return
    handled.current = pending.target
    pending.consume()
    // 版本提交属于工作台的全局动作，没有独立的任务会话。
    if (pending.target.phase !== 'release') navigate(pending.target)
  }, [pending, ready, navigate])
}
