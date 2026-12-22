import { ApiOutlined } from '@ant-design/icons'
import { Form, Input, Switch } from 'antd'
import type { FormInstance } from 'antd'
import type { ReactElement } from 'react'
import { useEffect } from 'react'
import type { ApplicationDraft } from '../../typings'
import { cx } from '../../utils'

const RUNIU_TASK_DDL = `CREATE TABLE \`runiu_task\` (
   \`id\` INT NOT NULL AUTO_INCREMENT COMMENT '主键ID',
   \`ticket_id\` INT NOT NULL COMMENT '工单号',
   \`ticket_sn\` VARCHAR(64) NOT NULL COMMENT '工单SN号',
   \`status\` INT NOT NULL DEFAULT 0 COMMENT '流程系统工单处理状态',
   PRIMARY KEY (\`id\`),
   KEY \`idx_ticket_id\` (\`ticket_id\`),
   KEY \`idx_ticket_sn\` (\`ticket_sn\`)
) ENGINE=InnoDB
 DEFAULT CHARSET=utf8mb4
 COLLATE=utf8mb4_general_ci
 COMMENT='流程系统工单详情表';`

/** 新建时编辑孺牛开关，应用设置中展示已保存的状态和固定建表语句。 */
export default function RuniuConfigFields({ form, savedEnabled }: {
  form: FormInstance<ApplicationDraft>
  savedEnabled?: boolean
}): ReactElement {
  const draftEnabled = Form.useWatch(['runiu', 'enabled'], form) === true
  const enabled = savedEnabled ?? draftEnabled
  const readOnly = savedEnabled !== undefined
  const authEnabled = Form.useWatch(['auth', 'enable'], form) === true

  // 一号通关闭后立即撤销孺牛开关，避免表单保留无法提交的非法组合。
  useEffect(() => {
    if (!readOnly && !authEnabled && draftEnabled) {
      form.setFieldValue(['runiu', 'enabled'], false)
    }
  }, [authEnabled, draftEnabled, form, readOnly])

  return (
    <section className={cx('application-form-section', 'application-form-section--full', 'application-form-section--toggle')}>
      <div className={cx('application-form-section-head')}>
        <div className={cx('application-form-section-title')}>
          <span className={cx('application-form-section-icon')}>
            <ApiOutlined />
          </span>
          <span className={cx('application-form-section-text')}>孺牛系统</span>
        </div>
        {readOnly ? (
          <Switch aria-label="孺牛系统" checked={enabled} checkedChildren="启用" disabled unCheckedChildren="关闭" />
        ) : <Form.Item
          className={cx('application-form-switch')}
          name={['runiu', 'enabled']}
          valuePropName="checked"
          noStyle
        >
          <Switch
            aria-label="孺牛系统"
            checkedChildren="启用"
            disabled={!authEnabled}
            unCheckedChildren="关闭"
          />
        </Form.Item>}
      </div>
      <div className={cx('application-form-section-description')}>
        {readOnly
          ? (enabled ? '已启用孺牛。请在应用数据库中执行下方建表语句。' : '当前应用未启用孺牛。')
          : authEnabled
          ? '启用后，后续模板生成将包含孺牛调用基础代码。请先在自己的数据库中执行下方建表语句。'
          : '孺牛依赖一号通登录，请先开启一号通登录。'}
      </div>
      {enabled ? (
        <Form.Item label="孺牛工单表 DDL" className={cx('runiu-ddl-form-item')}>
          <Input.TextArea
            aria-label="孺牛工单表 DDL"
            autoSize={{ minRows: 10, maxRows: 18 }}
            readOnly
            value={RUNIU_TASK_DDL}
          />
        </Form.Item>
      ) : null}
    </section>
  )
}
