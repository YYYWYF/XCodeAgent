import { state, safe } from '../state.js';
import { apiBindingReady, contractContext, contractProgress, missingPlanContext, sourceKindLabels, sourceLabel, sourceVerification } from '../data/data-journey.js';
import { artifactHeader, backButton, emptyState, factList, sectionHeading } from '../components/artifact-detail.js';
import { action, agentHeader, aiEditButton } from '../components/video-common.js';
import { clarificationFormCard, nextStepCard } from '../components/requirement-review.js';
import { artifactPath, progressLabels, contractParent } from '../data/artifacts.js';
import { nextContract, pendingContractQuestion } from '../contract-actions.js';
import { portalNewsDeleteContext } from '../../showcase/portal-news.js';

// 只给已经生成过、当前需要重新生成的契约补充说明。
function staleContract({row,signature}, progress) {
  if (progress !== 'active' || !row?.design?.result) return '';
  return row.design.signature !== signature ? '契约输入已变更' : '数据来源待校验';
}

// 清单的状态始终使用三态，具体下一步由操作列说明。
export function contractCells(api, {ready,reference}) {
  const journey = state.dataJourney;
  const progress = contractProgress(state,api);
  const context = contractContext(state,api);
  const pending = pendingContractQuestion(context);
  const stale = staleContract(context,progress);
  const needsDebug = reference?.kind === 'feed' && sourceVerification(state,reference) !== 'passed';
  const status = `<span class="task-status is-${progress}">${progressLabels[progress]}</span>${stale ? `<small class="contract-status-note">${stale}</small>` : ''}`;
  const attrs = `data-id="${safe(api.id)}"`;
  const editor = journey.bindingEditor;
  const view = `<button type="button" class="req-link" data-node="contract:${safe(api.id)}">查看契约</button>`;
  const debug = action('查看并调试','data-open-binding-' + api.id,'class="req-link"');
  let buttons;
  if (journey.requirementChange) buttons = view;
  else if (editor?.apiId === api.id) {
    buttons = (needsDebug ? debug : action('重新生成','contract-regenerate',`${attrs} class="primary" ${ready ? '' : 'disabled'}`))
      + action('取消','contract-cancel-config',attrs + ' class="req-link"');
  } else if (stale) {
    buttons = view + (needsDebug ? debug : action('重新生成','contract-generate',`${attrs} class="primary" ${ready ? '' : 'disabled'}`));
  } else if (needsDebug) buttons = debug;
  else if (progress === 'done') {
    buttons = view + action('重新配置','contract-reconfigure',
      `${attrs} id="contract-config-${safe(api.id)}" class="req-link" ${editor ? 'disabled' : ''}`);
  } else {
    const label = pending === 'context' ? '补充上下文' : pending ? '继续澄清' : '生成契约';
    const disabled = !ready ? ' disabled' : '';
    buttons = action(label,pending ? 'contract-open' : 'contract-generate',attrs + ' class="primary"' + disabled);
  }
  return `<td>${status}</td><td><div class="artifact-table-ops">${buttons}</div></td>`;
}

// 规划和开发阶段查看同一份契约，生成规划后只允许查看。
export function contractDetail(api) {
  const journey = state.dataJourney;
  const context = contractContext(state,api);
  const {row,source,page} = context;
  const progress = contractProgress(state,api);
  const stale = staleContract(context,progress);
  const result = journey.stage === 'confirmed' ? journey.confirmed.bindings.find(item => item.id === api.id)
    : progress === 'done' || stale ? row.design.result : null;
  const editing = state.phase === 1 && journey.stage === 'bindings' && !journey.requirementChange;
  const attrs = `data-id="${safe(api.id)}"`;
  const chatAttrs = `${attrs} aria-expanded="${state.drawer?.type === 'chat' && state.drawer.key === 'contract:' + api.id}"`;
  const pending = pendingContractQuestion(context);
  const ready = apiBindingReady(state,row);
  const merged = state.reached >= 2;
  const parent = merged ? {label:journey.config.backend ? '接口' : '页面',node:contractParent(state,api)}
    : editing ? {label:'契约清单',action:'contract-list',id:api.id}
    : {label:'技术规划',node:'doc:technical'};
  let next = merged ? aiEditButton('contract:' + api.id) : '';
  let back = journey.requirementChange ? undefined : parent;
  if (editing) {
    if (stale) {
      if (!ready) back = undefined;
      next = ready ? action('重新生成','contract-generate',attrs + ' class="primary"')
        : backButton({label:'清单配置来源',action:'contract-list',id:api.id});
    } else if (progress === 'done') {
      next = action('AI 修改契约','contract-open',chatAttrs);
      const following = nextContract(api);
      if (following) next += action(`生成下一条「${safe(following.name)}」→`,'contract-generate',
        `data-id="${safe(following.id)}" class="primary"`);
      else {
        const blocked = journey.apiInventory.find(item => contractProgress(state,item) !== 'done');
        if (blocked) {
          back = undefined;
          next += backButton({label:'清单配置来源',action:'contract-list',id:blocked.id});
        }
      }
    } else if (pending) {
      next = action(pending === 'context' ? '补充上下文' : '继续澄清','contract-open',chatAttrs + ' class="primary"');
    }
  }
  const viewChange = journey.requirementChange ? '<button type="button" class="primary" data-node="doc:requirement">核对需求变更</button>' : '';
  const crumbs = merged ? [...artifactPath(state,contractParent(state,api)),'API 契约']
    : artifactPath(state,'contract:' + api.id);
  const header = artifactHeader({crumbs,glyph:'api',title:safe(api.name),
    back,actions:viewChange + next});
  // 在资源名称前标明存量表或外部 API，便于在契约内直接核对来源。
  const reference = result?.sources[0] || source;
  const label = sourceLabel(reference) || '未选择';
  const kind = reference?.kind === 'table' ? '存量数据表'
    : reference?.kind === 'feed' ? sourceKindLabels.feed : '';
  const rows = [['功能描述',safe(api.purpose)],['数据来源',safe(kind ? `${kind} · ${label}` : label)]];
  if (result) {
    rows.push(['请求方式',`<code>${safe(result.method)} ${safe(result.path)}</code>`],
      ['请求参数',`<code>${safe(result.input || '无')}</code>`],
      ['响应字段',`<code>${safe(result.output || '无')}</code>`]);
    if (result.contract.pageSize) rows.push(['默认分页',`每页 ${result.contract.pageSize} 条`]);
    if (result.instruction && !/^.{0,4}每页(?:默认|显示|返回|改为|调整为|展示|\s)*\d+\s*条[。！]?$/.test(result.instruction)) {
      rows.push(['补充说明',safe(result.instruction)]);
    }
  }
  const waitingForChange = journey.requirementChange?.id === api.id;
  const status = waitingForChange ? '确认需求变更后继续生成。'
    : pending === 'conflict' ? '需求与数据来源存在冲突，澄清后继续生成。'
    : pending === 'context' ? '补充删除规则后继续生成。'
    : row?.awaitingReplacement ? '请返回契约清单，选择含新闻来源的资源后继续生成。'
    : journey.requirementChange ? '需求变更待确认。' : ready ? '请在契约清单中生成后查看。' : '请在契约清单中完成数据来源配置。';
  return `${header}<section class="artifact-section contract-detail">${sectionHeading('api',stale ? '上次生成的契约' : '契约内容')}
    ${stale ? `<p class="data-revision-note" role="status">${stale}，请${ready ? '重新生成' : '在清单中核对来源后重新生成'}。</p>` : ''}
    ${factList(rows)}
    ${result ? '' : `<div role="status">${emptyState(status)}</div>`}</section>`;
}

// 冲突发生在对话中，用户可以换资源，也可以进入需求文档审阅建议。
function conflictCard(api,conflict) {
  const question = {
    label:'上下文冲突',
    title:'新闻列表是否要展示来源？',
    context:'引入的数据来源缺少需求文档规定的字段。请确认以哪一方为准。'
  };
  const excerpts = [
    {sourceName:'需求文档',location:'新闻资讯',body:conflict.before + '。'},
    {sourceName:conflict.resource,body:conflict.evidence}
  ];
  const options = [
    {value:'replace',label:'以需求文档为准，更换数据来源'},
    {value:'change',label:`以${conflict.kind === 'feed' ? '外部 API' : '存量表'}为准，修改需求文档`}
  ];
  return agentHeader(1) + clarificationFormCard(question,excerpts,options,{
    selected:'replace',
    attributes:`id="contract-clarification-form" data-id="${safe(api.id)}"`
  });
}

// 新修改对话从空白开始；仅待补充业务规则时填入演示答案。
export function contractChat(key) {
  const journey = state.dataJourney;
  const api = journey.apiInventory.find(item => 'contract:' + item.id === key);
  if (!api) return {card:'',disabled:true};
  const context = contractContext(state,api);
  const editable = state.phase === 1 && journey.stage === 'bindings' && !journey.requirementChange;
  const done = contractProgress(state,api) === 'done';
  const pending = editable ? pendingContractQuestion(context) : '';
  const ready = apiBindingReady(state,context.row);
  if (pending === 'conflict') return {card:conflictCard(api,context.row.design.conflict),disabled:true};
  if (pending === 'context') {
    const {question,explanation,answer} = portalNewsDeleteContext;
    const card = `${agentHeader(1)}<article class="req-agent-question-card"><h3>${safe(question)}</h3>
      <p class="req-question-context">${safe(explanation)}</p></article>`;
    return {card,disabled:!ready,draft:answer};
  }
  // 只有全部契约完成且技术规划可以生成时，才在输入框上方提示推进。
  const total = journey.apiInventory.length;
  const summary = editable && done && !missingPlanContext(state)
    ? nextStepCard({label:'API 契约全部就绪', summary:`API 契约已完成 ${total} / ${total}`,
      next:'技术规划', button:'生成技术规划', command:'data-generate'}) : '';
  return {summary,disabled:!editable || !done || !ready};
}

