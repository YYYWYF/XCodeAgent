import { createContext } from 'react'
import type { RequirementMaterialMetadata } from '../../../../service/requirementMaterials'

export type DesignArtifactMaterials = {
  materials: RequirementMaterialMetadata[]
  loading: boolean
  /** 新增参考保存成功后重读材料树，不触发生成或规划同步。 */
  refresh?: () => void
}

// 产物树只读取一次材料清单，设计清单中的下拉选项共享同一份当前工作区事实。
export const DesignArtifactMaterialsContext = createContext<DesignArtifactMaterials>({ materials: [], loading: false })
