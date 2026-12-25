import { state, safe } from '../state.js';
import { icon } from './icons.js';
import { artifactTree, progressLabels, artifactByKey, contractParent } from '../data/artifacts.js';

const app = document.querySelector('#app');

// 单个产物节点：图标、名称、变更标记、第二行说明与状态点；depth 控制层级缩进。
function nodeRow(node, selected, depth) {
  const pane = state.reached < 2 && selected === state.artifact && state.paneView === 'design' ? 'design' : '';
  const current = selected === node.key && (node.paneView || '') === pane;
  const text = `<span class="node-text"><span class="node-name">${safe(node.name)}${node.tag ? `<span class="change-tag">${node.tag}</span>` : ''}</span>${node.meta ? `<small class="node-sub">${safe(node.meta)}</small>` : ''}</span>`;
  const label = progressLabels[node.dot];
  const status = node.status && node.status !== label ? `${label} · ${node.status}` : label;
  const dot = node.dot ? `<i class="status-dot ${node.dot}" role="img" aria-label="${status}" data-tip="${status}"></i>` : '';
  return `<button type="button" class="artifact-node${current ? ' is-selected' : ''}" data-node="${safe(node.key)}"${node.paneView ? ` data-pane-view="${node.paneView}"` : ''} data-search="${safe(node.name)}" style="--depth:${depth}" aria-current="${current}">${icon(node.icon || 'file')}${text}${dot}</button>`;
}

// 产物分组：带折叠箭头的标题行、完成计数，以及节点或子分组。
function groupSection(group, selected, depth) {
  // 搜索时忽略折叠状态，保证命中的节点直接可见。
  const collapsed = !state.treeQuery.trim() && Boolean(state.treeCollapsed[group.id]);
  const count = group.done === undefined ? group.total : `${group.done} / ${group.total}`;
  const content = collapsed ? '' : (group.nodes || []).map(node => nodeRow(node, selected, depth + 1)).join('')
    + (group.children || []).map(child => groupSection(child, selected, depth + 1)).join('');
  return `<section class="artifact-group"><button type="button" class="artifact-group-head" data-tree-toggle="${group.id}" data-search="${safe(group.name)}" style="--depth:${depth}" aria-expanded="${!collapsed}"><i class="caret${collapsed ? ' is-collapsed' : ''}" aria-hidden="true"></i>${icon(group.icon || (depth === 0 ? 'files' : ''))}<span>${group.name}</span>${count !== undefined ? `<span class="group-count">${count}</span>` : ''}</button>${content}</section>`;
}

// 左侧产物树面板：搜索框和按阶段生成的产物分组；抽屉打开时高亮抽屉对应的产物。
export function artifactTreePanel() {
  // 需求文档可展示当前设计稿，目录仍选中用户点击的入口。
  const selected = state.phase === 0 && state.designStep && state.paneView === 'requirement-progress'
    ? 'doc:requirement' : state.reached >= 2 && state.artifact.startsWith('contract:')
      ? contractParent(state,artifactByKey(state,state.artifact)) : state.artifact;
  return `<aside class="artifact-panel" aria-label="应用产物"><div class="artifact-search">${icon('search')}<input id="artifact-search" aria-label="搜索产物" placeholder="搜索产物" value="${safe(state.treeQuery)}" autocomplete="off"><button type="button" class="icon-button" data-action="refresh-artifacts" title="刷新产物" aria-label="刷新产物">${icon('refresh')}</button></div><div class="artifact-groups">${artifactTree(state).map(group => groupSection(group, selected, 0)).join('')}</div></aside>`;
}

// 按关键词过滤产物树：自身或上级分组名命中时保留整组，否则只保留命中的节点，并隐藏没有任何可见节点的分组。
export function filterArtifactTree(keyword) {
  const query = String(keyword || '').trim().toLowerCase();
  const filterGroup = (group, inherited) => {
    const groupMatch = inherited || (Boolean(query) && group.querySelector(':scope > .artifact-group-head').dataset.search.toLowerCase().includes(query));
    let visible = 0;
    group.querySelectorAll(':scope > .artifact-node').forEach(node => {
      const match = !query || groupMatch || node.dataset.search.toLowerCase().includes(query);
      node.hidden = !match;
      if (match) visible++;
    });
    group.querySelectorAll(':scope > .artifact-group').forEach(child => { visible += filterGroup(child, groupMatch); });
    group.hidden = Boolean(query) && !visible && !groupMatch;
    return group.hidden ? 0 : visible;
  };
  app.querySelectorAll('.artifact-groups > .artifact-group').forEach(group => filterGroup(group, false));
}
