import { useEffect, useMemo, useRef, useState } from 'react'
import { useUiDesignPagesWithCode } from '../../../../hooks/useUiDesignPagesWithCode'
import { useUiDesignCancellation } from '../../../../hooks/useUiDesignCancellation'
import { submitUiDesignPageAction, type UiDesignPageAction } from '../../../../service/uiDesignPageAction'
import type { DevelopmentPlanningPageOption } from '../../../../typings'
type PageState = { submitting?: boolean; opening?: boolean; error?: string }

/** 左侧预览负责生成和模板选择，改稿入口只打开该页的普通修改会话。 */
export function usePageDesign({
  scope, workspaceRoot, pages, selectedPageId, editing, onModify
}: {
  scope: string
  workspaceRoot: string
  pages: DevelopmentPlanningPageOption[]
  selectedPageId?: string
  editing: boolean
  onModify: (pageId: string, label: string) => Promise<void>
}) {
  const [preview, setPreview] = useState<{ scope: string; id: string }>()
  const previewing = preview?.scope === scope && preview.id === selectedPageId
  const page = previewing ? pages.find((item) => item.pageId === selectedPageId) : undefined
  const pageId = page?.pageId || ''
  const key = JSON.stringify([scope, pageId])
  const [records, setRecords] = useState<Record<string, PageState>>({})
  const record = records[key] || {}
  const locks = useRef(new Set<string>())
  // 页面切换重置左侧预览，右侧由工作台按产物保存标签和选中项。
  useEffect(() => {
    if (preview && (preview.scope !== scope || preview.id !== selectedPageId)) {
      setPreview(undefined)
    }
  }, [preview, scope, selectedPageId])
  /** 只更新发起操作的页面，切换时不覆盖其他预览。 */
  const update = (patch: PageState): void => {
    setRecords((current) => ({ ...current, [key]: { ...current[key], ...patch } }))
  }
  const submitting = Boolean(record.submitting)
  const sourcePages = useMemo(() => pageId ? pages.map((item) => ({
    pageId: item.pageId, name: item.label, path: item.path,
    status: item.pageId === pageId && submitting ? 'queued' : 'pending', code: ''
  })) : undefined, [pages, pageId, submitting])
  const read = useUiDesignPagesWithCode(pageId ? workspaceRoot : undefined, sourcePages)
  const current = read.pages.find((item) => item.pageId === pageId)
  const status = current?.status || 'pending'
  const busy = submitting || ['queued', 'generating', 'stopping'].includes(status)
  const slotsFull = read.pages.filter((item) => ['queued', 'generating', 'stopping'].includes(item.status)).length >= 3
  const disabled = !page || page.changeStatus === 'deleted' || busy || !!record.opening || read.loading || slotsFull
  const cancellation = useUiDesignCancellation(pageId ? workspaceRoot : undefined, () => { void read.retry() })
  const readError = read.error || read.pageErrors[pageId]

  /** 生成和选模板仍走原单页生成池，完成实际重读后撤销本地加载状态。 */
  const submit = async (action: Exclude<UiDesignPageAction, 'adjust_pages'>, templateId?: string): Promise<void> => {
    if (disabled || locks.current.has(key)) return
    locks.current.add(key)
    update({ submitting: true, error: '' })
    try {
      await submitUiDesignPageAction({ workspaceRoot, pageId, action, ...(templateId ? { templateId } : {}) })
      await read.retry()
    } catch (failure) {
      update({ error: failure instanceof Error ? failure.message : '设计稿操作失败。' })
    } finally {
      locks.current.delete(key)
      update({ submitting: false })
    }
  }

  /** 打开标签时不提交修改意见，和修改页面共用会话创建与复用逻辑。 */
  const open = async (): Promise<void> => {
    if (!page || disabled || locks.current.has(key)) return
    locks.current.add(key)
    update({ opening: true, error: '' })
    try {
      await onModify(pageId, page.label)
    } catch (failure) {
      update({ error: failure instanceof Error ? failure.message : '打开设计稿对话失败。' })
    } finally {
      locks.current.delete(key)
      update({ opening: false })
    }
  }
  return {
    page, pageId, current, read, readError, status, busy, disabled, submitting, cancellation, record,
    submit, editing, previewing, open,
    /** 进入设计稿只浏览，不自动提交或展开对话。 */
    show: (id: string) => setPreview({ scope, id }),
    /** 仅退出左侧预览，不关闭右侧标签。 */
    back: () => setPreview(undefined)
  }
}

export type PageDesign = ReturnType<typeof usePageDesign>
