'use strict';

async function teacherWechatApplications(){
 const path='/v1/teacher/wechat-parent-applications';
 const {items,history=[]}=await api(path);
 const heading=campusHeading('家长绑定申请','请通过已有家校联系方式或当面核实家长身份，再批准对应学生。');
 heading.append(button('刷新',teacherWechatApplications,'secondary'));
 const panel=node('section',undefined,'panel attendance-panel');
 if(!items.length)panel.append(node('p','你的任课班级暂无待确认申请。','empty'));
 else{
  const table=directoryTable(['学生','班级','申请人','操作']);
  table.table.setAttribute('aria-label','待确认的家长申请');
  for(const item of items){
   const row=node('tr'),actions=node('td'),controls=node('div',undefined,'attendance-actions');
   const approve=button('核实并通过',()=>openTeacherWechatDecision(item,path,'approved'));
   approve.disabled=!item.students.length;
   controls.append(approve,button('不通过',()=>openTeacherWechatDecision(item,path,'declined'),'secondary'));
   if(!item.students.length)actions.append(node('small','班级名单中没有匹配的学生。','hint'));
   actions.append(controls);
   row.append(node('td',item.student_name),node('td',item.class_name),
    node('td',item.guardian_name+' · '+item.relationship),actions);
   table.body.append(row);
  }
  panel.append(table.scroll);
 }
 if(history.length){
  const past=node('details'),table=directoryTable(['学生','班级','审核结果','时间']);
  past.append(node('summary','我最近审核的申请（'+history.length+' 条）'),table.scroll);
  for(const item of history){
   const row=node('tr');
   row.append(node('td',item.student_name),node('td',item.class_name),node('td',item.status==='approved'?'已通过':'未通过'),
    node('td',new Date(item.decided_at*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})));
   table.body.append(row);
  }
  panel.append(past);
 }
 $('main').replaceChildren(heading,panel);
}

function openTeacherWechatDecision(item,path,decision){
 const approved=decision==='approved';
 const content=directoryDialog(approved?'确认监护人身份':'不通过绑定申请');
 const form=node('form',undefined,'directory-form');
 form.append(node('p',item.guardian_name+'（'+item.relationship+'）申请绑定 '+item.student_name+' · '+item.class_name,'hint'));
 let student,confirmed;
 if(approved){
  student=staffSelect(form,'匹配到的学生',item.students.map(s=>[s.id,s.name+' · 学号 '+s.external_ref]));
  if(item.students.length===1)student.value=item.students[0].id;
  const label=node('label',undefined,'check directory-confirm'),input=node('input');
  input.type='checkbox';input.required=true;confirmed=input;
  label.append(input,document.createTextNode(' 我已通过已有家校联系方式或当面核实监护人身份。'));form.append(label);
 }
 const submit=node('button',approved?'确认通过':'确认不通过');submit.type='submit';
 const status=node('p',undefined,'hint');status.setAttribute('role','status');
 form.append(submit,status);content.append(form);$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;status.textContent='正在保存…';
  try{
   await api(path+'/'+encodeURIComponent(item.id),approved?
    {decision,student_id:student.value,identity_confirmed:confirmed.checked}:{decision});
   $('device-dialog').close();await teacherWechatApplications();notify(approved?'家长绑定已通过':'已标记为未通过');
  }catch(error){
   if(error.code==='wechat_application_decided'){
    $('device-dialog').close();await teacherWechatApplications();notify(error.message);
   }else status.textContent=error.message;
  }finally{submit.disabled=false;}
 });
}

function staffSelect(form,title,choices){
 const label=node('label',title),select=node('select');
 select.required=true;select.setAttribute('aria-label',title);
 select.append(new Option('请选择',''));
 for(const [value,text] of choices)select.append(new Option(text,value));
 label.append(select);form.append(label);return select;
}

async function teacherStudentsDashboard(receipt=null){
 const {items,classes=[],enrollment_classes=[]}=await api('/v1/teacher/students');
 const faceClasses=new Set(classes.filter(item=>item.can_enroll_face).map(item=>item.id));
 const faceEnabled=webFaceEnabled()&&faceClasses.size>0;
 const heading=campusHeading('我的学生',faceEnabled?'在已开放的班级可提前录入人脸。':'按班级查看学生名单和剩余课时。');
 heading.append(workbenchHomeButton(),
  button('我的调班申请',()=>openWorkbenchDetail(()=>staffRequestDashboard('teacher'),{section:'my-transfers'}),'secondary'),
  button('我的长期不来申请',()=>openWorkbenchDetail(()=>studentLongAbsenceDashboard(false),{section:'my-long-absences'}),'secondary'));
 if(enrollment_classes.length)heading.append(button('录入学生',()=>openTeacherEnrollment(enrollment_classes)));
 const saved=[];
 if(receipt?.lesson_details){
  const done=node('section',undefined,'panel enrollment-receipt enrollment-wide');
  done.append(node('h2',receipt.name+' 已加入 '+receipt.class_name),entryLessonSummary(receipt,{teacher:true}));
  saved.push(done);
 }
 const filter=node('section',undefined,'panel teacher-filter');
 const label=node('label','任课班级'),classroom=node('select');
 classroom.setAttribute('aria-label','任课班级');
 classroom.append(new Option('全部任课班级',''));
 for(const item of classes){
  classroom.append(new Option(item.name+' · '+item.course_name,item.id));
 }
 if(classes.length===1)classroom.value=classes[0].id;
 label.append(classroom);filter.append(label);
 const search=field(filter,'搜索学生、学号或班级','search');search.required=false;
 search.placeholder='姓名、学号、班级或课程';search.autocomplete='off';
 const courseByClass=new Map(classes.map(c=>[c.id,c.course_name]));
 const total=node('p',undefined,'hint');total.setAttribute('role','status');
 filter.append(button('清除筛选',()=>{classroom.value='';search.value='';render();search.focus();},'secondary'),total);
 search.addEventListener('input',()=>render());
 const panel=node('section',undefined,'panel attendance-panel teacher-roster');
 function render(focusId=''){
  const term=search.value.trim().toLocaleLowerCase();
  const visible=items.filter(item=>(!classroom.value||item.class_id===classroom.value)&&
   [item.name,item.external_ref,item.class_name,courseByClass.get(item.class_id)].some(v=>String(v||'').toLocaleLowerCase().includes(term)));
  total.textContent='当前任教范围 · '+new Set(visible.map(s=>s.student_id)).size+' 人 · '+visible.length+' 条在班记录';
  panel.replaceChildren();
  if(!visible.length){
   panel.append(node('p',term?'没有匹配结果，请检查任课班级或清除筛选。':classroom.value?'该班级暂无在读学生。':'当前任课班级暂无在读学生。','empty'));
   return;
  }
  const table=directoryTable(['学生','班级','剩余课时','操作']);
  table.table.setAttribute('aria-label','任课班级学生名单');
  let focusTarget=null;
  for(const item of visible){
   const row=node('tr'),actions=node('td'),controls=node('div',undefined,'attendance-actions');
   if(faceEnabled&&faceClasses.has(item.class_id)){
    if(item.face_registered){
     const state=node('span','人脸已录入','badge arrived');
     if(item.student_id===focusId){state.tabIndex=-1;focusTarget=state;}
     controls.append(state);
    }else{
     const capture=button('录入人脸',()=>openTeacherRosterFace(item,()=>{
      if(!panel.isConnected)return;
      item.face_registered=true;
      render(item.student_id);
     }));
     capture.setAttribute('aria-label','为'+item.name+'录入人脸');
     controls.append(capture);
    }
   }
   actions.append(controls);
   controls.append(button('长期转班或升级',()=>openTeacherClassTransfer(item),'secondary'),
    button('申请长期不来',()=>openLongAbsenceRequest(item,item,item.name),'secondary'));
   const student=node('td',undefined,'student-name');
   student.append(studentIdentityLine(item,node('span',item.name),{class_id:item.class_id}));
   if(item.external_ref)student.append(node('small','学号 '+item.external_ref,'revision'));
   row.append(student,node('td',item.class_name),node('td',item.annual_fee_class?'年费 · 不扣课时':teacherLessonHours(item.balance_units)),actions);
   table.body.append(row);
  }
  panel.append(table.scroll);
  focusTarget?.focus();
 }
 classroom.addEventListener('change',()=>render());
 render();
 label.hidden=!classes.length;
 $('main').replaceChildren(heading,...saved,filter,panel);
}

function openTeacherEnrollment(classes){
 const dialog=$('device-dialog'),content=directoryDialog('录入本班学生'),form=node('form',undefined,'directory-form');
 const name=field(form,'学生姓名'),schoolId=field(form,'学号');
 name.maxLength=schoolId.maxLength=80;
 const classroom=staffSelect(form,'任教班级',classes.map(item=>[item.id,item.name]));
 if(classes.length===1)classroom.value=classes[0].id;
 previewEntryLessons(form,classroom,{teacher:true});
 const hours=field(form,'期初剩余课时','number');
 hourInput(hours,-1000000,10000000);
 form.append(node('p','请按核对后的名册填写学号和当前课时。没有剩余课时时填 0。','hint'));
 const submit=node('button','保存学生');submit.type='submit';
 const status=node('p','','hint');status.setAttribute('role','status');status.hidden=true;
 form.append(status,submit);content.append(form);if(!dialog.open)dialog.showModal();
 const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(submit.disabled)return;
  submit.disabled=true;form.setAttribute('aria-busy','true');status.hidden=false;status.textContent='正在保存学生…';
  try{
   const result=await api('/v1/teacher/students',command({
    name:name.value.trim(),external_ref:schoolId.value.trim(),class_id:classroom.value,
    opening_units:lessonUnits(hours.value)
   }));
   if(!form.isConnected||!dialog.open)return;
   dialog.close();
   notify(result.name+' 已加入 '+result.class_name+'。'+(result.skipped_lessons?
    '有 '+result.skipped_lessons+' 个课次需由校区管理员核对扣课规则。':''));
   await teacherStudentsDashboard(result).catch(()=>notify('学生已保存，请刷新名单查看。'));
  }catch(error){status.textContent=error.message;showError(error);}
  finally{submit.disabled=false;form.removeAttribute('aria-busy');}
 });
}

async function openTeacherClassTransfer(student){
 const data=await api('/v1/teacher/students/'+encodeURIComponent(student.student_id)+'/class-options?'+
  new URLSearchParams({class_id:student.class_id}));
 const dialog=$('device-dialog');
 const content=directoryDialog(data.student.name+' · 长期转班或升级');
 content.append(node('p','通过后变更固定班级和后续名单。仅换一节课，请回到原课堂名单选择“仅换这一次”。','hint'));
 if(data.classes.length){
  const form=node('form',undefined,'directory-form');
  const kind=staffSelect(form,'申请类型',[['promotion','升级'],['transfer','长期转班']]);
  const target=staffSelect(form,'目标班级',data.classes.map(item=>[item.id,item.name+' · '+item.course_name]));
  const reason=scheduleReason(form,'申请原因','填写升级或调班依据');
  const submit=node('button','提交申请');submit.type='submit';form.append(submit);
  content.append(form);
  const command=directoryCommandState(form);
  form.addEventListener('submit',async event=>{
   event.preventDefault();submit.disabled=true;
   try{
    await api('/v1/teacher/class-requests',command({
     student_id:student.student_id,source_class_id:student.class_id,target_class_id:target.value,
     kind:kind.value,expected_version:data.student.version,reason:reason.value.trim()
    }));
    $('device-dialog').close();notify('已提交，等待校区管理员确认');
   }catch(error){showError(error);}finally{submit.disabled=false;}
  });
 }else content.append(node('p','当前校区没有该学生可调入的班级。','hint'));
 if(!dialog.open)dialog.showModal();
}

async function openCrossCampusLesson(lesson){
 const {items}=await api('/v1/admin/lessons/'+encodeURIComponent(lesson.id)+'/cross-campus-teachers');
 const content=directoryDialog('申请跨校区代课 · '+lesson.class_name);
 if(items.length){
  const form=node('form',undefined,'directory-form');
  const selection=substitutionFields(form,lesson,items,true);
  const reason=scheduleReason(form,'申请原因','填写代课安排及交接信息');
  const submit=node('button','提交给对方校区');submit.type='submit';form.append(submit);content.append(form);
  const command=directoryCommandState(form);
  form.addEventListener('submit',async event=>{
   event.preventDefault();submit.disabled=true;
   try{
    await api('/v1/admin/lessons/'+encodeURIComponent(lesson.id)+'/cross-campus-requests',command({
     ...selection(),expected_version:lesson.version,reason:reason.value.trim()
    }));
    $('device-dialog').close();await staffRequestDashboard('cross');notify('已提交，等待对方校区确认');
   }catch(error){showError(error);}finally{submit.disabled=false;}
  });
 }else content.append(node('p','暂无可选的外校区教师。','hint'));
 if(!$('device-dialog').open)$('device-dialog').showModal();
}

const longAbsenceStatus={pending:'待审核',approved:'长期不来',rejected:'已退回',restored:'已恢复'};

async function studentLongAbsenceDashboard(staff, selected=''){
 const main=$('main'),origin=main.firstElementChild;
 const {items}=await api(staff?'/v1/admin/long-absences':'/v1/teacher/long-absence-requests');
 if(main.firstElementChild!==origin)return;
 const heading=campusHeading(staff?'长期不来学生':'我的长期不来申请',
  staff?'审核本校区的申请，或为学生重新安排上课班级。':'审核通过后，从审核所在周的周一开始生效。');
 heading.append(staff?workbenchHomeButton():button('返回我的学生',
  ()=>returnFromWorkbenchDetail(()=>goWorkbenchSection('students')),'secondary'));
 const panel=node('section',undefined,'panel attendance-panel'),tabs=node('nav',undefined,'directory-tabs'),list=node('div');
 let current=selected||(items.some(item=>item.status==='pending')?'pending':'approved');
 if(staff){
  tabs.setAttribute('aria-label','按长期不来状态筛选');panel.append(tabs);
 }
 panel.append(list);
 function render(){
  if(staff){
   const filters=[['pending','待审核'],['approved','长期不来'],['history','已处理']];
   tabs.replaceChildren(...filters.map(([status,label])=>{
    const tab=button(label,()=>{current=status;render();tabs.querySelector('[aria-pressed="true"]')?.focus();},
     current===status?'':'secondary');
    tab.setAttribute('aria-pressed',String(current===status));return tab;
   }));
  }
  const visible=staff?items.filter(item=>current==='history'?['rejected','restored'].includes(item.status):item.status===current):items;
  if(!visible.length){
   list.replaceChildren(node('p',staff?'当前没有'+(current==='history'?'已处理':longAbsenceStatus[current])+'记录。':'你还没有提交过长期不来申请。','empty'));
   return;
  }
  const headers=['学生','原班级','状态','说明'];
  if(staff)headers.push('操作');
  const table=directoryTable(headers);
  table.table.setAttribute('aria-label',staff?'长期不来学生名单':'我的长期不来申请');
  for(const item of visible){
   const row=node('tr'),details=node('td');
   details.append(node('div',item.reason),node('small',
    (item.requester_name?item.requester_name+' · ':'')+monthlyTime(item.created_at),'revision'));
   if(item.restored_class_name)details.append(node('small','已恢复到 '+item.restored_class_name,'revision'));
   else if(item.decision_reason)details.append(node('small',item.decision_reason,'revision'));
   row.append(node('td',item.student_name),node('td',item.source_class_name),node('td',longAbsenceStatus[item.status]),details);
   if(staff){
    const cell=node('td'),actions=node('div',undefined,'attendance-actions');
    if(item.status==='pending'&&item.can_decide===false)actions.append(node('span','等待其他管理员审核'));
    else if(item.status==='pending'){
     const review=button('审核',()=>openLongAbsenceDecision(item),'secondary');
     review.setAttribute('aria-label','审核'+item.student_name+'的长期不来申请');actions.append(review);
    }else if(item.status==='approved'){
     const restore=button('恢复上课',()=>openLongAbsenceRestore(item),'secondary');
     restore.setAttribute('aria-label','恢复'+item.student_name+'上课');actions.append(restore);
    }
    cell.append(actions);row.append(cell);
   }
   table.body.append(row);
  }
  list.replaceChildren(table.scroll);
 }
 render();main.replaceChildren(heading,panel);
}

function longAbsenceDialog(title,description){
 const dialog=$('device-dialog'),content=directoryDialog(title),form=node('form',undefined,'directory-form');
 content.append(node('p',description,'hint'),form);
 if(!dialog.open)dialog.showModal();
 return {dialog,form};
}

function bindLongAbsenceSubmit({dialog,form},label,save,complete,panelGuard){
 const status=node('p','','hint'),submit=node('button',label);
 status.setAttribute('role','status');status.hidden=true;
 submit.type='submit';form.append(status,submit);
 form.querySelector('select, textarea')?.focus();
 form.addEventListener('submit',async event=>{
  event.preventDefault();
  if(submit.disabled)return;
  submit.disabled=true;form.setAttribute('aria-busy','true');status.hidden=false;status.textContent='正在保存…';
  try{
   const result=await save();
   if(!dialog.open||!form.isConnected)return;
   dialog.close();await complete(result);
  }catch(error){
   if(dialog.open&&form.isConnected)status.textContent=error.message;
   else showError(error);
  }finally{
   if(form.isConnected){submit.disabled=!!panelGuard?.();form.removeAttribute('aria-busy');}
  }
 });
}

function loadAbsenceImpact(panel,url){
 const summary=node('p','正在核对本周及以后的课次…','hint'),list=node('details');
 summary.setAttribute('role','status');panel.form.append(summary,list);
 api(url).then(data=>{
  if(!panel.form.isConnected)return;
  const removed=new Set(data.removed_lesson_ids),settled=new Set(data.retained_finalized_lesson_ids);
  panel.form.dataset.impactKey=data.impact_key;
  summary.textContent='预计自 '+data.effective_week_start+' 起，移出本班 '+removed.size+' 节，保留 '+(data.lessons.length-removed.size)+' 节。其他班级不受影响。';
  if(!data.lessons.length){list.remove();return;}
  list.append(node('summary','查看受影响课次'));
  for(const row of data.lessons){
   const label=removed.has(row.id)?'移出名单':settled.has(row.id)?'保留 · 已结算或审核':
    row.temporary_transfer?'保留 · 临时调班':row.status==='arrived'?'保留 · 已到':row.status==='leave'?'保留 · 请假':'保留 · 已处理';
   list.append(node('p',monthlyTime(row.starts_at)+' · '+label));
  }
 }).catch(error=>{summary.textContent='暂时无法预览。'+error.message;});
}
function openLongAbsenceRequest(student,lesson,name){
 const panel=longAbsenceDialog('申请长期不来 · '+name,
  '由校区管理员审核。通过后，从审核所在周的周一开始生效，其他班级照常上课。');
 loadAbsenceImpact(panel,'/v1/teacher/long-absence-impact?'+new URLSearchParams({student_id:student.student_id,class_id:lesson.class_id}));
 const reason=scheduleReason(panel.form,'申请原因','说明这名学生为何暂停本班课程');
 const command=directoryCommandState(panel.form);
 bindLongAbsenceSubmit(panel,'提交申请',()=>api('/v1/teacher/long-absence-requests',command({
  student_id:student.student_id,class_id:lesson.class_id,reason:reason.value.trim(),command_ref:'',
 })),async()=>{
  notify('已提交，等待校区管理员审核');
  await studentLongAbsenceDashboard(false);
 });
}

function openLongAbsenceDecision(item){
 const panel=longAbsenceDialog('审核长期不来 · '+item.student_name,item.source_class_name+' · '+item.reason);
 const path='/v1/admin/long-absences/'+encodeURIComponent(item.id);
 loadAbsenceImpact(panel,path+'/impact');
 const action=staffSelect(panel.form,'审核结果',[['approved','通过'],['rejected','退回']]);
 const reason=scheduleReason(panel.form,'审核说明','填写已核对的信息或退回原因');
 bindLongAbsenceSubmit(panel,'确认审核',()=>{
  const impact_key=panel.form.dataset.impactKey;
  if(action.value==='approved'&&!impact_key)throw Error('请等课次预览加载完成，失败时请重新打开。');
  return api(path,{action:action.value,reason:reason.value.trim(),impact_key},'PUT');
 },async result=>{
   notify(result.status==='approved'?'已设为长期不来'+
    (result.effective_week_start?'，自 '+result.effective_week_start+' 起生效':''):'已退回申请');
   await studentLongAbsenceDashboard(true,result.status==='approved'?'approved':'pending');
 });
}

async function openLongAbsenceRestore(item){
 const url='/v1/admin/long-absences/'+encodeURIComponent(item.id)+'/restore';
 const panel=longAbsenceDialog('恢复上课 · '+item.student_name,'确认后立即恢复班级成员身份，余额不变。只补入复课日起尚未开始、符合扣课规则的课次。');
 const {form,dialog}=panel;
 const loading=node('p','正在读取可选班级…','hint');loading.setAttribute('role','status');form.append(loading);
 let options;
 try{options=await api(url+'-options');}
 catch(error){if(form.isConnected&&dialog.open)loading.textContent=error.message;return;}
 if(!form.isConnected||!dialog.open)return;
 if(!options.items.length){loading.textContent='当前校区没有可加入的班级。';return;}
 loading.remove();
 const target=staffSelect(form,'恢复后的上课班级',options.items.map(row=>[row.id,row.name+' · '+row.course_name]));
 const day=field(form,'复课日期','date');day.min=day.value=options.today;
 const summary=node('div',undefined,'entry-plan enrollment-wide');
 summary.setAttribute('aria-live','polite');form.append(summary);
 const command=directoryCommandState(form);
 let version=0,plan;
 const controls=()=>({class_id:target.value,first_day:day.value});
 const key=()=>JSON.stringify(controls());
 bindLongAbsenceSubmit(panel,'确认恢复上课',async()=>{
  if(!plan||plan.key!==key())throw Error('请先核对最新复课预览。');
  target.disabled=day.disabled=true;
  try{return await api(url,command({...controls(),impact_key:plan.data.impact_key,command_ref:''}));}
  catch(error){
   if(error.code==='restore_plan_changed'){plan=null;summary.replaceChildren(button('重新预览',load,'secondary'));}
   throw error;
  }finally{target.disabled=day.disabled=false;}
 },async result=>{
  notify('已恢复到 '+result.class_name+'，自 '+result.first_day+' 起新增 '+result.added_future_count+' 节课'+
   (result.skipped_future_count?'，另有 '+result.skipped_future_count+' 节需核对扣课规则':''));
  await studentLongAbsenceDashboard(true,'approved');
 },()=>!plan);
 const submit=form.querySelector('button[type="submit"]');
 async function load(){
  if(form.hasAttribute('aria-busy'))return;
  const revision=++version,requested=key();
  plan=null;submit.disabled=true;
  form.querySelector('[role="status"]').hidden=true;
  if(!target.value||!day.validity.valid){summary.replaceChildren(node('span','请选择班级及今天或之后的复课日期。'));return;}
  summary.replaceChildren(node('span','正在核对课次和余额…'));
  try{
   const data=await api(url+'-preview?'+new URLSearchParams(controls()));
   if(!form.isConnected||!dialog.open||revision!==version||requested!==key())return;
   const rows=[...data.earlier.map(row=>[row,'早于复课日，不补入']),
    ...data.ready_lessons.map(row=>[row,'将加入']),
    ...data.already_present_lessons.map(row=>[row,'已有名单记录，保留']),
    ...data.skipped_lessons.map(row=>[row,row.reason==='mixed_charge_rule'?'班内扣课规则不一致':'缺少扣课规则'])].sort((a,b)=>a[0].starts_at-b[0].starts_at);
   const first=data.ready_lessons[0];
   summary.replaceChildren(node('strong','剩余 '+teacherLessonHours(data.balance_units)+' · 预计新增 '+data.ready_count+' 节'),
    node('span',first?'首次新增课次 · '+monthlyTime(first.starts_at):'当前没有可新增的课次，请核对排课。'));
   if(data.skipped_count)summary.append(node('span',data.skipped_count+' 节需核对扣课规则，本次跳过。'));
   if(rows.length){
    const list=node('details');list.append(node('summary','查看 '+rows.length+' 节课次明细'));
    for(const [row,label] of rows)list.append(node('p',monthlyTime(row.starts_at)+' · '+label));
    summary.append(list);
   }
   summary.append(button('重新预览',load,'secondary'));
   plan={key:requested,data};submit.disabled=false;
  }catch(error){
   if(revision===version)summary.replaceChildren(node('span',error.message),button('重试预览',load,'secondary'));
  }
 }
 target.addEventListener('change',load);day.addEventListener('input',load);
 load();
}

async function staffRequestDashboard(kind){
 const cross=kind==='cross',teacher=kind==='teacher',accounts=kind==='accounts';
 const paths={cross:'/v1/admin/cross-campus-requests',teacher:'/v1/teacher/class-requests',
  class:'/v1/admin/class-requests',accounts:'/v1/admin/teacher-account-requests'};
 const path=paths[kind];
 const {items}=await api(path);
 const titles={cross:'跨校区代课申请',teacher:'我的调班申请',class:'学生调班申请',accounts:'教师开户申请'};
 const heading=campusHeading(titles[kind],cross?'开课校区发起，由受邀教师所属校区确认。':
  accounts?(usesOwnerDuties()?'校区提交后，由老板审核并开通教师账号。':'校区提交后，由系统管理员开通教师账号。'):'升级或调班经确认后更新班级和后续应到名单。');
 heading.append(teacher?button('返回我的学生',()=>returnFromWorkbenchDetail(()=>goWorkbenchSection('students')),'secondary'):workbenchHomeButton());
 if(accounts&&hasStaffRole('campus_admin'))heading.append(button('申请开通教师账号',openTeacherAccountRequest));
 const list=node('section',undefined,'panel device-list');
 const statuses={pending:'待确认',approved:'已确认',rejected:'已退回'};
 if(!items.length)list.append(node('p','暂无申请。','empty'));
 for(const item of items){
  const row=node('article',undefined,'item');
  const title=cross?item.class_name+' · '+item.teacher_name+(item.replaced_teacher_name?' 代替 '+item.replaced_teacher_name:''):accounts?item.display_name+' · '+item.login:
   item.student_name+' · '+(item.kind==='promotion'?'升级':'调班');
  const details=cross?monthlyTime(item.starts_at)+' · '+item.host_campus_name+' 课次 · '+item.teacher_campus_name+' 教师':
   accounts?item.campus_name+' · '+item.requester_name:
   item.source_class_name+' → '+item.target_class_name+' · '+item.requester_name;
  row.append(node('h2',title),node('p',details),node('p',statuses[item.status]+' · '+item.reason));
  if(cross)row.append(node('p',item.status==='pending'?'等待'+item.teacher_campus_name+'管理员确认，当前安排不变。':
   '处理人 · '+(item.decider_name||'未记录'),'hint'));
  if(item.decision_reason)row.append(node('p',item.decision_reason,'hint'));
  if(item.can_decide){
   const actions=node('div',undefined,'toolbar');
   actions.append(button('确认申请',()=>openStaffRequestDecision(kind,path,item,'approved')),
    button('退回申请',()=>openStaffRequestDecision(kind,path,item,'rejected'),'secondary'));
   row.append(actions);
  }
  list.append(row);
 }
 $('main').replaceChildren(heading,list);
}

function openTeacherAccountRequest(){
 const content=directoryDialog('申请开通教师账号'),form=node('form',undefined,'directory-form');
 const name=field(form,'教师姓名'),login=field(form,'登录账号');
 name.maxLength=80;login.minLength=3;login.maxLength=64;login.pattern='[a-z0-9][a-z0-9_.\\-]{2,63}';
 const reason=scheduleReason(form,'申请原因','例如：新教师入职');
 const submit=node('button','提交开户申请');submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{
   await api('/v1/admin/teacher-account-requests',command({
    display_name:name.value.trim(),login:login.value.trim(),reason:reason.value.trim()
   }));
   $('device-dialog').close();await staffRequestDashboard('accounts');notify(usesOwnerDuties()?'已提交给老板审核':'已提交给系统管理员');
  }catch(error){showError(error);}finally{submit.disabled=false;}
 });
}

function openStaffRequestDecision(kind,path,item,action){
 const approved=action==='approved',content=directoryDialog(approved?'确认申请':'退回申请');
 if(kind==='cross'){
  content.append(node('p',item.host_campus_name+' · '+item.class_name+' · '+monthlyTime(item.starts_at)+'–'+lessonTime(item.ends_at)),
   node('p',item.teacher_campus_name+'的'+item.teacher_name+' 代替 '+(item.replaced_teacher_name||'原主讲教师')+
    '。'+(approved?'仅本节生效，课时费归实际授课教师。':'本节任课安排保持不变。'),'hint'));
 }
 const form=node('form',undefined,'directory-form'),reason=scheduleReason(form,'处理说明','填写核对依据');
 if(kind==='accounts'&&approved)accountActivationHint(form);
 const submit=node('button',approved?'确认并生效':'退回申请');submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{
   const saved=await api(path+'/'+encodeURIComponent(item.id),{action,reason:reason.value.trim()},'PUT');
   $('device-dialog').close();presentActivation(saved);await staffRequestDashboard(kind);notify(approved?'申请已生效':'申请已退回');
  }catch(error){showError(error);}finally{submit.disabled=false;}
 });
}

async function staffPerformanceDashboard(period='week',day=chinaToday()){
 const data=await api('/v1/staff/performance?'+new URLSearchParams({period,date:day}));
 const heading=campusHeading('教师到课率',data.start+' 至 '+data.end+' · 只统计已结束课次');
 heading.append(workbenchHomeButton());
 const panel=node('section',undefined,'panel'),form=node('form',undefined,'directory-form');
 const periodField=staffSelect(form,'统计周期',[['week','每周'],['month','每月']]);periodField.value=period;
 const date=field(form,'查询日期','date');date.value=day;
 const submit=node('button','查看统计');submit.type='submit';form.append(submit);panel.append(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{await staffPerformanceDashboard(periodField.value,date.value);}
  catch(error){showError(error);}finally{submit.disabled=false;}
 });
 const table=directoryTable(['教师','应到人次','实到人次','到课率','课时费']);
 for(const item of data.items.filter(row=>row.lessons.length)){
  const expected=item.lessons.reduce((total,lesson)=>total+lesson.expected_count,0);
  const arrived=item.lessons.reduce((total,lesson)=>total+lesson.arrived_count,0);
  const row=node('tr');
  for(const value of [item.display_name,expected,arrived,expected?(arrived/expected*100).toFixed(1)+'%':'—',
   teachingFeeMoney(item.total_cents)+(item.unrated_lessons?' · 费率待核对':'')])row.append(node('td',value));
  table.body.append(row);
 }
 if(table.body.childElementCount)panel.append(table.scroll);
 else panel.append(node('p','该周期没有已结束的授课记录。','empty'));
 $('main').replaceChildren(heading,panel);
}

function payrollDetails(lessons){
 const table=directoryTable(['课次','上课校区','实到 × 单价','课时费']);
 for(const lesson of lessons){
  const row=node('tr'),money=value=>value==null?'待定':teachingFeeMoney(value);
  for(const value of [(lesson.flexible_checkin?flexibleCheckinLabel(lesson):monthlyTime(lesson.starts_at))+' · '+lesson.class_name+
   (lesson.is_substitute?'（代课）':''),lesson.lesson_campus_name||'—',
   lesson.arrived_count+' × '+money(lesson.rate_cents),money(lesson.total_cents)])row.append(node('td',value));
  table.body.append(row);
 }
 workbenchRecordCards(table.table);return table.scroll;
}
function payrollQuestion(item,month,reply){
 const content=directoryDialog((reply?'回复异议':'提出异议')+' · '+month+' · '+item.display_name);
 const form=node('form',undefined,'directory-form');
 if(reply)content.append(node('p',item.question));
 const input=scheduleReason(form,reply?'处理意见':'异议说明','请写明课次日期、涉及金额及原因');
 input.maxLength=500;
 const send=node('button',reply?'确认回复':'提交给绩效审核员');send.type='submit';
 form.append(node('p','每份工资单可提交一次异议。回复不会直接改动已发布金额。','hint'),send);
 content.append(form);$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(send.disabled)return;send.disabled=true;
  try{
   await api('/v1/payroll/'+month+'/question',{text:input.value.trim(),...(reply?{teacher_id:item.teacher_id}:{})});
   $('device-dialog').close();await payrollDashboard(month);
  }catch(error){showError(error);}finally{send.disabled=false;}
 });
}
function payrollCheckPanel(form,data,eligible){
 const panel=node('section',undefined,'panel workbench-panel');
 panel.append(node('h2','按上课校区核对课时费'),node('p','校区数取自月度审核单。共同授课按每位老师分别计入，未定单价暂不计入合计。','hint'));
 const statuses={submitted:'待审核',returned:'已退回',approved:'已通过',settled:'已结算'};
 let mismatch=false;
 for(const check of data.campus_checks||[]){
  const part=node('details',undefined,'item'),hasReview=check.reviewed_cents!=null;
  const delta=hasReview?check.current_cents-check.reviewed_cents:null;
  const changed=hasReview&&check.changes.length>0;
  mismatch ||= changed;
  part.append(node('summary',check.name+' · '+(statuses[check.status]||'未提交月度审核单')+
   ' · 最新 '+teachingFeeMoney(check.current_cents)+(hasReview?' · 校区 '+teachingFeeMoney(check.reviewed_cents)+
   ' · 差额 '+(delta>0?'+':'')+teachingFeeMoney(delta)+' · '+check.changes.length+' 项变动':'')));
  const describe=r=>!r?'无':r.teacher+' · '+r.arrived+' 人 × '+(r.rate==null?'待定':teachingFeeMoney(r.rate));
  for(const diff of check.changes){
   const r=diff.after||diff.before;
   part.append(node('p',monthlyTime(r.starts_at)+' · '+r.class_name+' · '+(hasReview?describe(diff.before)+' → ':'')+describe(diff.after)));
  }
  if(!check.changes.length)part.append(node('p','课次明细一致'));
  panel.append(part);
 }
 if(data.refunds?.length){
  mismatch=true;
  panel.append(node('h3','涉及退款的原单'),node('p','请核对奖励，必要时在对应教师的工资调整中填写金额及理由。','hint'));
  for(const row of data.refunds)panel.append(node('p',[row.campus_name,row.student_name,row.source_ref,
    row.status==='posted'?'已冲账':'办理中',monthlyReceipt(row.amount_cents),row.original_bonus==null?'原奖励待核对':'原奖励 '+monthlyReceipt(row.original_bonus)].join(' · ')));
 }
 if(panel.childElementCount>2)form.append(panel);
 if(!eligible||!mismatch)return null;
 const note=scheduleReason(form,'差异处理说明','说明校区确认后发生的变化及处理结果');note.maxLength=500;note.required=true;
 return note;
}
async function payrollDashboard(month=null){
 const reviewer=hasStaffRole('performance_reviewer'),owner=hasStaffRole('owner');
 const data=await api('/v1/payroll'+(month?'?'+new URLSearchParams({month}):''));
 const heading=campusHeading(reviewer||owner?'工资明细':'我的工资单',
  data.month?data.month+' · 已发放工资单':'按工资月份查看已发放的工资单');
 heading.append(workbenchHomeButton());
 if(reviewer)heading.append(button('核对并发放工资',()=>openWorkbenchDetail(
  ()=>payrollPreviewDashboard(data.month||shiftMonth(chinaToday().slice(0,7),-1)),
  {section:'payroll',previous:()=>payrollDashboard(data.month)})));
 const panel=node('section',undefined,'panel');
 if(data.months.length){
  const label=node('label','工资月份'),select=node('select');select.setAttribute('aria-label','工资月份');
  for(const value of data.months)select.append(new Option(value,value));
  select.value=data.month;
  select.addEventListener('change',()=>goWorkbenchSection('payroll',{action:()=>payrollDashboard(select.value)}).catch(showError));label.append(select);panel.append(label);
 }
 if(!data.items.length)panel.append(node('p','暂无已发放工资单。','empty'));
 else{
  panel.append(node('p','应发合计 '+teachingFeeMoney(data.total_cents)));
  for(const item of data.items){
   const details=node('details',undefined,'item'),summary=node('summary',item.display_name+' · '+teachingFeeMoney(item.final_cents));
   details.append(summary,node('p','课时费 '+teachingFeeMoney(item.fee_cents)+' · 调整 '+teachingFeeMoney(item.adjustment_cents)),
    node('p','发放于 '+monthlyTime(item.published_at),'hint'));
   if(item.enrollment_bonus_cents)details.append(node('p','纳新奖励 '+teachingFeeMoney(item.enrollment_bonus_cents)));
   if(item.renewal_bonus_cents)details.append(node('p','续费奖励 '+teachingFeeMoney(item.renewal_bonus_cents)));
   if(item.adjustment_reason)details.append(node('p',item.adjustment_reason));
   if(item.snapshot.lessons.length)details.append(payrollDetails(item.snapshot.lessons));
   if(item.question){
    summary.append(document.createTextNode(item.answer?' · 已回复':' · 异议待回复'));
    details.append(node('p','异议 · '+item.question));
    if(item.answer)details.append(node('p','回复 · '+item.answer));
    else if(reviewer)details.append(button('回复异议',()=>payrollQuestion(item,data.month,true),'secondary'));
   }else if(!reviewer&&!owner)details.append(button('提出异议',()=>payrollQuestion(item,data.month,false),'secondary'));
   panel.append(details);
  }
 }
 $('main').replaceChildren(heading,panel);
}

async function payrollPreviewDashboard(month){
 const data=await api('/v1/payroll/preview?'+new URLSearchParams({month}));
 const heading=campusHeading('核对并发放工资','发布后老板可查看全校明细，收件人只能查看本人。发布工资单不会实际转账。');
 heading.append(button('返回工资明细',()=>returnFromWorkbenchDetail(()=>payrollDashboard()),'secondary'));
 if(data.pending_bonus_count)heading.append(button('核对本月业务奖励',
  ()=>openWorkbenchDetail(()=>workbenchEnrollment(month+'-01',true,{
   back:()=>payrollPreviewDashboard(month),backLabel:'返回工资核对',
  }),{section:'registration-month',previous:()=>payrollPreviewDashboard(month)}),'secondary'));
 const filter=node('form',undefined,'panel directory-form'),monthField=field(filter,'工资月份','month');
 monthField.value=month;
 const view=node('button','重新计算');view.type='submit';filter.append(view);
 filter.addEventListener('submit',async event=>{
  event.preventDefault();if(!confirmWorkbenchLeave())return;
  const selected=monthField.value;view.disabled=true;
  try{await payrollPreviewDashboard(selected);rememberWorkbenchPage('payroll',()=>payrollPreviewDashboard(selected));}
  catch(error){showError(error);}finally{view.disabled=false;}
 });
 const form=node('form',undefined,'panel directory-form'),entries=[];
 const eligible=data.closed&&data.items.length&&!data.published&&!data.pending_bonus_count;
 const reviewNote=payrollCheckPanel(form,data,eligible);
 if(data.published)form.append(node('p','该月工资单已发放。','hint'));
 else if(!data.closed)form.append(node('p','月份结束且相关课次完成后可以发放。','hint'));
 else if(data.pending_bonus_count)form.append(node('p','有 '+data.pending_bonus_count+' 笔纳新或续费奖励待核对。','hint'));
 else if(!eligible)form.append(node('p','该月没有可发放的工资单。','hint'));
 for(const item of data.items){
  const row=node('fieldset',undefined,'item'),title=item.display_name+(item.campus_name?' · '+item.campus_name:'');
  row.append(node('legend',title),node('p','课时费 '+teachingFeeMoney(item.total_cents)+
   (item.unrated_lessons?' · '+item.unrated_lessons+' 节缺少费率':'')));
  if(item.lessons?.length){
   const detail=node('details');detail.append(node('summary','逐节核对 · '+item.lessons.length+' 节'),payrollDetails(item.lessons));row.append(detail);
  }
  if(item.enrollment_bonus_cents)row.append(node('p','纳新奖励 '+teachingFeeMoney(item.enrollment_bonus_cents)));
  if(item.renewal_bonus_cents)row.append(node('p','续费奖励 '+teachingFeeMoney(item.renewal_bonus_cents)));
  if(eligible){
   const amount=field(row,'工资调整（元，可为负）','number'),reason=field(row,'调整说明');
   amount.required=Boolean(item.unrated_lessons);amount.min='-1000000';amount.max='1000000';amount.step='0.01';
   reason.required=Boolean(item.unrated_lessons);reason.maxLength=200;
   amount.setAttribute('aria-label',title+' 工资调整');reason.setAttribute('aria-label',title+' 调整说明');
   if(item.unrated_lessons)row.append(node('p','请将未定费率课次的核对金额填入工资调整，并说明依据。','hint'));
   amount.addEventListener('input',()=>{reason.required=Boolean(item.unrated_lessons)||(amount.value!==''&&amount.valueAsNumber!==0);});
   entries.push({id:item.id,amount,reason,unrated:item.unrated_lessons});
  }
  form.append(row);
 }
 if(eligible){
  const label=node('label',undefined,'check directory-confirm'),check=node('input');check.type='checkbox';check.required=true;
  label.append(check,node('span','已核对本月课时费、纳新和续费奖励、调整金额及收件人'));
  form.addEventListener('input',event=>{if(event.target!==check)check.checked=false;});
  const submit=node('button','确认发放工资单');submit.type='submit';form.append(label,submit);
  const command=directoryCommandState(form);
  const clearDraft=trackWorkbenchForm(form);
  form.addEventListener('submit',async event=>{
   event.preventDefault();if(submit.disabled)return;
   const adjustments=entries.filter(entry=>entry.unrated||(entry.amount.value&&entry.amount.valueAsNumber!==0))
    .map(entry=>({teacher_id:entry.id,cents:Math.round(entry.amount.valueAsNumber*100),reason:entry.reason.value.trim()}));
   submit.disabled=true;form.setAttribute('aria-busy','true');
   try{
    await api('/v1/payroll',command({month:data.month,source_digest:data.source_digest,adjustments,...(reviewNote?{review_note:reviewNote.value.trim()}:{})}));
    clearDraft();
    const openPublished=()=>payrollDashboard(data.month);
    form.removeAttribute('aria-busy');
    await returnFromWorkbenchDetail(openPublished,{refreshPrevious:openPublished});
    notify('工资单已发放');
   }catch(error){showError(error);}finally{submit.disabled=false;form.removeAttribute('aria-busy');}
  });
 }
 $('main').replaceChildren(heading,filter,form);
}
