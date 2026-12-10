const PREFIX = 'devagentstudio:session-draft:'

/** 使用窗口会话存储保留未发送草稿，刷新可恢复，退出应用后自然失效。 */
export function readSessionDraft(key: string): string {
  return typeof window === 'undefined' ? '' : window.sessionStorage?.getItem(`${PREFIX}${key}`) || ''
}

/** 输入时立即同步草稿，不依赖页面卸载或延时回调才能恢复。 */
export function writeSessionDraft(key: string, value: string): void {
  if (typeof window === 'undefined') return
  if (value) window.sessionStorage?.setItem(`${PREFIX}${key}`, value)
  else window.sessionStorage?.removeItem(`${PREFIX}${key}`)
}
