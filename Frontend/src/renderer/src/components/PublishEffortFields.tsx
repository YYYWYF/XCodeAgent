import { Input, Select } from 'antd'
import { useId } from 'react'
import type { BaselineDevelopmentMethod, VersionEffortDraft, VersionEffortErrors } from '../service/versionPublish'
import { cx } from '../utils'

const BASELINE_METHODS: { value: BaselineDevelopmentMethod; label: string }[] = [
  { value: 'traditional', label: '传统编码' },
  { value: 'low_code', label: '低代码' }
]

type PublishEffortFieldsProps = {
  draft: VersionEffortDraft
  disabled: boolean
  errors: VersionEffortErrors
  onChange: (value: VersionEffortDraft, field: keyof VersionEffortDraft) => void
}

/** 在变更说明下常驻耗时控件，并展示点击提交后返回的字段提示。 */
export default function PublishEffortFields({ draft, disabled, errors, onChange }: PublishEffortFieldsProps): JSX.Element {
  const id = useId()

  /** 为两个数字字段绑定相同的步进、原始输入和错误提示。 */
  const numberField = (field: 'studioPersonDays' | 'baselinePersonDays'): JSX.Element => {
    const error = errors[field]
    return (
      <div className={cx('publish-effort-number')}>
        <Input
          id={`${id}-${field}`}
          type="number"
          inputMode="decimal"
          min={0.5}
          max={999999999.5}
          step={0.5}
          placeholder="请输入"
          disabled={disabled}
          status={error ? 'error' : undefined}
          aria-invalid={!!error}
          aria-describedby={error ? `${id}-${field}-error` : `${id}-hint`}
          value={draft[field]}
          onChange={(event) => onChange({ ...draft, [field]: event.currentTarget.value }, field)}
        />
        {error && (
          <span id={`${id}-${field}-error`} className={cx('publish-effort-error')} role="alert">
            {error}
          </span>
        )}
      </div>
    )
  }

  const methodError = errors.baselineMethod
  return (
    <div className={cx('publish-effort-fields')}>
      <div className={cx('publish-effort-row', 'publish-effort-current')}>
        <label htmlFor={`${id}-studioPersonDays`} className={cx('publish-effort-label')}>
          <span aria-hidden="true">*</span>开发耗时（人天）
        </label>
        {numberField('studioPersonDays')}
      </div>
      <div className={cx('publish-effort-row')}>
        <label htmlFor={`${id}-baselinePersonDays`} className={cx('publish-effort-label')}>
          <span aria-hidden="true">*</span>以往开发耗时（人天）
        </label>
        <div className={cx('publish-effort-method')}>
          <Select<BaselineDevelopmentMethod>
            aria-label="以往开发方式"
            aria-invalid={!!methodError}
            aria-describedby={methodError ? `${id}-method-error` : `${id}-hint`}
            placeholder="请选择开发方式"
            value={draft.baselineMethod}
            options={BASELINE_METHODS}
            disabled={disabled}
            status={methodError ? 'error' : undefined}
            onChange={(baselineMethod) => onChange({ ...draft, baselineMethod }, 'baselineMethod')}
          />
          {methodError && (
            <span id={`${id}-method-error`} className={cx('publish-effort-error')} role="alert">{methodError}</span>
          )}
        </div>
        {numberField('baselinePersonDays')}
      </div>
      <p id={`${id}-hint`} className={cx('publish-effort-hint')}>
        首次发布必填，同一版本补推可留空。人天按 0.5 递增，以往耗时按相同工作范围估算。
      </p>
    </div>
  )
}
