export const requirementSections = [
  {id:'概览', title:'应用目标与范围', add:'添加功能'},
  {id:'页面', title:'页面与操作', add:'添加页面'},
  {id:'业务流程与规则', title:'业务流程与规则', add:'添加业务规则'},
  {id:'角色与权限', title:'角色与权限', add:'添加权限规则'}
];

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
  document:{name:'苏州分行门户需求说明.docx',excerpt:'1. 建设目标\n为分行员工与访客提供新闻浏览入口。\n\n2.1 门户首页\n按行情聚焦、战略推动、一线扫描、文化故事展示新闻。列表包含标题、摘要、发布日期与来源。用户进入首页，找到对应新闻板块，点击标题查看正文。\n\n2.2 新闻展示规则\n每个新闻板块内，新闻按发布日期从新到旧排列。\n\n3. 使用角色\n分行员工和访客均可浏览门户新闻。'},
  html:{name:'苏州分行门户原型.zip',sourceType:'archive',excerpt:'门户首页\n每个新闻板块内，新闻按录入顺序排列。\n行情聚焦  /  战略推动  /  一线扫描  /  文化故事\n新闻标题、摘要、发布日期、来源\n点击新闻标题查看正文'},
  screenshot:[
    {name:'苏州分行老门户首页.png',sourceType:'image',imagePath:'assets/suzhou-legacy-portal.png',view:'门户首页',excerpt:'截图文字提取结果\n苏州分行门户 · 门户首页\n新闻资讯\n行情聚焦　战略推动　一线扫描　文化故事\n新闻条目包含标题、摘要和日期信息\n\n截图展示了门户首页及四个新闻板块；排序、空板块处理和访问范围需要进一步确认。'}
  ]
};

// 只计算还有哪些澄清需要处理，供工作流和确认动作复用。
export function unresolvedQuestions(review) {
  return review.questions.filter(question => !review.answers[question.id]);
}
