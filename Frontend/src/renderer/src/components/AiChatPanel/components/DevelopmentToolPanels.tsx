import type { ComponentProps, ReactElement } from 'react'
import FieldMappingWorkspace from './FieldMapping'
import InternalApiDebugPanel from './InternalApiDebug'
import { cx } from '../../../utils'

/** 右侧工具页签切换只改变显隐，映射草稿与调试输入保留在原组件中。 */
export default function DevelopmentToolPanels({ active, debugOpened, mapping, debug }: {
  active?: 'field-mapping' | 'internal-api-debug'
  debugOpened: boolean
  mapping: ComponentProps<typeof FieldMappingWorkspace>
  debug: ComponentProps<typeof InternalApiDebugPanel>
}): ReactElement {
  return <>
    <div className={cx('assistant-tool-content')} aria-hidden={active !== 'field-mapping'}
      style={{ display: active === 'field-mapping' ? 'flex' : 'none' }}>
      <FieldMappingWorkspace {...mapping} />
    </div>
    {debugOpened && <div className={cx('assistant-tool-content')} aria-hidden={active !== 'internal-api-debug'}
      style={{ display: active === 'internal-api-debug' ? 'flex' : 'none' }}>
      <InternalApiDebugPanel {...debug} />
    </div>}
  </>
}
