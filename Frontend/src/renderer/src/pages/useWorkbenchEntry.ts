import { message } from 'antd'
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  workbenchEntryFailureMessage,
  workbenchSessionEntryFailure,
  type WorkbenchEntryFailure
} from './workbenchEntryMessages'

type WorkbenchEntryStage = 'loading' | 'leaving' | 'ready'
const MIN_VISIBLE_MS = 520
const FADE_MS = 280

// 入口等待必要资源返回，只有明确的加载错误才触发失败回调。
export function useWorkbenchEntry(onEntryLoadFailure: () => void): {
  entryStage: WorkbenchEntryStage
  /** 工作区 application.json 已完成首次读取，分支恢复可以安全启动。 */
  configurationLoaded: boolean
  developmentPlanningPagesLoaded: boolean
  failWorkbenchEntry: (reason: WorkbenchEntryFailure) => void
  markConfigurationLoaded: () => void
  markPlanningArtifactsLoaded: () => void
  handleSessionHistoryReadyChange: (ready: boolean, error?: string) => void
} {
  const [entryStage, setEntryStage] = useState<WorkbenchEntryStage>('loading')
  const [configurationLoaded, setConfigurationLoaded] = useState(false)
  const [developmentPlanningPagesLoaded, setPlanningLoaded] = useState(false)
  const [chatSessionHistoryReady, setHistoryReady] = useState(false)
  const startedAtRef = useRef(Date.now())
  const stageRef = useRef<WorkbenchEntryStage>('loading')
  const failedRef = useRef(false)

  // 首个入口错误只处理一次，界面仅展示对应的业务提示。
  const failWorkbenchEntry = useCallback((reason: WorkbenchEntryFailure): void => {
    if (stageRef.current !== 'loading' || failedRef.current) return
    failedRef.current = true
    message.error(workbenchEntryFailureMessage(reason), 6)
    onEntryLoadFailure()
  }, [onEntryLoadFailure])

  // 记录应用配置已读取。
  const markConfigurationLoaded = useCallback((): void => {
    setConfigurationLoaded(true)
  }, [])

  // 规划检查完成即可放行，文档缺失或待确认仍沿用原有业务处理。
  const markPlanningArtifactsLoaded = useCallback((): void => {
    setPlanningLoaded(true)
  }, [])

  // 会话错误只进入安全的业务类别，原始异常仅写入诊断日志。
  const handleSessionHistoryReadyChange = useCallback((ready: boolean, error?: string): void => {
    setHistoryReady(ready)
    if (error) {
      console.warn('工作台入口恢复历史会话失败。', error)
      failWorkbenchEntry(workbenchSessionEntryFailure(error))
    }
  }, [failWorkbenchEntry])

  useEffect(() => {
    if (
      !configurationLoaded ||
      !developmentPlanningPagesLoaded ||
      !chatSessionHistoryReady ||
      entryStage !== 'loading'
    )
      return
    const remaining = Math.max(0, MIN_VISIBLE_MS - (Date.now() - startedAtRef.current))
    const timer = window.setTimeout(() => {
      if (failedRef.current) return
      stageRef.current = 'leaving'
      setEntryStage('leaving')
    }, remaining)
    return () => window.clearTimeout(timer)
  }, [
    configurationLoaded,
    developmentPlanningPagesLoaded,
    chatSessionHistoryReady,
    entryStage
  ])

  useEffect(() => {
    if (entryStage !== 'leaving') return
    const timer = window.setTimeout(() => {
      stageRef.current = 'ready'
      setEntryStage('ready')
    }, FADE_MS)
    return () => window.clearTimeout(timer)
  }, [entryStage])

  return {
    entryStage,
    configurationLoaded,
    developmentPlanningPagesLoaded,
    failWorkbenchEntry,
    markConfigurationLoaded,
    markPlanningArtifactsLoaded,
    handleSessionHistoryReadyChange
  }
}
