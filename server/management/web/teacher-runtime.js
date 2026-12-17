'use strict';
let teacherDay='',teacherLessons=[],currentLesson=null,teacherDashboardRequest=0;
const chinaDateFormat=new Intl.DateTimeFormat('en-US',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'});
const lessonTimeFormat=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false});
function chinaDateKey(date){
 const values={};
 for(const part of chinaDateFormat.formatToParts(date))values[part.type]=part.value;
 return values.year+'-'+values.month+'-'+values.day;
}
function chinaToday(){return chinaDateKey(new Date());}
function lessonTime(seconds){return lessonTimeFormat.format(new Date(seconds*1000));}
function flexibleCheckinDates(lesson){
 const first=chinaDateKey(new Date(lesson.starts_at*1000)).slice(5).replace('-','/');
 const last=chinaDateKey(new Date((lesson.ends_at-1)*1000)).slice(5).replace('-','/');
 return first+' 至 '+last;
}
function flexibleCheckinLabel(lesson){return flexibleCheckinDates(lesson)+' 全天签到';}
function attendanceLabel(student){if(student.temporary_transfer_to)return['本节已调出','badge'];if(!student.expected)return['无需到课','badge'];return{arrived:['已到','badge arrived'],leave:['请假','badge leave'],missing:['未签到','badge late']}[student.status]||['待核对','badge'];}
function attendanceCounts(students){
 const counts={expected:0,arrived:0,leave:0,missing:0};
 for(const student of students){
  if(student.expected)counts.expected++;
  if(student.status==='arrived')counts.arrived++;
  else if(student.expected&&student.status==='leave')counts.leave++;
  else if(student.expected&&student.status==='missing')counts.missing++;
 }
 return counts;
}
function countCards(counts){const container=node('div',undefined,'course-counts');for(const [key,label] of [['expected','应到'],['arrived','已到'],['leave','请假'],['missing','未签到']]){const item=node('div');item.append(node('strong',String(counts[key])),node('span',label));container.append(item);}return container;}
function teacherIdentity(){managementIdentity();mountWorkbenchNavigation();}
const teacherDisplayDate=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'long',day:'numeric',weekday:'long'});
function teacherWeekStrip(selected){
 const weekdayNames=['一','二','三','四','五','六','日'];
 const date=new Date(selected+'T12:00:00+08:00');
 const monday=date.getTime()-((date.getUTCDay()+6)%7)*86400000;
 const week=node('div',undefined,'teacher-week-strip');
 week.setAttribute('role','group');week.setAttribute('aria-label','选择本周课堂日期');
 weekdayNames.forEach((weekday,index)=>{
  const day=new Date(monday+index*86400000),key=chinaDateKey(day);
  const choice=button('周'+weekday,async()=>{
   if(key!==teacherDay)await teacherDashboard(key);
   if(key===teacherDay)$('main').querySelector('.teacher-week-strip [aria-pressed="true"]')?.focus();
  },'teacher-week-day');
  choice.setAttribute('aria-label',teacherDisplayDate.format(day));
  choice.setAttribute('aria-pressed',String(key===selected));
  choice.append(node('strong',String(Number(key.slice(-2)))));
  week.append(choice);
 });
 return week;
}

function teacherFilingPreview(){
 const panel=workSection('工作填报');
 panel.classList.add('teacher-filing-preview');
 panel.append(button('查看填报',()=>goWorkbenchSection('reports-entry'),'secondary'));
 const list=node('ul',undefined,'workbench-task-list');
 panel.append(list);
 api('/v1/workbench?date='+encodeURIComponent(chinaToday())).then(data=>{
  if(!panel.isConnected)return;
  for(const task of data.tasks){
   const item=node('li'),copy=node('div'),period=workPeriodLabel(task.kind,task.period);
   const monthly=workMonthlyKinds.has(task.kind);
   copy.append(node('strong',monthly?period+' · '+task.title:task.title),
    node('span',monthly?workFilingText(task):period+' · '+workFilingText(task),'teacher-filing-dates'));
   const state=task.editable?'待填写':({upcoming:'未开放',closed:'已截止'}[task.filing_state]||'当前不可填');
   const status=node('span',workStatus[task.status]||state,'workbench-status');
   status.dataset.state=task.status||task.filing_state;
   item.append(copy,status);list.append(item);
  }
 }).catch(()=>{
  if(panel.isConnected)panel.append(node('p','暂时无法读取填报状态。','muted'));
 });
 return panel;
}

async function teacherDashboard(day=teacherDay||chinaToday()){
 const request=++teacherDashboardRequest,session=identity,origin=$('main').firstElementChild;
 const data=await api('/v1/teacher/lessons?date='+encodeURIComponent(day));
 if(session!==identity||request!==teacherDashboardRequest||$('main').firstElementChild!==origin)return;
 teacherDay=data.date;teacherLessons=data.items;currentLesson=null;teacherIdentity();
 const controls=node('div',undefined,'workbench-overview-date'),filter=node('details');
 filter.id='teacher-date-options';filter.append(node('summary','选择日期或刷新'));
 const form=node('form',undefined,'classroom-date'),label=node('label','课堂日期'),date=node('input');
 date.id='teacher-date-input';date.type='date';date.required=true;date.value=teacherDay;
 label.append(date);
 const submit=node('button','查看课堂','secondary');submit.type='submit';
 form.append(label,submit);
 if(teacherDay!==chinaToday())form.append(button('回到今天',()=>teacherDashboard(chinaToday()),'secondary'));
 form.append(button('刷新',()=>teacherDashboard(teacherDay),'secondary'));
 filter.append(form);controls.append(teacherWeekStrip(teacherDay),filter);
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{await teacherDashboard(date.value);}catch(error){showError(error);}finally{submit.disabled=false;}
 });
 const name=identity.profile_display_name||identity.display_name;
 workbenchOverview({date:teacherDay,dateControls:controls,sidePanel:teacherFilingPreview(),
  loadLessons:()=>data.items.map(lesson=>({...lesson,teacher_name:lesson.teacher_name||name})),
  inspect:lesson=>teacherLesson(lesson.id),balanceEndpoint:'/v1/teacher/students',
  shortcuts:['students','my-fees','payroll'],
 });
}

function updateTeacherCheckinButtons(lesson,controls,panel){
 if(!controls.length)return;
 const offset=lesson.server_now?lesson.server_now*1000-Date.now():0;
 const opens=Number(lesson.checkin_opens_at??lesson.starts_at)*1000;
 const day=chinaDateKey(new Date(lesson.starts_at*1000));
 const closes=(lesson.checkin_closes_at!=null?lesson.checkin_closes_at*1000:lesson.flexible_checkin?lesson.ends_at*1000:
  Date.parse(day+'T00:00:00+08:00')+86400000);
 function update(){
  if(!panel.isConnected)return;
  const now=Date.now()+offset,before=now<opens,after=now>=closes;
  const message=before?(lesson.flexible_checkin?'周末签到尚未开放':lessonTime(opens/1000)+' 开放签到'):
   after?(lesson.flexible_checkin?'周末签到已结束':'课堂当天的签到已结束'):'';
  for(const {face,reason} of controls){
   face.disabled=Boolean(message);reason.hidden=!message;
   if(reason.textContent!==message)reason.textContent=message;
   if(message)face.setAttribute('aria-describedby',reason.id);
   else face.removeAttribute('aria-describedby');
  }
  if(!after)setTimeout(update,Math.min(30000,(before?opens:closes)-now));
 }
 update();
}

async function teacherLesson(lessonId,originPanel=null,focusStudent=null){
 const data=await api('/v1/teacher/lessons/'+encodeURIComponent(lessonId));
 if(originPanel&&!originPanel.isConnected)return;
 const sameLesson=currentLesson?.lesson.id===lessonId;
 const oldFilter=sameLesson&&!focusStudent?$('main').querySelector('.teacher-attendance-filters [aria-pressed="true"]')?.dataset.status:null;
 const oldSearch=sameLesson&&!focusStudent?$('teacher-attendance-search')?.value:'';
 currentLesson=data;teacherIdentity();
 const lesson=data.lesson,summary=teacherLessons.find(item=>item.id===lessonId),title=summary?.class_name||lesson.class_name||'课堂签到';
 const heading=node('div',undefined,'runtime-summary teacher-heading teacher-flat-hero teacher-lesson-hero');
 const copy=node('div'),meta=node('div',undefined,'lesson-meta');
 const time=lesson.flexible_checkin?flexibleCheckinLabel(lesson):
  chinaDateKey(new Date(lesson.starts_at*1000))+' · '+lessonTime(lesson.starts_at)+'–'+lessonTime(lesson.ends_at);
 meta.append(node('p',[time,summary?.course_name].filter(Boolean).join(' · ')));
 if(lesson.state!=='scheduled')meta.append(node('span','已取消','badge lesson-cancelled'));
 if(lesson.state==='scheduled'&&lesson.checkin_opens_at&&lesson.checkin_closes_at)
  meta.append(node('p','签到窗口 · '+monthlyTime(lesson.checkin_opens_at)+' 至 '+monthlyTime(lesson.checkin_closes_at-1)+'（北京时间）'));
 if(lesson.annual_fee_class)meta.append(node('span','年费班 · 只记出勤','badge'));
 copy.append(button('返回课堂列表',()=>returnFromWorkbenchDetail(()=>teacherDashboard(teacherDay)),'teacher-hero-back'),
  node('h1',title),meta);
 const actions=node('div',undefined,'toolbar teacher-actions');
 const refresh=button('刷新名单',async()=>{
  if(refresh.getAttribute('aria-busy')==='true')return;
  refresh.setAttribute('aria-busy','true');
  try{
   if(await teacherLesson(lessonId,panel)){
    $('main').querySelector('.teacher-refresh-roster')?.focus();announceWorkbench('签到名单已更新');
   }
  }finally{refresh.removeAttribute('aria-busy');}
 },'secondary teacher-refresh-roster');
 actions.append(refresh);
 if(lesson.campus_id&&lesson.state==='scheduled'&&(lesson.server_now||Date.now()/1000)>=lesson.starts_at)
  actions.append(button('考勤纠错',()=>openAttendanceFix(lesson,data.students),'secondary'));
 heading.append(copy,actions);
 const table=node('table'),head=node('thead'),headRow=node('tr');table.setAttribute('aria-label','学生签到名单');for(const label of ['学生','签到状态',lesson.annual_fee_class?'本次扣课':'剩余课时','操作']){const cell=node('th',label);cell.scope='col';headRow.append(cell);}head.append(headRow);const body=node('tbody');
 const entries=[],checkinControls=[];
 for(const student of data.students){const row=node('tr'),name=node('td',undefined,'student-name');name.append(studentIdentityLine(student,node('span',student.name),{lesson_id:lesson.id}));const status=node('td'),[label,className]=attendanceLabel(student);status.append(node('span',label,className));const balance=node('td',lesson.annual_fee_class?'0 课时':teacherLessonHours(student.balance_units),lesson.annual_fee_class?'annual-fee-attendance':undefined),operations=node('td'),buttons=node('div',undefined,'attendance-actions');
  if(student.temporary_transfer_to){
   const starts=student.temporary_target_starts_at,ends=student.temporary_target_ends_at;
   const date=student.temporary_target_flexible?flexibleCheckinLabel({starts_at:starts,ends_at:ends}):
    chinaDateKey(new Date(starts*1000))+' '+lessonTime(starts);
   status.append(node('small','去 '+student.temporary_transfer_to+' · '+date+(student.temporary_target_state==='cancelled'?'（目标课次已取消）':''),'revision'));
  }
  if(student.temporary_transfer_from)name.append(node('small','临时调入 · '+student.temporary_transfer_from,'revision'));
  if(student.expected&&student.status==='missing'&&lesson.state==='scheduled'){
   if(student.student_active!==false){
    const face=button('人脸签到',()=>openTeacherFaceCheckin(student,lesson),'gold');
    face.dataset.action='face-checkin';face.dataset.studentId=student.student_id;
    face.setAttribute('aria-label','为'+student.name+'人脸签到');
    buttons.append(face);
    if(webFaceEnabled()){
     const reason=node('small',undefined,'teacher-checkin-reason');reason.id='checkin-reason-'+student.student_id;
     buttons.append(reason);checkinControls.push({face,reason});
    }
   }
   const leave=button('请假',()=>openTeacherLeave(student),'secondary');
   leave.dataset.action='leave';leave.dataset.studentId=student.student_id;buttons.append(leave);
  }
  const canTransfer=student.student_active&&student.enrolled_in_class&&lesson.campus_id&&lesson.state==='scheduled';
  if(canTransfer&&student.expected&&student.status==='missing'&&!student.temporary_transfer_from){
   const move=button('仅换这一次',()=>openTemporaryTransfer(student,lesson),'secondary');
   move.setAttribute('aria-label','为'+student.name+'临时调班，仅换这一次');
   const leave=buttons.querySelector('[data-action="leave"]');
   if(leave&&buttons.querySelector('[data-action="face-checkin"]'))buttons.append(workbenchMore(student.name,[leave,move]));
   else buttons.append(move);
  }
  if(canTransfer&&student.temporary_transfer_to&&student.temporary_target_can_undo&&(lesson.server_now*1000||Date.now())<student.temporary_target_ends_at*1000){
   if(student.temporary_target_id){
    const replace=button('改调至…',()=>openTemporaryTransfer(student,lesson),'secondary');
    replace.setAttribute('aria-label','为'+student.name+'改调至其他课次');buttons.append(replace);
   }
   let undoRef;
   const undo=button('撤回临时调班',()=>undoTemporaryTransfer(student,lesson,undo,undoRef??=runtimeRequestRef()),'secondary');
   undo.setAttribute('aria-label','撤回'+student.name+'的临时调班');
   undo.classList.add('danger');buttons.append(workbenchMore(student.name,[undo]));
  }
  if(!buttons.childElementCount)buttons.append(node('span','无需操作','muted'));
  operations.append(buttons);row.append(name,status,balance,operations);body.append(row);
  entries.push({row,id:student.student_id,name:student.name,status:student.temporary_transfer_to?'outgoing':student.expected||student.status==='arrived'?student.status:null});
 }
 const panel=node('section',undefined,'panel attendance-panel teacher-roster teacher-lesson-roster');
 const rosterTitle=node('div',undefined,'teacher-roster-title'),total=node('span');
 total.setAttribute('role','status');
 rosterTitle.append(node('h2','课堂签到'),total);panel.append(rosterTitle);
 const tools=node('div',undefined,'teacher-attendance-tools'),filters=node('div',undefined,'teacher-attendance-filters');
 filters.setAttribute('role','group');filters.setAttribute('aria-label','按签到状态筛选');
 const search=node('input');search.type='search';search.id='teacher-attendance-search';
 search.setAttribute('aria-label','搜索学生姓名');search.placeholder='搜索学生姓名';search.value=oldSearch||'';
 let selected=oldFilter||'all';
 const statuses=[['all','全部'],['missing','未签到'],['arrived','已到'],['leave','请假']];
 const outgoing=entries.filter(entry=>entry.status==='outgoing').length;
 if(outgoing)statuses.push(['outgoing','本次已调出 '+outgoing+' 人']);
 else if(selected==='outgoing')selected='all';
 const filterButtons=statuses.map(([key,label])=>{
  const item=button(label,()=>{selected=key;updateVisible();},'teacher-attendance-filter');
  item.dataset.status=key;filters.append(item);return item;
 });
 tools.append(filters,search);panel.append(tools);
 table.append(head,body);
 const scroll=node('div',undefined,'table-scroll'),empty=node('p','没有符合条件的学生。','empty');
 scroll.append(table);panel.append(scroll,empty);
 function updateVisible(){
  const query=search.value.trim().toLocaleLowerCase();
  let visible=0;
  for(const entry of entries){
   const matches=(selected==='all'||selected===entry.status)&&entry.name.toLocaleLowerCase().includes(query);
   entry.row.hidden=!matches;
   if(matches)visible++;
  }
  for(const item of filterButtons)item.setAttribute('aria-pressed',String(item.dataset.status===selected));
  total.textContent='显示 '+visible+' 人';
  empty.hidden=visible>0;scroll.hidden=visible===0;
 }
 search.addEventListener('input',updateVisible);
 updateVisible();
 const counts=countCards(attendanceCounts(data.students));
 counts.classList.add('teacher-lesson-totals');
 $('main').replaceChildren(heading,counts,panel);
 updateTeacherCheckinButtons(lesson,checkinControls,panel);
 if(focusStudent){
  const target=entries.find(item=>item.id===focusStudent)?.row;
  if(target){target.tabIndex=-1;target.dataset.listReturn='true';}
  else notify('当前名单已变化，未找到该学生，请核对班级。');
 }
 return true;
}
function temporaryTransferPath(lesson,student){
 return '/v1/teacher/lessons/'+encodeURIComponent(lesson.id)+'/students/'+encodeURIComponent(student.student_id);
}
function openTemporaryTransfer(student,lesson){
 const replacing=student.temporary_target_id;
 const dialog=$('device-dialog'),content=directoryDialog((replacing?'改调至其他课次 · ':'临时调班 · ')+student.name);
 const originPanel=$('main').querySelector('.teacher-roster');
 const form=node('form',undefined,'directory-form'),day=field(form,'目标课次日期','date');
 day.min=chinaToday();day.value=[day.min,chinaDateKey(new Date(lesson.starts_at*1000))].sort()[1];
 const scope=staffSelect(form,'课程范围',[]);
 scope.replaceChildren(new Option('仅同课程','same'),new Option('所有可调课程','all'));
 const search=field(form,'筛选教师、班级或时间','search');
 search.required=false;search.placeholder='输入姓名、班级或 14:00';
 const target=staffSelect(form,'目标课次',[]);
 const feedback=node('p','','transfer-status');feedback.setAttribute('role','status');
 const fullList=node('details',undefined,'transfer-full');fullList.hidden=true;
 const retry=button('重新加载课次',()=>readOptions(true),'secondary');
 const preview=node('div',undefined,'transfer-preview');preview.setAttribute('aria-live','polite');
 const original=lesson.class_name||teacherLessons.find(item=>item.id===lesson.id)?.class_name||'原班';
 const describe=item=>item.flexible_checkin?flexibleCheckinLabel(item):monthlyTime(item.starts_at)+'–'+lessonTime(item.ends_at);
 const previewLine=(label,name,item)=>label+' · '+name+'\n'+describe(item);
 preview.append(node('p',previewLine('原课',original,lesson)));
 if(replacing)preview.append(node('p',previewLine('当前去向',student.temporary_transfer_to,{
  starts_at:student.temporary_target_starts_at,ends_at:student.temporary_target_ends_at,flexible_checkin:student.temporary_target_flexible
 })));
 const next=node('p','');preview.append(next);
 form.append(feedback,fullList,retry,preview,node('p','仅本次换课，之后仍回原班。'+(lesson.annual_fee_class?'年费班只记出勤。':'签到后按原课次规则扣课。')+
  (replacing?'新安排保存成功后才替换当前去向。':''),'hint'));
 const submit=node('button',replacing?'确认改调':'确认临时调班');submit.type='submit';submit.disabled=true;
 form.append(submit);content.append(form);if(!dialog.open)dialog.showModal();day.focus();
 const command=directoryCommandState(form),path=temporaryTransferPath(lesson,student);
 let generation=0,requestedDay=null,saving=false,items=[];
 const active=()=>dialog.open&&form.isConnected;
 const selected=()=>items.find(item=>item.id===target.value&&!item.time_conflict&&item.remaining_seats!==0);
 const seats=item=>item.remaining_seats==null?'不限人数':item.remaining_seats===0?'已满':'余 '+item.remaining_seats+' 位';
 function update(){
  const item=selected();
  next.textContent=item?previewLine('新去向',[item.class_name,item.course_name,item.teacher_names||'未安排教师'].filter(Boolean).join(' · '),item)+
   (item.transfer_capacity==null?'':'\n调入后 '+(item.expected_count+1)+' / '+item.transfer_capacity+' 人'+(item.remaining_seats===1?' · 最后一个名额':'')):'新去向 · 待选择';
  submit.disabled=saving||!item?.selection_key;
 }
 function renderOptions(){
  const query=search.value.trim().toLowerCase().replaceAll('：',':');
  const shown=items.filter(item=>scope.value==='all'||item.same_course).filter(item=>
   [item.class_name,item.course_name,item.teacher_names,describe(item)].join(' ').toLowerCase().includes(query));
  target.replaceChildren(new Option('请选择课次',''));
  let available=0,full=0,conflicts=0;
  const summary=node('summary'),list=node('ul');
  for(const item of shown){
   const times=item.flexible_checkin?flexibleCheckinLabel(item):lessonTime(item.starts_at)+'–'+lessonTime(item.ends_at);
   const option=new Option([seats(item),item.time_conflict?'时间冲突':null,times,item.class_name,item.course_name,item.teacher_names].filter(Boolean).join(' · '),item.id);
   option.disabled=item.time_conflict||item.remaining_seats===0;
   if(item.remaining_seats===0){
    full++;
    list.append(node('li',[times,item.course_name,item.class_name,item.teacher_names,item.expected_count+' / '+item.transfer_capacity+' 人',item.time_conflict?'时间冲突':null].filter(Boolean).join(' · ')));
   }
   else if(item.time_conflict)conflicts++;
   if(!option.disabled)available++;
   target.append(option);
  }
  target.disabled=!available;
  summary.textContent='查看已满课次（'+full+'）';
  fullList.replaceChildren(summary,list);fullList.hidden=!full;
  retry.hidden=!full;
  feedback.textContent=!items.length?'这一天没有尚未结束的可调课次，请换个日期。':
   !shown.length?'没有匹配的课次，请更换课程范围或清空筛选。':
   '可选 '+available+' 节'+(full?'，已满 '+full+' 节':'')+(conflicts?'，时间冲突 '+conflicts+' 节':'')+
   (available?'。':'。请换个日期或调整筛选条件。');
  update();
 }
 async function readOptions(force=false){
  const selectedDay=day.value;
  if(saving||(!force&&selectedDay===requestedDay))return;
  requestedDay=selectedDay;
  const request=++generation;
  items=[];scope.disabled=search.disabled=target.disabled=true;retry.hidden=fullList.hidden=true;
  target.replaceChildren(new Option('请选择课次',''));update();
  feedback.textContent='正在查找可调入课次…';
  if(!selectedDay||!day.validity.valid){feedback.textContent='请选择今天或之后的日期。';return;}
  try{
   const result=await api(path+'/temporary-transfer-options?'+new URLSearchParams({date:selectedDay}));
   if(request!==generation||!active())return;
   if((result.current_target_id||null)!==(replacing||null)||result.source_starts_at!==lesson.starts_at||
      result.source_ends_at!==lesson.ends_at||(replacing&&(result.current_target_starts_at!==student.temporary_target_starts_at||
      result.current_target_ends_at!==student.temporary_target_ends_at))){
    feedback.textContent='原课或去向已经变化，请关闭窗口并刷新名单。';return;
   }
   items=result.items;scope.disabled=search.disabled=false;renderOptions();
  }catch(error){if(request===generation&&active()){requestedDay=null;retry.hidden=false;feedback.textContent=error.message;}}
 }
 day.addEventListener('input',()=>readOptions());day.addEventListener('change',()=>readOptions());
 scope.addEventListener('change',renderOptions);search.addEventListener('input',renderOptions);target.addEventListener('change',update);
 form.addEventListener('submit',async event=>{
  event.preventDefault();
  const item=selected();
  if(saving||!item?.selection_key||day.value!==requestedDay)return;
  const payload=command({target_lesson_id:item.id,selection_key:item.selection_key,...(replacing?{replace_target_id:replacing}:{})});
  saving=true;day.disabled=scope.disabled=search.disabled=target.disabled=true;update();feedback.textContent='正在保存…';
  try{
   const result=await api(path+'/temporary-transfer',payload);
   if(!active())return;
   dialog.close();notify(student.name+'本节已调到'+result.target_class_name);
   await teacherLesson(lesson.id,originPanel).catch(()=>notify('已保存临时调班，请刷新课堂名单'));
  }catch(error){
   if(!active())return;
   saving=false;day.disabled=false;
   if(error.status===409){
    items=[];fullList.hidden=true;target.replaceChildren(new Option('请重新加载课次',''));retry.hidden=false;
   }else scope.disabled=search.disabled=target.disabled=false;
   feedback.textContent=error.message;update();
  }
 });
 readOptions();
}
async function undoTemporaryTransfer(student,lesson,control,commandRef){
 if(control.disabled)return;
 control.disabled=true;
 try{
  await api(temporaryTransferPath(lesson,student)+'/temporary-transfer/undo',{
   command_ref:commandRef,expected_target_id:student.temporary_target_id,expected_revision:student.attendance_revision
  });
  notify(student.name+'已恢复到本节签到名单');
  if(control.isConnected)await teacherLesson(lesson.id,control.closest('.teacher-roster'));
 }catch(error){showError(error);}
 finally{if(control.isConnected)control.disabled=false;}
}
function openTeacherLeave(student){
 if(!currentLesson)throw Error('课堂资料已失效，请刷新后重试');const lesson=currentLesson.lesson,content=$('dialog-content');content.replaceChildren();const heading=node('h2','为学生请假');heading.id='dialog-title';content.append(heading);
 const fact=node('div',undefined,'correction-student');fact.append(node('strong',student.name),node('p','当前状态：未签到 · 状态版本 '+student.attendance_revision));const form=node('form'),label=node('label','请假原因'),reason=node('textarea');reason.className='correction-reason';reason.required=true;reason.maxLength=200;reason.placeholder='请填写具体原因（1–200 字）';label.append(reason);form.append(label,node('p','确认后签到状态改为“请假”，本次不扣课时。','hint'));
 const submit=node('button','确认请假');submit.type='submit';form.append(submit);content.append(form);const eventRef=runtimeRequestRef();
 form.addEventListener('submit',async event=>{event.preventDefault();const value=reason.value.trim();if(!value){reason.setCustomValidity('请填写原因');reason.reportValidity();return;}reason.setCustomValidity('');submit.disabled=true;try{await api('/v1/teacher/lessons/'+encodeURIComponent(lesson.id)+'/leave',{student_id:student.student_id,reason:value,event_ref:eventRef,expected_revision:student.attendance_revision});$('device-dialog').close();await teacherLesson(lesson.id);notify('请假成功，本次未扣课时');}catch(error){if(error.status===409){$('device-dialog').close();await teacherLesson(lesson.id);notify('签到资料已变化，已为你刷新，请重新核对后再操作');}else showError(error);}finally{submit.disabled=false;}});
 reason.addEventListener('input',()=>reason.setCustomValidity(''));if(!$('device-dialog').open)$('device-dialog').showModal();reason.focus();
}

const attendanceFixNames={missing:'漏签补到',leave:'请假改到',arrived:'撤销误签'};
function fixImpact(status,units){
 return !units?'只改出勤，不扣课':(status==='arrived'?'返还 ':'扣除 ')+teacherLessonHours(units);
}

function openAttendanceFix(lesson,students){
 const dialog=$('device-dialog'),content=directoryDialog('申请考勤纠错'),form=node('form',undefined,'directory-form');
 content.append(node('p',lesson.class_name+' · '+monthlyTime(lesson.starts_at)),
  node('p','提交后由校区管理员审核。通过后才更新签到和余额，已发工资另行核对。此操作不会自动向家长重发微信。','hint'));
 const options=students.filter(s=>s.expected&&s.status in attendanceFixNames);
 const type=staffSelect(form,'纠错类型',Object.entries(attendanceFixNames).filter(([key])=>options.some(s=>s.status===key)));
 const all=button('全选当前类型',()=>{for(const item of entries)if(!item.done)item.input.checked=true;update();},'secondary');
 const list=node('div',undefined,'fix-options'),summary=node('p',undefined,'hint'),errors=node('div');
 errors.setAttribute('role','alert');summary.setAttribute('role','status');form.append(all,list,summary);
 const reason=field(form,'申请原因');reason.maxLength=200;
 const submit=node('button','提交校区审核');submit.type='submit';form.append(errors,submit);content.append(form);
 let entries=[],saving=false;
 function update(){
  const count=entries.filter(e=>e.input.checked&&!e.done).length;
  summary.textContent='本次选择 '+count+' 人。请逐一核对名单和课时。';
  submit.disabled=saving||!count;
 }
 function choose(){
  list.replaceChildren();errors.replaceChildren();
  entries=options.filter(s=>s.status===type.value).map(s=>{
   const label=node('label',undefined,'check'),input=node('input');input.type='checkbox';input.onchange=update;
   const text=node('span',s.name+(s.external_ref?' · '+s.external_ref:'')+' · '+fixImpact(s.status,s.charge_units));
   label.append(input,text);list.append(label);
   return {s,input,label,ref:runtimeRequestRef()};
  });
  all.disabled=!entries.length;update();
 }
 type.onchange=choose;choose();
 form.onsubmit=async event=>{
  event.preventDefault();if(saving)return;
  const selected=entries.filter(item=>item.input.checked&&!item.done);
  if(!selected.length||!reason.value.trim()){errors.textContent='请选择学生并填写原因';return;}
  const originalToken=token;
  const hold=e=>e.preventDefault();
  dialog.addEventListener('cancel',hold);$('close-dialog').disabled=true;
  saving=true;errors.replaceChildren();type.disabled=reason.disabled=all.disabled=true;
  for(const item of entries)item.input.disabled=true;
  update();
  try{
   for(const item of selected){
    if(!form.isConnected||token!==originalToken)break;
    const s=item.s;
    try{
     await api('/v1/teacher/attendance-fixes',{lesson_id:lesson.id,student_id:s.student_id,
      expected_revision:s.attendance_revision,from_status:s.status,reason:reason.value.trim(),command_ref:item.ref});
     item.done=true;item.input.checked=false;item.label.append(node('strong','已提交'));
    }catch(err){errors.append(node('p',s.name+' · '+err.message));}
   }
   if(!errors.childElementCount&&form.isConnected){
    dialog.close();notify('申请已提交，可在「考勤纠错」查看审核进度。');
   }
  }finally{
   dialog.removeEventListener('cancel',hold);$('close-dialog').disabled=false;
   saving=false;type.disabled=reason.disabled=all.disabled=false;
   for(const item of entries)item.input.disabled=!!item.done;
   update();
  }
 };
 dialog.showModal();type.focus();
}

async function attendanceFixDashboard(){
 const teacher=hasStaffRole('teacher'),reviewer=hasStaffRole('performance_reviewer');
 const endpoint='/v1/'+(teacher?'teacher':reviewer?'performance':'admin')+'/attendance-fixes';
 const session=identity,{items}=await api(endpoint);if(session!==identity)return;
 const heading=campusHeading(reviewer?'考勤补差':'考勤纠错',teacher?'从已开始的课堂进入「考勤纠错」申请补签或撤销误签。':
  reviewer?'只显示有结算记录的更正。请对照原工资单和最新课时费核对差额。':'核实原课次及学生后再审核。本人申请由其他校区管理员处理。');
 heading.append(workbenchHomeButton(),button('刷新',attendanceFixDashboard,'secondary'));
 const panel=node('section',undefined,'panel'),list=node('div');
 const filters=node('div',undefined,'toolbar'),search=field(filters,'搜索学生、班级或老师','search');
 search.required=false;
 panel.append(filters,list);
 function render(){
  list.replaceChildren();
  for(const item of items){
   if(![item.student_name,item.class_name,item.requester,item.external_ref].some(s=>s?.includes(search.value.trim())))continue;
   const card=node('article',undefined,'item'),status={pending:'待审核',approved:'已通过',rejected:'已退回'}[item.status];
   card.append(node('h2',item.student_name+' · '+attendanceFixNames[item.from_status]+' · '+status),
    node('p',[item.external_ref,item.class_name,monthlyTime(item.starts_at),item.requester].filter(Boolean).join(' · ')),
    node('p',fixImpact(item.from_status,item.charge_units)+' · '+item.reason));
   if(item.decision_reason)card.append(node('p','审核意见 · '+item.decision_reason));
   if(item.payroll_difference)card.append(node('p','原课已审核或结算，请绩效核对补差。','hint'));
   if(item.can_decide)card.append(button('核对申请',()=>openFixReview(item)));
   list.append(card);
  }
  if(!list.children.length)list.append(node('p','暂无匹配的申请。','empty'));
 }
 search.oninput=render;render();$('main').replaceChildren(heading,panel);
}
function openFixReview(item){
 const dialog=$('device-dialog'),content=directoryDialog('审核 · '+item.student_name),form=node('form',undefined,'directory-form');
 content.append(node('p',item.class_name+' · '+monthlyTime(item.starts_at)),
  node('p',attendanceFixNames[item.from_status]+' · '+fixImpact(item.from_status,item.charge_units)),
  node('p',item.requester+' · '+item.reason),node('p','确认通过后会立即更正出勤和课时。若已通知家长，请另行说明更正结果。','hint'));
 const reason=field(form,'审核意见');reason.maxLength=200;
 const reject=node('button','退回','secondary'),approve=node('button','确认通过并更正');
 reject.type=approve.type='submit';form.append(reject,approve);content.append(form);
 form.onsubmit=async event=>{
  event.preventDefault();if(approve.disabled||!event.submitter)return;
  const action=event.submitter===approve?'approved':'rejected';
  approve.disabled=reject.disabled=true;
  try{
   await api('/v1/admin/attendance-fixes/'+encodeURIComponent(item.id),{action,reason:reason.value.trim()},'PUT');
   dialog.close();await attendanceFixDashboard();notify(action==='approved'?'已更正课堂考勤':'已退回申请');
  }catch(error){showError(error);}finally{approve.disabled=reject.disabled=false;}
 };
 dialog.showModal();
}
