import { message } from 'antd'
import { useEffect, useMemo, useState } from 'react'
import {
  developmentTargetKey, readDevelopmentOutline, type ArtifactDevelopmentTarget,
  type DevelopmentExecution, type DevelopmentOutlineItem
} from '../../../../service/pageArtifacts'
import type { ArtifactStatuses, WorkbenchArtifactView } from '../ApplicationOutline/workbenchArtifactBadge'
import { developmentBadgeFlow, type DevelopmentIssue } from './PageDevelopmentIssue'

export type OutlineProgressProps = {
  outlineRevision?: number
  outlineExecution?: DevelopmentExecution
  outlineFailure?: { target: ArtifactDevelopmentTarget; issue: DevelopmentIssue }
}

/** 目录进度独立于浏览项。按工作区和分支隔离，只在真实开发状态变化时重读。 */
export function useDevelopmentOutline({
  workspaceRoot, currentBranch, catalogLoading, apiDesignRefreshKey, outlineRevision, outlineExecution, outlineFailure
}: OutlineProgressProps & {
  workspaceRoot?: string; currentBranch?: string; catalogLoading?: boolean; apiDesignRefreshKey?: number
}) {
  const scope = JSON.stringify([workspaceRoot, currentBranch])
  const [snapshot, setSnapshot] = useState<{ scope: string; items: DevelopmentOutlineItem[] }>()
  const [refresh, setRefresh] = useState(0)
  const items = snapshot?.scope === scope ? snapshot.items : undefined
  const runningKey = outlineExecution && developmentTargetKey(outlineExecution.target)
  const [lastRun, setLastRun] = useState<{ scope: string; key: string }>()
  // 首次进入时即使有执行也加载其他行。已有目录时，流中每次任务更新不重复读盘。
  const waitForRun = Boolean(runningKey && items)
  useEffect(() => {
    if (runningKey) setLastRun({ scope, key: runningKey })
  }, [scope, runningKey])
  useEffect(() => {
    if (!workspaceRoot || catalogLoading || waitForRun) return
    const controller = new AbortController()
    const { signal } = controller
    void readDevelopmentOutline(workspaceRoot, signal).then((result) => {
      if (!signal.aborted) setSnapshot({ scope, items: result })
    }).catch((error: unknown) => {
      if (!signal.aborted) message.error(error instanceof Error ? error.message : '开发目录进度读取失败。')
    }).finally(() => {
      if (!signal.aborted && !runningKey) setLastRun(undefined)
    })
    return () => controller.abort()
  }, [scope, workspaceRoot, catalogLoading, waitForRun, runningKey, outlineRevision, apiDesignRefreshKey, refresh])

  const artifactStatuses = useMemo<ArtifactStatuses>(() => {
    const views = new Map<string, WorkbenchArtifactView>()
    const failedKey = outlineFailure && developmentTargetKey(outlineFailure.target)
    for (const { target, flow } of items || []) {
      const key = developmentTargetKey(target)
      views.set(key, { flow: key === failedKey ? developmentBadgeFlow(flow, outlineFailure?.issue) : flow })
    }
    if (runningKey && outlineExecution) {
      views.set(runningKey, { runtime: outlineExecution.runtime })
    } else if (lastRun?.scope === scope) {
      // 流已结束、最新文件还在读取时，保留静态进度，避免短暂退回上轮状态。
      views.set(lastRun.key, { settling: true })
    }
    return views
  }, [items, runningKey, outlineExecution, outlineFailure, lastRun, scope])
  return { artifactStatuses, refreshOutline: () => setRefresh((value) => value + 1) }
}
