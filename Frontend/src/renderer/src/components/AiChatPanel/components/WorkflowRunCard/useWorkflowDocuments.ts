import { useCallback, useEffect, useMemo, useState } from 'react'
import type { WorkflowRunPayload } from '../../../../typings'
import { isArtifactReference, readWorkflowArtifact } from '../../../../service/workflowArtifacts'

/** 当前确认卡按需读取资料；展示副本不写回会话，也不用于恢复执行。 */
export function useWorkflowDocuments(
  source: WorkflowRunPayload,
  workspace: string | undefined,
  enabled: boolean
): {
  workflow: WorkflowRunPayload
  loading: boolean
  error?: string
  retry: () => void
} {
  const [attempt, setAttempt] = useState(0)
  /** 仅重新读取当前卡片资料，不提交确认或重新执行业务节点。 */
  const retry = useCallback((): void => setAttempt((value) => value + 1), [])
  const [loaded, setLoaded] = useState<{
    key: string
    fields?: Record<string, unknown>
    content?: string
    error?: string
  }>()
  const mode = String(
    (source.state?.clarification as { mode?: string })?.mode ||
      source.summary.clarification?.mode ||
      ''
  )
  // 需求卡只显示操作和提示，正文与读取状态统一取自工作台的需求文档视图。
  const required =
    enabled &&
    [
      'project_plan_confirmation',
      'technical_plan_confirmation',
      'revision_draft_confirmation'
    ].includes(mode)
  const refs = source.state?.artifactRefs as Record<string, unknown> | undefined
  const keys = required
    ? mode === 'project_plan_confirmation'
      ? ['project_plan']
      : ['technical_plan', 'product_plan', 'technical_plan_baseline']
    : []
  const needsMarkdown = required && mode !== 'technical_plan_confirmation' && mode !== 'revision_draft_confirmation'
  const missing = keys.filter((key) => source.state?.[key] == null && isArtifactReference(refs?.[key]))
  const markdown = needsMarkdown && !source.confirmationArtifact?.content
    ? source.confirmationArtifact?.contentRef : undefined
  const hasRefs = missing.length > 0 || Boolean(markdown)
  // 同一张确认卡会随会话同步多次渲染。仅按缺少的内容引用读取，不把整份快照作为依赖。
  const documentKey = hasRefs ? JSON.stringify([
    workspace, source.threadId, source.runId, mode, attempt, missing.map((key) => [key, refs?.[key]]), markdown
  ]) : undefined

  useEffect(() => {
    let stale = false
    if (!documentKey || !workspace) {
      setLoaded(undefined)
      return
    }
    /** 只保留补读的字段，切换工作区、执行或引用后丢弃迟到的资料响应。 */
    const load = async (): Promise<void> => {
      try {
        const fields: Record<string, unknown> = {}
        // 串行读取控制瞬时内存，不预取未展示阶段或历史卡片的资料。
        for (const key of missing) {
          const ref = refs?.[key]
          if (isArtifactReference(ref)) fields[key] = await readWorkflowArtifact(workspace, ref)
          if (stale) return
        }
        let content: string | undefined
        if (markdown) {
          const value = await readWorkflowArtifact(workspace, markdown)
          if (typeof value !== 'string') throw new Error('确认文档正文格式无效。')
          content = value
        }
        if (!stale) setLoaded({ key: documentKey, fields, content })
      } catch (error) {
        if (!stale)
          setLoaded({
            key: documentKey,
            error: error instanceof Error ? error.message : '资料读取失败。'
          })
      }
    }
    void load()
    return () => {
      stale = true
    }
  }, [documentKey, workspace])

  // 始终保留最新的确认权限与交互，只把对应的资料合入展示副本。
  const workflow = useMemo(() => {
    if (!loaded?.fields || loaded.key !== documentKey) return source
    const artifact = source.confirmationArtifact
    return {
      ...source,
      state: { ...source.state, ...loaded.fields },
      confirmationArtifact: artifact && loaded.content !== undefined ? { ...artifact, content: loaded.content } : artifact
    }
  }, [source, loaded, documentKey])
  if (!required || !hasRefs) return { workflow: source, loading: false, retry }
  if (!workspace)
    return { workflow: source, loading: false, error: '缺少工作区，无法读取确认资料。', retry }
  return loaded && loaded.key === documentKey
    ? { workflow, loading: false, error: loaded.error, retry }
    : { workflow: source, loading: true, retry }
}
