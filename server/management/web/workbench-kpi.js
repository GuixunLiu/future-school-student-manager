'use strict';

const kpiXlsxType='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
const kpiUploadLimit=1024*1024;
const kpiPeriodLabel=month=>month.slice(0,4)+' 年 '+Number(month.slice(5))+' 月';

async function kpiRequest(path, body, type, reason=''){
 const response=await fetch('/v1/workbench/'+path,{
  method:body?'PUT':'GET',headers:{...runtimeAuthHeaders(),...(body?{'Content-Type':type}:{}),...(reason?{'X-KPI-Reason':encodeURIComponent(reason)}:{})},
  cache:'no-store',body
 });
 if(response.ok)return response;
 if(response.status===401){login();throw Error('请重新登录');}
 const result=await response.json().catch(()=>null);
 if(response.status===413)throw Error('文件超过 1 MB，请核对后重新选择');
 const error=Error(result?.error?.message||'KPI 文件暂时无法读取，请重试');
 error.issues=result?.error?.issues;
 throw error;
}

function setKpiImage(image,url){
 image.src=url;
 const stop=new MutationObserver(()=>{
  if(image.isConnected)return;
  stop.disconnect();URL.revokeObjectURL(url);
 });
 stop.observe($('main'),{childList:true,subtree:true});
}

function kpiImagePanel(title,label){
 const panel=workSection(title),preview=node('div',undefined,'kpi-image-scroll');
 preview.tabIndex=0;preview.setAttribute('role','region');preview.setAttribute('aria-label',label+'，可横向滚动');
 const image=node('img',undefined,'kpi-table-image');
 image.alt=label;
 const zoom=button('放大图片',()=>{
  const enlarged=preview.toggleAttribute('data-enlarged');
  zoom.textContent=enlarged?'适合页面宽度':'放大图片';
  zoom.setAttribute('aria-pressed',String(enlarged));
 },'secondary');
 zoom.setAttribute('aria-pressed','false');
 preview.append(image);panel.append(preview,zoom);
 zoom.hidden=true;image.addEventListener('load',()=>{zoom.hidden=false;});
 return {panel,image};
}

function kpiPersonalResult(personal){
 const panel=workSection('我的考核结果');
 if(!personal){
  panel.append(node('p','这一期没有你的考核记录。','hint'));
  return panel;
 }
 const {result,columns}=personal;
 panel.append(node('p',result.name+' · '+result.campus,'hint'));
 const list=node('dl',undefined,'kpi-personal-fields');
 columns.forEach((column,index)=>{
  const field=node('div');
  field.append(node('dt',column),node('dd',result.values[index]||'—'));list.append(field);
 });
 panel.append(list);
 return panel;
}

async function workbenchKpi(date,month){
 const query=month?'?'+new URLSearchParams({month}):'';
 const data=await api('/v1/workbench/kpi'+query);
 const heading=campusHeading('KPI 考核结果','');
 heading.append(workbenchHomeButton());
 const nodes=[heading];
 if(data.months.length){
  const section=workSection('考核月份');
  const label=node('label','查看月份'),picker=node('select');
  picker.setAttribute('aria-label','查看月份');
  for(const entry of data.months)picker.append(new Option(kpiPeriodLabel(entry.month),entry.month));
  picker.value=data.report?data.month:data.months[0].month;
  label.append(picker);section.append(label);
  picker.addEventListener('change',async()=>{
   picker.disabled=true;
   try{await workbenchKpi(date,picker.value);}catch(error){showError(error);picker.value=data.month;}
   finally{picker.disabled=false;}
  });
  nodes.push(section);
 }
 if(data.report){
  if(data.can_publish&&data.report.history?.length){
   const log=workSection('发布记录');
   for(const row of data.report.history){
    log.append(kpiChanges(row.changes||[],'第 '+row.revision+' 版 · '+kpiTimestamp(row.created_at)+' · '+(row.reason||'发布')));
   }
   nodes.push(log);
  }
  if(data.can_view_personal)nodes.push(kpiPersonalResult(data.personal));
  const {image_scope:scope}=data;
  const title=scope.kind==='school'?'全校教师总表':(scope.name||'本校区')+'教师总表';
  if(!scope.available){
   const panel=workSection(title);
   panel.append(node('p',scope.kind==='no_campus'?'账号尚未分配常驻校区，请联系管理员核对。':
    '这一期没有可查看的本校区总表。','hint'));
   nodes.push(panel);
   $('main').replaceChildren(...nodes);
   return;
  }
  const {panel,image}=kpiImagePanel(title,(scope.kind==='school'?'全校教师':scope.name)+' KPI 总表');
  if(scope.average_score!=null)panel.insertBefore(node('p','校区KPI平均分 '+scope.average_score,'hint'),image.parentNode);
  const state=node('p','正在读取总表图片…','hint');
  const retry=button('重新读取',()=>workbenchKpi(date,data.month),'secondary');
  state.setAttribute('role','status');retry.hidden=true;
  panel.insertBefore(state,image.parentNode);panel.append(retry);image.hidden=true;nodes.push(panel);
  image.addEventListener('load',()=>{image.hidden=false;state.hidden=true;});
  image.addEventListener('error',()=>{
   state.textContent='无法显示总表图片，请重新读取。';retry.hidden=false;
  });
  async function load(){
   state.hidden=false;state.textContent='正在读取总表图片…';retry.hidden=true;
   try{
    const response=await kpiRequest('kpi-image?'+new URLSearchParams({
     month:data.month,revision:data.report.revision
    }));
    const blob=await response.blob();
    if(!image.isConnected)return;
    setKpiImage(image,URL.createObjectURL(blob));
   }catch(error){
    state.textContent=error.message;retry.hidden=false;
   }
  }
  if(data.can_publish)nodes.push(kpiPublisher(date,data.month));
  $('main').replaceChildren(...nodes);
  await load();
 }else{
  const empty=workSection('暂无已发布的 KPI');
  empty.append(node('p','发布后可在这里按月份查看。','hint'));
  nodes.push(empty);
  if(data.can_publish)nodes.push(kpiPublisher(date,chinaToday().slice(0,7)));
  $('main').replaceChildren(...nodes);
 }
}

function kpiIssues(issues){
 const panel=workSection('需要核对的单元格'),list=node('ol',undefined,'kpi-check-list');
 const search=field(panel,'查找工作表、行列、原值或原因','search');
 search.required=false;
 const count=node('p','','hint');count.setAttribute('role','status');
 const lines=issues.map(issue=>[
  issue.sheet,'第 '+issue.row+' 行',issue.column,'原值「'+(issue.value||'空')+'」',issue.message
 ].join(' · '));
 function filter(){
  const query=search.value.trim().toLowerCase();
  const matches=lines.filter(line=>line.toLowerCase().includes(query));
  list.replaceChildren(...matches.map(line=>node('li',line)));
  count.textContent='显示 '+matches.length+' / '+lines.length+' 处。请修改原表后重新选择文件。';
 }
 search.oninput=filter;filter();panel.append(count,list);
 return panel;
}

function kpiChanges(changes,title){
 const group=node('details',undefined,'kpi-changes');
 const list=node('ul',undefined,'kpi-check-list');
 group.append(node('summary',title+' · '+changes.length+' 项'));
 for(const c of changes){
  const score=c.kind==='变更'&&c.before===c.after?'总分不变，请核对明细和排名':(c.before??'—')+' → '+(c.after??'—');
  list.append(node('li',[c.kind,c.campus,c.name,score].join(' · ')));
 }
 if(changes.length)group.append(list);
 return group;
}

const kpiTimestamp=value=>new Date(value*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});

function kpiPreview(draft,picture,groups){
 const panel=workSection('发布前核对');
 panel.classList.add('kpi-review');
 const label=node('label','按校区预览'),select=node('select');
 const scope=node('div'),status=node('p','','hint');
 status.setAttribute('role','status');
 select.append(new Option('全校教师 · '+draft.items.length+' 人',''));
 for(const [id,items] of groups){
  select.append(new Option(items[0].campus+' · '+items.length+' 人 · 平均分 '+items[0].campus_average,id));
 }
 label.append(select);panel.append(label,status,scope);
 const withoutCampus=draft.items.filter(item=>!item.campus_id);
 if(withoutCampus.length)panel.prepend(node('p','未分配校区，未计入校区总表 · '+withoutCampus.map(item=>item.name).join('、'),'hint'));
 if(draft.revision)panel.prepend(kpiChanges(draft.changes,'与上次发布对比（'+kpiTimestamp(draft.previous_at)+'）'));
 let generation=0;
 async function show(){
  const current=++generation,items=groups.get(select.value);
  const title=items?items[0].campus+'教师':'全校教师';
  scope.replaceChildren();status.textContent='正在生成预览…';
  try{
   const blob=items?await renderKpiTable({...draft,items},title):picture;
   if(current!==generation||!panel.isConnected)return;
   const view=kpiImagePanel(title+'总表',title+' KPI 总表');
   scope.append(view.panel);setKpiImage(view.image,URL.createObjectURL(blob));
   status.textContent=items?'仅预览该校区，发布将更新全校。':'校区平均分按'+(draft.layout==='detail_and_ranking'?'基本得分':'KPI 分数')+'计算。';
  }catch(error){if(current===generation)status.textContent=error.message;}
 }
 select.onchange=show;
 return {panel,show};
}

function kpiPublisher(date,selected){
 const panel=workSection('导入与发布'),form=node('form',undefined,'workbench-form');
 const month=field(form,'考核月份','month');
 month.min='2000-01';month.max=chinaToday().slice(0,7);month.value=selected;
 month.pattern='20[0-9]{2}-(0[1-9]|1[0-2])';month.placeholder='YYYY-MM';
 const input=field(form,'KPI Excel','file');
 input.required=false;input.accept='.xlsx,'+kpiXlsxType;
 const feedback=node('p','请选择 .xlsx 文件，最大 1 MB。','hint');
 form.append(node('p','按模板填写左侧分数明细和右侧排名。两边的校区、姓名须一致，校区平均分按 KPI 基本得分计算。','hint'));
 feedback.setAttribute('role','status');form.append(feedback);
 const bar=node('div',undefined,'toolbar kpi-actions');
 const preview=node('button','预览总表');preview.type='submit';preview.disabled=true;
 bar.append(preview,button('下载 Excel 模板',async()=>{
  const response=await kpiRequest('kpi-template');
  workDownload(await response.blob(),'KPI-导入模板.xlsx');
 },'secondary'));form.append(bar);
 const review=node('div');
 panel.append(form,review);
 let file=null,pending=false;
 function reset(){
  review.replaceChildren();preview.disabled=!file;
  feedback.textContent=file?file.name:'请选择 .xlsx 文件，最大 1 MB。';
 }
 function busy(value){
  pending=value;preview.disabled=value||!file;
  month.disabled=input.disabled=value;
 }
 input.addEventListener('change',()=>{
  file=input.files[0]||null;input.value='';
  if(file&&(!file.name.toLowerCase().endsWith('.xlsx')||!file.size||file.size>kpiUploadLimit)){
   file=null;reset();feedback.textContent='请选择不超过 1 MB 的 .xlsx 文件。';return;
  }
  reset();
 });
 month.addEventListener('change',reset);
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(!file||pending)return;
  reset();busy(true);
  try{
   feedback.textContent='正在核对教师身份和成绩…';
   const response=await kpiRequest('kpi-import?'+new URLSearchParams({month:month.value}),file,kpiXlsxType);
   const draft=await response.json(),picture=await renderKpiTable(draft);
   if(!form.isConnected)return;
   feedback.textContent=kpiPeriodLabel(draft.month)+' · '+draft.items.length+' 位教师。';
   const groups=new Map();
   for(const item of draft.items){
    if(!item.campus_id)continue;
    if(!groups.has(item.campus_id))groups.set(item.campus_id,[]);
    groups.get(item.campus_id).push(item);
   }
   const {panel:picturePanel,show}=kpiPreview(draft,picture,groups);
   review.append(picturePanel);await show();
   const reason=draft.revision?field(picturePanel,'订正原因'):null;
   if(reason){reason.maxLength=200;reason.placeholder='请说明本次替换原因';}
   const publish=button(draft.revision?'替换本月结果':'发布本月结果',async()=>{
    if(pending)return;
    const explanation=reason?.value.trim();
    if(reason&&!explanation){
     reason.value='';reason.focus();reason.reportValidity();return;
    }
    if(reason)reason.disabled=true;
    busy(true);publish.disabled=true;
    try{
     feedback.textContent='正在生成各校区总表…';
     for(const [campus,items] of groups){
      const campusImage=await renderKpiTable({...draft,items},items[0].campus+'教师');
      if(!form.isConnected)return;
      await kpiRequest('kpi-campus-image?'+new URLSearchParams({draft:draft.draft_id,campus}),campusImage,'image/jpeg');
     }
     const saved=await kpiRequest('kpi-publish?'+new URLSearchParams({draft:draft.draft_id}),picture,'image/jpeg',explanation);
     const result=await saved.json();
     if(!form.isConnected)return;
     await workbenchKpi(date,result.month);
     notify('KPI 已发布。');
    }catch(error){feedback.textContent=error.message;}
    finally{busy(false);publish.disabled=false;if(reason)reason.disabled=false;}
   });
   picturePanel.append(node('p',draft.revision?'发布后将替换这一期的个人成绩和各校区总表。':
    '发布后，教师可查看本人成绩以及所属校区的总表图片。','hint'),publish);
  }catch(error){
   feedback.textContent=error.message;
   if(error.issues?.length)review.replaceChildren(kpiIssues(error.issues));
  }finally{busy(false);}
 });
 return panel;
}

async function renderKpiTable(draft,scope='全校教师'){
 const staffName=item=>item.former_staff?item.name+'（已离职）':item.name;
 const tables=draft.layout==='detail_and_ranking'?[
  {title:'分数明细表',columns:['校区','教师姓名',...draft.columns.slice(3),'校区KPI平均分'],
   values:draft.items.map(item=>[item.campus,staffName(item),...item.values.slice(3),item.campus_average])},
  {title:'排名表',columns:[scope==='全校教师'?'名次':'全校名次','考核档','KPI分数','校区','姓名'],
   values:[...draft.items].sort((a,b)=>a.ranking_position-b.ranking_position)
    .map(item=>[item.values[2],item.values[1],item.values[0],item.campus,staffName(item)])}
 ]:[
  {columns:['教师姓名','校区',...draft.columns,'校区KPI平均分'],
   values:draft.items.map(item=>[item.name,item.campus,...item.values,item.campus_average])}
 ];
 const canvas=node('canvas'),context=canvas.getContext('2d');
 if(!context)throw Error('当前浏览器无法生成总表图片');
 const font='16px "Microsoft YaHei", "PingFang SC", sans-serif';
 context.font=font;
 function wrap(value,limit){
  const lines=[];
  for(const paragraph of value.split(/\r?\n/)){
   let line='';
   for(const letter of paragraph){
    if(line&&context.measureText(line+letter).width>limit){lines.push(line);line='';}
    line+=letter;
   }
   lines.push(line);
  }
  return lines;
 }
 const measured=tables.map(({title,columns,values})=>{
  const rows=[columns,...values.map(row=>row.map(value=>value||'—'))];
  const widths=columns.map((_,index)=>Math.max(90,Math.min(220,
   Math.ceil(Math.max(...rows.map(row=>context.measureText(row[index]).width))+24))));
  return {title,widths,rows:rows.map(row=>{
   const cells=row.map((value,index)=>wrap(value,widths[index]-24));
   return {cells,height:12+22*Math.max(...cells.map(lines=>lines.length))};
  })};
 });
 const width=32+Math.max(...measured.map(table=>table.widths.reduce((total,size)=>total+size,0)));
 const height=60+measured.reduce((total,table)=>total+(table.title?52:20)+
  table.rows.reduce((sum,row)=>sum+row.height,0),0);
 const scale=Math.min(1.35,4096/width,4096/height,Math.sqrt(12000000/(width*height)));
 canvas.width=Math.ceil(width*scale);canvas.height=Math.ceil(height*scale);
 context.scale(scale,scale);context.fillStyle='#fff';context.fillRect(0,0,width,height);
 context.font='bold 22px "Microsoft YaHei", "PingFang SC", sans-serif';context.fillStyle='#163653';
 context.fillText(kpiPeriodLabel(draft.month)+scope+' KPI 考核结果',16,36);
 context.textBaseline='top';
 let y=60;
 for(const table of measured){
  if(table.title){
   context.font='bold '+font;context.fillStyle='#163653';
   context.fillText(table.title,16,y);y+=32;
  }
  context.font=font;
  table.rows.forEach((row,index)=>{
   let x=16;
   row.cells.forEach((lines,column)=>{
    const cellWidth=table.widths[column];
    context.fillStyle=index===0?'#e6f1fa':index%2?'#fff':'#f4f8fc';
    context.fillRect(x,y,cellWidth,row.height);
    context.strokeStyle='#d4e2ef';context.strokeRect(x,y,cellWidth,row.height);
    context.fillStyle='#163653';
    lines.forEach((line,offset)=>context.fillText(line,x+12,y+6+22*offset));
    x+=cellWidth;
   });
   y+=row.height;
  });
  y+=20;
 }
 for(const quality of [.9,.8,.68,.55]){
  const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/jpeg',quality));
  if(blob&&blob.size<=kpiUploadLimit)return blob;
 }
 throw Error('总表图片超过 1 MB，请核对 Excel 的行列数后重试');
}
