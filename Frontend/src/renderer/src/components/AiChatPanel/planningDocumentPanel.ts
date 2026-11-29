import type { WorkbenchPhase } from '../../workbenchPhase'
import type { RightPanelState } from './types'

/** 设计与计划阶段始终提供有效文档面板，显示尺寸只由用户选择的布局决定。 */
export function planningDocumentPanel(
  phase: WorkbenchPhase,
  panel: RightPanelState | undefined,
  pendingStageEntry: boolean
): RightPanelState | undefined {
  if (phase !== 'product' && phase !== 'planning') return panel
  const defaultKey = phase === 'product' || pendingStageEntry
    ? 'requirement-spec' : 'technical-plan'
  if (panel?.type === 'doc' && (
    panel.docKey === defaultKey || (phase === 'product' && panel.docKey === 'ui-design')
  )) return panel
  // 首帧、会话恢复和阶段交接都不等待 effect 补开面板，避免中间空帧收回整块区域。
  return { type: 'doc', docKey: defaultKey }
}
