import { developmentStep } from './development-data.js';
import { unresolvedQuestions } from './requirement-import.js';

// 产物树的统一模型：把状态里的文档、需求材料、页面和接口整理成分组和节点，供左侧树、阶段概览与详情页共用。
// 数据表不作为独立产物出现：新建表的字段与 DDL 在技术规划里，开发前的建表确认在引用它的接口详情里完成。

const materialKinds = [['document', 'PRD文档'], ['html', 'HTML原型'], ['screenshot', 'UI截图']];
const documentNames = { 'doc:requirement': '需求文档', 'doc:product': '产品规划', 'doc:technical': '技术规划', 'doc:test-report': '测试报告', 'doc:review-report': '审查报告' };
const designed = state => page => ['done', 'adjusted'].includes(designState(state, page));

// 设计阶段以需求文档的页面清单为准，后续阶段沿用技术规划确认的页面；需求条目保留在 item 上供页面说明取用。
export function stagePages(state) {
  const items = state.requirementImport?.sections?.['页面'] || [];
  const planned = state.dataJourney?.pages || [];
  if (state.phase === 0 && state.dataJourney?.config.frontend !== false && items.length) {
    return items.map(item => ({ id: item.id, name: item.title, path: item.route || (item.id === 'home' ? state.dataJourney?.config.homePath || '' : ''), item }));
  }
  return planned.map(page => ({ ...page, item: items.find(item => item.id === page.id) || null }));
}

// 读取页面的设计稿状态：导入需求按页记录，纯文字创建只记录首页是否已生成。
export function designState(state, page) {
  if (state.requirementImport) {
    const value = state.requirementImport.generated[page.id];
    return typeof value === 'string' ? 'adjusted' : value ? 'done' : state.uiSkipped ? 'skipped' : 'none';
  }
  return state.uiGenerated ? 'done' : state.uiSkipped ? 'skipped' : 'none';
}

export const designLabels = { done: '已生成', adjusted: '已调整', skipped: '已跳过', none: '未生成' };

// 判断设计稿环节是否完成：全部页面已生成，或用户选择跳过 UI 设计。
export function designReady(state) {
  if (state.uiSkipped) return true;
  const pages = stagePages(state);
  return pages.length > 0 && pages.every(designed(state));
}

// 页面是否作为独立产物列出：需求文档确认前页面只是需求文档里的内容，确认后才进入产物树和阶段概览。
// 确认后再次修改需求文档会回到草稿，此时已经生成的设计稿不被隐藏。
export function pagesListed(state) {
  return state.phase !== 0 || Boolean(state.designStep) || stagePages(state).some(designed(state));
}

// 重新判断设计稿环节是否“已跳过”：其余页面沿用之前的跳过选择，全部页面都有设计稿后才不再算跳过。
export function settleDesignSkip(state) {
  state.uiSkipped = state.uiSkipped && !stagePages(state).every(designed(state));
}

// 为一个页面生成设计稿：导入需求的应用按页记录，纯文字创建的应用只记录整体已生成，并把这一轮生成
// 写进页面的修改对话。template 表示经由“选模板”生成；已有设计稿的页面再次生成时记为“重新生成”。
export function generatePageDesign(state, page, { template = false } = {}) {
  const regenerated = !template && designed(state)(page);
  if (state.requirementImport) state.requirementImport.generated[page.id] = true;
  state.uiGenerated = true;
  state.uiVariant++;
  settleDesignSkip(state);
  addChat(state, `page:${page.id}`,
    { role:'user', text: template ? '使用 UI 设计模板' : `${regenerated ? '重新生成' : '生成'}${page.name} UI 设计稿` },
    { role:'agent', text:`产品 Agent 已生成${page.name}设计稿，预览见页面下方。` });
}

// 把需求条目拆成页面用途与主要功能：第一句是用途，其余句子和补充操作是功能点。
export function pageDescription(state, page) {
  const sentences = String(page.item?.body || '').split(/(?<=[。！？；])/).map(text => text.trim()).filter(Boolean);
  if (!sentences.length) {
    return state.isDemo ? {
      purpose: '面向分行员工与访客，按四个区块浏览门户新闻。',
      functions: [
        { text: '按行情聚焦、战略推动、一线扫描、文化故事四个区块展示新闻资讯。' },
        { text: '新闻列表包含标题、摘要、发布日期、来源与内容。' },
        { text: '数据来自「查询新闻列表」接口。' }
      ]
    } : { purpose:state.description, functions:[] };
  }
  return {
    purpose: sentences[0],
    functions: [...sentences.slice(1).map(text => ({ text })), ...(page.item.operations || []).map(operation => ({ label: operation.title, text: operation.body }))]
  };
}

// 接口清单在技术规划生成前后共用同一份条目，契约与数据来源从规划草稿或确认稿补齐。
export function apiViews(state) {
  const journey = state.dataJourney;
  const plan = journey?.draft || journey?.confirmed;
  return (journey?.apiInventory || []).map(api => ({ ...api, ...(plan?.bindings.find(binding => binding.id === api.id) || {}) }));
}

// 按产物树节点编号取回对应的页面或接口；编号格式为“类型:标识”，标识本身可能含冒号。
export function artifactByKey(state, key) {
  const kind = String(key).slice(0, String(key).indexOf(':'));
  const id = String(key).slice(kind.length + 1);
  if (kind === 'page') return pagesListed(state) ? stagePages(state).find(page => page.id === id) || null : null;
  if (kind === 'api') return apiViews(state).find(api => api.id === id) || null;
  return null;
}

// 产物名称，供对话抽屉与“对话管理”列表使用。
export function artifactName(state, key) {
  if (documentNames[key]) return documentNames[key];
  return artifactByKey(state, key)?.name || '';
}

// 把开发步骤换算成树上的状态点：已完成、进行中或未开始。
function devDot(state, name) {
  return state.completed.includes(name) ? 'done' : developmentStep(state, name) ? 'active' : 'pending';
}

// 组装当前阶段的产物树：每个分组带节点、可选的完成计数和子分组。
export function artifactTree(state) {
  const phase = state.phase;
  const journey = state.dataJourney;
  // 技术规划确认后才列出页面和接口，设计稿按设计进度独立展示。
  const plannedArtifacts = phase > 0 && Boolean(journey?.confirmed);
  const groups = [];
  const materials = materialKinds.flatMap(([kind, label]) => {
    const material = state.requirementImport?.materials[kind];
    return (Array.isArray(material) ? material : material ? [material] : []).map((file, index) => ({
      key: `material:${kind}:${index}`, name: file.name, meta: label, icon: kind === 'document' ? 'file' : kind === 'html' ? 'page' : 'image'
    }));
  });
  if (materials.length) groups.push({ id: 'materials', name: '需求材料', icon: 'files', nodes: materials });
  const requirementKey = 'doc:requirement';
  const needsClarification = !state.designStep && state.requirementImport && unresolvedQuestions(state.requirementImport).length > 0;
  const docs = [{
    key: requirementKey, name: documentNames[requirementKey], dot: state.designStep ? 'done' : 'active',
    status: state.designStep ? '已确认' : needsClarification ? '待澄清' : '待确认'
  }];
  if (phase >= 1 && journey) {
    const key = 'doc:technical';
    const done = journey.stage === 'confirmed';
    docs.push({ key, name: documentNames[key], dot: done ? 'done' : 'active',
      status: done ? '已确认' : journey.stage === 'review' ? '待确认' : '进行中' });
  }
  groups.push({ id: 'docs', name: '文档', icon: 'file', nodes: docs });

  const pages = stagePages(state);
  // 部分跳过时保留已生成的设计稿；进入计划后用独立视图打开，与页面开发详情分别高亮。
  const designs = pagesListed(state) ? pages.filter(page => designState(state, page) !== 'skipped') : [];
  if (designs.length) {
    groups.push({
      id: 'designs', name: 'UI设计稿', icon: 'image', total: designs.length, done: designs.filter(designed(state)).length,
      nodes: designs.map(page => ({
        key: `page:${page.id}`, paneView: phase === 0 ? '' : 'design', name: page.name, icon: 'image',
        meta: designLabels[designState(state, page)], dot: designed(state)(page) ? 'done' : 'pending'
      }))
    });
  }
  if (pages.length && plannedArtifacts) {
    groups.push({
      id: 'pages', name: '页面', icon: 'page', total: pages.length,
      done: phase >= 2 ? pages.filter(page => state.completed.includes(page.name)).length : undefined,
      nodes: pages.map(page => ({
        key: `page:${page.id}`, name: page.name, icon: 'page',
        meta: page.path, tag: '新增', dot: devDot(state, page.name)
      }))
    });
  }
  const apis = plannedArtifacts ? journey.confirmed.bindings : [];
  if (apis.length) {
    const done = phase >= 2 ? apis.filter(api => state.completed.includes(api.name)).length : undefined;
    const nodes = apis.map(api => ({
      key: `api:${api.id}`, name: api.name, icon: 'api', tag: '新增',
      dot: phase >= 2 ? devDot(state, api.name) : ''
    }));
    const group = journey.pages[0]?.name;
    // 接口按所属页面分组；不生成前端的应用没有页面，接口直接平铺在接口分组下。
    groups.push({
      id: 'apis', name: '接口', icon: 'api', total: apis.length, done,
      nodes: group ? [] : nodes, children: group ? [{ id: 'apis-page', name: group, total: apis.length, done, nodes }] : []
    });
  }
  return groups;
}

// 每个产物各自保留一段修改对话，键与产物树节点编号一致。
export function chatLog(state, key) {
  return state.chats[key] || (state.chats[key] = []);
}

// 向指定产物的对话追加消息；空的用户消息会被忽略。
export function addChat(state, key, ...messages) {
  chatLog(state, key).push(...messages.filter(message => message.role !== 'user' || message.text));
}

// 已有修改对话的产物列表，供“对话管理”抽屉展示；轮数按用户消息计，待澄清的需求文档也计入。
export function chatSessions(state) {
  const pending = key => key === 'doc:requirement' && state.phase === 0 && state.designStep === 0
    && state.requirementImport && unresolvedQuestions(state.requirementImport).length > 0;
  return [...new Set([...Object.keys(state.chats), 'doc:requirement'])].filter(key => state.chats[key]?.length || pending(key)).map(key => ({
    key, name: artifactName(state, key), count: Math.max((state.chats[key] || []).filter(message => message.role === 'user').length, 1)
  }));
}
