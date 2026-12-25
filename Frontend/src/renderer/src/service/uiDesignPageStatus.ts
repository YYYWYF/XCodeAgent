import { uiDesignPendingLabel, type UiDesignOrigin } from './iterationOrigin'

export type UiDesignOutlineStatusTone = 'completed' | 'active' | 'pending' | 'failed'

export type UiDesignStatusPageLike = {
  status?: string
  code?: string
  change_status?: string
}

export type UiDesignStatusPresentation = {
  label: string
  tone: UiDesignOutlineStatusTone
}

/** 判断设计稿页面是否处于本轮待删除态（同时兼容 change_status 与 status）。 */
export function isUiDesignPageDeleted(page: UiDesignStatusPageLike): boolean {
  return page.change_status === 'deleted' || page.status === 'deleted'
}

/**
 * 统一左侧应用产物目录树与中央设计稿清单表格的状态文案与色阶语义，
 * 避免同一页面在左右两处分别出现「待设计 / 待重新生成」「已删除 / 待删除」「已确认 / 已生成」等不一致。
 */
export function uiDesignPageStatus(
  page: UiDesignStatusPageLike,
  options?: {
    generating?: boolean
    stopping?: boolean
    origin?: UiDesignOrigin
  }
): UiDesignStatusPresentation {
  if (isUiDesignPageDeleted(page)) return { label: '待删除', tone: 'failed' }
  if (options?.stopping || page.status === 'stopping') return { label: '正在停止', tone: 'active' }
  if (page.status === 'queued') return { label: '排队中', tone: 'active' }
  if (options?.generating || page.status === 'generating') return { label: '生成中', tone: 'active' }
  if (page.status === 'confirmed') return { label: '已生成', tone: 'completed' }
  if (page.status === 'generation_failed') return { label: '生成失败', tone: 'failed' }
  if (page.status === 'cancelled') return { label: '已停止', tone: 'pending' }
  if (page.status === 'skipped') return { label: '已跳过', tone: 'pending' }
  if (page.code || options?.origin?.designedIn) return { label: '待重新生成', tone: 'pending' }
  return { label: uiDesignPendingLabel(options?.origin), tone: 'pending' }
}
