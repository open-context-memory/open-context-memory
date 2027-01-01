// The cookie-authenticated owner reviews typed records separately from raw evidence.
const studio = (() => {
  const nav = el('studio-nav'), box = el('studio'), list = el('studio-list');
  const info = el('studio-detail'), notice = el('studio-message'), more = el('studio-more');
  const query = el('record-search'), filter = el('record-schema'), status = el('record-status');
  const graphNode = el('graph-node');
  const dialog = el('studio-dialog'), fields = el('editor-fields'), save = el('editor-save');
  const states = {active:'生效中', pending:'待确认', conflict:'有冲突', disabled:'已停用',
    superseded:'已替代', rejected:'已拒绝', expired:'已过期'};
  const labels = new Map(Object.entries({domain:'领域',key:'属性名',value:'内容',predicate:'关系',target:'目标实体',
    event:'事件',occurred_at:'发生时间',topic:'主题',decision:'决策',rationale:'理由',alternatives:'备选方案',
    status:'决策状态',rule:'行为规则'}));
  const hints = new Map(Object.entries({domain:'communication',key:'language',value:'zh-CN',predicate:'develops',
    target:'project/ocm',occurred_at:'2026-12-30T08:00:00Z',alternatives:'["方案 A", "方案 B"]'}));
  const text = value => typeof value==='string' ? value : JSON.stringify(value);
  const allowed = action => accountState?.allowedScopes?.includes('memory:'+action);
  const api = (path,body,method,signal) => request('memories/'+path,body,method,signal);
  const path = id => 'records/'+encodeURIComponent(id);
  const definition = r => defs.find(d=>d.name===r.schema && d.version===r.schemaVersion);
  const title = d => d?.builtin ? d.description : d?.name;
  const latest = () => [...new Map(defs.map(d=>[d.name,d])).values()];
  let mode, defs, registered, cursor, timer, fetching, reading;
  function button(label,handler,cls) {
    const b=node('button',label,cls);
    b.type='button';
    b.onclick=handler;
    return b;
  }
  function reset() {
    clearTimeout(timer);
    fetching?.abort();
    reading?.abort();
    mode='raw';
    defs=registered=[];
    dialog.close();
    fields.replaceChildren();
    dialog.onsubmit=null;
    box.hidden=more.hidden=info.hidden=true;
    box.inert=false;
    el('legacy').hidden=false;
    list.replaceChildren();
    info.replaceChildren();
    notice.textContent=query.value=el('studio-count').textContent='';
    graphNode.replaceChildren();
    filter.replaceChildren(new Option('全部模板',''));
    status.replaceChildren(new Option('全部状态',''),...Object.entries(states).map(([k,v])=>new Option(v,k)));
    for(const b of nav.children)b.setAttribute('aria-pressed',b.dataset.mode===mode);
  }
  function start() {
    el('create-record').hidden=!allowed('write');
  }
  async function catalog(signal) {
    const {schemas,scopes}=await api('schemas',undefined,'GET',signal);
    if(signal.aborted)return;
    defs=schemas;
    registered=scopes || [];
    const selected=filter.value;
    filter.replaceChildren(new Option('全部模板',''),...latest().map(d=>new Option(title(d),d.name)));
    filter.value=selected;
  }
  function switchTo(next,noticeText='') {
    fetching?.abort();
    reading?.abort();
    clearTimeout(timer);
    clearMemories();
    mode=next;
    for(const b of nav.children)b.setAttribute('aria-pressed',b.dataset.mode===mode);
    el('legacy').hidden=mode!=='raw';
    box.hidden=mode==='raw';
    query.value=filter.value=status.value='';
    if(mode==='raw')return loadMemories();
    graphNode.hidden=mode!=='graph';
    graphNode.value='';
    query.placeholder=mode==='graph'?'搜索关系名称或实体…':'搜索内容或主体…';
    status.hidden=mode!=='records';
    filter.hidden=mode==='graph' || mode==='catalog';
    query.hidden=mode==='catalog';
    el('schema-create').hidden=el('schema-import').hidden=mode!=='catalog' || !allowed('write');
    load(false,noticeText);
  }
  function select(b) {
    reading?.abort();
    list.querySelector('[aria-current]')?.removeAttribute('aria-current');
    b.setAttribute('aria-current','true');
    info.hidden=false;
    info.replaceChildren();
    info.scrollTop=0;
  }
  function showDetail() {
    if(narrow.matches) {
      info.prepend(button('← 返回列表',()=>{
        info.hidden=true;
        list.querySelector('[aria-current]')?.focus();
      },'back'));
      info.scrollIntoView({block:'start'});
    }
  }
  function summary(r) {
    const d=r.data;
    if(r.schema==='relationship')return r.subject+' · '+d.predicate+' → '+d.target;
    if(r.schema==='decision')return d.topic+' · '+d.decision;
    if(r.schema==='episode')return d.event;
    if(r.schema==='instruction')return d.key+' · '+d.rule;
    if(Object.hasOwn(d,'value') && d.key)return [d.domain,d.key,text(d.value)].filter(Boolean).join(' · ');
    return Object.entries(d).map(([k,v])=>k+' = '+text(v)).join(' · ');
  }
  function item(r) {
    const b=button('',()=>openRecord(b,r),'memory-item');
    if(mode==='graph') {
      const edge=node('span','','graph-edge');
      edge.append(node('span',r.subject),node('small',r.data.predicate),node('span',r.data.target));
      b.append(edge);
    } else {
      const meta=node('span',title(definition(r)) || r.schema,'memory-meta');
      meta.append(node('span',states[r.status],r.status),node('time',dateLabel(r.createdAt)));
      b.append(meta,node('strong',summary(r)),node('small',r.subject));
    }
    return b;
  }
  function schemaItem(d) {
    const b=button('',()=>openSchema(b,d),'memory-item');
    b.append(node('span',d.builtin?'内置':'自定义','memory-meta'),node('strong',title(d)+' · v'+d.version),node('small',d.builtin?d.name:d.description||'暂无说明'));
    return b;
  }
  async function load(append=false,note='',refresh=false) {
    clearTimeout(timer);
    fetching?.abort();
    fetching=new AbortController();
    const {signal}=fetching;
    more.hidden=true;
    notice.textContent='正在加载…';
    if(!append) {
      reading?.abort();
      info.hidden=true;
      info.replaceChildren();
      list.replaceChildren();
      el('studio-count').textContent='';
    }
    try {
      if(!defs.length || refresh)await catalog(signal);
      if(signal.aborted)return;
      const count=el('studio-count');
      if(mode==='catalog') {
        list.append(...defs.map(schemaItem));
        count.textContent=latest().length+' 个模板';
      } else {
        const params=new URLSearchParams({limit:'25'});
        if(query.value.trim())params.set('q',query.value.trim());
        if(mode==='graph'){
          if(graphNode.value)params.set('entity',graphNode.value);
        }else{
          if(filter.value)params.set('schema',filter.value);
          if(mode!=='records' || status.value)params.set('status',mode==='records'?status.value:mode);
        }
        if(append)params.set('cursor',cursor);
        const {items,page,nodes}=await api((mode==='graph'?'graph?':'records?')+params,undefined,'GET',signal);
        if(signal.aborted)return;
        if(mode==='graph') {
          const selected=graphNode.value;
          graphNode.replaceChildren(new Option('全部实体 · 一跳关系',''),...nodes.map(name=>new Option(name,name)));
          graphNode.value=selected;
          graphNode.title=selected || '选择实体查看入边和出边';
        }
        list.append(...items.map(item));
        count.textContent='共 '+page.totalSize+' 条';
        cursor=page.nextCursor;
        more.hidden=!cursor;
      }
      notice.textContent=note;
      if(!list.childElementCount) {
        const reason=mode==='pending'?'暂无待确认记忆':mode==='conflict'?'暂无冲突':
          mode==='graph'?'暂无生效的实体关系':'暂无模板记忆';
        const empty=node('p','','blank');
        empty.append(node('strong',query.value || filter.value || status.value?'没有匹配结果':reason),
          mode==='graph'?'新建「实体关系」后即可查看方向与目标。':'可以切换视图或筛选条件。');
        list.append(empty);
      }else if(!append && !narrow.matches)list.firstElementChild.click();
    }catch(e) {
      if(!signal.aborted)retry(notice,e.message,()=>load(append,note,refresh));
    }
  }
  function pair(dl,label,value) {
    dl.append(node('dt',label),node('dd',text(value)));
  }
  function dataTable(data) {
    const dl=node('dl');
    for(const [key,value] of Object.entries(data))pair(dl,labels.get(key)||key,value);
    return dl;
  }
  async function mutate(url,body,method,note) {
    const current=revision;
    box.inert=true;
    try {
      await api(url,body,method);
      if(current===revision)await load(false,note);
    }catch(e) {
      if(current===revision)notice.textContent=e.message;
    }finally {
      if(current===revision)box.inert=false;
    }
  }
  async function openRecord(b,entry) {
    select(b);
    reading=new AbortController();
    const {signal}=reading;
    try {
      const {record:r,history}=await api(path(entry.id),undefined,'GET',signal);
      if(signal.aborted)return;
      const d=definition(r);
      info.append(node('small',[title(d)||r.schema,'v'+r.schemaVersion,states[r.status]].join(' · ')),node('h2',r.subject),dataTable(r.data));
      const details=node('dl');
      pair(details,'记录时间',dateLabel(r.createdAt,true));
      if(r.validUntil)pair(details,'有效期至',dateLabel(r.validUntil,true));
      if(r.scopes?.length)pair(details,'作用域',r.scopes);
      pair(details,'置信度',Math.round(100*r.confidence)+'%');
      const origin=r.source;
      const kinds={manual:'网页手动录入',api:'客户端写入',document:'文档',turn:'对话'};
      pair(details,'来源',[kinds[origin.kind] || origin.kind,origin.reference,origin.id].filter(Boolean).join(' · '));
      info.append(details);
      if(history.length) {
        const timeline=node('ol');
        for(const prev of history) {
          const li=node('li');
          li.append(node('small',states[prev.status]+' · '+dateLabel(prev.createdAt,true)),node('span',summary(prev)));
          timeline.append(li);
        }
        info.append(node('h3','同一维度的其他记录'),timeline);
      }
      const actions=node('div','','actions');
      const current=history.find(item=>['active','disabled'].includes(item.status));
      const act=(action,note)=>mutate(path(r.id),action==='approve'?{action,expected_current_id:current?.id??null}:{action},'POST',note);
      if(allowed('write')) {
        if(['pending','conflict'].includes(r.status)) {
          if(r.schema==='instruction')info.append(node('p','行为规则会影响后续上下文。仅确认来自可信来源且符合自己意愿的规则。','warning'));
          actions.append(button('确认生效',()=>confirmAction('确认这条记忆？',summary(r)+'。生效后将替代该维度的当前值。','确认生效',null,[],()=>act('approve','已确认'))),
                         button('拒绝',()=>act('reject','已拒绝'),'danger'));
        }
        if(r.status==='active') {
          if(d && Object.keys(d.fields).some(k=>!d.identity.includes(k)))actions.append(button('编辑',()=>editRecord(r)));
          actions.append(button('停用',()=>act('disable','已停用')));
        }
        if(r.status==='disabled')actions.append(button('重新启用',()=>act('enable','已启用')));
      }
      if(allowed('forget'))actions.append(button('遗忘',()=>confirmAction('遗忘这条记忆？','这条记录及相关派生记忆将退出检索，原始文档与会话会保留。','确认遗忘',null,[],()=>mutate(path(r.id),undefined,'DELETE','已遗忘')),'danger'));
      if(actions.childElementCount)info.append(actions);
      showDetail();
    }catch(e) {
      if(!signal.aborted)retry(info,e.message,()=>openRecord(b,entry));
    }
  }
  function openSchema(b,d) {
    select(b);
    info.append(node('small',d.name+' · v'+d.version),node('h2',title(d)));
    if(!d.builtin)info.append(node('p',d.description));
    const dl=node('dl');
    pair(dl,'合并方式',({upsert:'按维度更新',append:'逐条追加',set:'集合去重'})[d.merge]);
    pair(dl,'确认条件',({never:'常规校验',always:'每次确认',inferred:'推断时确认'})[d.confirmation]);
    pair(dl,'有效期',d.ttl_days?d.ttl_days+' 天':'长期');
    pair(dl,'优先级',d.priority);
    const spec=node('dl');
    for(const [key,rule] of Object.entries(d.fields)) {
      pair(spec,key,[rule.type,rule.required?'必填':'选填',d.identity.includes(key)?'识别字段':''].filter(Boolean).join(' · '));
    }
    info.append(dl,node('h3','字段'),spec);
    const json=JSON.stringify(d,null,2);
    const disclosure=node('details');
    disclosure.append(node('summary','查看 JSON'),node('pre',json));
    const actions=node('div','','actions');
    actions.append(button('复制定义',async()=>{
      try { await navigator.clipboard.writeText(json); notice.textContent='已复制模板定义'; }
      catch {disclosure.open=true; getSelection().selectAllChildren(disclosure.lastChild);}
    }),button('导出 JSON',()=>{
      const link=node('a');
      link.href=URL.createObjectURL(new Blob([json],{type:'application/json'}));
      link.download=d.name+'-v'+d.version+'.json';
      link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),1000);
    }));
    if(allowed('write')) {
      const current=latest().find(item=>item.name===d.name);
      if(current.version===d.version)actions.append(button('新建记忆',()=>editRecord(null,d)));
      if(!d.builtin && current.version===d.version)actions.append(button('新建版本',()=>editSchema({...d,version:d.version+1})));
    }
    info.append(disclosure,actions);
    showDetail();
  }
  function editor(name,payload,done) {
    const current=revision;
    el('editor-title').textContent=name;
    const error=el('editor-error');
    error.textContent='';
    fields.replaceChildren();
    save.disabled=false;
    dialog.onsubmit=async event=>{
      event.preventDefault();
      if(save.disabled)return;
      save.disabled=true;
      try {
        const [url,body]=payload();
        const result=await api(url,body);
        if(current!==revision)return;
        dialog.close();
        done(result);
      }catch(e){
        if(current===revision)error.textContent=e.message;
      }finally {save.disabled=false;}
    };
    dialog.showModal();
  }
  function field(parent,label,tag='input') {
    const wrapper=node('label',label);
    const ctrl=node(tag);
    wrapper.append(ctrl);
    parent.append(wrapper);
    return ctrl;
  }
  function recordField(parent,key,rule,r,d) {
    const format=rule.type, value=r?.data[key], lock=r && d.identity.includes(key);
    const attrs=[rule.required?'必填':'选填',lock?'不可编辑':''].filter(Boolean).join(' · ');
    const ctrl=field(parent,(labels.get(key)||key)+' · '+attrs,rule.enum || format==='boolean'?'select':format==='string' && !['rule','event','decision'].includes(key)?'input':'textarea');
    ctrl.required=rule.required;
    ctrl.disabled=!!lock;
    ctrl.placeholder=hints.get(key) || ({object:'JSON 对象',array:'JSON 数组',number:'数字',integer:'整数'})[format] || '';
    if(ctrl.tagName==='SELECT'){
      ctrl.add(new Option('请选择',''));
      for(const v of rule.enum || [true,false])ctrl.add(new Option(text(v),JSON.stringify(v)));
      ctrl.value=value===undefined?'':JSON.stringify(value);
    }else if(value!==undefined) {
      ctrl.value=format==='any' && typeof value==='string' && /^[\[{"\d-]|^(true|false|null)$/.test(value)?JSON.stringify(value):text(value);
    }
    return ()=>{
      if(lock)return value;
      if(!ctrl.value.trim())return undefined;
      if(ctrl.tagName==='SELECT')return JSON.parse(ctrl.value);
      if(format==='string')return ctrl.value.trim();
      try {
        const parsed=JSON.parse(ctrl.value);
        return parsed===null && format==='any' ? ctrl.value.trim() : parsed;
      }catch{
        if(format==='any')return ctrl.value.trim();
        throw Error('请检查 '+key+' 的格式（'+format+'）');
      }
    };
  }
  function editRecord(r,initial) {
    let d=r?definition(r):initial || latest().find(x=>x.name===(mode==='graph'?'relationship':filter.value)) || latest()[0];
    let inputs;
    editor(r?'编辑记忆':'新建记忆',()=>{
      const data=Object.create(null);
      for (const [key,read] of inputs) {
        const value=read();
        if(value!==undefined)data[key]=value;
      }
      if(r)return [path(r.id),{action:'edit',data}];
      return ['records',{subject:subject.value.trim(),schema:d.name,schema_version:d.version,data,scopes:scope.value?[scope.value]:[]}];
    },({record})=>switchTo(['pending','conflict'].includes(record.status)?record.status:'records','已保存 · '+states[record.status]));
    const choice=field(fields,'模板','select');
    for(const spec of r?[d]:latest())choice.add(new Option(title(spec)+' · v'+spec.version,spec.name));
    choice.value=d.name;
    choice.disabled=!!r;
    const subject=field(fields,'主体 · 类型/标识');
    subject.value=r?.subject || 'person/self';
    subject.disabled=!!r;
    subject.required=true;
    subject.maxLength=256;
    const scope=field(fields,'作用域','select');
    scope.add(new Option('默认范围',''));
    if(r) {
      scope.disabled=true;
      if(r.scopes?.length)scope.options[0].text=text(r.scopes);
    } else {
      for(const name of registered)scope.add(new Option(name,name));
    }
    const area=node('section');
    fields.append(area);
    function refreshFields(){
      area.replaceChildren();
      inputs=Object.entries(d.fields).map(([key,rule])=>[key,recordField(area,key,rule,r,d)]);
      if(d.confirmation==='always')area.append(node('small','保存后仍需在「待确认」中审核。'));
    }
    choice.onchange=()=>{d=latest().find(item=>item.name===choice.value);refreshFields()};
    refreshFields();
  }
  function editSchema(template,creating=false) {
    editor(creating?'新建模板':template?'新建模板版本':'导入模板',()=>{
      let definition;
      try {definition=JSON.parse(json.value);}
      catch {throw Error('请输入有效的 JSON 对象。');}
      return ['schemas',{definition}];
    },({schema})=>{
      defs=[];
      switchTo('catalog','已保存 '+schema.name+' · v'+schema.version);
    });
    if(!template) {
      const file=field(fields,'选择文件，或直接粘贴 JSON');
      file.type='file';
      file.accept='.json,application/json';
      file.onchange=async()=>{
        const f=file.files[0];
        if(!f)return;
        try {
          if(f.size>128*1024)throw Error('文件过大');
          json.value=await f.text();
          el('editor-error').textContent='';
        }catch(e){el('editor-error').textContent=e.message}
      };
    }
    const json=field(fields,'自定义模板 JSON','textarea');
    json.required=true;
    json.rows=14;
    json.spellcheck=false;
    if(template)json.value=JSON.stringify(template,null,2);
    fields.append(node('small','只导入模板定义，不包含记忆内容。已保存的版本不可修改；发布新版本请递增 version。'));
  }
  for(const b of nav.children)b.onclick=()=>switchTo(b.dataset.mode);
  query.oninput=()=>{
    fetching?.abort();
    clearTimeout(timer);
    more.hidden=true;
    timer=setTimeout(()=>load(),250);
  };
  graphNode.onchange=filter.onchange=status.onchange=()=>load();
  more.onclick=()=>load(true);
  el('schema-create').onclick=()=>editSchema({
    name:'ticket',version:1,description:'工单进展',
    fields:{number:{type:'string',required:true},phase:{type:'string',required:true,enum:['open','closed']}},
    identity:['number'],merge:'upsert',priority:60,confirmation:'inferred',ttl_days:null
  },true);
  el('schema-import').onclick=()=>editSchema(null);
  el('create-record').onclick=async()=>{
    const current=revision;
    try {
      if(!defs.length) {
        fetching?.abort();
        fetching=new AbortController();
        await catalog(fetching.signal);
        if(current!==revision || !defs.length)return;
      }
      editRecord();
    }catch(e){if(current===revision && e.name!=='AbortError')message(e.message,true)}
  };
  el('editor-cancel').onclick=()=>dialog.close();
  dialog.onclose=()=>{fields.replaceChildren();dialog.onsubmit=null};
  return {reset,start,refresh:()=>mode==='raw'?loadMemories():load(false,'',true)};
})();
