import { useEffect, useMemo, useState, type ReactElement } from 'react'
import { Alert, Spin, Typography } from 'antd'
import { SafetyCertificateOutlined } from '@ant-design/icons'
import { cx } from '../../../../utils'
import { readRequirementAuthorization, type RequirementAuthorizationPreview } from '../../../../service/requirementAuthorization'
import { declaredRequirementAuthorizationRoles, requirementAuthorizationRoles } from './RequirementAuthorizationData'
import { buildChangeStatusMap, ChangeBadge, resolveChangeStatus } from './RequirementDocSections'
import type { JsonRecord } from './TechnicalPlanDocPanelData'
import './AuthorizationSections.less'

const { Text } = Typography

/** 在第一阶段展示角色和资源默认授权；接口绑定留给技术规划，不读取 TechnicalPlan。 */
export default function RequirementAuthorizationSection({ spec, productPlan, workspaceRoot, specDiff }: {
  spec: JsonRecord; productPlan: JsonRecord; workspaceRoot?: string
  /** 跨迭代增量合并产物，用于给角色加变更徽标。 */
  specDiff?: JsonRecord
}): ReactElement {
  const inputKey = JSON.stringify([workspaceRoot, spec, productPlan])
  const [state, setState] = useState<{ key: string; data?: RequirementAuthorizationPreview; error?: string }>()
  const current = state?.key === inputKey ? state : undefined
  useEffect(() => {
    if (!workspaceRoot) return
    const controller = new AbortController()
    void readRequirementAuthorization(workspaceRoot, spec, productPlan, controller.signal).then(
      (data) => { if (!controller.signal.aborted) setState({ key: inputKey, data }) },
      (error: unknown) => {
        if (!controller.signal.aborted) setState({ key: inputKey, error: error instanceof Error ? error.message : '角色与权限读取失败。' })
      }
    )
    return () => controller.abort()
    // 输入内容变化才重编译，避免无关工作流进度反复读取；旧结果不覆盖新草稿。
  }, [inputKey])
  const declared = useMemo(
    () => declaredRequirementAuthorizationRoles(spec, productPlan),
    [spec, productPlan]
  )
  const manifestEnabled = Boolean(current?.data?.enabled)
  const showDeclaredPreview = !manifestEnabled && declared.hasDeclaredRules
  const roles = manifestEnabled
    ? requirementAuthorizationRoles(spec, productPlan, current?.data?.manifest)
    : declared.roles
  const roleStatusMap = useMemo(
    () => buildChangeStatusMap(specDiff, 'user_roles', 'id'),
    [specDiff]
  )
  return (
    <section aria-label="角色与权限" className={cx('requirement-doc-section', 'authorization-stage-section')}
      id="requirement-doc-panel-authorization" role="tabpanel">
      <div className={cx('requirement-doc-section-title')}><SafetyCertificateOutlined /> <span>角色与权限</span></div>
      {!workspaceRoot ? <Alert type="warning" showIcon message="缺少工作区，暂时无法读取权限配置。" />
        : current?.error ? <Alert type="error" showIcon message="权限资源尚未就绪" description={current.error} />
          : !current ? <Spin tip="正在读取角色与权限…" />
            : !manifestEnabled
              ? <Text type="secondary">
                  {showDeclaredPreview
                    ? '需求已声明页面或操作权限规则；进入计划阶段选择「前后端工程」时将自动开启一号通登录与权限控制。'
                    : '当前需求未配置页面或操作权限限制，以下仅展示业务角色。'}
                </Text>
              : !current.data?.ready ? <Text type="secondary">页面与操作生成后显示默认权限，请一并确认。</Text>
                : <Text type="secondary">页面与操作分别授权；未设权限要求的功能不受限制。</Text>}
      <div className={cx('authorization-stage-cards')}>
        {roles.length ? (() => {
          const rolesWithStatus = roles.map((role) => ({
            role,
            changeStatus: resolveChangeStatus(roleStatusMap.get(role.key), Boolean(specDiff)),
          }))
          const changed = rolesWithStatus.filter((r) => r.changeStatus !== 'unchanged')
          const unchanged = rolesWithStatus.filter((r) => r.changeStatus === 'unchanged')
          const showGroups = changed.length > 0 && unchanged.length > 0
          const renderCard = (r: typeof rolesWithStatus[number]): ReactElement => (
            <article className={cx('authorization-stage-card')} key={r.role.key}>
              <div className={cx('authorization-stage-card-heading')}>
                <strong>{r.role.name}</strong>
                <ChangeBadge changeStatus={r.changeStatus} />
              </div>
              {r.role.description ? <Text type="secondary">{r.role.description}</Text> : null}
              {((manifestEnabled && current?.data?.ready) || showDeclaredPreview) ? <>
                <Text type="secondary">
                  {showDeclaredPreview
                    ? `默认拥有 ${r.role.resources.length} 项权限（待计划阶段开启权限控制后生效）`
                    : `默认拥有 ${r.role.resources.length} 项权限`}
                </Text>
                {r.role.resources.map((resource) => <div className={cx('authorization-stage-resource')} key={resource.key}>
                  <Text>{resource.permissionDescription}</Text>
                  {resource.description ? <Text type="secondary">{resource.description}</Text> : null}
                </div>)}
                {!r.role.resources.length ? <Text type="secondary">该角色暂无默认授予的权限。</Text> : null}
              </> : null}
            </article>
          )
          if (!showGroups) return <>{rolesWithStatus.map((r) => renderCard(r))}</>
          return (
            <>
              <div className={cx('requirement-doc-change-group', 'is-changed')}>
                <div className={cx('requirement-doc-page-group-title')}>
                  <span className={cx('requirement-doc-page-group-badge', 'is-changed')}>
                    本次迭代变更（{changed.length}）
                  </span>
                </div>
                <div className={cx('requirement-doc-card-list')}>
                  {changed.map((r) => renderCard(r))}
                </div>
              </div>
              <div className={cx('requirement-doc-change-group', 'is-unchanged')}>
                <div className={cx('requirement-doc-page-group-title')}>
                  <span className={cx('requirement-doc-page-group-badge', 'is-unchanged')}>
                    未变更内容（{unchanged.length}）
                  </span>
                </div>
                <div className={cx('requirement-doc-card-list')}>
                  {unchanged.map((r) => renderCard(r))}
                </div>
              </div>
            </>
          )
        })() : (
          <Text type="secondary">暂无业务角色。</Text>
        )}
      </div>
    </section>
  )
}
