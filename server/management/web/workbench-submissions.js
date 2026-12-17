'use strict';

const workStatus = {draft:'草稿',submitted:'已提交',returned:'已退回',approved:'已通过',
 published:'已发布',pending:'待审核',confirmed:'已计奖',excluded:'不计奖'};
const workQuery = (date, extra={}) => new URLSearchParams({date,...extra});
const workDeadline = value => value == null ? '无固定截止时间' : scheduleDateKey(value)+' '+lessonTime(value)+' 截止';
const workMonthlyKinds = new Set(['teacher_plan','teacher_month','campus_plan','campus_month']);
const workTeacherMonthlyKinds = new Set(['teacher_plan','teacher_month']);
const workReportKinds = new Set(['teacher_month','campus_month']);
const workPriorWeekKinds = new Set(['feedback','feedback_statistics','training']);

function workReviewRecipient(kind){
 if(kind!=='campus_week'&&!workMonthlyKinds.has(kind))return null;
 return workTeacherMonthlyKinds.has(kind)?'校区管理员':'绩效审核员';
}

function workMaterialStatus({kind,status}){
 if(status==='submitted'){
  const recipient=workReviewRecipient(kind);
  if(recipient)return recipient==='校区管理员'?'待校区审核':'待绩效审核';
 }
 return workStatus[status];
}

function workPeriodLabel(kind,period){
 if(kind==='campus_week'||workPriorWeekKinds.has(kind)){
  const last=Date.parse(period+'T00:00:00+08:00')/1000+6*86400;
  return period+' 至 '+scheduleDateKey(last);
 }
 if(!workMonthlyKinds.has(kind))return period+' 起';
 const [year,month]=period.split('-');
 return year+'年'+Number(month)+'月';
}

function workFilingText(data){
 if(data.kind==='feedback'&&data.opens_at!=null){
  return scheduleDateKey(data.opens_at)+' 至 '+scheduleDateKey(data.deadline-1)+' 可提交';
 }
 if(!workMonthlyKinds.has(data.kind)||data.opens_at==null)return workDeadline(data.deadline);
 return scheduleDateKey(data.opens_at)+' 至 '+scheduleDateKey(data.deadline-1)+' 可填写';
}
function workTable(headers, values, compact=false){
 const wrapper=node('div',undefined,'table-scroll workbench-table'),table=node('table'),head=node('thead'),tr=node('tr');
 for(const name of headers){const th=node('th',name);th.scope='col';tr.append(th);}
 head.append(tr);const body=node('tbody');
 for(const entries of values){
  const row=node('tr');
  for(const item of entries){
   const cell=node('td');
   if(item instanceof Node)cell.append(item);
   else cell.textContent=item===null||item===undefined||item===''?'—':String(item);
   row.append(cell);
  }
  body.append(row);
 }
 table.append(head,body);
 if(compact)workbenchRecordCards(table);
 wrapper.append(table);return wrapper;
}

function workSection(title){
 const section=node('section',undefined,'panel workbench-panel');
 section.append(node('h2',title));return section;
}

function workRecordList(date, items, selected={}){
 const section=workSection(hasStaffRole('performance_reviewer')?'已提交材料和校区审核汇总':
  hasStaffRole('campus_admin')?'校区材料与审核':'可查看的材料');
 const filters=node('div',undefined,'workbench-record-filters');
 filters.setAttribute('role','group');filters.setAttribute('aria-label','筛选材料');
 const campusKey=item=>item.campus_id??'unassigned';
 function addFilter(key,labelText,control){
  const field=node('div'),label=node('label',labelText);
  control.id='work-record-'+key;label.htmlFor=control.id;
  field.append(label,control);filters.append(field);
 }
 function select(key,labelText,entries,value){
  const control=node('select');
  control.append(new Option('全部',''));
  const options=[...new Map(entries)].sort((a,b)=>a[1].localeCompare(b[1],'zh-CN'));
  for(const [key,name] of options)control.append(new Option(name,key));
  if(options.some(([key])=>key===value))control.value=value;
  addFilter(key,labelText,control);
  return control;
 }
 const campus=select('campus','校区',items.map(item=>[campusKey(item),item.campus_name||'未标注校区']),selected.campus);
 const kind=select('kind','材料类型',items.map(item=>[item.kind,item.title]),selected.kind);
 const author=node('input');
 author.type='search';author.placeholder='输入姓名';author.value=selected.author??'';
 addFilter('author','提交人',author);
 const recordStatus=item=>workMaterialStatus(item)||item.status;
 const status=select('status','状态',items.map(item=>[recordStatus(item),recordStatus(item)]),selected.status);
 const state=workbenchListState('materials-'+date);
 const ordering=listOrder('排序',[['','默认顺序'],['latest','归属周期从新到旧'],['name','提交人姓名升序']],state,render);
 filters.append(author.parentElement,ordering);
 const pager=node('nav',undefined,'list-pager');
 const controls=[campus,kind,author,status];
 const choices=()=>({campus:campus.value,kind:kind.value,author:author.value,status:status.value});
 const summary=node('div',undefined,'workbench-record-summary'),count=node('p');
 count.setAttribute('role','status');
 const reset=button('清除筛选',()=>{
  for(const control of controls)control.value='';
  state.page=0;state.order=ordering.querySelector('select').value='';
  render();
  campus.focus();
 },'secondary');
 const results=node('div');
 summary.append(count,reset);
 section.append(filters,summary,pager,results);
 function render(){
  const current=choices(),query=current.author.trim().toLocaleLowerCase('zh-CN');
  const matches=items.filter(item=>
   (!current.campus||campusKey(item)===current.campus)&&
   (!current.kind||item.kind===current.kind)&&
   (!query||item.author?.toLocaleLowerCase('zh-CN').includes(query))&&
   (!current.status||recordStatus(item)===current.status));
  count.textContent=`显示 ${matches.length} / ${items.length} 份材料`;
  if(state.order==='latest')matches.sort((a,b)=>b.period_key.localeCompare(a.period_key));
  if(state.order==='name')matches.sort((a,b)=>(a.author||'').localeCompare(b.author||'','zh-CN'));
  if(state.target){
   const index=matches.findIndex(item=>item.id===state.target);
   if(index>=0)state.page=Math.floor(index/20);
   else count.textContent+=' · 原记录已不在当前列表';
  }
  const shown=listPage(matches,state,pager,render,'材料');
  Object.assign(state,choices());
  reset.disabled=!state.order&&!controls.some(control=>control.value);
  if(!matches.length){
   delete state.target;
   results.replaceChildren(node('p','没有符合条件的材料，请调整或清除筛选。','empty'));
   return;
  }
  const table=workTable(['材料','归属周期','提交人','校区','状态','操作'],shown.map(item=>{
   const action=button(item.reviewable?'审核':'查看',()=>{
    state.target=item.id;
    return openListedWorkForm(date,{id:item.id},choices());
   },item.reviewable?'':'secondary');
   if(item.id===state.target)action.dataset.listReturn='true';
   return [item.title,workPeriodLabel(item.kind,item.period_key),item.author,item.campus_name,recordStatus(item),action];
  }));
  delete state.target;
  tableEssentials(table.querySelector('table'),[1,3]);
  results.replaceChildren(table);
 }
 for(const control of controls)control.addEventListener('input',()=>{state.page=0;render();});
 render();
 return section;
}

async function workbenchDashboard(date,recordFilters){
 const route=workbenchRoute,calendar=workbenchListState('work-calendar');
 date=date||calendar.date||chinaToday();
 const data=await api('/v1/workbench?'+workQuery(date));
 if(route!==workbenchRoute)return;
 calendar.date=date;
 recordFilters=recordFilters||workbenchListState('materials-'+date);
 const heading=campusHeading('工作填报',''), actions=node('div',undefined,'toolbar');
 actions.append(workbenchHomeButton());
 const previous=()=>workbenchDashboard(date,recordFilters);
 if(data.settings)actions.append(button('填报设置',()=>openWorkbenchDetail(()=>workbenchSettings(date),{previous}),'secondary'));
 if(data.campus_settings)actions.append(button('校区填报负责人',()=>openWorkbenchDetail(()=>workbenchCampusLead(date),{previous}),'secondary'));
 if(data.weekly_plan_lead_settings)actions.append(button('周计划负责人',()=>openWorkbenchDetail(()=>workbenchWeeklyPlanLeads(date),{
  section:'weekly-plan-leads',previous,
 }),'secondary'));
 heading.append(actions);
 const filters=node('section',undefined,'panel workbench-filter'),filter=node('form',undefined,'toolbar');
 const input=field(filter,'选择日期','date');input.value=date;
 const submit=node('button','查看对应填报周期');submit.type='submit';filter.append(submit);filters.append(filter);
 filter.addEventListener('submit',async event=>{
  event.preventDefault();if(submit.disabled)return;
  const selected=input.value;
  input.disabled=submit.disabled=true;if(records)records.inert=true;
  try{await goWorkbenchSection('reports-entry',{action:()=>workbenchDashboard(selected)});}
  catch(error){showError(error);}
  finally{input.disabled=submit.disabled=false;if(records)records.inert=false;}
 });
 const sections=[heading,filters];
 filters.append(node('p','截图和周培训按上周归档，教师截图可交到周二结束。月报总结刚过去的月份，月计划安排接下来的月份。','hint'));
 if(data.bonus_corrections?.length){
  const panel=workSection('纳新奖励待我补充'),list=node('div',undefined,'toolbar');
  for(const entry of data.bonus_corrections){
   list.append(button(entry.week+' 当周 · '+entry.total+' 笔',()=>openWorkbenchDetail(
    ()=>workbenchEnrollment(entry.week,false,{corrections:true,back:previous,backLabel:'返回工作填报'}),{previous}),'secondary'));
  }
  panel.append(list);sections.push(panel);
 }
 if(data.tasks.length){
  const tasks=workSection('我的填报'),list=node('ul',undefined,'workbench-task-list');
  for(const task of data.tasks){
   const item=node('li'),copy=node('div');
   const period=workPeriodLabel(task.kind,task.period);
   const monthly=workMonthlyKinds.has(task.kind);
   copy.append(node('strong',monthly?period+' · '+task.title:task.title),
    node('span',monthly?workFilingText(task):period+' · '+workFilingText(task),'hint'));
   const recipient=workReviewRecipient(task.kind);
   if(recipient)copy.append(node('small',(workReportKinds.has(task.kind)?'总结完成情况':task.kind==='campus_week'?'安排本周工作':'安排月度工作')+' · 提交给'+recipient,'revision'));
   const status=task.editable?'待填写':task.filing_state==='upcoming'?'未开放':task.filing_state==='closed'?'已截止':'当前不可填';
   item.append(copy,node('span',workMaterialStatus(task)||status,'workbench-status'));
   if(task.id||task.editable)item.append(button(task.editable?(task.status==='draft'?'继续填写':'填写'):'查看',
    ()=>openListedWorkForm(date,{kind:task.kind,id:task.id,period:task.period},recordFilters),task.editable?'':'secondary'));
   list.append(item);
  }
  tasks.append(list);sections.push(tasks);
 }
 if(data.enrollment&&!hasStaffRole('performance_reviewer')){
  const panel=workSection('纳新与续费');
  panel.append(button('查看本周登记',()=>openWorkbenchDetail(()=>workbenchEnrollment(date),{previous}),'secondary'));
  sections.push(panel);
 }
 const records=data.records.length?workRecordList(date,data.records,recordFilters):null;
 if(records)sections.push(records);
 if(data.progress.length){
  const progress=workSection('填报进度');
  const grouped=new Map();
  for(const item of data.progress){
   const key=JSON.stringify([item.campus_name,item.kind,item.period]);
   if(!grouped.has(key))grouped.set(key,{...item,submitted:0,expected:0,rows:[]});
   const bucket=grouped.get(key);
   bucket.expected+=Number(item.total);
   if(['submitted','approved','published'].includes(item.status))bucket.submitted+=Number(item.total);
   bucket.rows.push(item);
  }
  const filter=node('div',undefined,'toolbar');
  const type=staffSelect(filter,'按材料查看',[...new Map(data.progress.map(item=>[item.kind,item.title]))]);
  type.options[0].textContent='全部材料';
  const showMissing=node('input');showMissing.type='checkbox';showMissing.dataset.progressMissing='true';
  const label=node('label',undefined,'check');label.append(showMissing,node('span','只看未交齐或未指定负责人'));
  filter.append(label);
  if(data.weekly_plan_lead_settings)filter.append(button('设置周计划负责人',()=>openWorkbenchDetail(()=>workbenchWeeklyPlanLeads(date),{previous}),'secondary'));
  const results=node('div');
  function drawProgress(){
   const visible=[...grouped.values()].filter(item=>(!type.value||type.value===item.kind)&&
    (!showMissing.checked||item.unassigned||item.submitted<item.expected));
   results.replaceChildren();
   for(const item of visible){
    const group=node('details',undefined,'submission-progress');
    const summary=node('summary',[item.campus_name||'未分配校区',item.title,workPeriodLabel(item.kind,item.period),
     item.unassigned?'未指定负责人':('已交 '+item.submitted+' / '+item.expected)].join(' · '));
    group.append(summary);
    for(const row of item.rows){
     const status=row.unassigned?'请由绩效审核员指定负责人':row.status==='missing'?'未交':workMaterialStatus(row)||'未交';
     group.append(node('p',status+' · '+((row.people||[]).filter(Boolean).join('、')||row.total+' 项')));
    }
    results.append(group);
   }
   if(!visible.length)results.append(node('p','当前条件下没有待查看的项目。','hint'));
  }
  type.onchange=showMissing.onchange=drawProgress;drawProgress();
  progress.append(filter,node('p','按当前在岗人员和负责人统计。展开查看人员，历史月份的应交人数可能受调岗影响。','hint'),results);
  sections.push(progress);
 }
 if(sections.length===2){
  const empty=workSection('暂无填报任务');empty.append(node('p','所选周期还没有可查看的材料。','hint'));sections.push(empty);
 }
 $('main').replaceChildren(...sections);
 if(!records)delete workbenchListState('materials-'+date).target;
}

function openListedWorkForm(date,options,filters){
 const previous=()=>workbenchDashboard(date,filters);
 return openWorkbenchDetail(()=>openWorkbenchForm(date,options,previous),{previous});
}

function workControl(label, kind, value, required){
 const wrap=node('label',label), control=node(kind==='text'?'textarea':kind==='yesno'?'select':'input');
 control.required=required;control.maxLength=1600;
 if(kind==='yesno')control.append(new Option('请选择',''),new Option('是','是'),new Option('否','否'));
 if(control.tagName==='INPUT'){
  control.type=kind==='date'?'date':'number';
  if(kind!=='date'){
   control.min=kind==='signed'?'-100000000':'0';
   control.max=kind==='percent'?'100':'100000000';
   control.step=kind==='count'?'1':'0.01';
  }
 }
 control.value=value??'';wrap.append(control);
 return {wrap,control};
}

function workFeedbackTeacherPicker(teachers, values){
 const wrap=node('div',undefined,'feedback-teacher-picker');
 const label=node('strong','老师姓名','feedback-field-label');
 const details=node('details'),summary=node('summary');
 const panel=node('div',undefined,'feedback-teacher-options'),search=node('input'),results=node('div',undefined,'feedback-teacher-results');
 search.type='search';search.placeholder='搜索教师姓名或校区';search.setAttribute('aria-label',search.placeholder);
 const previous=values.teacher&&{id:values.teacher_id||'',name:values.teacher,campus_name:'历史记录'};
 const active=teachers.find(teacher=>teacher.id===values.teacher_id);
 let selected=active||previous||null;
 const choices=previous&&!active?[previous,...teachers]:teachers;

 function updateSummary(){
  summary.textContent=selected?.label||selected?.name||'请选择老师';
  summary.setAttribute('aria-label','老师姓名，'+summary.textContent);
 }
 function render(){
  const query=search.value.trim().toLocaleLowerCase('zh-CN'),groups=new Map();
  for(const teacher of choices){
   const campus=teacher.campus_name||'未分配校区';
   const display=teacher.label||teacher.name;
   if(![display,campus].some(value=>value.toLocaleLowerCase('zh-CN').includes(query)))continue;
   const key=teacher.campus_id||campus;
   if(!groups.has(key)){
    const group=node('div',undefined,'feedback-teacher-group');
    group.append(node('p',campus));groups.set(key,group);
   }
   const option=button(display,()=>{
    const changed=teacher!==selected;
    selected=teacher;updateSummary();details.open=false;summary.focus();
    if(changed)summary.dispatchEvent(new Event('change',{bubbles:true}));
   },'feedback-teacher-choice');
   if(teacher===selected)option.setAttribute('aria-current','true');
   groups.get(key).append(option);
  }
  results.replaceChildren(...(groups.size?groups.values():[node('p',query?'没有匹配的老师。':'暂无可选老师。','hint')]));
 }
 details.addEventListener('toggle',()=>{
  if(details.open){search.value='';render();}
 });
 details.addEventListener('keydown',event=>{
  if(event.key==='Escape'&&details.open){event.preventDefault();details.open=false;summary.focus();}
 });
 search.addEventListener('input',render);
 search.addEventListener('keydown',event=>{if(event.key==='Enter')event.preventDefault();});
 panel.append(search,results);details.append(summary,panel);wrap.append(label,details);updateSummary();
 const selection=()=>{
  if(!selected){details.open=true;search.focus();throw Error('请选择老师姓名。');}
  return {teacher:selected.name,...(selected.id?{teacher_id:selected.id}:{})};
 };
 selection.current=()=>selected?.id;
 return {wrap,selection};
}

function workFeedbackStatisticsFields(data, values){
 const source=values.source_key&&data.feedback_sources?.find(s=>s.teacher_id===values.teacher_id&&s.campus_id===values.campus_id);
 const generated=!!values.source_key,changed=generated&&values.source_key!==source?.source_key;
 const picker=generated?{wrap:node('div',undefined,'feedback-teacher-picker'),
  selection:()=>({teacher:values.teacher,teacher_id:values.teacher_id,campus_id:values.campus_id,source_key:source?.source_key||values.source_key})}
  :workFeedbackTeacherPicker(data.feedback_teachers||[],values);
 if(generated){
  const teacher=data.feedback_teachers?.find(t=>t.id===values.teacher_id);
  picker.wrap.append(node('strong',teacher?.label||values.teacher),node('p',source?.campus_name||values.campus_name));
  if(changed)picker.wrap.append(node('p',source?'课表、请假或截图有变化，请重新核对。':'此行已无对应来源，请核对后移除此行。','hint'));
  if(source){
   const lessons=node('details');
   lessons.append(node('summary',source.lessons.length+' 节课 · 请假 '+source.leaves+' 人次'));
   for(const lesson of source.lessons)lessons.append(node('p',chinaDateKey(new Date(lesson.starts_at*1000))+' '+lessonTime(lesson.starts_at)+' · '+lesson.class_name+' · 请假 '+lesson.leaves+' 人次'));
   picker.wrap.append(lessons);
   if(source.pictures.length){
    const items=source.pictures.map((id,index)=>({label:source.teacher+' · 截图 '+(index+1),read:async()=>{
     const response=await fetch('/v1/workbench/forms/'+encodeURIComponent(source.submission_id)+'/pictures/'+encodeURIComponent(id),{headers:runtimeAuthHeaders(),cache:'no-store'});
     if(!response.ok)throw Error('截图读取失败');return response.blob();
    }}));
    picker.wrap.append(button('查看已交截图（'+items.length+'）',()=>openWorkPicturePreview(items,0),'secondary'));
   }else picker.wrap.append(node('small','本校区暂无已提交截图'));
  }
 }
 const right=node('div',undefined,'feedback-statistics-fields'),counts=node('div',undefined,'feedback-statistics-counts');
 const contact=workControl('请假是否联系家长','yesno',values.absence_contact,true);
 contact.control.replaceChildren(new Option('待核实','待核实'),new Option('已通知','是'),new Option('未通知','否'));
 if(source&&!source.leaves&&source.lessons.length){
  contact.control.append(new Option('不适用（无请假）','不适用'));
  contact.control.value='不适用';contact.control.disabled=true;
 }else contact.control.value=!changed&&['是','否'].includes(values.absence_contact)?values.absence_contact:'待核实';
 const instruction=node('p','请核实是否已联系家长，未回复时是否打语音或电话。签到通知不作凭据。','hint');
 instruction.id='feedback-contact-'+runtimeRequestRef();
 contact.control.setAttribute('aria-describedby',instruction.id);
 const controls={absence_contact:contact.control};
 for(const {key,label,type} of data.form.fields.filter(field=>field.type==='count')){
  const {wrap,control}=workControl(label,type,values[key],true);
  counts.append(wrap);controls[key]=control;
 }
 const note=workControl('核对备注（选填）','text',values.feedback_note,false);
 controls.feedback_note=note.control;note.control.rows=2;
 right.append(contact.wrap,counts,note.wrap);
 if(!contact.control.disabled)right.append(instruction);
 return {fields:[picker.wrap,right],controls,teacherSelection:picker.selection,source:generated?(source||values):null};
}

function workMetricEditor(data){
 const targetColumn=workReportKinds.has(data.kind);
 const notesColumn=Boolean(data.form.notes);
 const plan=data.kind.endsWith('_plan');
 const headers=['序号','指标',...(targetColumn?['计划目标']:[]),
  targetColumn?'实际完成':plan?'计划目标':'数据／说明',...(notesColumn?['备注']:[])];
 const values=data.rows[0],controls={};
 function cell(key,label,type,required){
  if(!data.editable)return values[key];
  const {control}=workControl(label,type,values[key],required);
  control.setAttribute('aria-label',label);
  controls[key]=control;
  return control;
 }
 const applicable=data.form.fields.filter(field=>!field.optional||
  data.teacher_options.includes(field.key)||values[field.key]!==undefined);
 const rows=applicable.map(({key,label,type},index)=>[
  index+1,label,...(targetColumn?[data.targets[key]]:[]),cell(key,label,type,true),
  ...(notesColumn?[cell(key+'_note',label+' · 备注','text',false)]:[])
 ]);
 const table=workTable(headers,rows);
 table.classList.add('workbench-metric-table');
 return {table,controls};
}

function workDownload(blob,name){
 const link=node('a'),url=URL.createObjectURL(blob);
 link.href=url;link.download=name;link.click();
 setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function downloadWorkbenchRows(data){
 const fields=data.form.fields;
 const csvCell=value=>{
  const text=String(value??'');
  const safe=/^[=+@\t\r]|^-(?!\d+(?:\.\d+)?$)/.test(text.trimStart())?"'"+text:text;
  return '"'+safe.replaceAll('"','""')+'"';
 };
 const extra=data.kind==='feedback_statistics'?['校区','课次数','请假人次','截图数','备注']:[];
 const labels=['周期起始','提交人',...extra,...fields.flatMap(({label})=>{
  if(workReportKinds.has(data.kind))return [label+' · 计划目标',label+' · 实际完成',
   ...(data.form.notes?[label+' · 备注']:[])];
  return data.form.notes?[label,label+' · 备注']:[label];
 })];
 const rows=data.rows.map(row=>[data.period,data.author,...(extra.length?[row.campus_name,row.lesson_count,row.leave_count,row.picture_count,row.feedback_note]:[]),...fields.flatMap(({key})=>{
  if(workReportKinds.has(data.kind))return [data.targets[key],row[key],
   ...(data.form.notes?[row[key+'_note']]:[])];
  return data.form.notes?[row[key],row[key+'_note']]:[row[key]];
 })]);
 const csv=[labels,...rows].map(row=>row.map(csvCell).join(',')).join('\r\n');
 workDownload(new Blob(['\uFEFF',csv],{type:'text/csv;charset=utf-8'}),data.form.title+'-'+data.period+'.csv');
}

function openWorkPicturePreview(items,start){
 const dialog=node('dialog',undefined,'workbench-picture-viewer'),title=node('h2','截图预览'),
  header=node('div',undefined,'workbench-picture-viewer-header'),footer=node('div',undefined,'workbench-picture-viewer-controls'),
  canvas=node('div',undefined,'workbench-picture-canvas'),status=node('p',undefined,'hint'),
  position=node('span',undefined,'workbench-picture-position');
 title.id='workbench-picture-viewer-title';dialog.setAttribute('aria-labelledby',title.id);
 status.setAttribute('role','status');position.setAttribute('aria-live','polite');
 const close=button('关闭预览',()=>dialog.close(),'secondary'),previous=button('上一张',()=>show(index-1),'secondary'),
  next=button('下一张',()=>show(index+1),'secondary'),zoom=button('查看原图',()=>{
   setMode(canvas.dataset.mode==='original'?'fit':'original');
  },'secondary');
 const retry=button('重新加载',()=>show(index),'secondary');
 header.append(title,close);canvas.append(status,retry);
 if(items.length>1)footer.append(previous,position,next);
 footer.append(zoom);dialog.append(header,canvas,footer);document.body.append(dialog);
 let index=start,version=0,currentUrl=null,picture=null;
 function setMode(mode){
  canvas.dataset.mode=mode;canvas.scrollTop=canvas.scrollLeft=0;
  zoom.textContent=mode==='original'?'适合屏幕':'查看原图';
 }
 function clear(){
  if(picture)picture.remove();
  if(currentUrl)URL.revokeObjectURL(currentUrl);
  picture=currentUrl=null;
 }
 function showError(){
  clear();status.hidden=false;status.textContent='截图无法预览，请重试。';retry.hidden=false;
 }
 async function show(nextIndex){
  if(nextIndex<0||nextIndex>=items.length)return;
  index=nextIndex;
  const request=++version,item=items[index];
  clear();setMode('fit');
  previous.disabled=index===0;next.disabled=index===items.length-1;zoom.disabled=true;
  position.textContent=(index+1)+' / '+items.length;
  status.hidden=false;status.textContent='正在加载截图…';retry.hidden=true;
  try{
   const blob=await item.read();
   if(request!==version||!dialog.open)return;
   picture=node('img');picture.alt=item.label;picture.hidden=true;
   picture.addEventListener('load',()=>{
    if(request!==version)return;
    status.hidden=true;picture.hidden=false;zoom.disabled=false;
   },{once:true});
   picture.addEventListener('error',()=>{if(request===version)showError();},{once:true});
   currentUrl=URL.createObjectURL(blob);canvas.append(picture);picture.src=currentUrl;
  }catch{
   if(request===version&&dialog.open)showError();
  }
 }
 dialog.addEventListener('keydown',event=>{
  if(canvas.dataset.mode==='original')return;
  if(event.key==='ArrowLeft'||event.key==='ArrowRight'){
   event.preventDefault();show(index+(event.key==='ArrowLeft'?-1:1));
  }
 });
 dialog.addEventListener('close',()=>{version++;clear();dialog.remove();},{once:true});
 dialog.showModal();close.focus();show(start);
}

function workPicturePanel(data, form){
 const panel=node('fieldset',undefined,'workbench-pictures'),list=node('ul'),files=[];
 const gallery=[];
 const staged=new WeakMap(),savedFiles=new WeakMap(),removeButtons=new Set();
 const existing=new Set(data.pictures);
 const status=node('p',undefined,'hint');status.setAttribute('role','status');
 let input, busy=false, selecting=false;
 panel.append(node('legend','反馈截图'),list);
 const previews=typeof IntersectionObserver==='function'?new IntersectionObserver(entries=>{
  for(const entry of entries)if(entry.isIntersecting){
   previews.unobserve(entry.target);entry.target.loadPicture();
  }
 }):null;
 function addPicture(label,load,remove){
  const row=node('li'),image=node('img'),notice=node('small','正在读取缩略图…');
  image.alt='';image.decoding='async';image.hidden=true;
  let pending=null,url=null;
  const read=()=>pending||(pending=Promise.resolve().then(load).catch(error=>{pending=null;throw error;}));
  const entry={label,read};gallery.push(entry);
  const preview=button('预览大图',()=>openWorkPicturePreview(gallery.slice(),gallery.indexOf(entry)),
   'secondary workbench-picture-thumb');
  preview.setAttribute('aria-label','预览'+label);preview.prepend(image,notice);
  row.loadPicture=()=>read().then(blob=>{
   if(!row.isConnected)return;
   url=URL.createObjectURL(blob);image.src=url;
  }).catch(()=>{notice.textContent='缩略图加载失败';});
  image.addEventListener('load',()=>{URL.revokeObjectURL(url);image.hidden=false;notice.hidden=true;});
  image.addEventListener('error',()=>{URL.revokeObjectURL(url);notice.textContent='缩略图无法显示';});
  row.append(preview,button('下载'+label,async()=>{
   const blob=await read();
   workDownload(blob,label+(blob.type==='image/png'?'.png':blob.type==='image/webp'?'.webp':'.jpg'));
  },'secondary'));
  if(remove){
   const control=button('移除'+label,()=>{
    remove();gallery.splice(gallery.indexOf(entry),1);previews?.unobserve(row);if(url)URL.revokeObjectURL(url);
    removeButtons.delete(control);row.remove();panel.dispatchEvent(new Event('change',{bubbles:true}));
   },'secondary');
   removeButtons.add(control);row.append(control);
  }
  list.append(row);
  if(previews)previews.observe(row);else queueMicrotask(row.loadPicture);
 }
 for(const [index,id] of data.pictures.entries()){
  const path='/v1/workbench/forms/'+encodeURIComponent(data.id)+'/pictures/'+encodeURIComponent(id);
  addPicture('截图 '+(index+1),async()=>{
   const response=await fetch(path,{headers:runtimeAuthHeaders(),cache:'no-store'});
   if(!response.ok)throw Error('截图读取失败，请重新打开该记录');
   return response.blob();
  },data.editable?()=>existing.delete(id):null);
 }
 if(data.editable){
  input=field(panel,'添加截图','file');input.required=false;input.multiple=true;input.accept='image/*';
  panel.append(node('p','支持 PNG、JPEG 和 WebP。选择后会自动保存草稿，待保存成功再退出。','hint'),status);
  let selectedIndex=data.pictures.length;
  input.addEventListener('change',async()=>{
   const batch=Array.from(input.files);input.value='';
   if(!batch.length)return;
   selecting=input.disabled=true;
   const rejected=[];
   try{
    for(const file of batch){
     if(!await workPictureIsSupported(file).catch(()=>false)){
      rejected.push(file.name);continue;
     }
     files.push(file);
     addPicture('截图 '+(++selectedIndex),()=>file,()=>{if(savedFiles.has(file))existing.delete(savedFiles.get(file));else files.splice(files.indexOf(file),1);});
    }
    const accepted='已添加 '+(batch.length-rejected.length)+' 张截图。';
    if(rejected.length<batch.length)panel.dispatchEvent(new Event('change',{bubbles:true}));
    status.textContent=rejected.length?accepted+' 无法读取或格式不支持：'+rejected.join('、')+'。请重新截图或转成 PNG／JPEG。':accepted;
   }finally{
    selecting=false;input.disabled=busy;
   }
  });
 }
 form.append(panel);
 return {
  setBusy(value){busy=value;if(input)input.disabled=busy||selecting;for(const button of removeButtons)button.disabled=busy;},
  showError(error){status.textContent=error.message;},
  resetStaged(){for(const file of files)staged.delete(file);},
  markSaved(ids){
   const appended=ids.slice(existing.size);
   if(appended.length!==files.length)throw Error('上传记录已变化，请重新打开表单核对。');
   files.forEach((file,index)=>{savedFiles.set(file,appended[index]);existing.add(appended[index]);});
   files.length=0;
   status.textContent='草稿已保存，共 '+ids.length+' 张截图。';
  },
  async collect(action){
   if(selecting)throw Error('正在读取截图，请稍等后再提交。');
   if(action==='submitted'&&!files.length&&!existing.size)throw Error('提交前请至少添加一张反馈截图。');
   const partSize=512*1024,uploaded=[];
   for(const [index,file] of files.entries()){
    let upload=staged.get(file);
    if(!upload||Date.now()-upload.updatedAt>=60*60*1000){
     upload={id:runtimeRequestRef(),next:0,updatedAt:Date.now()};staged.set(file,upload);
    }
    const part_count=Math.ceil(file.size/partSize);
    for(let part=upload.next;part<part_count;part++){
     status.textContent='正在上传第 '+(index+1)+' / '+files.length+' 张，'+Math.floor(part*100/part_count)+'%';
     try{
      const content=await workReadPicture(file.slice(part*partSize,(part+1)*partSize),'readAsDataURL');
      await workUploadPart({upload_id:upload.id,part,part_count,content:content.split(',',2)[1]});
     }catch(error){
      throw Error('「'+file.name+'」上传失败。'+(error instanceof TypeError?'请检查网络后重试。':error.message));
     }
     upload.next=part+1;upload.updatedAt=Date.now();
    }
    uploaded.push(upload.id);
   }
   if(files.length)status.textContent='截图已上传，正在保存记录…';
   return {picture_ids:Array.from(existing),upload_ids:uploaded};
  },
 };
}

function workReadPicture(blob,method){
 return new Promise((resolve,reject)=>{
  const reader=new FileReader();
  reader.onerror=()=>reject(Error('截图读取失败，请重新选择文件。'));
  reader.onload=()=>resolve(reader.result);
  reader[method](blob);
 });
}

async function workPictureIsSupported(file){
 const header=Array.from(new Uint8Array(await workReadPicture(file.slice(0,12),'readAsArrayBuffer')));
 return [137,80,78,71,13,10,26,10].every((byte,i)=>header[i]===byte)||
  [255,216,255].every((byte,i)=>header[i]===byte)||
  (String.fromCharCode(...header.slice(0,4))==='RIFF'&&String.fromCharCode(...header.slice(8,12))==='WEBP');
}

async function workUploadPart(payload){
 for(let attempt=0;attempt<3;attempt++){
  try{return await api('/v1/workbench/feedback-upload',payload,'PUT');}
  catch(error){
   if(attempt===2||!(error instanceof TypeError||[408,429,502,503,504].includes(error.status)))throw error;
   await new Promise(resolve=>setTimeout(resolve,350*(attempt+1)));
  }
 }
}

async function openWorkbenchForm(date,options,onBack=()=>workbenchDashboard(date)){
 const query=workQuery(options.period||date,options.id?{id:options.id}:{kind:options.kind});
 const data=await api('/v1/workbench/forms?'+query);
 const period=workPeriodLabel(data.kind,data.period);
 const monthly=workMonthlyKinds.has(data.kind);
 const context=[data.campus_name,data.author,monthly?null:period,workFilingText(data),workMaterialStatus(data)].filter(Boolean);
 const heading=campusHeading(monthly?period+' · '+data.form.title:data.form.title,context.join(' · '));
 heading.append(button('返回工作填报',()=>returnFromWorkbenchDetail(onBack),'secondary'));
 if(hasStaffRole('performance_reviewer')&&data.status&&data.status!=='draft'&&data.form.fields.length){
  heading.append(button('下载表格',()=>downloadWorkbenchRows(data),'secondary'));
 }
 const panel=node('section',undefined,'panel workbench-panel'),form=node('form',undefined,'workbench-form');
 let scheduleDraft=()=>{};
 const markEdited=event=>{
  if(!event?.target.matches('input[type="search"],input[type="file"]')){form.dataset.workbenchDraft='dirty';scheduleDraft();}
 };
 if(data.editable){form.addEventListener('input',markEdited);form.addEventListener('change',markEdited);}
 if(data.note)panel.append(node('p','审核意见 · '+data.note,'hint'));
 const rowContainer=node('div',undefined,'workbench-form-rows'),entries=[];
 const campusWeek=data.kind==='campus_week';
 const revenue=data.monthly_revenue;
 const metrics=['teacher_month','teacher_plan','campus_month','campus_plan'].includes(data.kind);
 const feedbackEditor=data.kind==='feedback_statistics'&&data.editable;
 let filterFeedback=()=>{};
 if(feedbackEditor){
  const tools=node('div',undefined,'feedback-source-tools'),campus=node('select'),todo=node('input'),label=node('label',undefined,'check');
  const counter=node('p','','hint');counter.setAttribute('role','status');
  const campuses=new Map();
  campus.setAttribute('aria-label','反馈统计校区');
  function fillCampuses(){
   const selected=campus.value;
   for(const s of [...(data.feedback_sources||[]),...data.rows])if(s.campus_name)campuses.set(s.campus_id||'-',s.campus_name);
   campus.replaceChildren(new Option('全部校区',''));
   for(const [id,title] of campuses)campus.append(new Option(title,id));
   if(campuses.has(selected))campus.value=selected;
  }
  fillCampuses();
  todo.type='checkbox';label.append(todo,node('span','只看待核实'));
  filterFeedback=()=>{
   let pending=0,shown=0;
   for(const item of entries){
    const open=item.controls.absence_contact.value==='待核实';
    if(open)pending++;
    item.row.hidden=!!((todo.checked&&!open)||(campus.value&&item.source&&campus.value!==(item.source.campus_id||'-')));
    if(!item.row.hidden)shown++;
   }
   counter.textContent='显示 '+shown+' / '+entries.length+' 行 · 待核实 '+pending+' 行。保存或提交包含全部校区。';
  };
  for(const control of [campus,todo]){
   control.addEventListener('input',event=>event.stopPropagation());
   control.addEventListener('change',event=>{event.stopPropagation();filterFeedback();});
  }
  const generate=button('按课表生成',async()=>{
   generate.disabled=true;
   try{
    const fresh=await api('/v1/workbench/forms?'+query);
    if(!form.isConnected)return;
    if(fresh.revision!==data.revision||!fresh.editable)throw Error('表单已更新，请先重新打开。');
    data.feedback_sources=fresh.feedback_sources||[];fillCampuses();
    const sources=data.feedback_sources.filter(s=>!campus.value||campus.value===(s.campus_id||'-'));
    if(!sources.length){notify('本周该范围暂无已排课堂或已交截图。');return;}
    const keys=new Map(),manual=new Set();
    for(const entry of entries){
     if(entry.source)keys.set(JSON.stringify([entry.source.teacher_id,entry.source.campus_id]),entry);
     else if(entry.teacherSelection?.current?.())manual.add(entry.teacherSelection.current());
    }
    const missing=sources.filter(s=>!keys.has(JSON.stringify([s.teacher_id,s.campus_id]))&&!manual.has(s.teacher_id));
    const first=entries[0];
    const blank=entries.length===1&&!first.source&&!first.teacherSelection.current()&&
     !first.controls.group_feedback.value&&!first.controls.private_feedback.value&&!first.controls.feedback_note.value;
    if(entries.length+missing.length-Number(blank)>200)throw Error('合计超过 200 行，请先核对手工补录记录。');
    if(blank){entries.pop();first.row.remove();}
    for(const source of sources){
     const old=keys.get(JSON.stringify([source.teacher_id,source.campus_id]));
     if(!old)continue;
     const values={...old.source,...Object.fromEntries(Object.entries(old.controls).map(([key,c])=>[key,c.value]))};
     if(values.source_key!==source.source_key){
      const index=entries.indexOf(old);entries.splice(index,1);old.row.remove();
      addRow(values);
     }
    }
    for(const source of missing)addRow(source);
    todo.checked=false;generate.textContent='重新取数';filterFeedback();markEdited();
    notify('新增 '+missing.length+' 行，保留已填写的数量和备注。'+(manual.size?'手工行涉及的老师未重复生成，请核对。':''));
   }finally{generate.disabled=false;}
  },'secondary');
  tools.append(campus,generate,label,counter);form.append(tools);
  form.addEventListener('invalid',()=>{campus.value='';todo.checked=false;filterFeedback();},true);
 }
 function addRow(values={}){
  const row=node(campusWeek?'div':'fieldset',undefined,campusWeek?'workbench-form-rows':'workbench-fields');
  if(data.form.repeated)row.append(node('legend',data.kind==='training'?'培训记录':'明细记录'));
  const entry={row,controls:{}};
  if(feedbackEditor){
   const {fields,controls,teacherSelection,source}=workFeedbackStatisticsFields(data,values);
   row.classList.add('feedback-statistics-row');row.append(...fields);
   Object.assign(entry,{controls,teacherSelection,source});
   controls.absence_contact.addEventListener('change',()=>{if(!controls.absence_contact.disabled)filterFeedback();});
  }else{
   function appendFields(group, fields, readOnly=false){
    for(const fieldDef of fields){
     const {key,label,type,optional}=fieldDef;
     const enabled=campusWeek||!optional||data.teacher_options.includes(key)||values[key]!==undefined;
     if(!enabled)continue;
     if(!data.editable||readOnly){
      const item=node('div',undefined,'workbench-read-field');
      item.append(node('strong',label),node('p',values[key]||'—'));
      group.append(item);continue;
     }
     const {wrap,control}=workControl(label,type,values[key],!optional||!campusWeek);
     group.append(wrap);entry.controls[key]=control;
    }
   }
   if(campusWeek){
    const month=Number(revenue.month.slice(-2));
    const monthlyKeys=new Set(['total_revenue','total_cost','profit']);
    const monthlyFields=data.form.fields.filter(field=>monthlyKeys.has(field.key));
    const revenueGroup=node('fieldset',undefined,'workbench-fields');
    revenueGroup.append(node('legend',month+'月营收目标'));
    appendFields(revenueGroup,monthlyFields,revenue.locked);
    if(revenue.missing){
     row.append(node('p','请先提交本月首周的营收目标。本周计划可以先保存草稿。','hint'),
      button('填写首周营收目标',()=>{
       if(confirmWorkbenchLeave())return openWorkbenchForm(date,{kind:data.kind,period:revenue.first_week},onBack);
      },'secondary'));
    }else if(revenue.locked){
     row.append(node('p','已带入本月首周提交的营收目标。','hint'));
    }
    row.append(revenueGroup);
    const groups=[
     ['本周目标',data.form.fields.filter(field=>!monthlyKeys.has(field.key)&&field.type!=='text')],
     ['其他事项与所需支持（选填）',data.form.fields.filter(field=>field.type==='text')],
    ];
    if(revenue.catchup)row.append(node('p','补填本月营收目标。后续周计划会自动带入这些数字。','hint'));
    for(const [title,fields] of revenue.catchup?[]:groups){
     const group=node('fieldset',undefined,'workbench-fields');
     group.append(node('legend',title));appendFields(group,fields);row.append(group);
    }
   }else{
    if(data.kind==='feedback_statistics'&&values.source_key)row.append(node('p',values.campus_name+' · 课堂 '+values.lesson_count+' 节 · 请假 '+values.leave_count+' 人次 · 截图 '+values.picture_count+' 张'));
    if(values.feedback_note)row.append(node('p',values.feedback_note));
    appendFields(row,data.form.fields);
   }
  }
  entries.push(entry);
  if(data.form.repeated&&data.editable)row.append(button('移除此行',()=>{
   if(entries.length<2){notify('请保留至少一条记录。');return;}
   entries.splice(entries.indexOf(entry),1);row.remove();filterFeedback();markEdited();
  },feedbackEditor?'secondary feedback-remove-row':'secondary'));
  rowContainer.append(row);
 }
 if(metrics){
  const {table,controls}=workMetricEditor(data);
  entries.push({controls});form.append(table);
 }else if(data.form.fields.length){
  for(const values of data.rows)addRow(values);
  form.append(rowContainer);filterFeedback();
  if(data.form.repeated&&data.editable)form.append(button('添加一行',()=>{addRow();filterFeedback();markEdited();},'secondary'));
  if(data.kind==='feedback_statistics'&&!data.editable){
   const group=data.rows.reduce((total,row)=>total+Number(row.group_feedback),0);
   const personal=data.rows.reduce((total,row)=>total+Number(row.private_feedback),0);
   form.append(node('p','合计 · 班级群反馈 '+group+' 条 · 家长私聊 '+personal+' 条','hint'));
  }
 }
 const pictures=data.form.pictures?workPicturePanel(data,form):null;
 if(data.editable){
  attachFormIssues(form);
  const recipient=workReviewRecipient(data.kind);
  if(recipient)form.append(node('p','提交后由'+recipient+'审核。','hint'));
  const bar=node('div',undefined,'toolbar workbench-form-actions');
  const save=node('button','保存草稿','secondary'),send=node('button','提交');
  save.type=send.type='submit';save.value='draft';send.value='submitted';save.formNoValidate=campusWeek||monthly||feedbackEditor;
  send.disabled=Boolean(revenue?.missing);
  const errorMessage=node('p',undefined,'workbench-inline-error');errorMessage.setAttribute('role','alert');
  const autoAllowed=monthly||campusWeek||Boolean(pictures);
  const autosaved=node('p',undefined,'hint');autosaved.setAttribute('role','status');
  if(autoAllowed)form.append(autosaved);
  let timer=null,automatic=false,editVersion=0;
  const originalIdentity=identity;
  scheduleDraft=()=>{
   if(!autoAllowed)return;
   editVersion++;clearTimeout(timer);autosaved.textContent='尚未保存';
   timer=setTimeout(()=>{
    if(!form.isConnected||identity!==originalIdentity||save.disabled||form.dataset.workbenchDraft!=='dirty')return;
    automatic=true;
    try{form.requestSubmit(save);}finally{automatic=false;}
   },3000);
  };
  bar.append(save,send);form.append(errorMessage,bar);
  form.addEventListener('submit',async event=>{
   event.preventDefault();
   const action=event.submitter?.value||'submitted',isAuto=automatic,version=editVersion;
   clearTimeout(timer);
   if(save.disabled||(action==='submitted'&&send.disabled))return;
   save.disabled=send.disabled=true;form.setAttribute('aria-busy','true');errorMessage.textContent='';pictures?.setBusy(true);
   let committed=false;
   if(isAuto)autosaved.textContent='正在保存草稿…';
   try{
    const rows=entries.length?entries.map(({controls,teacherSelection})=>({
     ...Object.fromEntries(Object.entries(controls).map(([key,control])=>[key,control.value])),
     ...teacherSelection?.(),
    })):[{}];
    const result=await api('/v1/workbench/forms',{kind:data.kind,period:data.period,revision:data.revision,
     action,rows,...(pictures?await pictures.collect(action):{})},'PUT');
    if(isAuto){
     data.id=result.id;data.revision=result.revision;
     if(pictures)pictures.markSaved(result.picture_ids);
     if(editVersion===version){
      delete form.dataset.workbenchDraft;
      autosaved.textContent='已自动保存 '+new Date().toLocaleTimeString('zh-CN')+' · 仍需点击提交';
     }else scheduleDraft();
     return;
    }
    committed=true;
    delete form.dataset.workbenchDraft;form.removeAttribute('aria-busy');
    try{await openWorkbenchForm(date,{id:result.id},onBack);}
    catch{
     const message=(action==='draft'?'草稿已保存。':'材料已提交。')+'页面刷新失败，请返回工作提交后重新打开。';
     pictures?.showError({message});notify(message);return;
    }
    notify(action==='draft'?'草稿已保存。':'材料已提交。');
   }catch(error){
    if(isAuto)autosaved.textContent=error.status===409?'记录已有更新，未覆盖。请保留当前内容后重新打开核对。':'自动保存失败，请重试保存草稿。';
    if(error.code==='workbench_picture_upload')pictures?.resetStaged();
    if(pictures)pictures.showError(error);
    else errorMessage.textContent=error.message||'保存失败，请重试。';
   }finally{form.removeAttribute('aria-busy');if(!committed){save.disabled=false;send.disabled=Boolean(revenue?.missing);pictures?.setBusy(false);}}
  });
 }
 panel.append(form);
 if(data.action)panel.append(workbenchReviewForm(date,data,onBack));
 $('main').replaceChildren(heading,panel);
}

function workbenchReviewForm(date,data,onBack){
 const form=node('form',undefined,'workbench-review'),actions=node('div',undefined,'toolbar');
 const {wrap,control}=workControl('审核意见','text','',false);
 control.maxLength=400;
 const choices=[['审核通过','approved'],['退回补正','returned']];
 for(const [name,value] of choices){
  const control=node('button',name,value==='returned'?'secondary':undefined);
  control.type='submit';control.value=value;actions.append(control);
 }
 form.append(wrap);
 form.append(actions);
 form.addEventListener('submit',async event=>{
  event.preventDefault();const action=event.submitter?.value;
  if(!action)return;
  if(action==='returned'&&!control.value.trim()){notify('请填写退回原因。');control.focus();return;}
  for(const child of actions.children)child.disabled=true;
  try{
   await api('/v1/workbench/forms/'+encodeURIComponent(data.id)+'/decision',
    {revision:data.revision,action,note:control.value},'PUT');
   await openWorkbenchForm(date,{id:data.id},onBack);
   notify(action==='approved'&&workTeacherMonthlyKinds.has(data.kind)?'已通过，已汇总给绩效审核员。':workStatus[action]+'。');
  }catch(error){showError(error);}finally{for(const child of actions.children)child.disabled=false;}
 });
 return form;
}

async function workbenchSettings(date){
 const endpoint='/v1/workbench/config?'+new URLSearchParams({month:date.slice(0,7)});
 const data=await api(endpoint),heading=campusHeading('填报设置',data.month);
 heading.append(button('返回工作填报',()=>returnFromWorkbenchDetail(()=>workbenchDashboard(date)),'secondary'));
 const panel=node('section',undefined,'panel workbench-panel'),form=node('form',undefined,'workbench-form');
 const rate=field(form,'旧版未指定校区规则的纳新奖励（元）','number');
 rate.required=false;rate.min='0.01';rate.max='1000000';rate.step='0.01';
 rate.value=data.enrollment_bonus_cents==null?'':(data.enrollment_bonus_cents/100).toFixed(2);
 const deadline=field(form,'本月最后一个工作日','date');
 deadline.required=false;deadline.value=data.last_workday||'';
 form.append(node('p','用于月末续费核对。留空时按周一至周五计算，调休月份可指定日期。月计划和月报的日期在各自任务里显示。','hint'));
 const assignments=node('fieldset',undefined,'workbench-fields'),campuses=new Map();
 assignments.append(node('legend','校区负责人'));
 for(const entry of data.candidates){
  if(!campuses.has(entry.campus_id)){
   const label=node('label',entry.campus_name),select=node('select');
   select.append(new Option('未指定',''));label.append(select);assignments.append(label);campuses.set(entry.campus_id,select);
  }
  if(entry.user_id&&entry.display_name){
   const select=campuses.get(entry.campus_id);
   select.append(new Option(entry.display_name,entry.user_id,false,entry.selected));
  }
 }
 const optional=node('fieldset',undefined,'workbench-fields'),checkboxes=[];
 optional.append(node('legend','启用的教师考核项目'));
 for(const option of data.options){
  const label=node('label',undefined,'check'),input=node('input');input.type='checkbox';input.value=option.key;
  input.checked=data.teacher_options.includes(option.key);checkboxes.push(input);
  label.append(input,node('span',option.label));optional.append(label);
 }
 const save=node('button','保存设置');save.type='submit';
 if(!data.campus_managed)form.append(assignments);
 form.append(optional,save);panel.append(form);
 const clearDraft=trackWorkbenchForm(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(save.disabled)return;
  save.disabled=true;form.setAttribute('aria-busy','true');
  try{
   await api(endpoint,{enrollment_bonus_cents:rate.value?Math.round(rate.valueAsNumber*100):null,
    last_workday:deadline.value||null,teacher_options:checkboxes.filter(input=>input.checked).map(input=>input.value),
    leads:Object.fromEntries(Array.from(campuses,([id,input])=>[id,input.value]).filter(([,value])=>value))},'PUT');
   clearDraft();form.removeAttribute('aria-busy');
   await returnFromWorkbenchDetail(()=>workbenchDashboard(date));notify('填报设置已保存。');
  }catch(error){showError(error);}finally{save.disabled=false;form.removeAttribute('aria-busy');}
 });
 $('main').replaceChildren(heading,panel);
}

async function workbenchCampusLead(date){
 const endpoint='/v1/workbench/campus-lead',data=await api(endpoint);
 const heading=campusHeading('校区填报负责人',data.campus_name);
 heading.append(button('返回工作填报',()=>returnFromWorkbenchDetail(()=>workbenchDashboard(date)),'secondary'));
 const panel=node('section',undefined,'panel workbench-panel'),form=node('form',undefined,'workbench-form');
 const label=node('label','负责人'),select=node('select');
 select.setAttribute('aria-label','负责人');
 select.append(new Option('未指定',''));
 for(const user of data.candidates)select.append(new Option(user.display_name,user.id));
 select.value=data.selected||'';label.append(select);
 const save=node('button','保存负责人');save.type='submit';form.append(label,save);panel.append(form);
 const clearDraft=trackWorkbenchForm(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(save.disabled)return;
  save.disabled=true;form.setAttribute('aria-busy','true');
  try{
   await api(endpoint,{user_id:select.value||null},'PUT');
   clearDraft();form.removeAttribute('aria-busy');
   await returnFromWorkbenchDetail(()=>workbenchDashboard(date));notify('校区负责人已保存。');
  }catch(error){showError(error);}finally{save.disabled=false;form.removeAttribute('aria-busy');}
 });
 $('main').replaceChildren(heading,panel);
}

async function workbenchWeeklyPlanLeads(date){
 const endpoint='/v1/workbench/weekly-plan-leads';
 const {campuses}=await api(endpoint);
 const heading=campusHeading('校区周计划负责人','每个校区指定一名管理员，负责填写和提交周计划。');
 heading.append(button('返回工作填报',()=>returnFromWorkbenchDetail(()=>goWorkbenchSection('reports-entry',{
  action:()=>workbenchDashboard(date),
 })),'secondary'));
 const panel=node('section',undefined,'panel workbench-panel');
 for(const campus of campuses){
  const form=node('form',undefined,'toolbar'),label=node('label',campus.name),select=node('select');
  select.setAttribute('aria-label',campus.name+'负责人');
  const save=node('button','保存');save.type='submit';save.disabled=true;
  save.setAttribute('aria-label','保存'+campus.name+'负责人');
  let selected=campus.lead_id||'';
  select.append(new Option(campus.candidates.length?'未指定':'暂无可选管理员',''));
  for(const entry of campus.candidates)select.append(new Option(entry.name,entry.id));
  select.value=selected;select.disabled=!campus.candidates.length;
  label.append(select);form.append(label,save);panel.append(form);
  select.addEventListener('change',()=>{save.disabled=select.value===selected;});
  form.addEventListener('submit',async event=>{
   event.preventDefault();if(save.disabled)return;
   save.disabled=select.disabled=true;
   try{
    const result=await api(endpoint+'/'+encodeURIComponent(campus.id),{user_id:select.value||null},'PUT');
    selected=result.lead_id||'';
    notify(campus.name+(selected?'的周计划负责人已保存。':'的周计划负责人已取消。'));
   }catch(error){showError(error);}
   finally{select.disabled=false;save.disabled=select.value===selected;}
  });
 }
 if(!campuses.length)panel.append(node('p','暂无可设置的校区。','hint'));
 $('main').replaceChildren(heading,panel);
}

function reminderSources(day){
 const sources=[];
 const add=(endpoint,read)=>sources.push({endpoint,read});
 const reminder=(title,detail,section,open,count=1)=>({title,detail,section,open,count,
  group:section==='payroll'?'通知':['my-transfers','my-long-absences'].includes(section)?'等他人处理':'待我处理'});
 const counted=(count,title,unit,section,open)=>{
  const text=Number(count)>0?count+' '+unit:'';
  return text?[reminder(title,text,section,open,Number(count))]:[];
 };
 const work=()=>workbenchDashboard(day);
 const query='?'+new URLSearchParams({date:day});
 const teacher=hasStaffRole('teacher'),campus=hasStaffRole('campus_admin');
 const reviewer=hasStaffRole('performance_reviewer'),owner=hasStaffRole('owner');
 add('/v1/workbench'+query,data=>{
  const tasks=data.tasks.filter(task=>task.editable);
  const returned=tasks.filter(task=>task.status==='returned').length;
  const reviewable=data.records.filter(record=>record.reviewable).length;
  const missing=reviewer?(data.progress||[]).filter(row=>!row.unassigned&&!['approved','submitted','published'].includes(row.status))
   .reduce((sum,row)=>sum+Number(row.total),0):0;
  return [...counted(missing,'材料未交齐','份待跟进','reports-entry',async()=>{
    await work();
    const input=$('main').querySelector('[data-progress-missing]');
    if(input){if(!input.checked)input.click();input.focus();input.scrollIntoView({block:'center'});}
   }),...counted(returned,'填报已退回','份待修改','reports-entry',work),
   ...counted(tasks.length-returned,'工作填报待完成','项待填写或提交','reports-entry',work),
   ...counted(reviewable,'材料待审核','份待审核','reports-entry',work)];
 });
 if(teacher){
  add('/v1/low-hours/teacher',data=>counted(data.items.filter(row=>row.history[0]?.due).length,
   '课时不足待回访','人已到回访日期','due-followups',()=>openWorkbenchLowHours([],true)));
  add('/v1/teacher/long-absence-requests',data=>counted(data.items.filter(x=>x.status==='pending').length,
   '我的长期不来申请','份等待校区审核','my-long-absences',()=>studentLongAbsenceDashboard(false)));
  add('/v1/teacher/class-requests',data=>counted(data.items.filter(item=>item.status==='pending').length,
   '我的调班申请','份正在处理','my-transfers',()=>staffRequestDashboard('teacher')));
  if(identity.wechat_teacher_review_enabled)add('/v1/teacher/wechat-parent-applications',data=>
   counted(data.items.length,'家长绑定申请','份待确认','parent-applications',teacherWechatApplications));
 }
 if(campus||hasStaffRole('admin')){
  if(campus)add('/v1/admin/attendance-fixes',data=>counted(data.items.filter(x=>x.can_decide).length,
   '考勤纠错','份待审核','attendance-fixes',attendanceFixDashboard));
  if(campus)add('/v1/admin/long-absences',data=>counted(data.items.filter(x=>x.status==='pending'&&x.can_decide!==false).length,
   '长期不来申请','份待审核','long-absences',()=>studentLongAbsenceDashboard(true)));
  add('/v1/admin/class-requests',data=>counted(data.items.filter(item=>item.can_decide).length,
   '学生调班申请','份待确认','transfer-requests',()=>staffRequestDashboard('class')));
  if(campus)add('/v1/admin/cross-campus-requests',data=>counted(
   data.items.filter(item=>item.can_decide&&Number(item.ends_at)>Date.now()/1000).length,
   '跨校区代课申请','份待确认','substitute',()=>staffRequestDashboard('cross')));
 }
 if(reviewer){
  if(usesOwnerDuties())add('/v1/balance-adjustment-requests',data=>counted(data.items.filter(x=>x.status==='pending').length,
   '课时调整申请','份待审核','balances',balanceRequestsDashboard));
  add('/v1/fee-reviews?include_snapshots=false',data=>counted(data.items.filter(item=>item.status==='submitted').length,
   '课时费待审核','份审核单','review',feeReviewDashboard));
  const current=day.slice(0,7);
  for(const month of [shiftMonth(current,-1),current]){
   const date=month+'-01';
   add('/v1/workbench/enrollment?'+new URLSearchParams({date,monthly:true,summary_only:true}),data=>
    counted(data.summary.pending_enrollment_bonuses+(data.summary.pending_adjustments||0),registrationMonthLabel(month)+'业务奖励','笔待核对','registration-month',
     ()=>monthlyRegistrationBoard(date)));
  }
 }
 if(ownerManagesOrganization()||hasStaffRole('account_admin')){
  add('/v1/admin/teacher-account-requests',data=>counted(data.items.filter(item=>item.can_decide).length,
   '教师开户申请','份待确认','account-requests',()=>staffRequestDashboard('accounts')));
 }
 if(teacher||campus||owner){
  add('/v1/payroll',data=>data.month&&data.items.some(item=>Number(item.published_at)>Date.now()/1000-7*86400)?
   [reminder('工资单已发布',registrationMonthLabel(data.month),'payroll',()=>payrollDashboard(data.month))]:[]);
 }
 return sources;
}

function openWorkbenchReminder(item){
 if(item.section==='due-followups')return item.open();
 return workbenchRoute?.entries.has(item.section)?goWorkbenchSection(item.section,{action:item.open}):openWorkbenchDetail(item.open);
}

async function workbenchReminders(){
 const selectedIdentity=identity;
 const heading=campusHeading('消息提醒','');
 const refresh=button('刷新提醒',load,'secondary');
 heading.append(refresh);
 const panel=node('section',undefined,'panel reminder-panel');
 panel.setAttribute('aria-label','工作台提醒');
 const content=node('div');
 panel.append(content);
 $('main').replaceChildren(heading,panel);

 async function load(){
  refresh.disabled=true;
  const loading=node('p','正在加载提醒…','hint');
  loading.setAttribute('role','status');
  content.replaceChildren(loading);
  try{
   const results=await Promise.allSettled(reminderSources(chinaToday()).map(async source=>source.read(await api(source.endpoint))));
   if(identity!==selectedIdentity||!panel.isConnected)return;
   const reminders=results.flatMap(result=>result.status==='fulfilled'?result.value:[]);
   const unavailable=results.some(result=>result.status==='rejected');
   if(reminders.length){
    content.replaceChildren();
    for(const group of ['待我处理','等他人处理','通知']){
     const entries=reminders.filter(item=>item.group===group);
     if(!entries.length)continue;
     const list=node('ul',undefined,'reminder-list');
     content.append(node('h2',group+' · '+entries.reduce((n,x)=>n+x.count,0)),list);
     for(const item of entries){
     const row=node('li'),copy=node('div');
     const open=button('查看',()=>item.section==='due-followups'?openWorkbenchLowHours([],true,load):openWorkbenchReminder(item),'secondary');
     open.setAttribute('aria-label','查看'+item.title);
     copy.append(node('strong',item.title),node('p',item.detail));
     row.append(copy,open);list.append(row);
    }
    }
   }else if(!unavailable)content.replaceChildren(node('p','当前没有需要查看的提醒。','empty'));
   else content.replaceChildren();
   if(unavailable){
    const warning=node('p',reminders.length?'部分提醒暂时无法加载。请点击刷新提醒重试。':
     '暂时无法加载提醒。请点击刷新提醒重试。','hint');
    warning.setAttribute('role','status');content.append(warning);
   }
  }finally{refresh.disabled=false;}
 }
 await load();
}

function registrationMonthLabel(month){
 const [year,part]=month.split('-');
 return year+'年'+Number(part)+'月';
}

function registrationSummary(data,showMissing){
 const summary=node('div');
 const list=node('dl',undefined,'registration-metrics');
 const missing=data.unrecorded_enrollment_amounts;
 const enrollmentAmount=data.new_students>0&&missing===data.new_students?'—':teachingFeeMoney(data.enrollment_amount_cents);
 const figures=[
  ['纳新人数',data.new_students+' 人'],
  ['续费人数',data.renewal_students+' 人',data.renewal_events+' 笔登记'],
  ['待审核纳新奖励',data.pending_enrollment_bonuses+' 笔'],
  ['纳新实收',enrollmentAmount],
  ['续费实收',teachingFeeMoney(data.renewal_amount_cents)],
  [missing?'已知实收合计':'实收合计',teachingFeeMoney(data.enrollment_amount_cents+data.renewal_amount_cents)],
  ...(data.refund_cents?[['本月已冲退款',teachingFeeMoney(data.refund_cents)],
    ['已知净实收',teachingFeeMoney(data.enrollment_amount_cents+data.renewal_amount_cents-data.refund_cents)]]:[]),
 ];
 for(const [label,value,detail] of figures){
  const group=node('div');group.append(node('dt',label),node('dd',value));
  if(detail)group.append(node('dd',detail,'registration-metric-detail'));
  list.append(group);
 }
 summary.append(list);
 if(missing){
  summary.append(node('p',missing+' 笔纳新未登记实收金额，合计按已登记金额计算。','registration-filter-status'));
  if(showMissing)summary.append(button('查看 '+missing+' 笔未登记实收',showMissing,'secondary missing-receipt-link'));
 }
 return summary;
}

function monthlyRegistrationBoard(date=chinaToday()){
 return workbenchEnrollment(date,true);
}

function registrationHomePanel(){
 const date=chinaToday();
 const panel=node('section',undefined,'panel registration-home');
 const header=node('div',undefined,'registration-home-heading'),contents=node('div');
 const title=node('h2',registrationMonthLabel(date.slice(0,7))+' · 纳新和续费');
 header.append(title,button('查看月度明细',()=>goWorkbenchSection('registration-month',{action:()=>monthlyRegistrationBoard(date)}),'secondary'));
 panel.append(header,contents);
 async function load(){
  const loading=node('p','正在加载月度汇总…','hint');loading.setAttribute('role','status');contents.replaceChildren(loading);
  try{
   const data=await api('/v1/workbench/enrollment?'+workQuery(date,{monthly:true,summary_only:true}));
   if(panel.isConnected)contents.replaceChildren(registrationSummary(data.summary,
    ()=>goWorkbenchSection('registration-month',{action:()=>workbenchEnrollment(date,true,{onlyMissing:true})})));
  }catch{
   if(panel.isConnected)contents.replaceChildren(node('p','暂时无法加载月度汇总。','hint'),button('重试',load,'secondary'));
  }
 }
 load();
 return panel;
}

function registrationMetrics(enrollments,renewals){
 return {new_students:enrollments.length,pending_enrollment_bonuses:enrollments.filter(row=>row.status==='pending').length,
  enrollment_amount_cents:enrollments.reduce((sum,row)=>sum+(row.amount_cents??0),0),
  unrecorded_enrollment_amounts:enrollments.filter(row=>row.amount_cents==null).length,
  renewal_students:registrationRenewalStudents(renewals),renewal_events:renewals.length,
  renewal_amount_cents:renewals.reduce((sum,row)=>sum+row.amount_cents,0)};
}

function registrationRenewalStudents(renewals){
 return new Set(renewals.map(row=>row.student_id||'history:'+row.campus_id+':'+row.student_name)).size;
}

async function workbenchEnrollment(date,monthly=false,options={}){
 const data=await api('/v1/workbench/enrollment?'+workQuery(date,monthly?{monthly:true}:{}));
 const heading=campusHeading(monthly?'纳新和续费月度看板':'纳新和续费',monthly?registrationMonthLabel(data.month):
  (data.week+' 起'+(data.cutoff?' · '+workDeadline(data.cutoff):'')));
 const navigation=node('div',undefined,'toolbar');
 let previous=()=>workbenchEnrollment(date,monthly,options);
 if(options.back)navigation.append(button(options.backLabel,()=>returnFromWorkbenchDetail(options.back),'secondary'));
 else if(monthly)navigation.append(workbenchHomeButton());
 else navigation.append(button('返回工作填报',()=>returnFromWorkbenchDetail(()=>workbenchDashboard(date)),'secondary'));
 if(data.campus||monthly&&hasStaffRole('performance_reviewer'))navigation.append(button('纳新登记',
  ()=>goWorkbenchSection('enrollment',{action:()=>adminEnrollmentDashboard(null,date),previous})));
 if(monthly&&hasStaffRole('performance_reviewer'))navigation.append(button('续费登记',
  ()=>goWorkbenchSection('renewal',{action:()=>adminRenewalDashboard(null,date),previous}),'secondary'));
 heading.append(navigation);
 if(data.counts){
  const overview=workSection('校区人数汇总');
  overview.append(workTable(['校区','新招学员人数','续费学员人数'],
   data.counts.map(item=>[item.campus_name,item.new_students,item.renewal_students]),true));
  $('main').replaceChildren(heading,overview);return;
 }
 if(monthly){
  const filters=node('section',undefined,'panel registration-month-panel'),form=node('form',undefined,'registration-month-controls');
  const month=field(form,'查看月份','month');month.value=data.month;
  const campusLabel=node('label','校区'),campus=node('select');campus.setAttribute('aria-label','校区');
  campus.append(new Option('全部校区',''));
  for(const item of data.campuses)campus.append(new Option(item.name,item.id));
  if([...data.enrollments,...data.renewals].some(row=>!row.campus_id))campus.append(new Option('未标注校区','__unassigned__'));
  if([...campus.options].some(option=>option.value===options.campusId))campus.value=options.campusId;
  previous=()=>workbenchEnrollment(data.month+'-01',true,{...options,campusId:campus.value});
  campusLabel.append(campus);
  const submit=node('button','查看月份');submit.type='submit';form.append(campusLabel,submit);
  const overview=node('div'),records=node('div',undefined,'registration-month-records');
  const onlyMissing=node('input'),toggle=node('label',undefined,'check missing-receipt-filter');
  onlyMissing.type='checkbox';onlyMissing.checked=!!options.onlyMissing;
  toggle.append(onlyMissing,node('span','只看未登记实收'));
  filters.append(form,overview);

  function render(){
   const matches=row=>!campus.value||(row.campus_id||'__unassigned__')===campus.value;
   const enrollments=data.enrollments.filter(matches).reverse(),renewals=data.renewals.filter(matches).reverse();
   const notice=node('p',campus.selectedOptions[0].textContent+' · '+enrollments.length+' 笔纳新 · '+renewals.length+' 笔续费','registration-filter-status');
   notice.setAttribute('role','status');
   const refunds=(data.refunds||[]).filter(matches);
   const totals=registrationMetrics(enrollments,renewals);
   if(!totals.unrecorded_enrollment_amounts)onlyMissing.checked=false;
   toggle.hidden=!totals.unrecorded_enrollment_amounts;
   overview.replaceChildren(registrationSummary({...totals,refund_cents:sumPostedRefunds(refunds)},()=>{
    onlyMissing.checked=true;render();onlyMissing.focus();toggle.scrollIntoView({block:'center'});
   }),notice);
   overview.append(...refundSections(refunds,()=>workbenchEnrollment(date,true,{...options,campusId:campus.value})));
   if(data.rates?.length)overview.append(registrationRewardComparison(data,enrollments,renewals));
   const filtered=onlyMissing.checked?enrollments.filter(item=>item.amount_cents==null):enrollments;
   const tables=workbenchRegistrationTables(date,{...data,enrollments:filtered,renewals:onlyMissing.checked?[]:renewals},true,
    ()=>workbenchEnrollment(date,true,{...options,campusId:campus.value,onlyMissing:onlyMissing.checked}));
   records.replaceChildren(toggle,...(onlyMissing.checked?[tables[0]]:tables));
  }
  onlyMissing.onchange=render;
  campus.addEventListener('change',()=>{onlyMissing.checked=false;render();});
  form.addEventListener('submit',async event=>{
   event.preventDefault();submit.disabled=true;
   const selected=month.value+'-01',selection={...options,campusId:campus.value};
   try{await workbenchEnrollment(selected,true,selection);rememberWorkbenchPage('registration-month',()=>workbenchEnrollment(selected,true,selection));}
   catch(error){showError(error);}finally{submit.disabled=false;}
  });
  render();$('main').replaceChildren(heading,filters,records);
  if(onlyMissing.checked)requestAnimationFrame(()=>{if(toggle.isConnected)toggle.scrollIntoView({block:'center'});});
  return;
 }
 const refresh=()=>workbenchEnrollment(date,false,options);
 if(options.corrections){
  const pending=data.enrollments.filter(item=>item.can_supplement);
  const panel=workSection('纳新奖励待我补充');
  if(pending.length)panel.append(bonusQueue(pending,data,refresh,true));
  else panel.append(node('p','本周已没有需要你补充的资料。','hint'));
  $('main').replaceChildren(heading,panel);return;
 }
 $('main').replaceChildren(heading,...workbenchRegistrationTables(date,data,false,refresh));
}

function registrationDate(item){
 const day=scheduleDateKey(item.occurred_at);
 return item.month_only?registrationMonthLabel(day.slice(0,7)):day;
}
function bonusStage(item,data){
 if(item.status!=='pending')return workStatus[item.status]||'历史登记';
 if(item.awaiting_rule)return '待设置规则';
 if(item.awaiting_supplement){
  if(item.can_supplement)return '待我补充';
  if(item.missing_delegate)return '缺少接手人';
  return item.needs_handoff?'待校区接手':'待登记人补充';
 }
 if(item.missing_reviewer)return '缺少独立复核人';
 if(data.reviewer&&item.needs_other_reviewer)return '需他人复核';
 if(data.reviewer||item.can_backup_review)return '待我复核';
 return '待复核';
}

function bonusAction(item,data,refresh){
 const stage=bonusStage(item,data);
 const rate=item.award_cents??data.bonus_cents;
 if(stage==='待我补充')return button(item.needs_handoff?'接手补充':'补充资料',()=>workbenchBonusDialog(item,rate,refresh));
 if(stage==='待我复核')return button(item.can_backup_review?'代核本校奖励':'核对奖励',()=>workbenchBonusDialog(item,rate,refresh),'secondary');
 if(item.exchanges?.length||item.reviewed_by)return button('查看记录',()=>workbenchBonusDialog(item,rate,refresh,true),'secondary');
}

function bonusQueue(items,data,refresh,corrections=false){
 const panel=node('div',undefined,'bonus-queue'),list=node('ul',undefined,'workbench-task-list');
 const groups=new Map();
 for(const item of items){
  const stage=bonusStage(item,data);
  if(!groups.has(stage))groups.set(stage,[]);
  groups.get(stage).push(item);
 }
 const label=node('label','奖励复核'),select=node('select');
 for(const stage of ['待我补充','待我复核','缺少接手人','待校区接手','待登记人补充','缺少独立复核人','需他人复核','待设置规则','待复核']){
  if(groups.has(stage))select.append(new Option(stage+'（'+groups.get(stage).length+'）',stage));
 }
 function render(){
  list.replaceChildren();
  for(const item of groups.get(select.value)||[]){
   const row=node('li'),copy=node('div'),rate=item.award_cents??data.bonus_cents;
   const amount=rate==null||item.awaiting_rule?'金额待定':teachingFeeMoney(rate);
   copy.append(node('strong',[item.student_name,item.course_name,item.campus_name].filter(Boolean).join(' · ')),
    node('span','登记人 '+(item.operator||'历史补录')+' · '+(item.split_teachers?
     '推荐 '+(item.recommended_teacher||'—')+' / 试听 '+(item.trial_teacher||'—'):'经办人计奖'),'hint'));
   if(item.rule_starts_on)copy.append(node('small',item.rule_starts_on+' 起适用 · 推荐占 '+item.referral_percent+'%','revision'));
   const last=item.exchanges?.[item.exchanges.length-1];
   if(last)copy.append(node('p',(last.action==='returned'?'退回原因 · ':last.delegated?'接手补充 · '+last.by+' · ':'补充说明 · ')+last.note));
   if(item.missing_delegate)copy.append(node('p','原登记人已无办理权限。请联系老板安排本校区未退回过此单、未参与分奖的管理员。'));
   else if(item.needs_handoff)copy.append(node('p',item.can_supplement?'原登记人已无办理权限，你可以代为补充。':'已转至本校区管理员的「工作填报」待办。'));
   if(select.value==='缺少独立复核人')copy.append(node('p',item.by_reviewer?'请老板指定本校区无利益冲突的备用复核人。':'需要另一名无利益冲突的绩效审核员。'));
   if(select.value==='需他人复核')copy.append(node('p','你登记过本单、补充过资料或参与分奖，请交由其他有权限的人员复核。'));
   row.append(copy,node('strong',amount));
   const action=bonusAction(item,data,refresh);if(action)row.append(action);
   list.append(row);
  }
 }
 if(!corrections){label.append(select);panel.append(label);}
 select.onchange=render;render();panel.append(list);return panel;
}

const rewardActions={requested:'申请调整',withdrawn:'撤回申请',approved:'通过调整',rejected:'驳回申请'};

function rewardAdjustmentButton(item,kind,refresh){
 const state=item.adjustment;
 if(!state||(!state.can_request&&!state.history.length))return null;
 const label=state.can_review?'复核调整':state.can_withdraw?'调整待复核':
  state.can_request?(state.revision?'调整记录与申请':'申请调整'):'调整记录';
 return button(label,()=>rewardAdjustmentDialog(item,kind,refresh),'secondary');
}

function rewardAdjustmentQueue(data,refresh){
 const list=node('ul',undefined,'workbench-task-list');
 for(const [kind,rows] of [['enrollment',data.enrollments],['renewal',data.renewals]]){
  for(const item of rows.filter(row=>row.adjustment?.pending)){
   const state=item.adjustment,last=state.history[state.history.length-1];
   const li=node('li'),copy=node('div');
   copy.append(node('strong',[item.student_name,kind==='renewal'?'续费':'纳新',item.campus_name].join(' · ')),
    node('span',last.author+' 申请 · '+teachingFeeMoney(last.previous_cents)+' → '+teachingFeeMoney(last.proposed_cents),'hint'));
   if(item.missing_reviewer)copy.append(node('p','缺少独立复核人，请联系老板安排。'));
   li.append(copy,node('span',state.can_review?'待我复核':state.can_withdraw?'等待复核':'需他人复核'),
    rewardAdjustmentButton(item,kind,refresh));
   list.append(li);
  }
 }
 if(!list.children.length)return [];
 const panel=workSection('奖励调整待复核 · '+list.children.length+' 笔');
 panel.append(node('p','复核通过前仍按原金额预览，待办处理完才能发放当月工资。','hint'),list);
 return [panel];
}

function rewardAdjustmentDialog(item,kind,refresh){
 const state=item.adjustment,last=state.history[state.history.length-1];
 const admission=kind==='enrollment',current=admission?item.cents:item.renewal_bonus_cents;
 const content=directoryDialog((admission?'纳新':'续费')+'奖励调整');
 const form=node('form',undefined,'workbench-form bonus-dialog');
 form.append(node('strong',[item.student_name,item.course_name,item.campus_name].filter(Boolean).join(' · ')),
  node('div','登记人 '+item.operator+' · 凭证 '+item.source_ref),
  node('div',state.month+' 工资 · 原始奖励 '+teachingFeeMoney(state.original_cents)+' · 当前 '+teachingFeeMoney(current)));
 for(const step of state.history){
  const box=node('div',undefined,'bonus-step');
  box.append(node('strong',rewardActions[step.action]+' · '+teachingFeeMoney(step.previous_cents)+' → '+teachingFeeMoney(step.proposed_cents)),
   node('small',step.author+' · '+monthlyTime(step.created_at),'revision'),node('p',step.reason));
  form.append(box);
 }
 content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 if(!state.can_request&&!state.can_review&&!state.can_withdraw)return;
 if(item.missing_reviewer)form.append(node('p','目前缺少独立复核人。未处理的申请会暂停本月工资发放，原登记人可撤回申请。','hint'));
 const amount=state.can_request?field(form,'调整后奖励总额（元）','text'):null;
 const preview=node('div',undefined,'hint');preview.setAttribute('aria-live','polite');
 const proposed=()=>amount?(/^\d{1,7}(?:\.\d{1,2})?$/.test(amount.value.trim())?Math.round(Number(amount.value)*100):NaN):last.proposed_cents;
 function update(){
  const cents=proposed();
  if(!Number.isSafeInteger(cents)||cents>100000000||cents===current){
   preview.textContent='请输入与当前值不同的总额，最多两位小数。填 0 表示本单不再计奖。';return false;
  }
  const diff=cents-current;
  const share=Math.floor(cents*(item.referral_percent??50)/100);
  const payees=admission&&item.split_teachers?
   '推荐 '+item.recommended_teacher+' '+teachingFeeMoney(share)+' · 试听 '+item.trial_teacher+' '+teachingFeeMoney(cents-share):
   (admission?item.operator:item.followup_teacher)+' '+teachingFeeMoney(cents);
  preview.textContent='通过后'+(diff>0?'增加 ':'减少 ')+teachingFeeMoney(Math.abs(diff))+' · '+payees;
  return true;
 }
 if(amount){amount.inputMode='decimal';amount.placeholder='填总金额，不填差额';amount.maxLength=10;amount.oninput=update;}
 update();
 const {wrap,control}=workControl(state.can_request?'申请原因':state.can_withdraw?'撤回原因':'复核说明','text','',true);
 control.maxLength=400;
 const actions=node('div',undefined,'toolbar');
 const choices=state.can_request?['requested']:state.can_withdraw?['withdrawn']:['approved','rejected'];
 for(const key of choices){
  const submit=node('button',key==='requested'?'提交申请':rewardActions[key],key==='approved'||key==='requested'?'':'secondary');
  submit.value=key;submit.type='submit';actions.append(submit);
 }
 form.append(preview,wrap,node('small','仅修改本单奖励，不改变实收、学生课时或校区规则。','revision'),actions);
 let saving=false;
 form.onsubmit=async event=>{
  event.preventDefault();
  const action=event.submitter?.value;
  if(saving||!choices.includes(action))return;
  if(!update()){amount?.focus();return;}
  if(!control.value.trim()){showError(Error('请填写原因或说明。'));control.focus();return;}
  saving=true;actions.inert=true;
  try{
   await api('/v1/workbench/rewards/'+kind+'/'+encodeURIComponent(item.id)+'/adjustment',{
    action,month:state.month,expected_revision:state.revision,expected_cents:current,
    proposed_cents:proposed(),reason:control.value.trim()},'PUT');
  }catch(error){
   saving=false;actions.inert=false;
   if(!form.isConnected)return;
   showError(error);
   if(error.status===409||!error.status)actions.replaceChildren(button('刷新核对',async()=>{$('device-dialog').close();await refresh();}));
   return;
  }
  if(!form.isConnected)return;
  $('device-dialog').close();
  notify(action==='requested'?'已提交奖励调整，等待独立复核。':rewardActions[action]+'已保存。');
  try{await refresh();}catch(error){showError(Error('操作已保存，请刷新页面核对调整记录。'));}
 };
}

function renewalRewardCell(item,refresh){
 const cell=node('div',item.awaiting_rule?'待定规则':item.renewal_bonus_cents!=null?teachingFeeMoney(item.renewal_bonus_cents):'—');
 const action=rewardAdjustmentButton(item,'renewal',refresh);
 if(action)cell.append(action);
 return cell;
}

function workbenchRegistrationTables(date,data,monthly,refresh){
 const enrollment=workSection('新招学员名单'),renewal=workSection('续费学员名单');
 const period=monthly?'本月':'本周';
 const showEnrollmentAmount=true;
 const showRenewalAmount=monthly||data.renewals.some(item=>item.historical);
 const showEnrollmentSource=data.enrollments.some(item=>item.source_channel||item.followup_teacher);
 function studentName(item){
  if(!item.historical)return item.student_name;
  const name=node('div',item.student_name);name.append(node('small','历史补录'));return name;
 }
 const pending=data.enrollments.filter(item=>item.status==='pending'&&(data.reviewer||item.can_backup_review||item.can_supplement));
 if(pending.length)enrollment.append(bonusQueue(pending,data,refresh));
 const enrollmentRows=data.enrollments.map((item,index)=>{
  const status=node('div');
  status.append(node('span',item.status==='confirmed'&&item.cents===0?'调整后不计奖':bonusStage(item,data)));
  if(item.cents!=null)status.append(node('p',teachingFeeMoney(item.cents)));
  if(item.note)status.append(node('p',item.note));
  if(item.awaiting_rule)status.append(node('p','等待老板设置校区规则'));
  const action=bonusAction(item,data,refresh);if(action)status.append(action);
  const adjustment=rewardAdjustmentButton(item,'enrollment',refresh);if(adjustment)status.append(adjustment);
  return [index+1,studentName(item),...(monthly?[item.campus_name]:[]),item.grade,item.course_name,item.contact,registrationDate(item),item.paid_on||'未记录',
   registrationHours(item.opening_units,item.gifted_units),
   ...(showEnrollmentAmount?[item.amount_cents==null?(!item.historical&&(data.campus||data.reviewer)?button('补录实收',()=>fillEnrollmentPayment(item,refresh),'secondary'):'—'):teachingFeeMoney(item.amount_cents)]:[]),
   ...(showEnrollmentSource?[[item.source_channel,item.followup_teacher].filter(Boolean).join(' · ')]:[]),
   item.source_ref,item.recommended_teacher,item.trial_teacher,item.operator,status];
 });
 if(enrollmentRows.length){
  const table=workTable(['序号','学生姓名',...(monthly?['校区']:[]),'年级','课程名称','联系电话','报名日期','收款日期','期初课时',
   ...(showEnrollmentAmount?['缴费金额']:[]),...(showEnrollmentSource?['来源及跟进教师']:[]),
   '报名或收款凭证编号','推荐教师','体验课教师','登记人','纳新奖励'],enrollmentRows);
  table.classList.add('workbench-register-table');enrollment.append(table);
 }
 else enrollment.append(node('p',period+'暂无纳新登记。','hint'));
 enrollment.append(node('p','合计 '+enrollmentRows.length+' 人','hint'));
 const renewalRows=data.renewals.map((item,index)=>[index+1,studentName(item),...(monthly?[item.campus_name]:[]),item.grade,item.previous_course,
  item.course_name,item.contact,registrationDate(item),item.paid_on||'未记录',registrationHours(item.units_added,item.gifted_units),item.source_ref,
  ...(showRenewalAmount?[teachingFeeMoney(item.amount_cents)]:[]),
  item.followup_teacher,renewalRewardCell(item,refresh),
  data.campus&&!item.historical?button('补填资料',()=>workbenchRenewalDialog(date,item),'secondary'):'—']);
 if(renewalRows.length){
  const table=workTable(['序号','学生姓名',...(monthly?['校区']:[]),'年级','原课程名称','续费后课程名称','联系电话',
   '续费日期','收款日期','续费课时','收款凭证编号',...(showRenewalAmount?['实收金额']:[]),'跟进老师','续费奖励','操作'],renewalRows);
  table.classList.add('workbench-register-table');renewal.append(table);
 }
 else renewal.append(node('p',period+'暂无续费登记。','hint'));
 renewal.append(node('p','合计 '+registrationRenewalStudents(data.renewals)+' 人 · '+renewalRows.length+' 笔','hint'));
 return [...rewardAdjustmentQueue(data,refresh),enrollment,renewal];
}

function registrationRewardComparison(data,enrollments,renewals){
 const details=node('details'),rows=[];
 const money=value=>value==null?'—':teachingFeeMoney(value);
 for(const [kind,items] of [['纳新',enrollments],['续费',renewals]]){
  for(const item of items){
   const rule=registrationRate(data.rates,scheduleDateKey(item.occurred_at),item.campus_id);
   const enrollment=kind==='纳新',pending=item.awaiting_rule||enrollment&&item.status==='pending';
   const expected=!rule||item.month_only||(!enrollment&&item.amount_cents==null)?null:
    enrollment?rule.enrollment_cents:item.amount_cents>0?rule.renewal_cents:0;
   const recorded=pending?null:enrollment?(item.status==='excluded'?0:item.cents):item.renewal_bonus_cents;
   const delta=expected!=null&&recorded!=null?expected-recorded:null;
   rows.push([item.campus_name,kind,item.student_name,registrationDate(item),item.source_ref||'—',
    money(expected),money(recorded),pending?'待核定':delta==null?'待核对':(delta>0?'+':'')+money(delta)]);
  }
 }
 details.append(node('summary','核对奖励差额 · '+(data.payroll_published?'本月工资已发布':'本月工资未发布')),
  node('p','按业务当日校区标准减去已登记奖励。仅供核对，不会改动工资。日期不完整或缺少规则的记录需人工核对。','hint'),
  workTable(['校区','类型','学生','日期','来源编号','标准','已计','差额'],rows,true));
 return details;
}
function workbenchBonusDialog(item,rate,refresh,readOnly=false){
 const supplement=!readOnly&&item.can_supplement;
 const content=directoryDialog(readOnly?'纳新奖励记录':supplement?'补充纳新资料':'核对纳新奖励');
 const form=node('form',undefined,'workbench-form bonus-dialog');
 const proof=item.source_ref||'历史补录';
 form.append(node('strong',[item.student_name,item.course_name,item.campus_name].filter(Boolean).join(' · ')),
  node('div','登记人 '+(item.operator||'历史补录')+' · 凭证 '+proof),
  node('div','实收 '+(item.amount_cents==null?'未登记':teachingFeeMoney(item.amount_cents))+
   (item.paid_on?' · '+item.paid_on+' 收款':'')));
 const total=item.adjustment?.original_cents??item.cents??rate;
 if(total!=null&&item.status!=='excluded'){
  const share=Math.floor(total*(item.referral_percent??50)/100);
  const breakdown=item.split_teachers?
   ['推荐 '+item.recommended_teacher+' '+teachingFeeMoney(share),'试听 '+item.trial_teacher+' '+teachingFeeMoney(total-share)]:
   ['经办人 '+item.operator+' '+teachingFeeMoney(total)];
  form.append(node('p',item.month+' 工资 · '+(item.status==='confirmed'?'原单已计':'待核')+' '+teachingFeeMoney(total)+
    ' · '+breakdown.join(' · '),'hint'));
 }
 for(const entry of item.exchanges||[]){
  const step=node('div',undefined,'bonus-step');
  step.append(node('strong',entry.action==='returned'?'退回补资料':entry.delegated?'校区管理员接手补充':'已补充资料'),
   node('small',entry.by+' · '+monthlyTime(entry.at),'revision'),node('p',entry.note));
  form.append(step);
 }
 if(item.reviewed_by)form.append(node('p',workStatus[item.status]+' · '+item.reviewed_by+' · '+monthlyTime(item.decided_at)+(item.note?' · '+item.note:'')));
 content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 if(readOnly)return;
 const {wrap,control}=workControl(supplement?'补充说明':'审核说明','text','',supplement);
 control.maxLength=400;
 control.placeholder=supplement?'请说明已核实的内容或凭证编号':'退回补资料或不计奖时，请写明原因';
 const actions=node('div',undefined,'toolbar');
 const choices=supplement?[['supplemented','提交复核']]:[['confirmed','确认计奖'],
  ...(item.historical?[]:[['returned','退回补资料']]),['excluded','不计奖']];
 for(const [action,label] of choices){
  const submit=node('button',label,action==='returned'||action==='excluded'?'secondary':'');
  submit.type='submit';submit.value=action;
  submit.disabled=action==='confirmed'&&!rate;actions.append(submit);
 }
 if(supplement&&item.needs_handoff)form.append(node('p','你将以本校区管理员身份接手。原登记人保留，补充记录会署你的姓名。提交后你不能复核本单及其奖励调整。','hint'));
 if(supplement)form.append(node('small','补充说明不修改实收、学生课时或奖励金额。','revision'));
 form.append(wrap,actions);
 let saving=false;
 form.addEventListener('submit',async event=>{
  event.preventDefault();const action=event.submitter?.value;if(!action||saving)return;
  if(action!=='confirmed'&&!control.value.trim()){
   showError(Error(supplement?'请填写补充说明。':action==='returned'?'请填写退回原因。':'请填写不计奖原因。'));
   control.focus();return;
  }
  saving=true;actions.inert=true;
  try{
   await api('/v1/workbench/enrollment/'+encodeURIComponent(item.id)+'/bonus',
    {action,note:control.value.trim(),expected_cents:action==='confirmed'?rate:null,expected_revision:item.review_revision??0},'PUT');
  }catch(error){
   saving=false;actions.inert=false;
   if(!form.isConnected)return;
   showError(error);
   if(error.status===409||error.status===403){
    actions.replaceChildren(button('刷新核对',async()=>{$('device-dialog').close();try{await refresh();}catch(e){showError(e);}}));
   }
   return;
  }
  if(!form.isConnected)return;
  $('device-dialog').close();
  notify(supplement?'已补充资料，等待独立复核。':action==='returned'?'已退回，请在奖励复核列表查看补充进度。':'纳新奖励已审核。');
  try{await refresh();}catch(error){showError(Error('本次操作已保存，列表刷新失败，请刷新页面核对。'));}
 });
}

function workbenchRenewalDialog(date,item){
 const content=directoryDialog('补填续费资料 · '+item.student_name),form=node('form',undefined,'workbench-form');
 const grade=field(form,'年级'),contact=field(form,'联系电话','tel'),course=field(form,'原课程名称');
 grade.maxLength=contact.maxLength=40;course.maxLength=100;
 grade.value=item.grade||'';contact.value=item.contact||'';course.value=item.previous_course||'';
 const submit=node('button','保存资料');submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{
   await api('/v1/workbench/renewals/'+encodeURIComponent(item.id),
    {grade:grade.value,contact:contact.value,previous_course:course.value},'PUT');
   $('device-dialog').close();await workbenchEnrollment(date);notify('续费资料已保存。');
  }catch(error){showError(error);}finally{submit.disabled=false;}
 });
}
