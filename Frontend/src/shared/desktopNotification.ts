export const TASK_NOTIFICATION = {
  show: 'task-notification:show',
  open: 'task-notification:open'
} as const

/** 主进程和预加载脚本共用平台范围，避免只在一侧启用通知。 */
export function supportsDesktopNotifications(platform: string): boolean {
  return platform === 'win32' || platform === 'darwin'
}

/** 同一次开发可以同时完成页面及其依赖的多个接口。 */
export type NotificationArtifact =
  | { type: 'page'; pageId: string }
  | { type: 'endpoint'; apiContractId: string; endpointId: string }

export type NotificationDestination = {
  id: string
  workspaceRoot: string
  phase: 'product' | 'planning' | 'development' | 'test' | 'review' | 'acceptance' | 'release'
  threadId?: string
  sessionId?: string
  artifact?: NotificationArtifact
}

export type TaskNotification = {
  runId: string
  event: string
  title: string
  body: string
  destination: NotificationDestination
}

export type DesktopNotificationApi = {
  show: (notification: TaskNotification, viewingDestination: boolean) => void
  onOpen: (listener: (destination: NotificationDestination) => void) => () => void
}
