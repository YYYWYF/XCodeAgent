import { randomUUID, type HttpAgent } from '@ag-ui/client'
import { createAgUiHttpAgent } from './authentication'

export type UiDesignPageAction = 'regenerate' | 'select_template' | 'adjust_pages'
export type UiDesignPageActionResult = { transferToProduct: boolean; transferTargetLabel: string }
type Request = {
  workspaceRoot: string
  pageId: string
  action: UiDesignPageAction
  templateId?: string
  instruction?: string
}

/** 经原设计稿 AG-UI 端点提交单页操作，模型生成和写盘继续由现有生成池负责。 */
export async function submitUiDesignPageAction(
  request: Request,
  transport?: Pick<HttpAgent, 'runAgent'>,
  onGenerationReady?: () => void
): Promise<UiDesignPageActionResult> {
  const origin = window.devAgentStudio?.agentBaseUrl?.replace(/\/$/, '')
  const agent = transport || createAgUiHttpAgent({
    url: origin ? `${origin}/ui-design-generation/run` : '/api/agent/ui-design-generation/run',
    threadId: `ui-design-page-${randomUUID()}`
  })
  let accepted = false
  let failure = ''
  let transferToProduct = false
  let transferTargetLabel = ''
  let generationReady = false
  /** 只接受当前页面的成功回执，业务失败不能被正常结束帧掩盖。 */
  const receive = (value: unknown): void => {
    if (!value || typeof value !== 'object') return
    const result = value as { status?: string; progress?: { stage?: string }; pageId?: string; transferToProduct?: boolean;
      transferTargetLabel?: string; error?: { message?: string } }
    if (result.pageId === request.pageId && result.status === 'in_progress' && result.progress?.stage === 'generating' && !generationReady) {
      generationReady = true
      onGenerationReady?.()
    }
    if (result.status === 'failed') failure = result.error?.message || '设计稿操作失败。'
    if (result.status === 'completed' && result.pageId === request.pageId) {
      accepted = true
      transferToProduct = result.transferToProduct === true
      transferTargetLabel = result.transferTargetLabel || '需求文档阶段'
    }
  }
  await agent.runAgent({ forwardedProps: { uiDesignGeneration: request } }, {
    onCustomEvent: ({ event }) => { if (event.name === 'ui-design-generation') receive(event.value) },
    onStateSnapshotEvent: ({ event }) => receive((event.snapshot as { uiDesignGeneration?: unknown }).uiDesignGeneration)
  })
  if (failure) throw new Error(failure)
  if (!accepted) throw new Error('尚未收到设计稿操作回执，请重新读取后重试。')
  return { transferToProduct, transferTargetLabel }
}
