import { useEffect, useState } from 'react'
import { readPageArtifactOverview, type PageArtifactOverview } from '../../../service/pageArtifacts'

/** 按页面身份读取概览，自动刷新保留同一页面正文，切换或卸载时拒绝迟到回执。 */
export function usePageArtifactOverview(
  workspaceRoot: string,
  pageId: string,
  refreshKey?: string,
  catalogLoading?: boolean
): {
  overview?: PageArtifactOverview
  error?: string
  loading: boolean
  reload: () => void
} {
  const [attempt, setAttempt] = useState(0)
  const identity = JSON.stringify([workspaceRoot, pageId, catalogLoading, attempt])
  const [state, setState] = useState<{
    identity: string
    refreshKey?: string
    overview?: PageArtifactOverview
    error?: string
  }>()
  useEffect(() => {
    if (catalogLoading) return
    let cancelled = false
    const controller = new AbortController()
    const timeout = window.setTimeout(() => {
      controller.abort()
      if (!cancelled) setState({ identity, refreshKey, error: '读取页面概览超时，请重新读取。' })
    }, 15000)
    void readPageArtifactOverview(workspaceRoot, pageId, controller.signal)
      .then(
        (overview) => {
          if (!cancelled && !controller.signal.aborted) setState({ identity, refreshKey, overview })
        },
        (error: unknown) => {
          if (!cancelled && !controller.signal.aborted)
            setState({
              identity,
              refreshKey,
              error: error instanceof Error ? error.message : '页面概览读取失败。'
            })
        }
      )
      .finally(() => window.clearTimeout(timeout))
    return () => {
      cancelled = true
      window.clearTimeout(timeout)
      controller.abort()
    }
  }, [workspaceRoot, pageId, identity, refreshKey, catalogLoading])
  // 自动刷新期间保留可用正文，已失效的错误仍切回加载状态。
  const loading = state?.identity !== identity || state.refreshKey !== refreshKey
  const current = state?.identity === identity && (!loading || state.overview) ? state : undefined
  return {
    overview: current?.overview,
    error: current?.error,
    loading,
    reload: () => setAttempt((value) => value + 1)
  }
}
