import { useSyncExternalStore } from 'react'
import { developmentProcessSnapshot, subscribeDevelopmentProcess,
  type DevelopmentProcessTarget, type DevelopmentProcessSnapshot } from '../../../service/developmentProcess'

/** 只订阅当前产物的临时现场；切换页面或重开工作台不会从历史恢复记录。 */
export function useDevelopmentProcess(target?: DevelopmentProcessTarget): DevelopmentProcessSnapshot | undefined {
  return useSyncExternalStore(subscribeDevelopmentProcess, () => developmentProcessSnapshot(target), () => undefined)
}
