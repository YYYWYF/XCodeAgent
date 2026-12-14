import { state, safe } from '../state.js';
import { action } from '../components/video-common.js';
import { artifactHeader, progressSection, sectionHeading, stepBlock } from '../components/artifact-detail.js';
import { deliveryServicesReady, developmentEndpoints, serviceLayers } from '../data/development-data.js';

// 只有应用实际交付的模块出现在测试检查中。
function testChecks() {
  const layers = serviceLayers(state);
  return [
    ...(layers.includes('frontend') ? ['前端依赖安装检查','前端构建检查'] : []),
    ...(layers.includes('backend') ? ['后端构建检查','后端启动检查'] : []),
    ...(state.dataJourney ? developmentEndpoints(state).filter(endpoint => state.completed.includes(endpoint.name)).map(endpoint => `${endpoint.name} · ${endpoint.method} ${endpoint.path}`) : [])
  ];
}

// 是否交付了前端页面：只有前端应用才有可选的性能测试和页面预览。
const hasFrontend = () => state.dataJourney?.config.frontend !== false;

// 按最近一次预检状态展示前后端服务启动进度。
export function preflightRows() {
  const statusLabel={idle:'未检查',checking:'检查中',starting:'启动中',ready:'已就绪',failed:'启动失败',stopped:'已停止'};
  const statusFor=kind=>{
    const running=kind==='backend'?state.backendServiceRunning:state.frontendServiceRunning;
    const current=state.acceptancePreflightServices?.[kind] || 'idle';
    return current==='ready'&&!running?'stopped':current;
  };
  return serviceLayers(state).map(layer => `<div class="list-row"><span>${layer === 'backend' ? '后端服务' : '前端服务'}</span><span>${statusLabel[statusFor(layer)]||'未检查'}</span></div>`).join('');
}

// 测试报告详情：构建与启动检查完成后可选择是否执行性能测试，随后生成报告。
export function testReportDocument() {
  const done = Boolean(state.testStep);
  const checks = testChecks();
  const steps = [
    ...checks.map(name => ({ name, caption: '检查通过', state: 'done', label: '已完成' })),
    ...(hasFrontend() ? [{ name: '前端性能测试', caption: '验证页面加载性能', state: done ? 'done' : 'active', label: done ? (state.performanceSkipped ? '已跳过' : '已通过') : '待确认' }] : []),
    { name: '生成测试报告', caption: '汇总检查结果', state: done ? 'done' : 'pending', label: done ? '已完成' : '未开始' }
  ];
  const block = !done
    ? (hasFrontend()
        ? stepBlock('构建检查已完成', '<p>前端性能测试不是必需步骤，可能耗时较长，是否执行？</p>', action('执行性能测试', 'test-perform') + action('跳过性能测试', 'test-skip', 'class="primary"'), '前端性能测试')
        : stepBlock('构建与启动检查已完成', '<p>测试报告可以生成，请查看测试结果。</p>', action('查看测试结果', 'test-skip', 'class="primary"'), '生成测试报告'))
    : stepBlock('测试已完成', '<p>测试报告已生成，可在下方查看；确认无误后进入审查阶段。</p>', action('进入审查阶段 →', 'go-review', 'class="primary"'));
  const report = done
    ? `<section class="artifact-section">${sectionHeading('list', '检查结果')}<table class="video-table"><thead><tr><th>检查</th><th>状态</th><th>结果摘要</th></tr></thead><tbody>${checks.map(label => `<tr><td>${safe(label)}</td><td>通过</td><td>已完成</td></tr>`).join('')}${hasFrontend() ? `<tr><td>前端性能测试</td><td>${state.performanceSkipped ? '已跳过' : '通过'}</td><td>按本轮选择执行</td></tr>` : ''}</tbody></table></section>`
    : '';
  return `${artifactHeader({ crumbs: ['文档', '测试报告'], glyph: 'test', title: '测试报告', tag: done ? '已生成' : '测试中', tone: done ? 'tag-ok' : '', meta: '.devagentstudio/reports/test-report.md' })}
    ${progressSection('测试进度', steps, { glyph: 'test', block })}${report}`;
}

// 审查报告详情：全量审查后生成报告，并在这里完成验收前的服务检查。
export function reviewReportDocument() {
  const done = Boolean(state.reviewStep);
  const checking = state.acceptancePreflightOriginPhase === 4 && state.acceptancePreflightStatus === 'checking';
  const failed = state.acceptancePreflightOriginPhase === 4 && state.acceptancePreflightStatus === 'failed';
  const steps = ['扫描工作区代码', '前后端代码审查', '生成审查报告'].map((name, index) => ({
    name, caption: ['检查本轮改动范围', '检查代码规范、安全与健康度', '汇总审查结论'][index],
    // 审查开始前把第一步标为当前步骤，与下方“开始全量审查”的当前步骤说明保持一致。
    state: done ? 'done' : index === 0 ? 'active' : 'pending', label: done ? '已完成' : index === 0 ? '待开始' : '未开始'
  }));
  const failedKind = state.acceptancePreflightServices.backend === 'failed' ? 'backend' : 'frontend';
  let block = '';
  if (!done) {
    block = stepBlock('开始全量审查', '<p>对本轮前后端代码进行全量审查，检查代码规范、安全与健康度。</p>', action('开始全量审查', 'run-review', 'class="primary"'), '扫描工作区代码');
  } else if (checking) {
    block = stepBlock('验收前服务检查', `<p>正在检查本轮交付的服务，自动启动未运行的服务。</p>${preflightRows()}<div class="list-row"><span>等待服务就绪</span><span>检查中</span></div>`, '');
  } else if (failed) {
    block = stepBlock('服务未就绪，暂不能进入验收', `<p>${safe(state.acceptancePreflightError)}</p>${preflightRows()}<p class="hint">处理后回到此处重新检查；已运行的另一端会保留。</p>`,
      action(`查看${failedKind === 'backend' ? '后端' : '前端'}服务日志`, failedKind === 'backend' ? 'service-open-backend' : 'service-open-frontend') + action('重新检查并启动', 'go-acceptance', 'class="primary"'));
  } else {
    block = stepBlock('代码审查已完成', '<p>进入验收阶段前会重新检查前后端服务；未运行的服务将自动启动，就绪后再进入验收。</p>', action('进入验收阶段 →', 'go-acceptance', 'class="primary"'));
  }
  const report = done
    ? `<section class="artifact-section">${sectionHeading('list', '审查结果')}<table class="video-table"><thead><tr><th>审查项</th><th>结果</th><th>说明</th></tr></thead><tbody><tr><td>代码规范</td><td>通过</td><td>命名与结构检查</td></tr><tr><td>安全检查</td><td>通过</td><td>参数与访问检查</td></tr><tr><td>健康度</td><td>通过</td><td>构建及代码质量检查</td></tr></tbody></table></section>`
    : '';
  return `${artifactHeader({ crumbs: ['文档', '审查报告'], glyph: 'review', title: '审查报告', tag: done ? '已生成' : '未开始', tone: done ? 'tag-ok' : '', meta: '.devagentstudio/reports/code-review.md' })}
    ${progressSection('审查进度', steps, { glyph: 'review', block })}${report}`;
}

// 页面预览底部的版本验收条：服务未就绪时锁定验收通过，并提示先启动前后端服务。
export function acceptanceBar() {
  const servicesReady = deliveryServicesReady(state);
  const preflightRunning=state.acceptancePreflightOriginPhase===5 && state.acceptancePreflightStatus==='checking';
  const preflightFailed=state.acceptancePreflightOriginPhase===5 && state.acceptancePreflightStatus==='failed';
  const reminder = state.acceptanceReminderDismissed ? '' : `<div class="accept-reminder"><span>代码已通过自动检查，可先创建版本</span><div class="actions">${action('稍后','checkpoint-later')}${action('审阅并提交','checkpoint-review')}</div></div>`;
  const readinessHint = servicesReady?'请根据需求文档基线验收当前应用。':preflightRunning?'正在检查前后端状态，并自动启动未运行的服务。':preflightFailed?'服务未就绪，请查看对应服务日志并重试。':'前后端服务未就绪时，可在此重新检查并自动启动。';
  const serviceRows=servicesReady?'':preflightRows();
  const failedKind=state.acceptancePreflightServices.backend==='failed'?'backend':'frontend';
  const failureAction=action(failedKind==='backend'?'查看后端服务日志':'查看前端服务日志', failedKind==='backend'?'service-open-backend':'service-open-frontend');
  const retryActions=preflightRunning?'':`${preflightFailed?failureAction:''}${!servicesReady?action('重新检查并启动','go-acceptance','class="primary"'):''}`;
  const acceptAttributes = servicesReady?'class="primary"':'class="primary" disabled title="请先启动前后端服务"';
  return `<div class="accept-footer">${reminder}<div class="accept-bar"><div><strong>版本验收</strong><p class="hint">${readinessHint}</p>${preflightFailed?`<p>${safe(state.acceptancePreflightError)}</p>`:''}${serviceRows}</div><div class="actions">${action('不通过，提出修改意见','accept-reject') + retryActions + action('验收通过','accept',acceptAttributes)}</div></div></div>`;
}
