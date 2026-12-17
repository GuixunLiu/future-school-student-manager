'use strict';
function directoryTeacherNames(item,teachers){
 return (item.teacher_ids||[]).map((id,index)=>item.teacher_names?.[index]||
  teachers.find(teacher=>teacher.id===id)?.display_name||'姓名待核对').join('、')||'未安排';
}
function courseRateLabel(item){
 const format=cents=>cents==null?'按默认费率':teachingFeeMoney(cents)+' / 人';
 const current=Object.hasOwn(item,'current_teaching_fee_cents')?item.current_teaching_fee_cents:item.teaching_fee_cents;
 if(item.teaching_fee_effective_at*1000>Date.now()){
  return format(current)+' · '+scheduleDateKey(item.teaching_fee_effective_at)+' 生效 '+format(item.teaching_fee_cents);
 }
 return format(current);
}
function directoryReceipt(receipt){
 if(!receipt)return null;const titles={student:'学生资料已保存',teacher:'任课关系已保存',class:'班级资料已保存',course:'课程资料已保存'},panel=node('section',undefined,'panel directory-receipt');panel.append(node('h2',receipt.result.duplicate?'已恢复上次操作结果':titles[receipt.kind]));
 const result=receipt.result;if(receipt.kind==='student')panel.append(node('p',result.name+' · '+((result.class_names||[]).join('、')||'未分班')+' · '+(result.active?'在读':'已停用')),node('p','移出未处理旧班课次 '+result.removed_future_count+' 节；加入新班课次 '+result.added_future_count+' 节；保留已处理课次 '+result.retained_processed_count+' 节；待核对 '+result.skipped_future_count+' 节。'));
 else if(receipt.kind==='teacher')panel.append(node('p',result.class_name+' · '+((result.teacher_names||[]).join('、')||'未安排教师')),node('p','已调整未处理未来课次 '+result.future_lessons_updated+' 节；保留已有签到处理的课次 '+result.processed_future_lessons_retained+' 节，保留代课安排或待确认申请 '+(result.retained_substitution_lesson_ids?.length||0)+' 节。'));
 else if(receipt.kind==='course')panel.append(node('p',result.name+' · 标准单价 '+(result.unit_price_cents/100).toFixed(2)+' 元 / 课时 · '+(result.active?'启用':'已停用')),node('p','调价只影响后续默认报价；历史续费金额与成交单价快照保持不变。'));
 else {
  panel.append(node('p',result.name+' · '+result.course_name));
  if(result.first_lesson_date)panel.append(button('查看首节课 · '+result.first_lesson_date,()=>goWorkbenchSection('schedule',{
   action:()=>{adminScheduleView='daily';return adminScheduleDashboard(result.first_lesson_date);},
  }),'secondary'));
  if(result.class_id&&hasStaffRole('campus_admin'))panel.append(button('登记新生到本班',()=>goWorkbenchSection('enrollment',{
   action:()=>adminEnrollmentDashboard(null,null,null,null,result.class_id),
  }),'secondary'));
 }
 panel.append(node('p','历史签到、课时余额和课时流水均未改变，操作已记录审计。','hint'));return panel;
}
function directoryTable(headers){const table=node('table'),head=node('thead'),row=node('tr');for(const title of headers)row.append(node('th',title));head.append(row);table.append(head,node('tbody'));const scroll=node('div',undefined,'table-scroll');scroll.append(table);return{table,body:table.querySelector('tbody'),scroll};}
function canCreateDirectoryCourse(){
 return hasStaffRole('campus_admin')||(hasStaffRole('admin')&&!hasStaffRole('account_admin'));
}
async function directoryItems(key){
 const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000);
 try{
  const data=await api('/v1/admin/'+key,undefined,'GET',workbenchRole,workbenchCampus,controller.signal);
  return data.items;
 }finally{clearTimeout(timer);}
}
async function adminDirectoryDashboard(view='students',receipt=null){
 const readOnly=hasStaffRole('owner'),canCreateCourse=canCreateDirectoryCourse();
 const route=workbenchRoute,session=identity,state=workbenchListState('directory-'+view);
 const labels={students:'学生名单',classes:'班级列表',courses:'课程列表',teachers:'教师列表'};
 const resource=view==='teachers'?'classes':view;
 let records=[],attempt=0,editor=0,searchTimer;
 adminIdentity();
 const heading=node('div',undefined,'runtime-summary'),copy=node('div');
 copy.append(node('h1',readOnly?'学生、课程与班级':'学生、课程与班级管理'));
 const actions=node('div',undefined,'toolbar');
 const refresh=button('刷新',load,'secondary');
 actions.append(workbenchHomeButton(),refresh);
 if(!readOnly){
  if(view==='students'&&hasStaffRole('campus_admin'))actions.append(button('纳新登记',()=>goWorkbenchSection('enrollment')));
  if(view==='classes')actions.append(button('新建班级',()=>edit(['courses','teachers'],openNew)));
  if(view==='courses'&&canCreateCourse)actions.append(button('新建课程',()=>openDirectoryCourse(null)));
 }
 heading.append(copy,actions);
 const tabs=node('nav',undefined,'directory-tabs');tabs.setAttribute('aria-label','基础资料视图');
 for(const [key,label] of [['students','学生档案'],['classes','班级管理'],['courses','课程管理'],['teachers','任课关系']]){
  const tab=button(label,()=>{if(key!==view)return goWorkbenchSection('directory',{action:()=>adminDirectoryDashboard(key)});},key===view?'':'secondary');
  tab.setAttribute('aria-pressed',String(key===view));tab.dataset.view=key;tabs.append(tab);
 }
 const filter=node('section',undefined,'panel directory-filter list-filter');
 const label=node('label','搜索'),search=node('input');
 search.type='search';search.value=state.query||'';
 search.placeholder={students:'姓名、学号或班级',courses:'课程名称或内容',classes:'班级、课程或教师',teachers:'班级或教师'}[view];
 search.setAttribute('aria-label','搜索基础资料');label.append(search);
 const byClass=node('select'),classField=node('label','筛选班级');
 classField.append(byClass);
 if(view==='students')filter.append(classField);
 const sorts=[['','默认顺序'],['name',view==='students'?'姓名升序':'名称升序']];
 if(view==='students')sorts.push(['balance','剩余课时从少到多']);
 const order=listOrder('排序',sorts,state,render);
 const reset=button('清除筛选',()=>{
  search.value='';byClass.value='';order.querySelector('select').value=state.order='';filterChanged();search.focus();
 },'secondary');
 filter.append(label,order,reset);filter.hidden=true;
 const progress=node('div',undefined,'list-progress'),aux=node('div',undefined,'list-progress');
 progress.setAttribute('role','status');aux.setAttribute('role','status');
 const content=node('section',undefined,'panel directory-panel'),count=node('span'),pager=node('nav',undefined,'list-pager');
 const summary=node('div',undefined,'list-summary');summary.hidden=true;
 count.setAttribute('role','status');summary.append(count,pager);
 const sections=[heading],done=directoryReceipt(receipt);if(done)sections.push(done);
 const meta=node('div',undefined,'directory-meta');meta.append(progress,summary);
 sections.push(tabs,filter,meta,aux,content);
 $('main').replaceChildren(...sections);
 const current=()=>content.isConnected&&identity===session&&route===workbenchRoute;
 const openNew=({courses,teachers})=>openDirectoryClass(null,courses,teachers);
 function edit(keys,open){
  const request=++editor,loaded={};
  async function run(){
   if(!current()||request!==editor)return;
   aux.textContent='正在读取'+keys.filter(k=>!loaded[k]).map(k=>labels[k]).join('、')+'…';
   const failed=[];
   await Promise.all(keys.map(async key=>{
    if(loaded[key])return;
    try{loaded[key]=await directoryItems(key);}catch{failed.push(key);}
   }));
   if(!current()||request!==editor)return;
   aux.replaceChildren();
   if(failed.length){
    aux.append(node('span',failed.map(k=>labels[k]).join('、')+'加载失败，名单仍可查看。'),button('重试',run,'secondary'));
    aux.scrollIntoView({block:'nearest'});return;
   }
   if(!$('device-dialog').open)return open(loaded);
  }
  return run();
 }
 function filterChanged(){
  state.query=search.value;state.classId=byClass.value;state.page=0;render();
 }
 search.addEventListener('input',()=>{
  clearTimeout(searchTimer);state.query=search.value;state.page=0;
  searchTimer=setTimeout(()=>{if(current())render();},150);
 });
 byClass.onchange=filterChanged;
 async function load(){
  const id=++attempt;
  editor++;aux.replaceChildren();
  progress.textContent='正在读取'+labels[resource]+'…';refresh.disabled=true;
  let rows;
  try{rows=await directoryItems(resource);}
  catch{
   if(current()&&attempt===id){
    progress.replaceChildren(node('span',labels[resource]+'加载失败。'+(records.length?'下方保留上次读取的名单。':'')),button('重试',load,'secondary'));
   }
   return;
  }finally{if(current()&&id===attempt)refresh.disabled=false;}
  if(!current()||attempt!==id)return;
  records=rows;
  progress.textContent='更新于 '+new Date().toLocaleTimeString('zh-CN',{hour12:false});
  if(view==='students'){
   const names=new Map();
   for(const row of rows)(row.class_ids||[]).forEach((id,i)=>names.set(id,row.class_names?.[i]||'未命名班级'));
   byClass.replaceChildren(new Option('全部班级',''));
   for(const [id,name] of [...names].sort((a,b)=>a[1].localeCompare(b[1],'zh-CN')))byClass.append(new Option(name,id));
   if(names.has(state.classId))byClass.value=state.classId;
   else state.classId='';
  }
  filter.hidden=summary.hidden=false;render();
 }
 function render(){
  editor++;aux.replaceChildren();content.replaceChildren();
  const query=search.value.trim().toLowerCase(),group=byClass.value;
  const matches=records.filter(item=>{
   if(group&&!item.class_ids?.includes(group))return false;
   const fields=view==='students'?[item.name,item.external_ref,...(item.class_names||[])]:
    view==='courses'?[item.name,item.content]:[item.name,item.course_name,directoryTeacherNames(item,[])];
   return !query||fields.some(field=>String(field??'').toLowerCase().includes(query));
  });
  if(state.order==='balance')matches.sort((a,b)=>(a.balance_units??Infinity)-(b.balance_units??Infinity));
  if(state.order==='name')matches.sort((a,b)=>a.name.localeCompare(b.name,'zh-CN'));
  count.textContent='显示 '+matches.length+' / '+records.length+' 条';
  reset.disabled=!(query||group||state.order);
  const visible=listPage(matches,state,pager,render,labels[resource]);
  if(!visible.length){
   content.append(node('p',records.length?'没有符合条件的记录，请清除筛选。':'当前范围暂无记录。','empty'));return;
  }
  const headers={students:['学生 / 学号','当前班级','学籍','剩余课时','人脸','操作'],
   courses:['课程 / 内容','标准单价','教师课时费','状态','关联班级','操作'],
   classes:['班级 / 课程','在读 / 总人数','任课教师','资料版本','操作'],
   teachers:['班级 / 课程','当前任课','未来课次处理规则','操作']}[view];
  const {table,scroll,body}=directoryTable(headers);
  for(const item of visible){
   const row=node('tr'),title=node('td'),ops=node('td',undefined,'directory-actions');
   const controls=[];
   row.append(title);
   if(view==='students'){
    title.append(studentIdentityLine(item,node('strong',item.name)),node('small',item.external_ref));
    const status=node('td');
    status.append(node('span',item.active?'在读':'已停用',item.active?'badge arrived':'badge late'));
    row.append(node('td',(item.class_names||[]).join('、')||'未分班'),status,
     node('td',teacherLessonHours(item.balance_units),'list-number'),node('td',item.face_registered?'已录入':'未录入'));
    if(!readOnly){
     if(item.editable!==false){
      const change=button('编辑 / 多班 / 退班',()=>edit(['classes'],({classes})=>openDirectoryStudent(item,classes)),'secondary');
      change.dataset.action='edit-student';change.dataset.studentId=item.id;controls.push(change);
      if(hasStaffRole('campus_admin')&&item.class_ids?.length)controls.push(button('课程账户',()=>openCourseAccounts(item.id),'secondary'));
      if(hasStaffRole('campus_admin')&&item.face_registered)controls.push(button('头像授权',()=>openAvatarConsent(item),'secondary'));
     }else ops.append(node('span','跨校区资料由管理员处理','hint'));
     if(item.balance_units!=null&&(hasStaffRole('account_admin')||(hasStaffRole('campus_admin')&&item.editable!==false))){
      controls.push(button(hasStaffRole('account_admin')?'调整课时':'申请调课时',()=>openBalanceAdjustment(item),'secondary'));
     }
    }
   }else if(view==='courses'){
    title.append(node('strong',item.name),node('small',item.content));
    const status=node('td');
    status.append(node('span',item.active?'启用':'已停用',item.active?'badge arrived':'badge late'));
    row.append(node('td',(item.unit_price_cents/100).toFixed(2)+' 元 / 课时','list-number'),node('td',courseRateLabel(item),'list-number'),
     status,node('td',item.class_count+' 个'));
    if(!hasStaffRole('campus_admin')&&(!readOnly||ownerManagesOrganization())){
     const change=button('编辑 / 调价 / 停用',()=>openDirectoryCourse(item),'secondary');
     change.dataset.action='edit-course';change.dataset.courseId=item.id;
     controls.push(change,button('调整课时费',()=>openCourseTeachingFee(item),'secondary'));
    }else if(!readOnly&&item.class_count>0)controls.push(button('申请调整课时费',()=>openCourseTeachingFee(item,true),'secondary'));
   }else{
    title.append(node('strong',item.name),node('small',item.course_name));
    const names=directoryTeacherNames(item,[]);
    const assign=()=>edit(['teachers'],({teachers})=>openDirectoryTeacher(item,teachers));
    const job=item.handover;
    if(job)title.append(node('small',(job.status==='blocked'?'交接未执行':'交接预约')+' · '+scheduleDateKey(job.effective_at)+' · '+job.outgoing+' → '+job.incoming));
    const handover=()=>edit(['teachers'],({teachers})=>openClassHandover(item,teachers));
    if(!readOnly&&(job||item.teacher_ids?.length))controls.push(button(job?'查看交接预约':'长期交接任课',handover,'secondary'));
    if(view==='classes'){
     title.append(node('small',item.transfer_capacity==null?'临时调入不限人数':'调入后每节最多 '+item.transfer_capacity+' 人'));
     row.append(node('td',item.active_student_count+' / '+item.student_count),node('td',names),node('td','v'+item.version));
     if(!readOnly){
      const change=button('编辑班级',()=>edit(['courses'],({courses})=>openDirectoryClass(item,courses)),'secondary');
      change.dataset.action='edit-class';change.dataset.classId=item.id;
      controls.push(change);
      if(!job)controls.push(button('设置任课',assign,'secondary'));
     }
     if(hasStaffRole('account_admin')||(ownerManagesOrganization()&&!item.campus_id))controls.push(button('核对校区归属',()=>openClassCampus(item),'secondary'));
    }else{
     row.append(node('td',names),node('td','交接前可预览，已开始或已处理的课次保留原安排'));
     if(!readOnly&&!job){
      const change=button('设置任课',assign,'secondary');
      change.dataset.action='assign-teacher';change.dataset.classId=item.id;controls.push(change);
     }
    }
   }
   if(controls.length>2)ops.append(controls[0],workbenchMore(item.name,controls.slice(1)));
   else ops.append(...controls);
   if(!readOnly||ownerManagesOrganization()&&['classes','courses'].includes(view))row.append(ops);
   body.append(row);
  }
  if(body.rows[0].cells.length<headers.length)table.tHead.rows[0].lastElementChild.remove();
  tableEssentials(table,{students:[4],classes:[3],courses:[1,4],teachers:[2]}[view]);
  content.append(scroll);
 }
 void load().catch(showError);
}

function directoryDialog(titleText){const content=$('dialog-content');content.replaceChildren();const title=node('h2',titleText);title.id='dialog-title';content.append(title);$('device-dialog').scrollTop=0;return content;}
function directoryCommandState(form){let serialized='',reference='';return payload=>{const current=JSON.stringify({...payload,command_ref:undefined});if(current!==serialized){serialized=current;reference=runtimeRequestRef();}return{...payload,command_ref:reference};};}
function directoryConflict(error,view){if(error.status===409){$('device-dialog').close();adminDirectoryDashboard(view).then(()=>notify(error.message)).catch(showError);return true;}return false;}
function studentConflict(form,student,classes,changes){
 const session=identity,dialog=$('device-dialog');
 const conflict=node('section',undefined,'student-conflict'),status=node('p');
 conflict.tabIndex=-1;status.setAttribute('role','alert');
 form.inert=true;form.after(conflict);
 const current=()=>session===identity&&dialog.open&&form.isConnected;
 function description(item,labels){
  return [item.name,item.external_ref,item.active?'在读':'已停用',labels.join('、')||'未分班'].join(' · ');
 }
 async function compare(){
  conflict.replaceChildren(status);status.textContent='学生资料已变更，本次未保存。正在读取最新记录…';
  conflict.focus();
  try{
   const [students,options]=await Promise.all([directoryItems('students'),directoryItems('classes')]);
   if(!current())return;
   const latest=students.find(item=>item.id===student.id);
   if(!latest||latest.editable===false){
    status.textContent='当前已无法编辑这名学生，请关闭弹窗并刷新名单。';return;
   }
   status.textContent='其他人已更新资料，本次未保存。请比较后从最新资料重新编辑。';
   const labels=classes.filter(item=>changes.class_ids.includes(item.id)).map(item=>item.name);
   const table=node('div',undefined,'conflict-comparison');
   for(const [title,summary] of [['本次填写',description(changes,labels)],['最新记录',description(latest,latest.class_names||[])]]){
    const cell=node('div');cell.append(node('strong',title),node('p',summary));table.append(cell);
   }
   conflict.append(table,button('放弃本次修改，用最新资料重新编辑',()=>openDirectoryStudent(latest,options)));
  }catch{
   if(!current())return;
   status.textContent='未能读取最新记录，已保留本次填写。';
   conflict.append(button('重新读取',compare,'secondary'));
  }
 }
 return compare();
}
function openDirectoryStudent(student,classes){
 const content=directoryDialog('编辑学生 · '+student.name),form=node('form',undefined,'directory-form'),name=field(form,'学生姓名'),external=field(form,'学号');name.value=student.name;name.maxLength=80;external.value=student.external_ref;external.maxLength=80;
 const classGroup=node('fieldset',undefined,'workbench-class-picker'),classList=node('div',undefined,'workbench-class-options');
 classGroup.append(node('legend','当前班级（可多选）'));
 const classSearch=field(classGroup,'搜索班级','search');classSearch.required=false;
 const classStatus=node('p',undefined,'workbench-class-status'),classError=node('p',undefined,'workbench-inline-error');
 classStatus.setAttribute('role','status');classError.setAttribute('role','alert');
 const options=classes.map(item=>{
  const label=node('label'),check=node('input'),text=item.name+' · '+item.course_name;
  check.type='checkbox';check.value=item.id;check.checked=(student.class_ids||[]).includes(item.id);
  label.append(check,node('span',text));classList.append(label);return{label,check,text:text.toLocaleLowerCase()};
 });
 function updateClasses(){
  const query=classSearch.value.trim().toLocaleLowerCase();let shown=0;
  for(const item of options){item.label.hidden=!item.text.includes(query);if(!item.label.hidden)shown++;}
  classStatus.textContent='已选 '+options.filter(item=>item.check.checked).length+' 个班级'+(shown?'':' · 没有匹配的班级');
 }
 classSearch.addEventListener('input',updateClasses);
 classList.addEventListener('change',()=>{classError.textContent='';updateClasses();});
 classGroup.append(classStatus,classList,classError);form.append(classGroup);updateClasses();
 const activeLabel=node('label','学籍状态'),active=node('select');active.setAttribute('aria-label','学籍状态');for(const [value,text] of [['true','在读'],['false','停用']]){const option=node('option',text);option.value=value;active.append(option);}active.value=String(student.active);activeLabel.append(active);form.append(activeLabel);
 const reasonLabel=node('label','操作原因'),reason=node('textarea');reason.required=true;reason.maxLength=200;reason.className='directory-reason';reason.placeholder='例如：家长确认增加一个班级';reasonLabel.append(reason);form.append(reasonLabel,node('p','退出某个班只清理该班未处理的未来名单，不影响其他班；历史课次保留原班级快照。新增班级或恢复在读时，按各班课次规则加入未来名单；不会修改余额和历史。','hint'));
 const submit=node('button','保存学生资料');submit.type='submit';form.append(submit);content.append(form);if(!$('device-dialog').open)$('device-dialog').showModal();const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{event.preventDefault();if(submit.disabled)return;
  const classIds=options.filter(option=>option.check.checked).map(option=>option.check.value);
  if(!classIds.length){classError.textContent='请至少选择一个班级。';classSearch.focus();return;}
  classError.textContent='';
  const payload=command({class_ids:classIds,name:name.value.trim(),external_ref:external.value.trim(),active:active.value==='true',expected_version:student.version,reason:reason.value.trim(),command_ref:''});submit.disabled=true;
  try{const result=await api('/v1/admin/students/'+encodeURIComponent(student.id),payload,'PUT');$('device-dialog').close();await adminDirectoryDashboard('students',{kind:'student',result});notify('学生资料已保存；历史签到和余额未改变');}
  catch(error){
   if(!form.isConnected||!$('device-dialog').open)return;
   if(error.code==='student_changed')await studentConflict(form,student,classes,payload);
   else{classError.textContent=error.message;classError.scrollIntoView({block:'center'});}
  }finally{if(submit.isConnected&&!form.inert)submit.disabled=false;}
 });
}
function openCourseTeachingFee(item,proposal=false){
 const content=directoryDialog((proposal?'申请调整课时费 · ':'调整教师课时费 · ')+item.name);
 const form=node('form',undefined,'directory-form');
 const rate=field(form,'课时费（元 / 人）','number');
 rate.required=false;rate.min='0';rate.max='1000000';rate.step='0.01';rate.inputMode='decimal';
 rate.value=item.teaching_fee_cents==null?'':(item.teaching_fee_cents/100).toFixed(2);
 const effective=field(form,'生效日期','date');effective.min=chinaToday();effective.required=!proposal;
 if(!proposal)effective.value=chinaToday();
 const reason=scheduleReason(form,'调整原因','例如：本课程采用专项课时费');
 form.append(node('p','费率乘以实到人数。费率留空恢复默认标准。选择今天时从保存后起算，历史课次保留原费率。','hint'));
 const submit=node('button',proposal?'提交费率申请':'保存课时费');submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();
  const rateCents=rate.value===''?null:Math.round(rate.valueAsNumber*100);
  submit.disabled=true;
  try{
   await api('/v1/admin/courses/'+encodeURIComponent(item.id)+(proposal?'/teaching-fee-proposal':'/teaching-fee'),command({
    rate_cents:rateCents,expected_version:item.teaching_fee_version,reason:reason.value.trim(),
    ...(effective.value?{effective_date:effective.value}:{})
   }),proposal?'POST':'PUT');
   $('device-dialog').close();await adminDirectoryDashboard('courses');
   notify(proposal?'费率申请已提交':rateCents===null?'已恢复默认费率':'课程课时费已更新');
  }catch(error){if(!directoryConflict(error,'courses'))showError(error);}
  finally{submit.disabled=false;}
 });
}
function openDirectoryCourse(item=null){
 const content=directoryDialog(item?'编辑课程 · '+item.name:'新建课程'),form=node('form',undefined,'directory-form'),name=field(form,'课程名称');name.required=true;name.maxLength=80;if(item)name.value=item.name;
 const contentLabel=node('label','课程内容'),courseContent=node('textarea');courseContent.required=true;courseContent.maxLength=2000;courseContent.className='directory-reason';courseContent.placeholder='填写经人工确认的课程内容、适用阶段和教学目标';if(item)courseContent.value=item.content;contentLabel.append(courseContent);form.append(contentLabel);
 const price=field(form,'标准单价（元 / 课时）','number');price.required=true;price.min='0';price.max='1000000';price.step='0.01';price.inputMode='decimal';if(item)price.value=(item.unit_price_cents/100).toFixed(2);
 const activeLabel=node('label','课程状态'),active=node('select');active.setAttribute('aria-label','课程状态');for(const [value,text] of [['true','启用'],['false','停用']]){const option=node('option',text);option.value=value;active.append(option);}active.value=String(item?item.active:true);if(!item)active.disabled=true;activeLabel.append(active);form.append(activeLabel);
 const reasonLabel=node('label','操作原因'),reason=node('textarea');reason.required=true;reason.maxLength=200;reason.className='directory-reason';reason.placeholder=item?'例如：核对新价格或停用不再开设的课程':'例如：新开课程资料已确认';reasonLabel.append(reason);form.append(reasonLabel,node('p','金额按元录入、按整数分保存。调价不改写历史续费快照；停用保留现有班级与历史课次，但禁止后续建班、续费和新建课次。','hint'));
 const submit=node('button',item?'保存课程资料':'创建课程');submit.type='submit';form.append(submit);content.append(form);if(!$('device-dialog').open)$('device-dialog').showModal();const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{event.preventDefault();const priceCents=Math.round(Number(price.value)*100);if(!/^\d+(?:\.\d{1,2})?$/.test(price.value)||!Number.isSafeInteger(priceCents)||priceCents<0||priceCents>100000000){price.setCustomValidity('标准单价须为 0 至 1000000 元，最多两位小数');price.reportValidity();return;}price.setCustomValidity('');const values={name:name.value.trim(),content:courseContent.value.trim(),unit_price_cents:priceCents,reason:reason.value.trim(),command_ref:''};if(item)values.active=active.value==='true';const payload=command(values);submit.disabled=true;try{const result=await api(item?'/v1/admin/courses/'+encodeURIComponent(item.id):'/v1/admin/courses',payload,item?'PUT':'POST');$('device-dialog').close();await adminDirectoryDashboard('courses',{kind:'course',result});notify(item?'课程资料已保存；历史续费快照未改变':'课程已创建，可继续新建班级');}catch(error){if(!directoryConflict(error,'courses'))showError(error);}finally{if(submit.isConnected)submit.disabled=false;}});
 price.addEventListener('input',()=>price.setCustomValidity(''));
}
function directoryRegularSchedule(form,teachers,campus){
 const modeLabel=node('label','授课方式'),mode=node('select');
 mode.append(new Option('单教师','single'),new Option('两位老师同堂','joint'),new Option('两位老师每周轮换','alternating'));
 mode.setAttribute('aria-label','授课方式');
 modeLabel.append(mode);
 const label=node('label'),teacherTitle=document.createTextNode('任课教师'),teacher=node('select');
 teacher.required=true;
 label.append(teacherTitle,teacher);
 const secondLabel=node('label'),secondTitle=document.createTextNode('共同授课教师'),second=node('select');
 secondLabel.append(secondTitle,second);
 form.append(modeLabel,label,secondLabel);
 const first=field(form,'首节课日期','date'),start=field(form,'开始时间','time'),end=field(form,'结束时间','time');
 first.min=chinaToday();
 const cycleLabel=node('label','上课频率'),cycle=node('select');
 cycle.append(new Option('每周','1'),new Option('隔周','2'));
 cycle.setAttribute('aria-label','上课频率');
 cycleLabel.append(cycle);
 const rule=node('p',undefined,'hint');
 rule.setAttribute('role','status');
 form.append(cycleLabel,rule);
 function options(select,eligible,placeholder){
  const previous=select.value;
  select.replaceChildren(new Option(placeholder,''));
  for(const person of eligible)select.append(new Option(person.display_name+' · '+person.login,person.id));
  if(eligible.some(person=>person.id===previous))select.value=previous;
 }
 function refreshTeachers(){
  const eligible=campus?teachers.filter(person=>person.campus_id===campus.value):teachers;
  const placeholder=campus&&!campus.value?'请先选择校区':eligible.length?'请选择教师':'当前校区没有可用教师';
  options(teacher,eligible,placeholder);
  const partners=eligible.filter(person=>person.id!==teacher.value);
  options(second,partners,teacher.value&&!partners.length?'当前校区没有其他可用教师':placeholder);
 }
 function refreshMode(){
  const joint=mode.value==='joint',rotating=mode.value==='alternating';
  teacherTitle.data=rotating?'首周授课教师':'任课教师';
  secondTitle.data=rotating?'次周授课教师':'共同授课教师';
  teacher.setAttribute('aria-label',teacherTitle.data);
  second.setAttribute('aria-label',secondTitle.data);
  secondLabel.hidden=second.disabled=!(joint||rotating);
  second.required=joint||rotating;
  cycleLabel.hidden=cycle.disabled=rotating;
  rule.textContent=joint?'两位老师共享签到名单，各按全额结算。':
   rotating?'两位老师按周交替授课，课时费计给当周任课教师。':
   '保存后从首节课开始自动排课。临时调课请在课表中选择对应课次。';
 }
 campus?.addEventListener('change',refreshTeachers);
 teacher.addEventListener('change',refreshTeachers);
 mode.addEventListener('change',refreshMode);
 refreshTeachers();
 refreshMode();
 for(const input of [first,start,end])input.addEventListener('input',()=>{
  first.setCustomValidity('');end.setCustomValidity('');
 });
 return ()=>{
  const startAt=Date.parse(first.value+'T'+start.value+':00+08:00');
  const endAt=Date.parse(first.value+'T'+end.value+':00+08:00');
  if(!Number.isFinite(startAt)||startAt<=Date.now()){
   first.setCustomValidity('首节课须在未来');first.reportValidity();return null;
  }
  if(!Number.isFinite(endAt)||endAt<=startAt||endAt-startAt>12*3600000){
   end.setCustomValidity('结束时间须晚于开始时间，且时长不超过 12 小时');end.reportValidity();return null;
  }
  const schedule={teacher_id:teacher.value,first_date:first.value,start_time:start.value,end_time:end.value,
   interval_weeks:mode.value==='alternating'?1:Number(cycle.value)};
  if(mode.value!=='single'){
   schedule.mode=mode.value;
   schedule.second_teacher_id=second.value;
  }
  return schedule;
 };
}
async function openDirectoryClass(item=null,courseItems=[],teachers=[]){
 const courses=courseItems.filter(row=>row.active||(item&&row.id===item.course_id));
 if(!courses.length){
  const canCreateCourse=canCreateDirectoryCourse(),content=directoryDialog('新建班级');
  content.append(node('p',(canCreateCourse?'当前没有启用课程。请先新建课程，或请':'当前没有启用课程。校区管理员可新建课程，或请')+(usesOwnerDuties()?'老板':'系统管理员')+'启用已有课程。','hint'));
  if(canCreateCourse)content.append(button('新建课程',()=>openDirectoryCourse(null)));
  if(!$('device-dialog').open)$('device-dialog').showModal();
  return;
 }
 const content=directoryDialog(item?'编辑班级 · '+item.name:'新建班级'),form=node('form',undefined,'directory-form'),name=field(form,'班级名称');name.maxLength=80;if(item)name.value=item.name;
 const courseLabel=node('label','所属课程'),course=node('select');
 course.required=true;course.setAttribute('aria-label','所属课程');
 for(const row of courses){
  course.append(new Option(row.name+(row.active?'':' · 已停用，仅保留当前归属'),row.id));
 }
 if(item)course.value=item.course_id;
 courseLabel.append(course);form.append(courseLabel);
 const campuses=!item&&hasStaffRole('account_admin')?(await api('/v1/admin/campuses')).items:null;
 const campus=campuses?campusField(form,campuses,'','班级校区'):null;
 const capacity=field(form,'临时调入后每节课人数上限','number');
 capacity.required=false;capacity.min='1';capacity.max='2147483647';capacity.step='1';capacity.inputMode='numeric';
 capacity.placeholder='留空不限人数';capacity.value=item?.transfer_capacity??'';
 const help=node('p','按本节应到总人数判断。请假保留座位，临时调出释放座位。留空不限，不影响正式入班或已有名单。','hint');
 help.id='class-transfer-capacity-help';capacity.setAttribute('aria-describedby',help.id);form.append(help);
 const regularSchedule=item?null:directoryRegularSchedule(form,teachers,campus);
 const reasonLabel=node('label','操作原因'),reason=node('textarea');
 reason.required=true;reason.maxLength=200;reason.className='directory-reason';
 reason.placeholder=item?'例如：核对班级名称与课程':'例如：新学期建班';
 reasonLabel.append(reason);form.append(reasonLabel);
 if(item)form.append(node('p','班级名称与课程只影响后续展示和业务归属，不改写历史签到、课次归属或课时账本。课程价格调整请到课程管理中核对。','hint'));
 const preview=node('section',undefined,'class-schedule-preview');
 let approved='',version=0;
 const submit=node('button',item?'保存班级资料':'预览四周课表');submit.type='submit';
 if(!item){
  preview.hidden=true;preview.tabIndex=-1;preview.setAttribute('aria-label','四周课表预览');form.append(preview);
  const invalidate=()=>{
   version++;approved='';
   if(!preview.hidden){preview.hidden=true;preview.replaceChildren();}
   if(submit.textContent!=='预览四周课表')submit.textContent='预览四周课表';
  };
  form.addEventListener('input',invalidate);form.addEventListener('change',invalidate);
 }
 form.append(submit);content.append(form);if(!$('device-dialog').open)$('device-dialog').showModal();const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();
  const values={name:name.value.trim(),course_id:course.value,reason:reason.value.trim(),command_ref:''};
  if(capacity.value!=='')values.transfer_capacity=capacity.valueAsNumber;
  else if(item?.transfer_capacity!=null)values.transfer_capacity=null;
  if(item)values.expected_version=item.version;
  if(campus)values.campus_id=campus.value;
  if(regularSchedule){values.schedule=regularSchedule();if(!values.schedule)return;}
  const payload=command(values);submit.disabled=true;
  const request=version;
  try{
   if(!item&&approved!==JSON.stringify(values)){
    const data=await api('/v1/admin/classes/preview',payload);
    if(request!==version||!form.isConnected||!$('device-dialog').open)return;
    const mode=values.schedule.mode,conflict=data.items.some(row=>row.conflicts.length);
    const title=node('h3',values.name+' · '+course.selectedOptions[0].text);
    const hint=node('p','首日起四周 · '+data.items.length+' 节 · '+values.schedule.start_time+' – '+values.schedule.end_time+
     (mode==='joint'?' · 两位教师各按全额结算':mode==='alternating'?' · 按周轮换':''),'hint');
    preview.replaceChildren(title,hint,node('p',values.transfer_capacity?'临时调入后每节最多 '+values.transfer_capacity+' 人':'临时调入不限人数','hint'));
    for(const row of data.items){
     const line=node('div',undefined,'class-preview-row'),date=new Date(row.date+'T12:00:00+08:00');
     line.append(node('span',row.date+' 周'+'日一二三四五六'[date.getUTCDay()]),node('strong',row.teachers.join('、')));
     if(row.conflicts.length)line.append(node('p','撞课 · '+row.conflicts.join('、')+' 已有其他课堂','error'));
     preview.append(line);
    }
    preview.append(node('p',conflict?'请更换任课老师或时段后再预览。':'已核对教师课表。确认后按固定规则滚动排课，首批生成两周。','hint'));
    preview.hidden=false;preview.focus();
    if(!conflict){approved=JSON.stringify(values);submit.textContent='确认创建班级';}
    return;
   }
   const result=await api(item?'/v1/admin/classes/'+encodeURIComponent(item.id):'/v1/admin/classes',payload,item?'PUT':'POST');
   $('device-dialog').close();
   await adminDirectoryDashboard('classes',{kind:'class',result});
   notify(item?'班级资料已保存':'班级已创建，课表已更新');
  }catch(error){if(!item&&error.code==='teacher_time_conflict'){approved='';preview.hidden=true;submit.textContent='重新预览课表';}if(!item||!directoryConflict(error,'classes'))showError(error);}
  finally{if(submit.isConnected)submit.disabled=false;}
 });
}
function openClassHandover(item,teachers,preferred=''){
 const dialog=$('device-dialog'),job=item.handover,session=identity;
 const content=directoryDialog((job?'交接预约':'长期交接')+' · '+item.name);
 const form=node('form',undefined,'directory-form handover-form'),command=directoryCommandState(form);
 const path='/v1/admin/classes/'+encodeURIComponent(item.id)+'/handover';
 const live=()=>session===identity&&dialog.open&&form.isConnected;
 const save=async(payload,submit)=>{
  submit.disabled=true;
  try{
   const result=await api(path+(job?'/cancel':''),command(payload),job?'POST':'PUT');
   if(!live())return;
   dialog.close();
   await adminDirectoryDashboard('teachers');
   notify(job?'已撤销交接预约':result.status==='pending'?'已预约交接，生效时将重新核对课表':'任课交接已完成');
  }catch(error){if(live())showError(error);}
  finally{submit.disabled=false;}
 };
 content.append(form);
 if(!dialog.open)dialog.showModal();
 if(job){
  form.append(node('p',job.outgoing+' → '+job.incoming+' · '+scheduleDateKey(job.effective_at)+' 生效','hint'));
  form.append(node('p',job.status==='blocked'?'未执行，原安排不变。'+job.blocked_reason+'。请撤销后重新预约。':'生效前继续由原老师授课，撤销不会更改课表。','hint'));
  const reason=scheduleReason(form,'撤销原因','请说明撤销交接的原因'),submit=node('button','撤销交接预约','danger');
  submit.type='submit';form.append(submit);
  form.onsubmit=e=>{e.preventDefault();if(!submit.disabled)save({handover_id:job.id,reason:reason.value.trim()},submit);};
  return;
 }
 const current=item.teacher_ids||[],options=teachers.filter(t=>!current.includes(t.id));
 if(!options.length){form.append(node('p','没有可接手的本校区教师，请先核对教师账号和常驻校区。','hint'));return;}
 const outgoing=staffSelect(form,'交出老师',current.map((id,i)=>[id,item.teacher_names?.[i]||teachers.find(t=>t.id===id)?.display_name||'姓名待核对']));
 if(current.includes(preferred))outgoing.value=preferred;
 else if(current.length===1)outgoing.value=current[0];
 const incoming=staffSelect(form,'接手老师',options.map(t=>[t.id,t.display_name+' · '+t.login]));
 const day=field(form,'生效日期','date');day.min=day.value=chinaToday();
 form.append(node('p','按北京时间生效。选今天将立即交接，选未来日期会在当天复核。只替换所选老师，其他老师的安排不变。','hint'));
 const reason=scheduleReason(form,'交接原因','例如，原老师调岗');
 const panel=node('section',undefined,'handover-preview'),submit=node('button','预览交接');
 const inputs=Array.from(form.children);
 const back=button('返回修改',()=>{reset();outgoing.focus();},'secondary handover-back');
 back.hidden=true;panel.tabIndex=-1;
 panel.setAttribute('aria-live','polite');submit.type='submit';form.append(panel,back,submit);
 let preview=null,serial=0;
 function reset(){
  serial++;preview=null;panel.replaceChildren();submit.textContent='预览交接';submit.hidden=false;
  back.hidden=true;for(const input of inputs)input.hidden=false;
 }
 form.addEventListener('input',reset);
 for(const control of [outgoing,incoming,day])control.addEventListener('change',reset);
 form.onsubmit=async e=>{
  e.preventDefault();if(submit.disabled)return;
  const data={outgoing_id:outgoing.value,incoming_id:incoming.value,effective_date:day.value,expected_version:item.version};
  if(preview){
   const payload={...data,reason:reason.value.trim(),preview_key:preview.preview_key};
   back.disabled=true;await save(payload,submit);back.disabled=false;if(live())reset();return;
  }
  const request=++serial;
  submit.disabled=true;
  try{
   const plan=await api(path+'/preview',data,'POST');
   if(!live()||serial!==request)return;
   for(const input of inputs)input.hidden=true;
   back.hidden=false;submit.hidden=plan.blocked;
   panel.append(node('h3',plan.outgoing+' → '+plan.incoming),node('p',day.value+' 生效 · '+reason.value.trim()),
    node('p','同步 '+plan.templates.length+' 个排课模板，已排课次中变更 '+plan.changed.length+' 节，保留 '+(plan.items.length-plan.changed.length)+' 节。'));
   const expected=plan.items.reduce((total,row)=>total+(row.retain_reason?0:row.expected_count),0);
   panel.append(node('p','变更课次共应到 '+expected+' 人次。课时费按实际授课老师和实到人数结算，学生余额不变。','hint'));
   if(plan.blocked)panel.append(node('p','接手人撞课，无法提交。请调整人选或生效日期。','error'));
   const list=node('ul');
   for(const row of plan.items){
    const line=node('li');
    line.append(node('span',monthlyTime(row.starts_at)+'–'+lessonTime(row.ends_at)),node('strong',row.retain_reason||'改由'+plan.incoming+'授课'));
    list.append(line);
   }
   if(list.childElementCount)panel.append(list);
   if(!plan.blocked){preview=plan;submit.textContent=day.value===chinaToday()?'确认立即交接':'确认预约交接';}
   panel.focus({preventScroll:true});dialog.scrollTop=0;
  }catch(error){if(live()&&serial===request)showError(error);}
  finally{submit.disabled=false;}
 };
}
function openDirectoryTeacher(item,teachers){
 const content=directoryDialog('设置任课 · '+item.name),form=node('form',undefined,'directory-form'),teacherLabel=node('label','任课教师（可多选）'),teacher=node('select');teacher.setAttribute('aria-label','任课教师');teacher.multiple=true;teacher.size=Math.min(6,Math.max(2,teachers.length));for(const person of teachers){const option=node('option',person.display_name+' · '+person.login);option.value=person.id;option.selected=(item.teacher_ids||[]).includes(person.id);teacher.append(option);}teacherLabel.append(teacher);form.append(teacherLabel,node('p','可授权两名教师轮流授课；具体某节课以排课模板或课次教师为准。全部取消选择可清空班级授权。','hint'));
 content.append(node('p','当前任课：'+directoryTeacherNames(item,teachers)));
 const reasonLabel=node('label','交接原因'),reason=node('textarea');reason.required=true;reason.maxLength=200;reason.className='directory-reason';reason.placeholder='例如：两名教师隔周轮流授课';reasonLabel.append(reason);form.append(reasonLabel,node('p','保存后，所选教师获得本班授权。无排课模板的未处理未来课次由首位教师授课；有模板的课次仍按模板教师归属。已开始、已有签到处理、已安排代课或正等待跨校确认的课次，均保留本节任课安排。','hint'));
 const checkLabel=node('label',undefined,'check directory-confirm'),check=node('input');check.type='checkbox';check.required=true;checkLabel.append(check,node('span','已核对班级、任课教师和已有签到处理的课次保留规则'));form.append(checkLabel);const submit=node('button','确认任课设置');submit.type='submit';form.append(submit);content.append(form);if(!$('device-dialog').open)$('device-dialog').showModal();const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{event.preventDefault();const payload=command({teacher_ids:[...teacher.selectedOptions].map(option=>option.value),expected_version:item.version,reason:reason.value.trim(),command_ref:''});submit.disabled=true;try{const result=await api('/v1/admin/classes/'+encodeURIComponent(item.id)+'/teacher',payload,'PUT');$('device-dialog').close();await adminDirectoryDashboard('teachers',{kind:'teacher',result});notify('任课关系已保存；历史课次与课时账本未改变');}catch(error){if(!directoryConflict(error,'teachers'))showError(error);}finally{if(submit.isConnected)submit.disabled=false;}});
}

async function openCourseAccounts(studentId,result=null){
 const url='/v1/admin/course-accounts/'+encodeURIComponent(studentId),session=identity;
 const data=result||await api(url);
 if(session!==identity)return;
 const source=data.items.find(row=>row.id===studentId),dialog=$('device-dialog');
 const content=directoryDialog('课程账户 · '+source.name);
 content.append(node('p','不同账户分别扣课。关联只标记同一学生，余额、考勤、人脸、家长绑定和原学号均保留在原账户。','hint'));
 function render(row){
  const section=node('section',undefined,'item');
  section.append(node('h3',row.name+' · '+row.external_ref+(row.id===studentId?'（当前）':'')),
   node('p',row.courses.join('、')+' · '+row.classes.join('、')),
   node('p',(row.annual_only?'年费 · 不扣课时':'剩余 '+teacherLessonHours(row.units))+' · 已到 '+row.attended+' 次 · 家长绑定 '+row.guardian_count+' 个'));
  if(row.paid_courses>1)section.append(node('p','此档案多门课程共用余额。请先核对原始流水，不会自动拆分。','hint'));
  if(row.units==null&&!row.annual_only)section.append(node('p','尚无已确认的课时余额，请先核对期初。','hint'));
  if(row.id!==studentId&&(row.linked||row.available)){
   const details=node('details'),action=row.linked?'解除关联':'确认是同一人';
   const form=node('form',undefined,'directory-form');
   details.append(node('summary',action),form);
   const reason=scheduleReason(form,'核对依据','请先核对学号、课程和家长确认情况');
   const submit=node('button',row.linked?'仅解除关联':'确认关联，保留独立课时');
   submit.type='submit';form.append(submit);
   form.addEventListener('submit',async event=>{
    event.preventDefault();if(submit.disabled)return;submit.disabled=true;
    try{
     const next=await api(url,{action:row.linked?'unlink':'link',target_id:row.id,reason:reason.value.trim(),version:data.version},'PUT');
     if(form.isConnected&&dialog.open)await openCourseAccounts(studentId,next);
    }catch(error){showError(error);}finally{submit.disabled=false;}
   });section.append(details);
  }else if(!row.linked)section.append(node('p','已关联其他档案，请先核对原关联。','hint'));
  content.append(section);
 }
 data.items.filter(row=>row.linked).forEach(render);
 const others=data.items.filter(row=>!row.linked);
 if(others.length){
  content.append(node('h3','同名待核对 · '+others.length),node('p','仅凭姓名无法确认身份，请勿直接关联。','hint'));
  others.forEach(render);
 }
 content.append(button('为该生登记新课程',()=>{
  dialog.close();return goWorkbenchSection('enrollment',{action:()=>adminEnrollmentDashboard(null,null,null,{source,version:data.version})});
 }));
 if(!dialog.open)dialog.showModal();
}

async function openAvatarConsent(item){
 const url='/v1/admin/students/'+encodeURIComponent(item.id)+'/avatar-consent',session=identity;
 const state=await api(url);
 if(session!==identity)return;
 const dialog=$('device-dialog'),content=directoryDialog('头像授权 · '+item.name+' · '+item.external_ref);
 content.append(node('p','人脸签到核验和保存名单头像分别授权。此处只管理名单头像，不影响签到核验。','hint'),
  node('p',state.reference?'已登记头像授权 · 凭证编号 '+state.reference:'尚未登记头像授权，名单仅显示姓名。'));
 const revoke=!!state.reference||state.stored,form=node('form',undefined,'directory-form');
 let ref;
 if(revoke){
  form.append(node('p',state.reference?'撤回后将清除已存头像，今后签到不再保存头像。':'存在未单独授权的历史头像，清除后可重新登记授权。'));
 }else{
  ref=field(form,'监护人同意单独保存头像的凭证编号');
  ref.maxLength=120;ref.required=true;
  form.append(node('p','仅在核对监护人授权后登记。下次网页人脸签到成功时保存头像。','hint'));
 }
 const submit=node('button',revoke?(state.reference?'确认撤回并清除头像':'清除历史头像'):'确认登记头像授权');
 submit.type='submit';form.append(submit);content.append(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(submit.disabled)return;submit.disabled=true;
  try{
   await api(url,{action:revoke?'revoke':'grant',profile_id:state.profile_id,revision:state.revision,reference:ref?.value.trim()||''},'PUT');
   if(!form.isConnected||session!==identity)return;
   dialog.close();notify(revoke?'头像已清除，签到核验不受影响':'已登记头像授权');
   await adminDirectoryDashboard('students');
  }catch(error){showError(error);}finally{submit.disabled=false;}
 });
 if(!dialog.open)dialog.showModal();
}
