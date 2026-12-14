import assert from 'node:assert/strict'
import { test } from 'node:test'
import { Input } from 'antd'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { installRendererDom } from './rendererDomHarness'
import { beginDevelopmentProcess, endDevelopmentProcess, receiveDevelopmentProcess } from '../src/renderer/src/service/developmentProcess'
import type { VerificationReport } from '../src/renderer/src/service/pageArtifacts'
import { PageAcceptanceCriteria, PageRelatedEntities } from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactSections'
import PageArtifactDescription from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactDescription'

const catalog = { pages: [], outlineLocked: false, onPageSelect: () => undefined }
const details = { access: '需登录', actions: [], businessRules: [] }
const processTarget = { workspaceRoot: '/workspace', type: 'page' as const, targetId: 'orders' }
const criteria = [
  { id: 'browse.sorted', title: '【浏览订单】最新订单排在首位' },
  { id: 'filter.sorted', title: '【筛选订单】最新订单排在首位' }
]

test('页面说明按实际行高独立展开和收起，三行列表直接显示，宽度改变后重新判断', () => {
  const restore = installRendererDom()
  const page = {
    ...details, goal: '在当前页查看订单、查询状态并跟踪处理进度。',
    informationItems: ['编号', '状态', '金额'].map((label) => ({ id: label, label, description: '' })),
    businessRules: [{ id: 'order', name: '下单', text: '第一条\n第二条\n第三条\n第四条' }]
  }
  const goal = { offsetHeight: 96 }
  const observers = new Set<() => void>()
  Object.assign(window, {
    getComputedStyle: () => ({ lineHeight: '24px' }),
    requestAnimationFrame: (callback: () => void) => callback(),
    ResizeObserver: class {
      /** 保存当前栏的测量回调。 */
      constructor(private measure: () => void) {}
      /** 模拟开始监听正文尺寸。 */
      observe(): void { observers.add(this.measure) }
      /** 取消已卸载栏目的测量。 */
      disconnect(): void { observers.delete(this.measure) }
    }
  })
  let mounted: ReactTestRenderer | undefined
  try {
    act(() => {
      mounted = create(createElement(PageArtifactDescription, { page, catalog }), {
        /** 模拟四行正文、含两个间距的三行列表和单行短文。 */
        createNodeMock: (element) => {
          if (element.type !== 'div' || !element.props.id) return null
          const content = element.props.children
          if (content === page.goal) return goal
          if (content.type === 'ul') return { offsetHeight: content.props.children.length === 3 ? 80 : 96 }
          return { offsetHeight: 24 }
        }
      })
    })
    /** 读取每个开关对应的栏目和当前展开状态。 */
    const toggles = () => mounted!.root.findAllByType('button').map(({ props }) => [props['aria-label'], props['aria-expanded']])
    const [purpose, rules] = mounted!.root.findAllByType('button')
    assert.deepEqual(toggles(), [['展开页面用途', false], ['展开业务规则', false]])
    // 按钮只显示方向图标，读屏仍可获取动作和栏目名。
    assert.equal(purpose.children.length, 1)
    assert.equal(purpose.findByType('svg').props['data-icon'], 'down')
    act(() => purpose.props.onClick())
    assert.deepEqual(toggles(), [['收起页面用途', true], ['展开业务规则', false]])
    assert.equal(purpose.children.length, 1)
    assert.equal(purpose.findByType('svg').props['data-icon'], 'up')
    act(() => rules.props.onClick())
    assert.deepEqual(toggles(), [['收起页面用途', true], ['收起业务规则', true]])
    act(() => rules.props.onClick())
    assert.deepEqual(toggles(), [['收起页面用途', true], ['展开业务规则', false]])
    goal.offsetHeight = 72
    act(() => observers.forEach((measure) => measure()))
    assert.deepEqual(toggles(), [['展开业务规则', false]])
    goal.offsetHeight = 96
    act(() => observers.forEach((measure) => measure()))
    assert.deepEqual(toggles(), [['展开页面用途', false], ['展开业务规则', false]])
  } finally {
    act(() => mounted?.unmount())
    restore()
  }
})

test('页面和实体链接使用目录身份，组合操作保留步骤、角色和业务原文', () => {
  const target = { pageId: 'other', label: '详情', path: '/other', key: 'other', purpose: '查看详情', designed: false }
  const entity = { id: 'order', label: '订单', purpose: '订单信息', dataSourceType: 'database' }
  const selected: unknown[] = []
  const links = {
    pages: [target], entities: [entity], outlineLocked: false,
    onPageSelect: (value: unknown) => selected.push(value),
    onEntitySelect: (value: unknown) => selected.push(value)
  }
  const page = {
    goal: '查看订单', access: '需登录', informationItems: [],
    businessRules: [{ id: 'sort', name: '排序', text: '按创建时间排序' }],
    actions: [{ id: 'open', name: '提交并查看', defaultRoles: ['管理员'], requiresConfirmation: false,
      steps: [{ text: '保存', requiresConfirmation: true, target: null },
        { text: '查看', requiresConfirmation: false, target: { id: 'other', name: '详情' } }] }]
  }
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  try {
    act(() => { mounted = create(createElement(PageArtifactDescription, { page, catalog: links })) })
    const html = renderToStaticMarkup(createElement(PageArtifactDescription, { page, catalog: links }))
    assert.match(html, /需登录[\s\S]*需确认[\s\S]*保存[\s\S]*查看[\s\S]*管理员[\s\S]*按创建时间排序/)
    act(() => mounted!.root.findByType('button').props.onClick())
    act(() => mounted!.update(createElement(PageArtifactDescription, { page, catalog: { ...links, outlineLocked: true } })))
    assert.equal(mounted!.root.findAllByType('button').length, 0)
    act(() => mounted!.update(createElement(PageRelatedEntities, {
      entities: [{ id: 'order', name: '订单' }], catalog: links, onReload: () => undefined
    })))
    act(() => mounted!.root.findByType('button').props.onClick())
    assert.deepEqual(selected, [target, entity])
  } finally {
    act(() => mounted?.unmount())
    restore()
  }
})

test('验收表默认待验收，实时进度只按本页复合标识统计，折叠时也保持更新', () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const runId = 'acceptance-table'
  beginDevelopmentProcess(runId, processTarget.workspaceRoot)
  /** 模拟顺序不同且包含跳转目标的整页验收事件。 */
  const receive = (status: string): void => receiveDevelopmentProcess(runId, {
    runId, nodeName: 'feature_verification', attempt: 1, status: 'running',
    scope: { type: 'page', targetId: 'orders' },
    rows: [
      { id: 'filter.sorted', status, title: '最新订单排在首位', evidence: [] },
      { id: 'view.detail', status: 'passed', title: '展示选中订单', evidence: [] },
      { id: 'browse.sorted', status: 'failed', title: '最新订单排在首位', evidence: [] }
    ]
  })
  try {
    act(() => { mounted = create(createElement(PageAcceptanceCriteria, { criteria, processTarget })) })
    const button = mounted!.root.findByType('h3').findByType('button')
    const progress = mounted!.root.findByType('progress')
    /** 仅取表格的实际状态列，避免汇总数字掩盖跨行错配。 */
    const states = () => mounted!.root.findByType('tbody').findAllByType('tr').map((tr) => tr.props['data-status'])
    assert.equal(button.props['aria-expanded'], true)
    assert.equal(progress.props.max, 2)
    assert.equal(progress.props.value, 0)
    assert.deepEqual(states(), ['pending', 'pending'])
    act(() => receive('running'))
    assert.deepEqual(states(), ['failed', 'running'])
    assert.equal(progress.props.value, 1)
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /展示选中订单/)
    act(() => button.props.onClick())
    assert.equal(button.props['aria-expanded'], false)
    assert.equal(mounted!.root.findAllByType('table').length, 0)
    act(() => receive('passed'))
    assert.equal(progress.props.value, 2)
    assert.ok(button.findAllByType('span').some((span) => span.children.join('') === '已通过 1/2'))
    act(() => button.props.onClick())
    assert.equal(button.props['aria-expanded'], true)
    assert.deepEqual(states(), ['failed', 'passed'])
    act(() => receive('repairing'))
    assert.deepEqual(states(), ['failed', 'repairing'])
    act(() => receive('rechecking'))
    assert.deepEqual(states(), ['failed', 'rechecking'])
    assert.equal(progress.props.value, 1)
    act(() => endDevelopmentProcess(runId))
    assert.deepEqual(states(), ['pending', 'pending'])
  } finally {
    endDevelopmentProcess(runId)
    act(() => mounted?.unmount())
    restore()
  }
})

test('验收标准可组合筛选状态、原文和关联页，序号和汇总不变，切换条件回到表格顶部', () => {
  const restore = installRendererDom()
  const scroll = { scrollTop: 0 }
  let mounted: ReactTestRenderer | undefined
  try {
    act(() => {
      mounted = create(createElement(PageAcceptanceCriteria, {
        processTarget, criteria: [
          { ...criteria[0], verificationPage: '订单详情页', result: 'passed' },
          { ...criteria[1], waitingFor: ['订单详情页'] },
          { id: 'edit.save', title: '保存订单编号 ID', waitingFor: ['订单编辑页'] }
        ]
      }), {
        /** 只模拟验收标准列表的滚动位置。 */
        createNodeMock: (element) => element.props['aria-label'] === '验收标准列表' ? scroll : null
      })
    })
    const root = mounted!.root
    const filters = root.findByProps({ 'aria-label': '按验收状态筛选' }).findAllByType('button')
    /** 读取可见验收项的原始序号，不包含表头与无匹配提示行。 */
    const numbers = () => root.findByType('tbody').findAllByType('tr')
      .filter((row) => row.props['data-status']).map((row) => row.findAllByType('td')[0].findByType('span').children[0])
    /** 模拟输入关键词或清空搜索框。 */
    const search = (value: string) => act(() => root.findByType(Input).props.onChange({ target: { value } }))
    assert.deepEqual(filters.map((button) => button.children[0]), ['全部', '已通过', '暂缓验收'])
    assert.deepEqual(filters.map((button) => button.findByType('span').children[0]), ['3', '1', '2'])
    assert.deepEqual(numbers(), ['01', '02', '03'])
    scroll.scrollTop = 200
    act(() => filters[2].props.onClick())
    assert.equal(scroll.scrollTop, 0)
    assert.equal(filters[2].props['aria-pressed'], true)
    assert.deepEqual(numbers(), ['02', '03'])
    scroll.scrollTop = 80
    search(' 订单详情页 ')
    assert.equal(scroll.scrollTop, 0)
    assert.deepEqual(numbers(), ['02'])
    search('id')
    assert.deepEqual(numbers(), ['03'])
    act(() => filters[1].props.onClick())
    assert.match(JSON.stringify(mounted!.toJSON()), /没有符合筛选条件的验收项/)
    assert.equal(root.findByType('progress').props.value, 1)
    assert.equal(root.findByType('progress').props.max, 1)
    search('')
    assert.deepEqual(numbers(), ['01'])
    act(() => filters[0].props.onClick())
    assert.deepEqual(numbers(), ['01', '02', '03'])
  } finally {
    act(() => mounted?.unmount())
    restore()
  }
})

test('重开按有效报告显示，人工核对、跳过、旧轮次和临时状态不产生通过结论', () => {
  const report: VerificationReport = {
    id: 'report', pageId: 'orders', reviewed: true, elapsedMs: 1200, error: '',
    rows: [
      { ...criteria[1], status: 'review', detail: '待确认', evidence: [] },
      { ...criteria[0], status: 'passed', detail: '已排序', evidence: [] }
    ]
  }
  const flow = { stage: 'unit_test', status: 'pending', action: 'unit_test', verification: report } as const
  const props = { criteria, processTarget, flow }
  const html = renderToStaticMarkup(createElement(PageAcceptanceCriteria, props))
  assert.match(html, /已验收 2\/2[\s\S]*已通过 1\/2/)
  assert.match(html, /浏览订单[\s\S]*已通过[\s\S]*筛选订单[\s\S]*待验证/)
  const skipped = renderToStaticMarkup(createElement(PageAcceptanceCriteria, {
    ...props, flow: { ...flow, verification: undefined, verificationSkipped: true }
  }))
  assert.match(skipped, /已跳过/)
  assert.doesNotMatch(skipped, /已通过|<progress|待验收/)
  for (const stage of ['planning', 'build', 'feature_verification'] as const) {
    const restarting = renderToStaticMarkup(createElement(PageAcceptanceCriteria, { ...props, runtime: { stage } }))
    assert.match(restarting, /已验收 0\/2[\s\S]*已通过 0\/2/)
  }
  report.rows[0].status = 'running'
  const interrupted = renderToStaticMarkup(createElement(PageAcceptanceCriteria, props))
  assert.match(interrupted, /已验收 1\/2[\s\S]*待验收/)
  assert.doesNotMatch(interrupted, /验收中/)
  const empty = renderToStaticMarkup(createElement(PageAcceptanceCriteria, { ...props, criteria: [] }))
  assert.match(empty, /暂无关联的验收标准/)
  assert.doesNotMatch(empty, /<table|<progress/)
})

test('跨页等待与本页跳过分开统计，并展示最后完成页面的实际结论', () => {
  const flow = { stage: 'unit_test', status: 'pending', action: 'unit_test', verificationSkipped: true } as const
  const html = renderToStaticMarkup(createElement(PageAcceptanceCriteria, {
    processTarget, flow, criteria: [
      criteria[0],
      { id: 'view.detail', title: '展示订单', waitingFor: ['订单详情页', '订单编辑页'] },
      { id: 'create.save', title: '保存订单', verificationPage: '新增页', result: 'passed' }
    ]
  }))
  assert.match(html, /暂缓 1 项[\s\S]*已验收 1\/2[\s\S]*已通过 1\/2/)
  assert.match(html, /已跳过[\s\S]*等待订单详情页、订单编辑页完成代码开发[\s\S]*暂缓验收/)
  assert.match(html, /由「新增页」验收[\s\S]*已通过/)
})

test('页面说明使用真实用途和信息项，展示内容行没有图标，不增加验收或技术区域', () => {
  const page = {
    ...details,
    goal: '在当前页查看订单并了解处理进度。',
    informationItems: [
      { id: 'list', label: '订单列表', description: '展示订单编号和状态。' },
      { id: 'detail', label: '订单详情', description: '展示选中订单的详细内容。' },
      { id: 'feedback', label: '查询提示', description: '没有订单时显示暂无订单。' }
    ]
  }
  const html = renderToStaticMarkup(createElement(PageArtifactDescription, { page, catalog }))
  for (const label of ['页面说明', '页面用途', '展示内容', page.goal,
    ...page.informationItems.flatMap((item) => [item.label, item.description])]) {
    assert.ok(html.includes(label), label)
  }
  assert.equal((html.match(/<li>/g) || []).length, 3)
  assert.match(html, /订单列表：展示订单编号和状态。/)
  assert.ok(html.indexOf('订单列表') < html.indexOf('订单详情'))
  const functions = html.slice(html.indexOf('<ul'), html.indexOf('</ul>'))
  assert.doesNotMatch(functions, /anticon|<svg|<img/)
  assert.doesNotMatch(html, /验收|关联接口|页头|页脚|API|JSON/)
})

test('单列功能列表只展示一次相同文案，只有一个字段时保留该字段', () => {
  const header = '所属游戏名称、攻略标题与更新时间'
  const html = renderToStaticMarkup(createElement(PageArtifactDescription, {
    catalog, page: { ...details,
      goal: '阅读攻略',
      informationItems: [
        { id: 'header', label: header, description: header },
        { id: 'body', label: '攻略正文', description: '' },
        { id: 'hint', label: '', description: '攻略不存在' }
      ]
    }
  }))
  assert.equal(html.split(header).length - 1, 1)
  assert.match(html, />攻略正文<\/li>/)
  assert.match(html, />攻略不存在<\/li>/)
  assert.doesNotMatch(html, /<dt|<dd|暂未记录展示内容/)
})

test('缺少用途或功能内容时明确展示未记录，不推断页面能力', () => {
  const empty = renderToStaticMarkup(createElement(PageArtifactDescription, {
    catalog, page: { ...details, goal: '', informationItems: [] }
  }))
  assert.match(empty, /暂未记录页面用途/)
  assert.match(empty, /暂未记录展示内容/)
  assert.doesNotMatch(empty, /<ul/)
  const missingDescription = renderToStaticMarkup(createElement(PageArtifactDescription, {
    catalog, page: { ...details, goal: '查看订单', informationItems: [{ id: 'orders', label: '', description: '' }] }
  }))
  assert.match(missingDescription, /暂未记录展示内容/)
})
