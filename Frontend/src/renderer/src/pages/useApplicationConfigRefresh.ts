import { useEffect, type Dispatch, type SetStateAction } from 'react'
import { message } from 'antd'
import type { ApplicationConfig } from '../typings'
import { APPLICATION_CONFIG_REFRESHED_EVENT } from '../service/applicationConfigOperation'
import { loadWorkspaceApplicationConfig } from '../service/applicationStorage'

/** 配置提交完成后只读刷新当前工作区，阻止后续卡片继续消费过期快照。 */
export function useApplicationConfigRefresh(
  workspaceRoot: string,
  setApplication: Dispatch<SetStateAction<ApplicationConfig>>
): void {
  useEffect(() => {
    let active = true
    let refreshId = 0
    /** 只响应当前工作区的配置刷新通知，过期读取不得污染已切换应用。 */
    const refresh = (event: Event): void => {
      if ((event as CustomEvent<{ workspaceRoot: string }>).detail.workspaceRoot !== workspaceRoot) return
      const currentRefreshId = ++refreshId
      void loadWorkspaceApplicationConfig(workspaceRoot).then((schema) => {
        if (!active || currentRefreshId !== refreshId) return
        // 配置刷新只更新设置字段；分支、规划线程和生命周期仍由各自业务维护。
        setApplication((current) => ({
          ...current,
          appName: schema.appName,
          name: schema.appName,
          appIcon: schema.appIcon,
          repoUrl: schema.repoUrl,
          theme: schema.theme,
          auth: schema.auth,
          authorization: schema.authorization,
          datasource: schema.datasource,
          engineering: schema.engineering,
          runiu: schema.runiu,
          managedDatabase: schema.managedDatabase,
          configRevision: schema.configRevision
        }))
      }).catch(() => {
        if (active && currentRefreshId === refreshId) message.error('应用配置读取失败，请重新打开应用。')
      })
    }
    window.addEventListener(APPLICATION_CONFIG_REFRESHED_EVENT, refresh)
    return () => {
      active = false
      window.removeEventListener(APPLICATION_CONFIG_REFRESHED_EVENT, refresh)
    }
  }, [workspaceRoot, setApplication])
}
