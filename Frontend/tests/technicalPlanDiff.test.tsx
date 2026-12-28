import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { technicalPlanDiff } from '../src/renderer/src/components/AiChatPanel/components/DocPanel/technicalPlanDiff'
import TechnicalPlanReviewPanel from '../src/renderer/src/components/AiChatPanel/components/DocPanel/TechnicalPlanReviewPanel'

/** 构造包含共享类型和同名不同位置参数的实际 TechnicalPlan 结构。 */
function plan(): Record<string, any> {
  return {
    architecture: { frontend: 'React', backend: 'Spring', data: 'MySQL' },
    confirmation_status: 'confirmed',
    entities: [
      {
        id: 'task',
        name: '任务',
        fields: [
          { name: 'title', type: 'string', required: false },
          { name: 'status', type: 'string' }
        ]
      }
    ],
    api_contracts: [
      {
        id: 'tasks',
        name: '任务接口',
        schemas: {
          Task: {
            type: 'object',
            properties: { title: { type: 'string' }, nested: { $ref: 'Task' } },
            required: ['title']
          }
        },
        endpoints: [
          {
            id: 'list',
            name: '任务列表',
            method: 'GET',
            path: '/tasks',
            response_schema_ref: 'Task',
            parameters: [
              { name: 'id', in: 'path', required: true },
              { name: 'id', in: 'query', required: false }
            ]
          },
          {
            id: 'detail',
            name: '任务详情',
            method: 'GET',
            path: '/tasks/{id}',
            response_schema_ref: 'Task'
          }
        ]
      }
    ],
    pages: [{ pageId: 'tasks', references: { endpoint_dependencies: [{ endpoint_id: 'list' }] } }],
    authorization_manifest: { fingerprint: 'old', resources: [], bindings: { endpoints: [] } }
  }
}

test('待确认卡修订后的接口响应、删除与未变更徽标同步展示', () => {
  const before = plan(), after = plan()
  after.api_contracts[0].schemas.SubmitStatus = {
    type: 'object', properties: { status: { type: 'boolean' } }
  }
  const changed = after.api_contracts[0].endpoints[0]
  changed.response_schema_ref = 'SubmitStatus'
  changed._change_status = 'modified'
  after.api_contracts[0].endpoints[1]._change_status = 'deleted'
  after.api_contracts[0].endpoints.push({
    id: 'unchanged', name: '其他接口', method: 'GET', path: '/other',
    response_schema_ref: 'Task', _change_status: 'unchanged'
  })
  const markup = renderToStaticMarkup(createElement(TechnicalPlanReviewPanel, {
    plan: after, productPlan: {}, baseline: before
  }))
  assert.match(markup, /有变更/)
  assert.match(markup, /待删除/)
  assert.match(markup, /未变更/)
  assert.match(markup, /SubmitStatus/)
  const interfaces = technicalPlanDiff(before, after, {})[2].objects
  assert.equal(interfaces.find((item) => item.id.endsWith(':list'))?.kind, '修改')
  assert.equal(after.api_contracts[0].endpoints[1]._change_status, 'deleted')
})

test('确认事实、摘要、对象键与有身份列表的重排不产生业务差异', () => {
  const before = plan(),
    after = plan()
  after.confirmation_status = 'pending_user_confirmation'
  after.authorization_manifest.fingerprint = 'new'
  after.entities[0].fields.reverse()
  after.api_contracts[0].endpoints.reverse()
  after.architecture = { data: 'MySQL', backend: 'Spring', frontend: 'React' }
  assert.ok(technicalPlanDiff(before, after, {}).every((group) => group.objects.length === 0))
})

test('同一实体的多字段变化按一个对象统计，删除与新增保留各自真实内容', () => {
  const before = plan(),
    after = plan()
  after.entities[0].fields[0].required = true
  after.entities[0].fields[0].type = 'text'
  after.entities[0].fields.pop()
  after.entities.push({ id: 'comment', name: '评论', fields: [] })
  const entities = technicalPlanDiff(before, after, {})[1].objects
  assert.equal(entities.length, 2)
  assert.equal(entities[0].kind, '修改')
  assert.ok(
    entities[0].differences.some(
      (change) => change.path.includes('status') && change.after === undefined
    )
  )
  assert.equal(entities[1].kind, '新增')
  assert.ok(entities[1].differences.some((change) => change.after === '评论'))
})

test('共享响应类型变化标出全部受影响接口，循环引用可终止', () => {
  const before = plan(),
    after = plan()
  after.api_contracts[0].schemas.Task.properties.title.maxLength = 120
  const objects = technicalPlanDiff(before, after, {})[2].objects
  assert.equal(objects.length, 2)
  assert.ok(objects.every((item) => item.id.startsWith('endpoint:')))
  assert.ok(
    objects.every((item) =>
      item.differences[0].path.includes(
        '响应体（responseBody） → Task → 字段（properties） → title → 最长长度（maxLength）'
      )
    )
  )
})

test('类型由未引用变成被引用不伪报类型删除，集合顺序不影响差异', () => {
  const before = plan(),
    after = plan()
  before.api_contracts[0].endpoints = []
  after.api_contracts[0].schemas.Task.required = ['title']
  const objects = technicalPlanDiff(before, after, {})[2].objects
  assert.equal(objects.length, 2)
  assert.ok(objects.every((item) => item.kind === '新增' && item.id.startsWith('endpoint:')))
})

test('同名参数按位置匹配；仅名称变化且唯一的实体字段合并成一处名称变更', () => {
  const before = plan(),
    after = plan()
  after.api_contracts[0].endpoints[0].parameters[1].required = true
  after.entities[0].fields[0].name = 'subject'
  const groups = technicalPlanDiff(before, after, {})
  assert.match(groups[2].objects[0].differences[0].path, /query.id/)
  const changes = groups[1].objects[0].differences
  assert.equal(changes.length, 1)
  assert.equal(changes[0].kind, 'rename')
  assert.equal(changes[0].before, 'title')
  assert.equal(changes[0].after, 'subject')
  const markup = renderToStaticMarkup(
    createElement(TechnicalPlanReviewPanel, {
      plan: after,
      productPlan: {},
      baseline: before
    })
  )
  assert.match(markup, /技术规划章节/)
  assert.match(markup, /新建表 · 1/)
  assert.match(markup, /有变更/)
  assert.doesNotMatch(markup, /技术规划本次变更|修改前/)
})

test('嵌套 JSON Schema 的字段 key 改名合并展示，未变属性不重复展开', () => {
  const before = plan(),
    after = plan()
  after.api_contracts[0].schemas.Task.properties.subject =
    after.api_contracts[0].schemas.Task.properties.title
  delete after.api_contracts[0].schemas.Task.properties.title
  const objects = technicalPlanDiff(before, after, {})[2].objects
  assert.equal(objects.length, 2)
  for (const object of objects) {
    assert.equal(object.differences.length, 1)
    assert.equal(object.differences[0].kind, 'rename')
    assert.equal(object.differences[0].before, 'title')
    assert.equal(object.differences[0].after, 'subject')
    assert.match(object.differences[0].path, /响应体.*字段（properties）/)
  }
})

test('API 字段与实体引用同时改名时保留真实增删及引用变化', () => {
  const before = plan(),
    after = plan()
  before.api_contracts[0].schemas.Task.properties.title.entity_field_ref = 'task.title'
  after.api_contracts[0].schemas.Task.properties.subject = {
    type: 'string',
    entity_field_ref: 'task.subject'
  }
  delete after.api_contracts[0].schemas.Task.properties.title
  after.api_contracts[0].schemas.Task.required = ['subject']
  let changes = technicalPlanDiff(before, after, {})[2].objects[0].differences
  assert.ok(changes.every((change) => change.kind !== 'rename'))
  assert.ok(changes.some((change) => change.field === 'entity_field_ref' && change.before === 'task.title'))
  assert.ok(changes.some((change) => change.field === 'entity_field_ref' && change.after === 'task.subject'))
  after.api_contracts[0].schemas.Task.properties.subject.entity_field_ref = 'other.subject'
  changes = technicalPlanDiff(before, after, {})[2].objects[0].differences
  assert.ok(changes.every((change) => change.kind !== 'rename'))
})

test('API 字段改名且实体引用不变时只展示名称，required 同步改名不重复展示', () => {
  const before = plan(),
    after = plan()
  before.api_contracts[0].schemas.Task.properties.title = {
    type: 'string',
    description: '标题',
    entity_field_ref: 'task.title'
  }
  after.api_contracts[0].schemas.Task.properties.subject = {
    ...before.api_contracts[0].schemas.Task.properties.title
  }
  delete after.api_contracts[0].schemas.Task.properties.title
  after.api_contracts[0].schemas.Task.required = ['subject']
  const snapshot = JSON.stringify({ before, after })
  const objects = technicalPlanDiff(before, after, {})[2].objects
  for (const object of objects) {
    assert.equal(object.differences.length, 1)
    assert.equal(object.differences[0].kind, 'rename')
    assert.equal(object.differences[0].before, 'title')
    assert.equal(object.differences[0].after, 'subject')
    assert.equal(object.differences[0].unchanged, true)
  }
  const markup = renderToStaticMarkup(
    createElement(TechnicalPlanReviewPanel, { plan: after, productPlan: {}, baseline: before })
  )
  assert.match(markup, /有变更/)
  assert.match(markup, /subject/)
  assert.doesNotMatch(markup, /修改前|技术规划本次变更/)
  assert.equal(JSON.stringify({ before, after }), snapshot)
})

test('嵌套多字段改名合并 required，但真实必填变化仍保留', () => {
  const before = plan(),
    after = plan()
  before.api_contracts[0].schemas.Task.properties.details = {
    type: 'object',
    properties: {
      image: { type: 'string' },
      enabled: { type: 'boolean' },
      id: { type: 'integer' }
    },
    required: ['image', 'enabled', 'id']
  }
  after.api_contracts[0].schemas.Task.properties.details = {
    type: 'object',
    properties: {
      cup_image: { type: 'string' },
      active: { type: 'boolean' },
      id: { type: 'integer' }
    },
    required: ['id', 'active', 'cup_image']
  }
  let changes = technicalPlanDiff(before, after, {})[2].objects[0].differences
  assert.equal(changes.length, 2)
  assert.ok(changes.every((change) => change.kind === 'rename'))
  after.api_contracts[0].schemas.Task.properties.details.required = ['active', 'cup_image']
  changes = technicalPlanDiff(before, after, {})[2].objects[0].differences
  assert.equal(changes.length, 3)
  const required = changes.find((change) => change.field === 'required')!
  assert.deepEqual(required.before, ['image', 'enabled', 'id'])
  assert.deepEqual(required.after, ['active', 'cup_image'])
})

test('仅非名称属性完全相同的候选合并改名，其他候选与 required 仍保留', () => {
  const before = plan(),
    after = plan()
  before.api_contracts[0].schemas.Task.properties.title.entity_field_ref = 'task.title'
  after.api_contracts[0].schemas.Task.properties.subject = {
    type: 'string',
    entity_field_ref: 'task.title'
  }
  after.api_contracts[0].schemas.Task.properties.heading = {
    type: 'string',
    entity_field_ref: 'task.heading'
  }
  delete after.api_contracts[0].schemas.Task.properties.title
  after.api_contracts[0].schemas.Task.required = ['subject']
  const changes = technicalPlanDiff(before, after, {})[2].objects[0].differences
  assert.ok(changes.some((change) => change.kind === 'rename' && change.after === 'subject'))
  assert.ok(changes.some((change) => change.field === 'entity_field_ref' && change.after === 'task.heading'))
})

test('改名同时变更属性或匹配不唯一时保留增删，不隐藏实际变化', () => {
  const before = plan(),
    after = plan()
  after.entities[0].fields[0] = { name: 'subject', type: 'text', required: false }
  let changes = technicalPlanDiff(before, after, {})[1].objects[0].differences
  assert.ok(changes.every((change) => change.kind !== 'rename'))
  assert.ok(changes.some((change) => change.after === 'text'))
  before.entities[0].fields = [
    { name: 'a', type: 'string' },
    { name: 'b', type: 'string' }
  ]
  after.entities[0].fields = [
    { name: 'c', type: 'string' },
    { name: 'd', type: 'string' }
  ]
  changes = technicalPlanDiff(before, after, {})[1].objects[0].differences
  assert.ok(changes.every((change) => change.kind !== 'rename'))
  assert.ok(changes.some((change) => change.before === 'a' && change.after === undefined))
  assert.ok(changes.some((change) => change.after === 'd' && change.before === undefined))
})

test('多个可唯一对应的改名分别合并，其他字段属性变化照常保留', () => {
  const before = plan(),
    after = plan()
  before.entities[0].fields.push({ name: 'enabled', type: 'boolean' })
  after.entities[0].fields.push({ name: 'active', type: 'boolean' })
  after.entities[0].fields[0].name = 'subject'
  after.entities[0].fields[1].required = true
  const changes = technicalPlanDiff(before, after, {})[1].objects[0].differences
  assert.equal(changes.filter((change) => change.kind === 'rename').length, 2)
  assert.equal(changes.length, 3)
  assert.ok(changes.some((change) => change.path.includes('status') && change.after === true))
})

test('修改审阅保留上方中英文说明，下方用代码展示属性名和实际值', () => {
  const before = plan(),
    after = plan()
  before.api_contracts[0].endpoints[0].parameters[1].schema = {
    description: '按编号搜索',
    type: 'string'
  }
  after.api_contracts[0].endpoints[0].parameters[1].schema = { minLength: 1, type: 'string' }
  const markup = renderToStaticMarkup(
    createElement(TechnicalPlanReviewPanel, {
      plan: after,
      productPlan: {},
      baseline: before
    })
  )
  const changes = technicalPlanDiff(before, after, {})[2].objects[0].differences
  assert.ok(changes.some((change) => change.path.includes('请求参数（parameters） → query.id → 类型定义（schema） → 说明（description）')))
  assert.ok(changes.some((change) => change.field === 'minLength' && change.after === 1))
  assert.match(markup, /有变更/)
  assert.match(markup, /最短长度：1/)
  assert.doesNotMatch(markup, /片段行号|代码差异|修改前/)
})

test('页面绑定显示产品页面名称，连续两轮比较不会累积上一轮改动', () => {
  const first = plan(),
    second = plan(),
    third = plan()
  second.entities[0].fields[0].required = true
  third.entities[0].fields[0].required = true
  third.pages[0].references.endpoint_dependencies = []
  const groups = technicalPlanDiff(second, third, {
    pages: [{ pageId: 'tasks', name: '任务管理' }]
  })
  assert.equal(groups[1].objects.length, 0)
  assert.equal(groups[3].objects[0].name, '任务管理')
  assert.equal(
    technicalPlanDiff(first, third, {}).filter((group) => group.objects.length).length,
    2
  )
})

test('首次与修订均展示当前完整规划，修订章节保留变更计数和徽标', () => {
  const before = plan(),
    after = plan()
  after.entities[0].fields[0].required = true
  const first = renderToStaticMarkup(
    createElement(TechnicalPlanReviewPanel, { plan: after, productPlan: {} })
  )
  assert.doesNotMatch(first, /技术规划本次变更/)
  const changed = renderToStaticMarkup(
    createElement(TechnicalPlanReviewPanel, { plan: after, productPlan: {}, baseline: before })
  )
  assert.match(changed, /技术规划章节/)
  assert.match(changed, /新建表 · 1/)
  assert.match(changed, /未变更/)
  assert.doesNotMatch(changed, /技术规划本次变更|修改前|完整规划/)
})

test('草稿新增后撤回的对象不再进入章节计数和确认卡共用差异摘要', () => {
  const before = plan(), after = plan()
  after.entities = []
  after.api_contracts = []
  after.pages = []
  const original = structuredClone(after)
  const groups = technicalPlanDiff(before, after, {})
  assert.ok(groups.every((group) => group.objects.length === 0))
  const markup = renderToStaticMarkup(
    createElement(TechnicalPlanReviewPanel, { plan: after, productPlan: {}, baseline: before })
  )
  assert.doesNotMatch(markup, /新建表 · 1|页面绑定 · 1|待删除/)
  assert.match(markup, /API 契约 · 0/)
  assert.deepEqual(after, original)
})

test('当前规划显式保留的删除仍进入摘要计数，字段删除仍按原内容比较', () => {
  const before = plan(), after = plan()
  after.entities[0]._change_status = 'deleted'
  after.api_contracts[0].endpoints[1]._change_status = 'deleted'
  after.entities.push({ id: 'retained', name: '保留实体', fields: [{ name: 'old' }] })
  before.entities.push({ id: 'retained', name: '保留实体', fields: [{ name: 'old' }, { name: 'removed' }] })
  const groups = technicalPlanDiff(before, after, {})
  assert.equal(groups[1].objects.length, 2)
  assert.equal(groups[1].objects[0].declaredKind, '删除')
  assert.ok(groups[1].objects[1].differences.some((change) => change.path.includes('removed')))
  assert.equal(groups[2].objects.find((item) => item.id === 'endpoint:tasks:detail')?.declaredKind, '删除')
  const markup = renderToStaticMarkup(
    createElement(TechnicalPlanReviewPanel, { plan: after, productPlan: {}, baseline: before })
  )
  assert.match(markup, /待删除/)
})

test('无变化时展示说明，生成中保留旧版且不显示提示卡和未完成的差异', () => {
  const before = plan()
  const empty = renderToStaticMarkup(
    createElement(TechnicalPlanReviewPanel, { plan: before, productPlan: {}, baseline: before })
  )
  assert.match(empty, /未变更/)
  assert.doesNotMatch(empty, /有变更/)
  const running = renderToStaticMarkup(
    createElement(TechnicalPlanReviewPanel, {
      plan: before,
      productPlan: {},
      baseline: before,
      updating: true
    })
  )
  assert.doesNotMatch(running, /正在修改技术规划|下方保留修改前的内容/)
  assert.match(running, /API 契约/)
  assert.doesNotMatch(running, /技术规划本次变更/)
})
