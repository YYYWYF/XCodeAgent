import { developmentStep } from './development-data.js';
import { unresolvedQuestions } from './requirement-import.js';
import { contractProgress } from './data-journey.js';

export const progressLabels = {pending:'未开始', active:'进行中', done:'已完成'};

// 产物树的统一模型：把状态里的文档、需求材料、页面和接口整理成分组和节点，供左侧树、阶段概览与详情页共用。
// 数据表不作为独立产物出现：新建表的字段与 DDL 在技术规划里，开发前的建表确认在引用它的接口详情里完成。

const materialKinds = [['document', 'PRD文档'], ['html', 'HTML原型'], ['screenshot', 'UI截图']];
const documentNames = { 'doc:requirement': '需求文档', 'doc:technical': '技术规划', 'doc:test-report': '测试报告', 'doc:review-report': '审查报告' };
const designed = state => page => ['done', 'adjusted'].includes(designState(state, page));

// 设计阶段以需求文档的页面清单为准，后续阶段沿用技术规划确认的页面；需求条目保留在 item 上供页面说明取用。
export function stagePages(state) {
  const items = state.requirementImport?.sections?.['页面'] || [];
  const planned = state.dataJourney?.pages || [];
  if (state.phase === 0 && state.reached < 2 && state.dataJourney?.config.frontend !== false && items.length) {
    const root = state.dataJourney?.config.rootPath?.replace(/\/$/, '') || '';
    return items.map(item => ({ id: item.id, name: item.title, path: item.route || `${root}/${item.id}`, item }));
  }
  return planned.map(page => ({ ...page, item: items.find(item => item.id === page.id) || null }));
}

// 每个页面独立保留已生成的设计稿，修改中的生成依据不改变现有预览。
export function designState(state, page) {
  const result = state.designResults[page.id];
  if (!result) return 'none';
  if (result.skipped) return 'skipped';
  return result.feedback ? 'adjusted' : 'done';
}

// 设计稿的编辑中状态跟随配置草稿，跳过的页面不计入产物数。
export function designProgress(state,page) {
  if (state.designInputs[page.id]) return 'active';
  return designed(state)(page) ? 'done' : 'pending';
}

// 优先继续正在配置的设计稿，其次定位下一张待生成稿。全部处理后仍可回到交接步骤。
export function currentDesignPage(state) {
  const pages = stagePages(state);
  const selected = pages.find(page => state.artifact === 'page:' + page.id);
  const pending = pages.filter(page => designState(state,page) === 'none');
  return (selected && (pending.includes(selected) || state.designInputs[selected.id]) ? selected : null)
    || pages.find(page => state.designInputs[page.id] && !state.designResults[page.id]?.skipped)
    || pending[0] || selected || pages.find(designed(state)) || pages[0];
}

// 进入计划前每个页面都应有明确的生成或跳过选择。
export function designReady(state) {
  return Boolean(state.designStep) && stagePages(state).every(page => designState(state, page) !== 'none');
}

// 页面是否作为独立产物列出：需求文档确认前页面只是需求文档里的内容，确认后才进入产物树和阶段概览。
// 确认后再次修改需求文档会回到草稿，此时已经生成的设计稿不被隐藏。
export function pagesListed(state) {
  return state.phase !== 0 || Boolean(state.designStep) || stagePages(state).some(designed(state));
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
  if (kind === 'page' || kind === 'design') return pagesListed(state) ? stagePages(state).find(page => page.id === id) || null : null;
  if (kind === 'api') return apiViews(state).find(api => api.id === id) || null;
  if (kind === 'contract') return state.dataJourney?.apiInventory.find(api => api.id === id) || null;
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
  const phase = state.reached >= 2 ? state.reached : state.phase;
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
    key: requirementKey, name: documentNames[requirementKey], dot: state.designStep && !journey?.requirementChange && !state.revisionReview ? 'done' : 'active',
    tag: journey?.requirementChange || state.revisionReview ? '待修改' : '',
    status: journey?.requirementChange || state.revisionReview ? '需求变更待确认' : state.designStep ? '已确认' : needsClarification ? '待澄清' : '待确认'
  }];
  if ((phase >= 1 || journey?.requirementChange) && journey) {
    const key = 'doc:technical';
    const done = journey.stage === 'confirmed';
    docs.push({ key, name: documentNames[key], dot: done ? 'done' : 'active',
      status: done ? '已确认' : journey.stage === 'review' ? '待确认' : '进行中' });
  }
  for (const [stage, key, complete] of [
    [3, 'doc:test-report', state.testStep],
    [4, 'doc:review-report', state.reviewStep]
  ]) {
    if (phase >= stage) docs.push({key, name:documentNames[key], dot:complete ? 'done' : 'pending'});
  }
  groups.push({ id: 'docs', name: '文档', nodes: docs });

  const pages = stagePages(state);
  // 部分跳过时保留已生成的设计稿；进入计划后用独立视图打开，与页面开发详情分别高亮。
  const designs = pagesListed(state) ? pages.filter(page => designState(state, page) !== 'skipped') : [];
  // 只根据真实配置草稿与生成结果判断进度，浏览页面不启动任务。
  if (phase < 2 && designs.length) {
    groups.push({
      id: 'designs', name: 'UI 设计稿', total: designs.length, done: designs.filter(page => designProgress(state,page) === 'done').length,
      nodes: designs.map(page => ({
        key: `page:${page.id}`, paneView: phase !== 0 || designProgress(state,page) === 'done' ? 'design' : '', name: page.name, icon: 'image',
        dot: designProgress(state,page)
      }))
    });
  }
  if (phase < 2 && journey?.apiInventory.length && ['bindings','generate','review','confirmed'].includes(journey.stage)) {
    const children = journey.pages.map(page => {
      const nodes = journey.apiInventory.filter(api => api.pageId === page.id).map(api => ({
        key:'contract:' + api.id, name:api.name, icon:'api', dot:contractProgress(state,api)
      }));
      return {id:'contracts-' + page.id, name:page.name, icon:'page', nodes, total:nodes.length,
        done:nodes.filter(node => node.dot === 'done').length};
    }).filter(group => group.total);
    groups.push({id:'contracts', name:'API 契约', children, total:journey.apiInventory.length,
      done:children.reduce((count,group) => count + group.done,0)});
  }
  if (pages.length && plannedArtifacts) {
    groups.push({
      id: 'pages', name: '页面', total: pages.length,
      done: phase >= 2 ? pages.filter(page => state.completed.includes(page.name)).length : undefined,
      nodes: pages.map(page => ({
        key: `page:${page.id}`, name: page.name, icon: 'page',
        meta: page.path, tag: '新增', dot: devDot(state, page.name)
      }))
    });
  }
  const apis = plannedArtifacts && journey.confirmed.configuration.backend ? journey.confirmed.bindings : [];
  if (apis.length) {
    const done = phase >= 2 ? apis.filter(api => state.completed.includes(api.name)).length : undefined;
    const nodes = apis.map(api => ({
      key: `api:${api.id}`, name: api.name, icon: 'api', tag: '新增',
      dot: phase >= 2 ? devDot(state, api.name) : 'pending'
    }));
    const children = journey.pages.map(page => {
      const items = nodes.filter((node,index) => apis[index].pageId === page.id);
      return {id:'apis-' + page.id,name:page.name,icon:'page',total:items.length,nodes:items,
        done:phase >= 2 ? items.filter(item => item.dot === 'done').length : undefined};
    }).filter(group => group.total);
    groups.push({id:'apis',name:'接口',total:apis.length,done,nodes:[],children});
  }
  return groups;
}

// 按产物或分组编号从导航树取路径，折叠和搜索不会改变层级。
export function artifactPath(state, key, groupId) {
  function findPath(groups) {
    for (const group of groups) {
      if (group.id === key) return [group.name];
      const node = group.nodes?.find(item => item.key === key);
      if (node) return [group.name,node.name];
      const child = findPath(group.children || []);
      if (child.length) return [group.name,...child];
    }
    return [];
  }
  return findPath(artifactTree(state).filter(group => !groupId || group.id === groupId));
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
  return [...new Set([...Object.keys(state.chats), 'doc:requirement'])].filter(key =>
    (!key.startsWith('contract:') || artifactByKey(state,key)) && (state.chats[key]?.length || pending(key))).map(key => ({
    key, name: [artifactName(state,key), chatTitles[key.split(':')[0]]].filter(Boolean).join(' · '), count: Math.max((state.chats[key] || []).filter(message => message.role === 'user').length, 1)
  }));
}

export const chatTitles = {page:'前端页面', api:'后端接口', design:'UI 设计稿', contract:'API 契约'};

// 开发后，设计依据归属到实际开发节点，纯前端契约归属到调用页面。
export function contractParent(state, api) {
  return state.dataJourney.config.backend ? 'api:' + api.id : 'page:' + api.pageId;
}
