import type { WorkbenchPhase } from '../../workbenchPhase'
import type { RightPanelState } from './types'

/** 按阶段选择工作区入口，计划阶段进入应用产物并允许浏览预览和代码。 */
export function planningDocumentPanel(
  phase: WorkbenchPhase,
  panel: RightPanelState | undefined
): RightPanelState | undefined {
  if (phase === 'planning') {
    if (panel?.type === 'outline' || panel?.type === 'preview' || panel?.type === 'source') return panel
    return { type: 'outline' }
  }
  if (phase !== 'product') return panel
  if (panel?.type === 'doc' && (panel.docKey === 'requirement-spec' || panel.docKey === 'ui-design')) return panel
  return { type: 'doc', docKey: 'requirement-spec' }
}
