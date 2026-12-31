// 门户演示的接口清单、数据来源、登记资源和验收数据。
// 演示从新建应用开始，各表单的样例可独立修改。
export const portalNewsDemoForms = {
  creation:{
    repoUrl:'https://gitee.example.com/suzhou/portal.git', primaryColor:'#e60012',
    projectPath:'D:\\ExampleDevWorkspace\\suzhou-portal',
    description:'为苏州分行用户建设两页门户。「分行简介」展示分行概况、发展历程、企业文化和联系方式，可展开查看各阶段详情。「新闻资讯」按行情聚焦、战略推动、一线扫描、文化故事分页展示新闻，支持新增、查询、修改和删除。',
    materials:['document','html','screenshot']
  },
  clarification:{ 'order-conflict':'document', 'profile-update':'fixed' },
  mappingRules:{ 'news-list':'序号使用 id' },
  release:{ productivityMethod:'传统编程', previousEffort:'3', studioEffort:'1' }
};

// 删除契约待补的业务约定，与开发阶段的删除编排案例一致。
export const portalNewsDeleteContext = {
  question:'新闻已被删除，再次提交要返回什么？',
  explanation:'需求只说明按编号删除。重复提交时，契约还需要约定如何返回结果。',
  answer:'新闻编号必须为正整数。查不到对应新闻或新闻已被删除时，返回 success=false。'
};

export const portalNewsTable = {
  database:'新闻数据库', name:'portal_news',
  password:'demo',
  connection:{ mode:'本地直连', host:'127.0.0.1', port:'3306', schema:'portal', user:'demo' }
};
export const portalNewsColumns = [
  { name:'id', type:'BIGINT', constraints:'NOT NULL AUTO_INCREMENT', purpose:'新闻标识' },
  { name:'title', type:'VARCHAR(200)', constraints:'NOT NULL', purpose:'标题' },
  { name:'summary', type:'VARCHAR(500)', constraints:'', purpose:'摘要' },
  { name:'dimension', type:'VARCHAR(40)', constraints:'NOT NULL', purpose:'新闻板块' },
  { name:'publish_date', type:'DATE', constraints:'NOT NULL', purpose:'发布日期' },
  { name:'source', type:'VARCHAR(100)', constraints:'NOT NULL', purpose:'来源' },
  { name:'content', type:'TEXT', constraints:'NOT NULL', purpose:'正文' }
];

const writeFields = 'title · summary · category · publishedAt · sourceName · content';
const portalNewsOrigin = 'https://news-sz.example.com';

// 案例只核对新闻列表的展示要求，识别存量表字段及外部响应中的同义字段。
export function newsRequirementConflict({api, source, requirement}) {
  if (api.id !== 'news-list' || !['table','feed'].includes(source.kind)) return null;
  const before = requirement?.body.match(/(?:列表包含|新闻条目展示)[^。；]*[与和、]来源/)?.[0];
  if (!before) return null;
  const fields = [...source.fields];
  if (source.kind === 'feed' && source.responseDefinition?.trim().startsWith('{')) {
    const body = JSON.parse(source.responseDefinition);
    fields.push(...Object.keys(body.list?.[0] || {}));
  }
  if (fields.some(field => /^(source|source_?name|来源|新闻来源)$/i.test(field))) return null;
  return {before, after:before.replace(/[与和、]来源$/, ''), resource:source.label, kind:source.kind,
    evidence:source.kind === 'table' ? '表中缺少新闻来源字段。' : '接口返回的新闻中缺少来源字段。'};
}
const directNews = {
  title:'光伏行业市场观察', summary:'本周行业动态与市场分析', category:'行情聚焦',
  publishedAt:'2026-12-08', sourceName:'苏州分行', content:'本周光伏行业市场需求稳步增长。'
};
export const portalNewsExternal = {
  samples:{
    POST:{body:directNews,response:{id:1}},
    GET:{params:{category:'行情聚焦',current:1,pageSize:10},response:{total:1,current:1,pageSize:10,list:[{id:1,...directNews}]}},
    PUT:{params:{id:1},body:directNews,response:{id:1,...directNews}},
    DELETE:{params:{id:1},response:{success:true}}
  },
  domain:'行内新闻服务',
  backendUrl:portalNewsOrigin,
  direct:[
    {contractId:'news-create',name:'新增新闻',method:'POST',url:'/news',description:'新增新闻并返回新闻编号。'},
    {contractId:'news-list',name:'查询新闻列表',method:'GET',url:'/news',description:'按板块分页查询新闻。',request:'category · current · pageSize'},
    {contractId:'news-update',name:'修改新闻',method:'PUT',url:'/news/{id}',description:'更新指定编号的新闻。'},
    {contractId:'news-delete',name:'删除新闻',method:'DELETE',url:'/news/{id}',description:'按编号删除新闻并返回操作结果。'}
  ],
  operations:{
    publish:{ name:'新增门户新闻', method:'POST', url:`${portalNewsOrigin}/portal/news`, description:'新增新闻并返回新闻编号。', request:writeFields, response:'id：新闻编号' },
    update:{ name:'修改门户新闻', method:'PUT', url:`${portalNewsOrigin}/portal/news/{id}`, description:'按新闻编号修改内容并返回更新后的新闻。', request:`id · ${writeFields}`, response:'id；title；summary；category；publishedAt；sourceName；content' }
  }
};

export const portalNewsOpenApiDocument = {
  name:'portal-news-openapi.yaml',
  // 读取演示文档，交给正常的文件解析流程生成预览。
  async read() {
    const response = await fetch(new URL('showcase/' + this.name, document.baseURI));
    if (!response.ok) throw new Error('无法读取案例文档，请重新选择文件。');
    return new File([await response.blob()],this.name);
  }
};

export const portalNewsApis = [
  { id:'news-create', name:'新增新闻', purpose:'新增一条门户新闻，保存标题、摘要、板块、日期、来源和正文。',
    contract:{ method:'POST', path:'/api/news' }, source:{ type:'external-api', operation:'publish' } },
  { id:'news-list', name:'查询新闻列表', purpose:'按新闻板块和分页条件读取门户新闻，供页面展示。',
    contract:{ method:'GET', path:'/api/news', input:'dimension、current、pageSize', output:'total、current、pageSize、list（sequenceNumber、title、summary、dimension、publishDate、source、content）' },
    source:{ type:'table' } },
  { id:'news-update', name:'修改新闻', purpose:'按新闻标识更新门户新闻内容和展示信息。',
    contract:{ method:'PUT', path:'/api/news/{newsId}' }, source:{ type:'external-api', operation:'update' } },
  { id:'news-delete', name:'删除新闻', purpose:'按新闻标识删除门户新闻记录。',
    contract:{ method:'DELETE', path:'/api/news/{newsId}', input:'newsId', output:'success' }, source:{ type:'custom' } }
];

export const portalNewsExample = {
  name:'查询门户新闻', method:'GET', url:`${portalNewsOrigin}/portal/news`,
  description:'支持分页、发布日期排序及总数，返回发布机构编码。',
  request:'category · page · size · sort', response:'total · id · title · summary · category · publishedAt · sourceName · content'
};

// 调试和验收共用的列表接口响应样例。
export function portalNewsListResponse(params) {
  return {
    total:2, current:Number(params.current)||1, pageSize:Number(params.pageSize)||10,
    list:[{sequenceNumber:1,title:'新闻标题',summary:'新闻摘要',dimension:String(params.dimension||''),publishDate:'2026-12-08',source:'苏州分行',content:'新闻正文'}]
  };
}

const existingNewsIds = [1, 2];
// 调试参数按接口配置，与编排规则分开。演示时可以切换参数或直接修改请求。
const newsFields = {
  title:'光伏行业市场观察', summary:'本周行业动态与市场分析', dimension:'行情聚焦',
  publish_date:'2026-12-08', source:'苏州分行', content:'本周光伏行业市场需求稳步增长。'
};
export const portalNewsDebugInputs = {
  'news-create':[{ name:'新增行业资讯', input:newsFields }],
  'news-list':[
    { name:'行情聚焦', input:{ dimension:'行情聚焦', current:'1', pageSize:'10' } },
    { name:'一线扫描', input:{ dimension:'一线扫描', current:'1', pageSize:'10' } }
  ],
  'news-update':[{ name:'修改新闻标题', input:{ ...newsFields, newsId:'1', title:'光伏行业市场观察（更新）',
    category:newsFields.dimension, publishedAt:newsFields.publish_date, sourceName:newsFields.source } }],
  'news-delete':[
    { name:'删除已有新闻', input:{ newsId:String(existingNewsIds[0]) } },
    { name:'新闻不存在', input:{ newsId:'999' } },
    { name:'编号无效', input:{ newsId:'0' } }
  ]
};

export const portalNewsOrchestration = {
  'news-delete':{
    tableName:portalNewsTable.name,
    rules:[
      ['业务目标','按编号删除一条门户新闻，让该新闻从列表中移除。'],
      ['前置条件','newsId 必须是正整数。校验失败时直接返回，不执行删除。'],
      ['数据获取','在{资源}中按主键 id 查找指定记录，只读取该编号对应的新闻。'],
      ['处理规则（执行顺序、条件与循环）','找到记录后按同一主键删除；仅在删除一条记录时返回成功。'],
      ['特殊情况','查无记录或记录已被删除时，返回 success=false。'],
      ['异常处理','数据操作失败时回滚本次操作，返回 success=false。'],
      ['业务结果','删除成功返回 success=true；其余情况返回 success=false。']
    ],
    // 各次调试独立，便于重复演示。
    response:({ newsId }) => ({ success:existingNewsIds.includes(Number(newsId)) })
  }
};
