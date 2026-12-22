import { CaretDownOutlined, FolderOpenOutlined } from '@ant-design/icons'
import OutlineArtifactTooltip from './OutlineArtifactTooltip'
import type { DevelopmentArtifacts, DevelopmentPlanningApiContract } from '../../../../typings'
import { developmentCompletedCount } from '../../../../developmentArtifacts'
import { cx } from '../../../../utils'
import { apiEndpointDisplayPath } from '../../utils'
import type { ApplicationOutlineProps } from './index'
import { apiEndpointSelectionKey } from './outlineUtils'
import type { WorkbenchArtifactView } from './workbenchArtifactBadge'
import OutlineArtifact, { outlineArtifact } from './OutlineArtifact'
import { isDeletedStatus } from './WorkbenchChangeBadge'

type Props = {
  contract: DevelopmentPlanningApiContract
  allEndpoints: DevelopmentPlanningApiContract['endpoints']
  /** 当前迭代的分支名，用于标注接口归属。 */
  currentBranch?: string
  developmentArtifacts?: DevelopmentArtifacts
  currentArtifactStatus?: WorkbenchArtifactView
  expanded: boolean
  onToggle: () => void
  onSelect: ApplicationOutlineProps['onApiEndpointSelect']
  selectedKey: string
}

/** 展示接口分组和各接口的变更与进度，分组计数始终包含被搜索条件隐藏的接口。 */
export default function ApiOutlineGroup({
  contract,
  allEndpoints,
  currentBranch,
  developmentArtifacts,
  currentArtifactStatus,
  expanded,
  onToggle,
  onSelect,
  selectedKey
}: Props): JSX.Element {
  const completed = developmentCompletedCount(
    allEndpoints.map(
      (endpoint) =>
        developmentArtifacts?.endpoints[endpoint.apiContractId || contract.id]?.[endpoint.id]
    )
  )
  return (
    <div>
      <button
        aria-expanded={expanded}
        aria-label={`${contract.name || '未命名接口分组'}，${contract.label}`}
        className={cx('api-group-title')}
        onClick={onToggle}
        type="button"
      >
        <CaretDownOutlined className={cx(!expanded && 'collapsed')} />
        <FolderOpenOutlined />
        <span className={cx('api-group-label')}>
          {/* 分组只作为目录，不展示变更标识：变更只落在组内具体接口上。 */}
          <strong>{contract.name || '未命名接口分组'}</strong>
        </span>
        <span className={cx('development-count')}>
          {completed}/{allEndpoints.length}
        </span>
      </button>
      {expanded ? (
        <div className={cx('api-list', 'artifact-list')}>
          {contract.endpoints.map((endpoint) => {
            const endpointId = endpoint.id
            const apiContractId = endpoint.apiContractId || contract.id
            const endpointKey = apiEndpointSelectionKey(apiContractId, endpointId)
            const displayPath = apiEndpointDisplayPath(endpoint.path, contract.label)
            // 已删除的接口仍可点选：点进去执行的是清理该接口产物的删除动作，
            // 与页面的待删除项保持一致（整组删除时组内接口同样视为删除）。
            const deleted = isDeletedStatus(endpoint.changeStatus) || isDeletedStatus(contract.changeStatus)
            const view = currentArtifactStatus?.target.apiContractId === apiContractId &&
              currentArtifactStatus.target.endpointId === endpointId ? currentArtifactStatus : undefined
            const progress = developmentArtifacts?.endpoints[apiContractId]?.[endpointId]
            const name = endpoint.name || displayPath
            const artifact = outlineArtifact({
              status: deleted ? 'deleted' : endpoint.changeStatus,
              progress: view ? view.progress : progress, flow: view?.flow, runtime: view?.runtime,
              currentBranch, artifactBranch: progress?.completedBranchName
            })
            return (
              <div className={cx('api-node')} key={endpointKey}>
                <OutlineArtifactTooltip name={name} artifact={artifact} endpoint={endpoint}>
                  <button
                    aria-current={selectedKey === endpointKey ? 'true' : undefined}
                    aria-label={`${name}，${endpoint.method} ${endpoint.path}${endpoint.summary ? `，${endpoint.summary}` : ''}，${artifact.detail}`}
                    className={cx('api-row', selectedKey === endpointKey && 'selected', deleted && 'is-deleted')}
                    onClick={() => {
                      onSelect({
                        apiContractId,
                        endpointId,
                        endpointKey,
                        label: `${endpoint.name || displayPath} · ${endpoint.method} ${displayPath}`.trim()
                      })
                    }}
                    type="button"
                  >
                    <OutlineArtifact name={name} artifact={artifact} />
                  </button>
                </OutlineArtifactTooltip>
              </div>
            )
          })}
        </div>
      ) : null}
    </div>
  )
}
