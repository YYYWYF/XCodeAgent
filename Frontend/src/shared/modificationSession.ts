/** 修改对话使用独立入口身份，普通开发与规划历史不参与退出清理。 */
export const MODIFICATION_SESSION_PREFIX = 'modification:'
export const PAGE_DESIGN_SESSION_PREFIX = `${MODIFICATION_SESSION_PREFIX}ui-design:`

/** 用会话入口区分同一页面的设计稿与前端实现，切换标签不会改变修改对象。 */
export function isPageDesignSession(session?: { entryKey?: string }): boolean {
  return Boolean(session?.entryKey?.startsWith(PAGE_DESIGN_SESSION_PREFIX))
}

/** 判断当前记录是否为仅保留到应用退出的修改对话。 */
export function isModificationSession(session?: { entryKey?: string }): boolean {
  return Boolean(session?.entryKey?.startsWith(MODIFICATION_SESSION_PREFIX))
}
