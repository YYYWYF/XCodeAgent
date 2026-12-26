/** 修改对话使用独立入口身份，普通开发与规划历史不参与退出清理。 */
export const MODIFICATION_SESSION_PREFIX = 'modification:'
export type ModificationArtifact = 'ui-design' | 'api-contract'

/** 由修改入口区分正式产物和代码，切换标签不改变会话的修改对象。 */
export function modificationArtifact(session?: { entryKey?: string }): ModificationArtifact | undefined {
  if (session?.entryKey?.startsWith(`${MODIFICATION_SESSION_PREFIX}ui-design:`)) return 'ui-design'
  if (session?.entryKey?.startsWith(`${MODIFICATION_SESSION_PREFIX}api-contract:`)) return 'api-contract'
  return undefined
}

/** 产物修改的标签始终标明对象，不随首条消息或会话重命名变化。 */
export function modificationTitle(label: string, artifact?: ModificationArtifact): string {
  const subject = artifact === 'ui-design' ? '设计稿' : artifact === 'api-contract' ? '契约' : ''
  return `修改${subject}：${label}`
}

/** 判断当前记录是否为仅保留到应用退出的修改对话。 */
export function isModificationSession(session?: { entryKey?: string }): boolean {
  return Boolean(session?.entryKey?.startsWith(MODIFICATION_SESSION_PREFIX))
}
