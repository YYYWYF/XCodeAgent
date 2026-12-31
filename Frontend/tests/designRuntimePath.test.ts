import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import vm from 'node:vm'

import { resolveDesignRuntimeFile } from '../src/main/designRuntimePath'
import { compileTsx } from '../src/renderer/src/components/DesignRenderer/compileTsx'

// 专用协议只允许 iframe 文档及其 runtime bundle，不能成为任意本地文件读取入口。
assert.equal(
  resolveDesignRuntimeFile('devagentstudio-design://runtime/design-frame.html', '/bundle'),
  join('/bundle', 'design-frame.html')
)
assert.equal(
  resolveDesignRuntimeFile('devagentstudio-design://runtime/antd5-runtime.js', '/bundle'),
  join('/bundle', 'antd5-runtime.js')
)
assert.equal(
  resolveDesignRuntimeFile('devagentstudio-design://runtime/material-html-frame.html', '/bundle'),
  join('/bundle', 'material-html-frame.html')
)
assert.equal(resolveDesignRuntimeFile('devagentstudio-design://runtime/secret.txt', '/bundle'), null)
assert.equal(resolveDesignRuntimeFile('devagentstudio-design://runtime/../secret.txt', '/bundle'), null)
assert.equal(resolveDesignRuntimeFile('devagentstudio-design://other/design-frame.html', '/bundle'), null)
assert.equal(resolveDesignRuntimeFile('file:///bundle/design-frame.html', '/bundle'), null)

// 回归：设计稿 `import dayjs from 'dayjs'` 经 sucrase 转译后必须能直接调用 dayjs(s)，不报 `_dayjs2.default.call is not a function`。
const bundlePath = resolve(process.cwd(), 'src/renderer/public/design-runtime/antd5-runtime.js')
const bundle = readFileSync(bundlePath, 'utf8')
const stubEl = () => ({
  style: {}, setAttribute() {}, getAttribute() { return null }, appendChild() {}, removeChild() {},
  insertBefore() {}, querySelector() { return null }, querySelectorAll() { return [] },
  addEventListener() {}, removeEventListener() {}, classList: { add() {}, remove() {} }
})
const ctx = vm.createContext({
  console, setTimeout, clearTimeout, setInterval, clearInterval, queueMicrotask,
  URL, URLSearchParams, TextEncoder, TextDecoder,
  navigator: { userAgent: 'Mozilla/5.0' },
  document: {
    createElement: stubEl, createElementNS: stubEl, createTextNode: () => ({}),
    head: stubEl(), body: stubEl(), documentElement: stubEl(),
    querySelector: () => null, querySelectorAll: () => [], getElementsByTagName: () => [],
    addEventListener: () => {}
  },
  matchMedia: () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }),
  process: { env: { NODE_ENV: 'production' }, versions: {}, platform: 'browser' }
})
Object.assign(ctx, { window: ctx, self: ctx, globalThis: ctx })
vm.runInContext(bundle, ctx)
const compiled = compileTsx(`
import React from 'react'
import dayjs from 'dayjs'
const parseD = (s: string) => dayjs(s)
export default function Demo() {
  return parseD('2026-11-30').add(1, 'day').format('YYYY-MM-DD')
}
`)
vm.runInContext(compiled, ctx)
assert.equal((ctx as { __DESIGN_COMPONENT__: () => string }).__DESIGN_COMPONENT__(), '2026-12-01')

console.log('Design runtime protocol paths and dayjs interop passed')
