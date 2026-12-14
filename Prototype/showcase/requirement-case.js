import { screenshotReference } from '../src/data/requirement-import.js';

// 新闻门户演示的材料、提取内容和澄清选项。
export const sampleRequirements = {
  '概览': [{id:'scope',title:'门户新闻浏览',body:'为分行员工与访客提供新闻浏览入口，首页按新闻板块展示新闻列表。',source:'document'}],
  '页面': [{id:'home',title:'门户首页',body:'按行情聚焦、战略推动、一线扫描、文化故事展示新闻。列表包含标题、摘要、发布日期与来源；点击新闻标题查看正文。',source:'html',operations:[]}],
  '业务流程与规则': [{id:'ordering',title:'新闻排序',body:'每个新闻板块内，新闻按发布日期从新到旧排列。',source:'document'}, {id:'browse',title:'浏览流程',body:'进入首页，找到新闻板块，点击标题查看正文。',source:'document'}],
  '角色与权限': [{id:'reader',title:'员工与访客',body:'分行员工和访客均可浏览门户新闻。',source:'document'}]
};

export const sampleConflict = {
  id:'order-conflict', item:'ordering', section:'业务流程与规则',
  label:'材料冲突',
  title:'每个新闻板块内，新闻按什么顺序展示？',
  context:'需求文件与 HTML 原型对新闻排序的说明不同。',
  options:[
    {value:'document', label:'采用 PRD 文档',source:'document',location:'2.2 新闻展示规则',body:'每个新闻板块内，新闻按发布日期从新到旧排列。'},
    {value:'html',label:'采用 HTML 原型',source:'html',location:'门户首页 · 列表说明',body:'每个新闻板块内，新闻按录入顺序排列。'}
  ]
};

export const sampleEmptyStateQuestion = {
  id:'empty-list', item:'empty', section:'业务流程与规则',
  label:'待补充', title:'任一新闻板块无资讯时，首页要如何呈现？',
  context:'仅依据可提取的文字核对，PRD 文档与 HTML 原型都没有说明无资讯时的展示规则。',
  options:[
    {value:'show',label:'保留板块并显示「暂无资讯」',body:'新闻板块没有可展示的新闻时，保留该板块，并显示「暂无资讯」。'},
    {value:'hide',label:'隐藏没有资讯的板块',body:'新闻板块没有可展示的新闻时，首页隐藏该板块。'}
  ]
};

export const sampleRoleQuestion = {
  id:'audience', item:'reader', section:'角色与权限',
  label:'待补充', title:'访客可以查看门户新闻吗？',
  context:'HTML 有首页和新闻列表，未说明访问范围。',
  evidence:{source:'html',location:'门户首页 · 首页入口',body:'原型展示门户首页和新闻列表，未标注登录入口或访问角色。'},
  options:[
    {value:'public',label:'员工和访客均可浏览',body:'分行员工与访客均可浏览门户新闻。'},
    {value:'internal',label:'仅分行员工可浏览',body:'只有分行员工可以浏览门户新闻。'}
  ]
};

export const screenshotOrderQuestion = {
  id:'screenshot-order', item:'ordering', section:'业务流程与规则',
  label:'待补充', title:'每个新闻板块内，新闻按什么规则排序？',
  context:'截图能看到新闻列表的当前顺序，但不能判断这是固定排序规则还是示例数据顺序。',
  evidence:{source:'screenshot',index:0,location:'门户首页截图 · 新闻列表',body:'截图展示了各板块中的新闻卡片；当前画面无法说明列表排序规则。'},
  options:[
    {value:'date-desc',label:'按发布日期从新到旧',body:'每个新闻板块内，新闻按发布日期从新到旧排列。'},
    {value:'manual',label:'按后台录入顺序',body:'每个新闻板块内，新闻按后台录入顺序排列。'}
  ]
};

export const screenshotEmptyStateQuestion = {
  id:'screenshot-empty-state', item:'empty', section:'业务流程与规则',
  label:'待补充', title:'新闻板块没有资讯时，首页如何显示？',
  context:'截图展示的是有新闻内容的页面，没有体现空板块的处理方式。',
  evidence:{source:'screenshot',index:1,location:'门户首页截图 · 新闻板块',body:'截图中的四个板块均显示了新闻条目，未展示无资讯状态。'},
  options:[
    {value:'keep-empty',label:'保留板块并显示「暂无资讯」',body:'新闻板块没有可展示的新闻时，保留该板块，并显示「暂无资讯」。'},
    {value:'hide-empty',label:'隐藏没有资讯的板块',body:'新闻板块没有可展示的新闻时，首页隐藏该板块。'}
  ]
};

export const screenshotAudienceQuestion = {
  id:'screenshot-audience', item:'reader', section:'角色与权限',
  label:'待补充', title:'门户新闻面向哪些用户开放？',
  context:'界面截图可以提供页面内容和布局线索，但无法确定访问角色及权限范围。',
  evidence:{source:'screenshot',index:0,location:'门户首页截图 · 页面入口',body:'截图未显示可确认访问角色或权限范围的信息。'},
  options:[
    {value:'staff-and-guests',label:'分行员工与访客',body:'分行员工与访客均可浏览门户新闻。'},
    {value:'staff-only',label:'仅分行员工',body:'只有分行员工可以浏览门户新闻。'}
  ]
};

export const sampleOverview = '面向分行员工与访客的 PC 端门户，按四个新闻板块展示新闻资讯。';

export const sampleMaterials = {
  document:{showcase:true,name:'苏州分行门户需求说明.docx',excerpt:'1. 建设目标\n为分行员工与访客提供新闻浏览入口。\n\n2.1 门户首页\n按行情聚焦、战略推动、一线扫描、文化故事展示新闻。列表包含标题、摘要、发布日期与来源。用户进入首页，找到对应新闻板块，点击标题查看正文。\n\n2.2 新闻展示规则\n每个新闻板块内，新闻按发布日期从新到旧排列。\n\n3. 使用角色\n分行员工和访客均可浏览门户新闻。'},
  html:{showcase:true,name:'苏州分行门户原型.zip',sourceType:'archive',excerpt:'门户首页\n每个新闻板块内，新闻按录入顺序排列。\n行情聚焦  /  战略推动  /  一线扫描  /  文化故事\n新闻标题、摘要、发布日期、来源\n点击新闻标题查看正文'},
  screenshot:[
    {showcase:true,name:'苏州分行老门户首页.png',sourceType:'image',imagePath:'assets/suzhou-legacy-portal.png',view:'门户首页',excerpt:'截图文字提取结果\n苏州分行门户 · 门户首页\n新闻资讯\n行情聚焦　战略推动　一线扫描　文化故事\n新闻条目包含标题、摘要和日期信息\n\n截图展示了门户首页及四个新闻板块；排序、空板块处理和访问范围需要进一步确认。'}
  ]
};

// 根据演示材料生成门户需求草稿并准备需用户确认的澄清问题。
export function buildPortalRequirement(materials, intro) {
  const { document:documentSource, html, screenshot = [] } = materials;
  const hasScreenshots = screenshot.length > 0;
  const sections = structuredClone(sampleRequirements);
  const questions = [];

  // 截图单独导入时，只从可见界面整理一页草稿，并把规则缺口留给澄清。
  if (hasScreenshots && !documentSource && !html) {
    questions.push(
      structuredClone(screenshotOrderQuestion),
      structuredClone(screenshotEmptyStateQuestion),
      structuredClone(screenshotAudienceQuestion)
    );
    sections['概览'][0] = {
      id:'scope',title:'老系统门户迁移',
      body:`根据 ${screenshot.length} 张老系统首页截图梳理门户新闻浏览页面，保留截图中可见的新闻分区和内容信息。`,source:'screenshot'
    };
    sections['页面'][0] = {
      id:'home',title:'门户首页',
      body:'首页展示行情聚焦、战略推动、一线扫描、文化故事四个新闻板块；新闻条目展示标题、摘要、发布日期和来源。',
      source:'screenshot',operations:[]
    };
    sections['业务流程与规则'][0] = {
      id:'ordering',title:'新闻排序',body:'截图展示了新闻列表，排序规则待澄清。',source:'screenshot'
    };
    sections['业务流程与规则'].push({
      id:'empty',title:'新闻板块无资讯时的处理',body:'截图未展示无资讯状态，处理规则待澄清。',source:'screenshot'
    });
    sections['角色与权限'][0] = {
      id:'reader',title:'门户访问范围',body:'截图无法确定门户面向的用户范围，待澄清。',source:'screenshot'
    };
    for (const item of Object.values(sections).flat()) item.source = 'screenshot';
    if (intro) sections['概览'].push({id:'supplement',title:'补充说明',body:intro,manual:true});
    return {
      description:intro || '基于苏州分行老系统门户首页截图，迁移现有新闻浏览页面。',
      review:{
        materials:{...materials}, sections, questions, answers:{}, answerDrafts:{}, sourceKind:'screenshot', sourceScreenshotIndex:0,
        references:{home:screenshotReference(screenshot)},
        generated:{}, focus:'', nextId:1
      }
    };
  }

  // 样例问题会随澄清过程被改写，每次导入都使用独立副本，避免同一页面里先后创建的应用互相影响。
  if (documentSource && html) {
    questions.push(structuredClone(sampleConflict));
    sections['业务流程与规则'][0].body = '两份材料对排序的说明不同，待确认采用的规则。';
  }
  if (documentSource) {
    const emptyQuestion = structuredClone(sampleEmptyStateQuestion);
    if (hasScreenshots && !html) {
      emptyQuestion.context = 'PRD 文档没有说明无资讯时的展示规则；截图只展示了有内容的板块。';
      emptyQuestion.evidence = {source:'screenshot',index:Math.min(1,screenshot.length - 1),location:'门户首页截图 · 新闻板块',body:'截图展示的是有新闻条目的状态，未体现无资讯时的处理方式。'};
    } else if (!html) {
      emptyQuestion.context = '需求文件没有说明无资讯时的展示规则。';
    }
    questions.push(emptyQuestion);
    sections['业务流程与规则'].push({id:'empty',title:'新闻板块无资讯时的处理',body:'无资讯时的展示规则待补充。'});
  }
  if (!html) sections['页面'][0].source = hasScreenshots ? 'screenshot' : 'document';
  if (!documentSource) {
    questions.push(hasScreenshots ? structuredClone(screenshotAudienceQuestion) : structuredClone(sampleRoleQuestion));
    for (const item of Object.values(sections).flat()) item.source = 'html';
    if (hasScreenshots) sections['页面'][0].source = 'screenshot';
    sections['概览'][0].body = '首页按四个新闻板块展示新闻资讯。';
    sections['业务流程与规则'][0].body = sampleConflict.options[1].body;
    sections['角色与权限'][0] = {id:'reader',title:'门户访问范围',body:hasScreenshots ? '截图无法确定门户面向的用户范围，待澄清。' : 'HTML 原型未提供角色和访问范围。'};
  }
  if (hasScreenshots) {
    for (const item of Object.values(sections).flat()) {
      if (item.id === 'home' || item.id === 'reader') item.source = 'screenshot';
    }
  }
  if (intro) sections['概览'].push({id:'supplement',title:'补充说明',body:intro,manual:true});
  return {
    description:intro || (documentSource ? sampleOverview : '首页按四个新闻板块展示新闻资讯。'),
    review:{
      materials:{...materials}, sections, questions, answers:{}, answerDrafts:{}, sourceKind:documentSource ? 'document' : hasScreenshots ? 'screenshot' : 'html', sourceScreenshotIndex:0,
      references:hasScreenshots ? {home:screenshotReference(screenshot)} : html ? {home:{kind:'html',name:html.name}} : {},
      generated:{}, focus:'', nextId:1
    }
  };
}

