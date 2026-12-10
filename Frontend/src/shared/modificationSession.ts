/** 修改对话使用独立入口身份，普通开发与规划历史不参与退出清理。 */
export const MODIFICATION_SESSION_PREFIX = 'modification:'

/** 判断当前记录是否为仅保留到应用退出的修改对话。 */
export function isModificationSession(session?: { entryKey?: string }): boolean {
  return Boolean(session?.entryKey?.startsWith(MODIFICATION_SESSION_PREFIX))
}
