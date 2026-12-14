import type { PageArtifactOverview } from '../src/renderer/src/service/pageArtifacts'

/** 为只验证开发进度的用例补齐当前概览的数据结构。 */
export function emptyPageDetails(): Pick<PageArtifactOverview['page'],
  'informationItems' | 'access' | 'actions' | 'businessRules' | 'acceptanceCriteria'> {
  return { informationItems: [], access: '', actions: [], businessRules: [], acceptanceCriteria: [] }
}

/** 无关联目标时仍保留与实际工作台一致的目录入口。 */
export const emptyPageCatalog = {
  pages: [], entities: [], outlineLocked: false,
  onPageSelect: () => undefined, onEntitySelect: () => undefined
}
