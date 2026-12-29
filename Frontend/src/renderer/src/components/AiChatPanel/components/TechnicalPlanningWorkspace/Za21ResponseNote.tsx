import { InfoCircleOutlined } from '@ant-design/icons'
import { Popover } from 'antd'
import type { ReactElement } from 'react'
import { cx } from '../../../../utils'
import './Za21ResponseNote.less'

const example = JSON.stringify({
  returnCode: 'SUC0000',
  errorMsg: '',
  body: { currentTime: '09:30:00', timezone: 'Asia/Shanghai' }
}, null, 2)

/** 在计划阶段解释业务字段与 ZA21 实际响应的关系，示例不参与契约生成或保存。 */
export function Za21ResponseNote(): ReactElement {
  return (
    <span className="pc-za21-note">
      仅展示业务数据（body），实际接口使用 ZA21 <code>BeeResponseEntity&lt;T&gt;</code> 包装。
      <Popover
        trigger={['hover', 'focus', 'click']}
        placement="bottomRight"
        overlayClassName="pc-za21-popover"
        content={
          <div className="pc-za21-example">
            <strong>ZA21 响应示例</strong>
            <p>T 表示 body 中业务数据的类型。returnCode 为 SUC0000 表示成功。</p>
            <pre>{example}</pre>
          </div>
        }
      >
        <button type="button" className={cx('technical-plan-transport-help')} aria-label="查看 ZA21 响应示例">
          <InfoCircleOutlined aria-hidden="true" />
        </button>
      </Popover>
    </span>
  )
}
