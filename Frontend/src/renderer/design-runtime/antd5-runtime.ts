/**
 * antd5 runtime bundle 入口。
 *
 * 这个文件被独立打包成一个 IIFE bundle（见 scripts/build-design-runtime.mjs），
 * 产物放在 public/design-runtime/antd5-runtime.js，供同源空白 iframe 注入。
 *
 * 它把 React、ReactDOM、antd5、@ant-design/icons、@ant-design/pro-components
 * 挂到 iframe 的 window 上，作为设计稿 .tsx 里 bare import 的运行时来源——
 * 由 DesignRenderer 在编译期把 `import { Button } from 'antd'` 这类引用改写
 * 成对 window 全局的具名取值。
 *
 * 注意：这里的 antd5 是通过 npm alias 装的 `antd5`（即 antd@5），与主工程
 * renderer 使用的 antd4 完全隔离——本入口只进 design-runtime bundle，绝不
 * 进入主 renderer chunk，因此两套 antd 不会在同一个 React 实例里冲突。
 */

import * as React from 'react'
import * as ReactDOM from 'react-dom'
import * as ReactDOMClient from 'react-dom/client'
import * as antd from 'antd5'
import * as antdIcons from '@ant-design/icons'
import * as proComponents from '@ant-design/pro-components'
import * as dayjs from 'dayjs'

type DayjsLike = { isValid: () => boolean }
type DayjsCallable = (input?: unknown) => DayjsLike

const dayjsFn: DayjsCallable =
  (dayjs as unknown as { default?: DayjsCallable }).default ?? (dayjs as unknown as DayjsCallable)

/**
 * 将设计稿中常见的字符串、Date 或时间戳安全转换为合法 dayjs 实例，
 * 避免 antd v5 rc-picker 调用 `value.isValid()` 时抛出 `TypeError: e.isValid is not a function`。
 */
function coerceDayjsValue(value: unknown, allowTimeOnly = false): unknown {
  if (value === undefined) return undefined
  if (value === null || value === '') return null
  if (typeof value === 'object' && typeof (value as Partial<DayjsLike>).isValid === 'function') {
    return (value as DayjsLike).isValid() ? value : null
  }
  const isDateObj = value instanceof Date || Object.prototype.toString.call(value) === '[object Date]'
  if (typeof value === 'string' || typeof value === 'number' || isDateObj) {
    const trimmed = typeof value === 'string' ? value.trim() : isDateObj ? (value as Date).getTime() : value
    if (trimmed === '') return null
    const parsed = dayjsFn(trimmed)
    if (parsed && typeof parsed.isValid === 'function' && parsed.isValid()) return parsed
    // TimePicker 常见传入纯时间字符串（如 "09:30" / "09:30:00"），补全基准日期再解析。
    if (allowTimeOnly && typeof trimmed === 'string' && /^\d{1,2}:\d{2}(:\d{2})?$/.test(trimmed)) {
      const timeParsed = dayjsFn(`1970-01-01 ${trimmed}`)
      if (timeParsed && typeof timeParsed.isValid === 'function' && timeParsed.isValid()) return timeParsed
    }
    return null
  }
  return null
}

/** 将 RangePicker 的起止日期数组安全转换为 dayjs 元组，非法项降级为 null 而不白屏。 */
function coerceDayjsRange(value: unknown, allowTimeOnly = false): unknown {
  if (value === undefined) return undefined
  if (value === null || value === '') return null
  if (!Array.isArray(value)) return null
  return value.map((item) => coerceDayjsValue(item, allowTimeOnly))
}

const PICKER_DATE_PROPS = ['value', 'defaultValue', 'pickerValue', 'defaultPickerValue'] as const

/** 包装单值日期/时间选择器，在渲染前自动规范日期属性类型并保留 ref 透传。 */
function wrapSinglePicker<P extends Record<string, unknown>>(
  Original: React.ComponentType<P>,
  allowTimeOnly = false
): React.ForwardRefExoticComponent<React.PropsWithoutRef<P> & React.RefAttributes<unknown>> {
  const SafePicker = React.forwardRef<unknown, P>((props, ref) => {
    const normalized: Record<string, unknown> = { ...props }
    const isMultiple = Boolean(normalized.multiple)
    for (const key of PICKER_DATE_PROPS) {
      if (key in normalized && normalized[key] !== undefined) {
        const raw = normalized[key]
        normalized[key] =
          isMultiple && Array.isArray(raw)
            ? raw.map((item) => coerceDayjsValue(item, allowTimeOnly)).filter(Boolean)
            : coerceDayjsValue(raw, allowTimeOnly)
      }
    }
    return React.createElement(Original as React.ComponentType<Record<string, unknown>>, { ...normalized, ref })
  })
  SafePicker.displayName = `Safe${Original.displayName || Original.name || 'Picker'}`
  return SafePicker
}

/** 包装区间选择器，自动将字符串/Date 区间数组规范为 dayjs 元组。 */
function wrapRangePicker<P extends Record<string, unknown>>(
  Original: React.ComponentType<P>,
  allowTimeOnly = false
): React.ForwardRefExoticComponent<React.PropsWithoutRef<P> & React.RefAttributes<unknown>> {
  const SafeRange = React.forwardRef<unknown, P>((props, ref) => {
    const normalized: Record<string, unknown> = { ...props }
    for (const key of PICKER_DATE_PROPS) {
      if (key in normalized && normalized[key] !== undefined) {
        normalized[key] = coerceDayjsRange(normalized[key], allowTimeOnly)
      }
    }
    return React.createElement(Original as React.ComponentType<Record<string, unknown>>, { ...normalized, ref })
  })
  SafeRange.displayName = `Safe${Original.displayName || Original.name || 'RangePicker'}`
  return SafeRange
}

const REACT_COMPONENT_KEYS = new Set(['$$typeof', 'render', 'displayName', 'propTypes', 'defaultProps'])

/** 只复制原组件的静态成员（如 generatePicker），绝不覆盖 forwardRef 自身的 render 与 $$typeof。 */
function copyStaticProps<T extends object>(
  target: T,
  source: Record<string, unknown>,
  overrides: Record<string, unknown>
): T {
  for (const key of Object.keys(source)) {
    if (!REACT_COMPONENT_KEYS.has(key)) {
      ;(target as Record<string, unknown>)[key] = source[key]
    }
  }
  return Object.assign(target, overrides)
}

/** 构造带日期容错包装的 antd 命名空间，保持全部静态子组件（RangePicker/MonthPicker 等）完整可用。 */
function createSafeAntd(): typeof antd {
  const OrigDatePicker = antd.DatePicker as unknown as React.ComponentType<Record<string, unknown>> & Record<string, unknown>
  const OrigTimePicker = antd.TimePicker as unknown as React.ComponentType<Record<string, unknown>> & Record<string, unknown>
  const SafeTimePicker = copyStaticProps(
    wrapSinglePicker(OrigTimePicker, true),
    OrigTimePicker,
    OrigTimePicker.RangePicker
      ? { RangePicker: wrapRangePicker(OrigTimePicker.RangePicker as React.ComponentType<Record<string, unknown>>, true) }
      : {}
  )
  const subPickers: Record<string, unknown> = { TimePicker: SafeTimePicker }
  if (OrigDatePicker.RangePicker) {
    subPickers.RangePicker = wrapRangePicker(OrigDatePicker.RangePicker as React.ComponentType<Record<string, unknown>>, false)
  }
  for (const name of ['MonthPicker', 'WeekPicker', 'YearPicker', 'QuarterPicker'] as const) {
    if (OrigDatePicker[name]) {
      subPickers[name] = wrapSinglePicker(OrigDatePicker[name] as React.ComponentType<Record<string, unknown>>, false)
    }
  }
  const SafeDatePicker = copyStaticProps(wrapSinglePicker(OrigDatePicker, false), OrigDatePicker, subPickers)
  return {
    ...antd,
    DatePicker: SafeDatePicker as unknown as typeof antd.DatePicker,
    TimePicker: SafeTimePicker as unknown as typeof antd.TimePicker
  }
}

const safeAntd = createSafeAntd()

// 挂到全局，供编译后的设计稿代码消费。
// 用一个命名空间对象收敛，避免污染 window 顶层过多。
// 注意：dayjs 是 CommonJS 默认函数导出，直接暴露可调用函数 dayjsFn，
// 避免 esbuild 的 `import * as dayjs` 命名空间壳（无 __esModule）被 sucrase 二次包装导致 `_dayjs2.default.call is not a function`。
const runtime = {
  React,
  ReactDOM,
  ReactDOMClient,
  antd: safeAntd,
  antdIcons,
  proComponents,
  dayjs: dayjsFn
} as const

;(globalThis as unknown as Record<string, unknown>).__DESIGN_RUNTIME__ = runtime

export default runtime
