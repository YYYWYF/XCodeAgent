import type { App, IpcMain, Notification, BrowserWindow } from 'electron'
import {
  supportsDesktopNotifications,
  TASK_NOTIFICATION,
  type TaskNotification
} from '../shared/desktopNotification'

type NotificationHost = {
  platform: NodeJS.Platform
  app: Pick<App, 'isHidden' | 'show'>
  icon: string
}

/** 通知只归发送它的 Studio 主窗口所有，不执行外部链接或工作流动作。 */
export function setupDesktopNotificationIpc(
  ipcMain: IpcMain,
  NativeNotification: typeof Notification,
  getWindow: () => BrowserWindow | null,
  activate: () => Promise<void>,
  host: NotificationHost
): void {
  if (!supportsDesktopNotifications(host.platform)) return
  // macOS 的 ⌘H 会隐藏整个应用，窗口最小化状态无法反映这一情况。
  const macApp = host.platform === 'darwin' ? host.app : undefined
  // 保留近期原生对象供通知中心回调，关闭横幅不清除本轮去重记录。
  const recent = new Map<string, Notification>()
  ipcMain.on(
    TASK_NOTIFICATION.show,
    (event, task: TaskNotification, viewingDestination: boolean) => {
      const owner = getWindow()
      if (!owner || owner.isDestroyed() || owner.webContents !== event.sender) return
      try {
        const { destination, runId, title, body } = task
        if (
          !runId ||
          !destination?.id ||
          !destination.workspaceRoot ||
          !NativeNotification.isSupported()
        )
          return
        // 渲染进程提供发送瞬间的工作区与阶段匹配结果，窗口焦点以主进程为准。
        if (
          viewingDestination &&
          !macApp?.isHidden() &&
          owner.isVisible() &&
          !owner.isMinimized() &&
          owner.isFocused()
        )
          return
        const key = JSON.stringify([
          destination.id,
          destination.workspaceRoot,
          runId,
          task.event,
          destination.artifact
        ])
        if (recent.has(key)) return
        // macOS 使用应用包图标，额外指定 icon 会把图片附在通知内容中。
        const toast = new NativeNotification(
          macApp ? { title, body } : { title, body, icon: host.icon }
        )
        toast.once('click', async () => {
          try {
            if (owner !== getWindow() || owner.isDestroyed()) return
            // 复用托盘的登录态检查，登录窗口可见时不向隐藏的工作台投递。
            await activate()
            if (macApp?.isHidden()) macApp.show()
            if (owner === getWindow() && !owner.isDestroyed() && owner.isVisible()) {
              owner.webContents.send(TASK_NOTIFICATION.open, destination)
            }
          } catch (error) {
            console.warn('打开桌面通知对应的任务失败。', error)
          }
        })
        toast.once('failed', (_event, error) => {
          recent.delete(key)
          console.warn('桌面通知显示失败。', error)
        })
        recent.set(key, toast)
        if (recent.size > 256) recent.delete(recent.keys().next().value!)
        try {
          toast.show()
        } catch (error) {
          recent.delete(key)
          throw error
        }
      } catch (error) {
        console.warn('无法创建桌面任务通知。', error)
      }
    }
  )
}
