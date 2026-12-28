import { useEffect, useRef, useState } from 'react'
import { readPageArtifactOverview, readEndpointArtifactOverview, type PageArtifactOverview, type EndpointArtifactOverview, type ArtifactDevelopmentTarget } from '../../../service/pageArtifacts'

/** 同页刷新保留已读内容；切换页面或工作区时隔离旧结果，拒绝迟到回执。 */
export function usePageArtifactOverview(
  workspaceRoot: string,
  pageId: string,
  refreshKey?: string,
  catalogLoading?: boolean
): OverviewState<PageArtifactOverview> {
  return useArtifactOverview(JSON.stringify([workspaceRoot, pageId]),
    (signal, check) => readPageArtifactOverview(workspaceRoot, pageId, signal, undefined, undefined, check), refreshKey, catalogLoading)
}

/** API 概览复用同一刷新、取消、超时与迟到回执隔离机制。 */
export function useEndpointArtifactOverview(
  workspaceRoot: string, target: { apiContractId: string; endpointId: string },
  refreshKey?: string, catalogLoading?: boolean
): OverviewState<EndpointArtifactOverview> {
  return useArtifactOverview(JSON.stringify([workspaceRoot, target.apiContractId, target.endpointId]),
    (signal, check) => readEndpointArtifactOverview(workspaceRoot, target, signal, undefined, undefined, check), refreshKey, catalogLoading)
}

/** 计划视图按明确产物身份读取，关闭与重新打开不依赖原会话。 */
export function useDevelopmentArtifactOverview(
  workspaceRoot: string, target: ArtifactDevelopmentTarget, refreshKey?: string
): OverviewState<PageArtifactOverview | EndpointArtifactOverview> {
  return useArtifactOverview<PageArtifactOverview | EndpointArtifactOverview>(JSON.stringify([workspaceRoot, target.pageId, target.apiContractId, target.endpointId]),
    (signal, check) => target.pageId === undefined
      ? readEndpointArtifactOverview(workspaceRoot, target, signal, undefined, undefined, check)
      : readPageArtifactOverview(workspaceRoot, target.pageId, signal, undefined, undefined, check), refreshKey)
}

type OverviewState<T> = { overview?: T; error?: string; loading: boolean; refreshing: boolean; reload: () => void; checkPrerequisites: () => Promise<T | undefined> }

/** 同一资源刷新保留内容，资源切换隔离旧结果，取消后拒绝迟到回执。 */
function useArtifactOverview<T extends PageArtifactOverview | EndpointArtifactOverview>(
  resourceIdentity: string, read: (signal: AbortSignal, check?: boolean) => Promise<T>,
  refreshKey?: string, catalogLoading?: boolean
): OverviewState<T> {
  const reader = useRef(read)
  reader.current = read
  const resource = useRef(resourceIdentity)
  resource.current = resourceIdentity
  const requestRevision = useRef(0)
  const [attempt, setAttempt] = useState(0)
  const identity = JSON.stringify([resourceIdentity, refreshKey, catalogLoading, attempt])
  const [state, setState] = useState<{
    resourceIdentity: string
    identity: string
    overview?: T
    error?: string
  }>()
  useEffect(() => {
    if (catalogLoading) return
    let cancelled = false
    const controller = new AbortController()
    const revision = ++requestRevision.current
    /** 后台更新失败时保留本页上次成功的内容，同时明确暴露读取错误。 */
    const fail = (error: string): void => {
      if (cancelled || revision !== requestRevision.current) return
      setState((previous) => ({
        resourceIdentity,
        identity,
        overview: previous?.resourceIdentity === resourceIdentity ? previous.overview : undefined,
        error
      }))
    }
    const timeout = window.setTimeout(() => {
      controller.abort()
      fail('读取页面概览超时，请重新读取。')
    }, 15000)
    void reader.current(controller.signal)
      .then(
        (overview) => {
          if (!cancelled && !controller.signal.aborted && revision === requestRevision.current)
            setState((previous) => {
              const waiting = previous?.resourceIdentity === resourceIdentity && previous.overview?.prerequisites
              // 保存后刷新可更新事实，但不能代替用户明确重新检测或自动进入后续步骤。
              const keepReview = waiting && !overview.deletion && !overview.prerequisites && !overview.issues.flow &&
                overview.flow?.stage !== 'completed'
              return { resourceIdentity, identity, overview: keepReview ? {
                ...overview, flow: { stage: 'prerequisites', status: 'blocked', action: 'generate' },
                prerequisites: { designs: waiting.designs.map((design) => ({
                  ...design, designed: false, status: 'awaiting_check', reason: '映射状态待检测，请重新检测。'
                })) }
              } : overview }
            })
        },
        (error: unknown) => {
          if (!cancelled && !controller.signal.aborted)
            fail(error instanceof Error ? error.message : '页面概览读取失败。')
        }
      )
      .finally(() => window.clearTimeout(timeout))
    return () => {
      cancelled = true
      requestRevision.current += 1
      window.clearTimeout(timeout)
      controller.abort()
    }
  }, [resourceIdentity, identity, catalogLoading])
  const current = state?.resourceIdentity === resourceIdentity ? state : undefined
  /** 提交确定性的映射检测，返回当前目标的有效回执供显式操作继续生成任务。 */
  const checkPrerequisites = async (): Promise<T | undefined> => {
    const controller = new AbortController()
    const revision = ++requestRevision.current
    const timeout = window.setTimeout(() => controller.abort(), 15000)
    try {
      const overview = await reader.current(controller.signal, true)
      if (controller.signal.aborted || resource.current !== resourceIdentity || revision !== requestRevision.current) return undefined
      setState({ resourceIdentity, identity, overview })
      return overview
    } finally {
      window.clearTimeout(timeout)
    }
  }
  // 只有本页尚无可展示的内容时才显示整页加载；请求身份仍用于判断首次读取是否结束。
  return {
    overview: current?.overview,
    error: current?.error,
    loading: !current?.overview && current?.identity !== identity,
    refreshing: current?.identity !== identity,
    reload: () => setAttempt((value) => value + 1),
    checkPrerequisites
  }
}
