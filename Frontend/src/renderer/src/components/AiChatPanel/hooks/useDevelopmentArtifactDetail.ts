import type { Dispatch, SetStateAction } from 'react'
import { useState } from 'react'
import type { DevelopmentPlanningApiContract, DevelopmentPlanningPageOption } from '../../../typings'
import type { ApplicationOutlineProps } from '../components/ApplicationOutline'
import { apiEndpointSelectionKey } from '../components/ApplicationOutline/outlineUtils'
import { ARTIFACT_DOCUMENTS } from '../components/ApplicationOutline/artifactDocuments'
import type { ArtifactDocumentKey } from '../components/ApplicationOutline/artifactDocuments'
import type { RightPanelLayout, RightPanelState } from '../types'
import { apiEndpointDisplayPath } from '../utils'

type ArtifactSelection = {
  applicationId: string
  defaultDocumentKey?: ArtifactDocumentKey
  label: string
  pageId?: string
  endpointKey?: string
  apiContractId?: string
  endpointId?: string
  entityId?: string
  documentKey?: ArtifactDocumentKey
}

type Options = {
  applicationId: string
  defaultDocumentKey?: ArtifactDocumentKey
  pages: DevelopmentPlanningPageOption[]
  apiContracts: DevelopmentPlanningApiContract[]
  setRightPanel: (panel?: RightPanelState) => void
  /** 打开产物详情时需要确保右侧可见；隐藏态下切回分栏，已是分栏/全宽则不动。 */
  setRightPanelLayout: Dispatch<SetStateAction<RightPanelLayout>>
}

type DevelopmentArtifactDetail = {
  openArtifactOverview: () => void
  artifactDetailLabel?: string
  apiTarget?: { apiContractId: string; endpointId: string }
  artifactOutlineProps: Pick<
    ApplicationOutlineProps,
    | 'onPageSelect'
    | 'onApiEndpointSelect'
    | 'onEntitySelect'
    | 'selectedPageId'
    | 'selectedApiEndpointKey'
    | 'selectedEntityId'
    | 'onDocumentSelect'
    | 'selectedDocumentKey'
  >
}

/** 按目录顺序优先浏览首个页面，无页面时浏览首个接口，空目录保持未选中。 */
function defaultArtifactSelection(
  applicationId: string,
  pages: DevelopmentPlanningPageOption[],
  apiContracts: DevelopmentPlanningApiContract[]
): ArtifactSelection | undefined {
  const page = pages[0]
  if (page) return { applicationId, pageId: page.pageId, label: page.label }
  const contract = apiContracts.find((item) => item.endpoints.length > 0)
  const endpoint = contract?.endpoints[0]
  if (!contract || !endpoint) return undefined
  const apiContractId = endpoint.apiContractId || contract.id
  const displayPath = apiEndpointDisplayPath(endpoint.path, contract.label)
  return {
    applicationId,
    apiContractId,
    endpointId: endpoint.id,
    endpointKey: apiEndpointSelectionKey(apiContractId, endpoint.id),
    label: `${endpoint.name || displayPath} · ${endpoint.method} ${displayPath}`.trim()
  }
}

/** 开发产物仅维护本地浏览选择，不改变会话、开发目标或工作流。 */
export function useDevelopmentArtifactDetail({
  applicationId,
  defaultDocumentKey,
  pages,
  apiContracts,
  setRightPanel,
  setRightPanelLayout
}: Options): DevelopmentArtifactDetail {
  const [selection, setSelection] = useState<ArtifactSelection>()
  // 用户的选择仅属于当前应用和入口；首帧即能打开计划文档，目录刷新保留手动选择。
  const currentSelection: ArtifactSelection | undefined =
    selection?.applicationId === applicationId && selection.defaultDocumentKey === defaultDocumentKey
      ? selection
      : defaultDocumentKey
        ? {
            applicationId,
            documentKey: defaultDocumentKey,
            label: ARTIFACT_DOCUMENTS.find((doc) => doc.key === defaultDocumentKey)!.label
          }
        : defaultArtifactSelection(applicationId, pages, apiContracts)

  /** 更新产物浏览选择，保持菜单与对应详情同时展示。 */
  const openDetail = (target: Omit<ArtifactSelection, 'applicationId'>): void => {
    setSelection({ ...target, applicationId, defaultDocumentKey })
    setRightPanel({ type: 'outline' })
    // 隐藏态下打开详情要恢复可见；已是分栏/全宽则保持用户当前布局。
    setRightPanelLayout((current) => (current === 'hidden' ? 'split' : current))
  }

  /** 点击页面只打开其事实概览，不启动正式开发任务。 */
  const onPageSelect: ApplicationOutlineProps['onPageSelect'] = (page) => {
    openDetail({ pageId: page.pageId, label: page.label })
  }

  /** 点击 API 只打开该接口的开发概览，不启动开发。 */
  const onApiEndpointSelect: ApplicationOutlineProps['onApiEndpointSelect'] = (endpoint) => {
    openDetail({
      apiContractId: endpoint.apiContractId,
      endpointId: endpoint.endpointId,
      endpointKey: endpoint.endpointKey,
      label: endpoint.label
    })
  }

  /** 点击实体打开其已保存的信息，仅更新本地浏览选择。 */
  const onEntitySelect: ApplicationOutlineProps['onEntitySelect'] = (entity) => {
    openDetail({ entityId: entity.id, label: entity.label })
  }

  /** 文档浏览只打开应用产物详情，不切换阶段或触发下游开发。 */
  const onDocumentSelect = (documentKey: ArtifactDocumentKey): void => {
    openDetail({ documentKey, label: ARTIFACT_DOCUMENTS.find((doc) => doc.key === documentKey)!.label })
  }

  return {
    /** 无关联实体时清除上次浏览对象，仅展示现有产物目录。 */
    openArtifactOverview: (): void => {
      setSelection({ applicationId, defaultDocumentKey, label: '' })
      setRightPanel({ type: 'outline' })
      setRightPanelLayout((current) => current === 'hidden' ? 'split' : current)
    },
    artifactDetailLabel: currentSelection?.label,
    apiTarget: currentSelection?.apiContractId && currentSelection.endpointId
      ? { apiContractId: currentSelection.apiContractId, endpointId: currentSelection.endpointId }
      : undefined,
    artifactOutlineProps: {
      onPageSelect,
      onApiEndpointSelect,
      onEntitySelect,
      onDocumentSelect,
      selectedDocumentKey: currentSelection?.documentKey,
      selectedPageId: currentSelection?.pageId || '',
      selectedApiEndpointKey: currentSelection?.endpointKey || '',
      selectedEntityId: currentSelection?.entityId || ''
    }
  }
}
