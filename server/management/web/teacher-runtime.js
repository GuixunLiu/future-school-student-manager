'use strict';
let teacherDay='',teacherLessons=[],currentLesson=null,teacherDashboardRequest=0;
let teacherCourseHighlightTimer;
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

function teacherQuickLinks(){
 const section=node('section',undefined,'panel teacher-quick-panel');
 section.append(node('h2','常用入口'));
 const shortcuts=node('div',undefined,'teacher-quick-links');
 const actions=[
  ['我的课表','calendar',()=>{$('teacher-date-options').open=true;$('teacher-date-input').focus();}],
  ['我的学生','students',teacherStudentsDashboard],
  ['工作提交','reports',workbenchDashboard],
  ['我的课时费','fees',()=>teachingFeesDashboard(false)],
 ];
 for(const [label,icon,action] of actions){
  const link=button('',()=>openWorkbenchPage(action),'teacher-quick-link');
  const mark=node('span',undefined,'teacher-quick-mark teacher-mark-'+icon);
  mark.setAttribute('aria-hidden','true');
  link.append(mark,node('span',label));shortcuts.append(link);
 }
 section.append(shortcuts);return section;
}

function teacherFilingPreview(){
 const panel=workSection('工作填报');
 panel.classList.add('teacher-filing-preview');
 panel.append(button('查看填报',()=>openWorkbenchPage(workbenchDashboard),'secondary'));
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

function watchTeacherCourseHighlights(day,rows,courses){
 clearTimeout(teacherCourseHighlightTimer);
 const endOfDay=Date.parse(day+'T00:00:00+08:00')+86400000;
 function refresh(){
  if(!rows.isConnected)return;
  const now=Date.now(),isToday=day===chinaDateKey(new Date(now));
  let next=Infinity;
  for(const {row,open,start,end} of courses){
   const current=isToday&&start<=now&&now<end;
   open.classList.toggle('secondary',!current);
   if(current)row.setAttribute('aria-current','time');
   else row.removeAttribute('aria-current');
   if(isToday&&end>now)next=Math.min(next,now<start?start:end,endOfDay);
  }
  if(Number.isFinite(next))teacherCourseHighlightTimer=setTimeout(refresh,next-now);
 }
 refresh();
}

async function teacherDashboard(day=teacherDay||chinaToday()){
 const request=++teacherDashboardRequest,origin=$('main').firstElementChild;
 const data=await api('/v1/teacher/lessons?date='+encodeURIComponent(day));
 if(request!==teacherDashboardRequest||$('main').firstElementChild!==origin)return;
 teacherDay=data.date;teacherLessons=data.items;currentLesson=null;teacherIdentity();
 const heading=node('div',undefined,'runtime-summary teacher-heading teacher-flat-hero');
 const copy=node('div'),dateLabel=teacherDisplayDate.format(new Date(teacherDay+'T12:00:00+08:00'));
 copy.append(node('p',[identity.teacher_campus_name||identity.campus_name,dateLabel].filter(Boolean).join(' · ')),
  node('h1','教师工作台'));
 heading.append(copy,teacherWeekStrip(teacherDay));

 const filter=node('details',undefined,'teacher-filter teacher-date-filter');
 filter.id='teacher-date-options';
 filter.append(node('summary','选择日期或刷新'));
 const form=node('form',undefined,'classroom-date'),label=node('label','课堂日期'),date=node('input');
 date.id='teacher-date-input';date.type='date';date.required=true;date.value=teacherDay;
 label.append(date);
 const submit=node('button','查看课堂','secondary');submit.type='submit';
 form.append(label,submit);
 const isToday=teacherDay===chinaToday();
 if(!isToday)form.append(button('回到今天',()=>teacherDashboard(chinaToday()),'secondary'));
 form.append(button('刷新',()=>teacherDashboard(teacherDay),'secondary'));
 filter.append(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{await teacherDashboard(date.value);}catch(error){showError(error);}finally{submit.disabled=false;}
 });

 const listHeading=node('div',undefined,'teacher-section-heading');
 listHeading.append(node('h2',isToday?'今日课堂':'当日课堂'),node('span',teacherLessons.length+' 节课'));
 const list=node('section',undefined,'panel teacher-course-list teacher-flat-lessons');
 list.setAttribute('aria-label','课堂列表');list.append(listHeading,filter);
 const rows=node('div',undefined,'teacher-course-rows'),timedCourses=[];list.append(rows);
 if(!teacherLessons.length)rows.append(node('div',isToday?'今天没有安排课堂':'这一天没有你的课堂','empty'));
 for(const lesson of teacherLessons){
  const row=node('article',undefined,'teacher-course-row');
  const schedule=node('div',undefined,'teacher-course-time');
  if(lesson.flexible_checkin)schedule.append(node('strong','全天签到'),node('span',flexibleCheckinDates(lesson)));
  else schedule.append(node('strong',lessonTime(lesson.starts_at)),node('span',lessonTime(lesson.ends_at)+' 结束'));
  if(lesson.state!=='scheduled')schedule.append(node('span','已取消','badge lesson-cancelled'));
  else if(lesson.is_substitute)schedule.append(node('span','临时代课','badge'));
  const name=node('div',undefined,'teacher-course-name');
  name.append(node('h3',lesson.class_name));
  name.append(node('p',[lesson.course_name,'应到 '+lesson.expected_count+' 人'].filter(Boolean).join(' · ')));
  name.append(node('p','已到 '+lesson.arrived_count+' · 请假 '+lesson.leave_count+' · 未签到 '+lesson.missing_count,'teacher-course-counts'));
  const open=button('查看签到',()=>openWorkbenchPage(()=>teacherLesson(lesson.id)),'secondary');
  open.dataset.lessonId=lesson.id;
  open.setAttribute('aria-label','查看'+lesson.class_name+'签到');
  row.append(schedule,name,open);
  rows.append(row);
  if(lesson.state==='scheduled'&&!lesson.flexible_checkin){
   timedCourses.push({row,open,start:lesson.starts_at*1000,end:lesson.ends_at*1000});
  }
 }
 const workspace=node('div',undefined,'teacher-flat-workspace'),left=node('div',undefined,'teacher-flat-stack');
 left.append(list,teacherFilingPreview());workspace.append(left,teacherQuickLinks());
 $('main').replaceChildren(heading,workspace);
 watchTeacherCourseHighlights(teacherDay,rows,timedCourses);
}
async function teacherLesson(lessonId,originPanel=null){
 const data=await api('/v1/teacher/lessons/'+encodeURIComponent(lessonId));
 if(originPanel&&!originPanel.isConnected)return;
 const sameLesson=currentLesson?.lesson.id===lessonId;
 const oldFilter=sameLesson?$('main').querySelector('.teacher-attendance-filters [aria-pressed="true"]')?.dataset.status:null;
 const oldSearch=sameLesson?$('teacher-attendance-search')?.value:'';
 currentLesson=data;teacherIdentity();
 const lesson=data.lesson,summary=teacherLessons.find(item=>item.id===lessonId),title=summary?.class_name||lesson.class_name||'课堂签到';
 const heading=node('div',undefined,'runtime-summary teacher-heading teacher-flat-hero teacher-lesson-hero');
 const copy=node('div'),meta=node('div',undefined,'lesson-meta');
 const time=lesson.flexible_checkin?flexibleCheckinLabel(lesson):
  chinaDateKey(new Date(lesson.starts_at*1000))+' · '+lessonTime(lesson.starts_at)+'–'+lessonTime(lesson.ends_at);
 meta.append(node('p',[time,summary?.course_name].filter(Boolean).join(' · ')));
 if(lesson.state!=='scheduled')meta.append(node('span','已取消','badge lesson-cancelled'));
 if(lesson.annual_fee_class)meta.append(node('span','年费班 · 只记出勤','badge'));
 copy.append(button('返回课堂列表',()=>openWorkbenchPage(()=>teacherDashboard(teacherDay)),'teacher-hero-back'),
  node('h1',title),meta);
 const actions=node('div',undefined,'toolbar teacher-actions');
 actions.append(button('刷新名单',()=>teacherLesson(lessonId),'secondary'));
 heading.append(copy,actions);
 const table=node('table'),head=node('thead'),headRow=node('tr');table.setAttribute('aria-label','学生签到名单');for(const label of ['学生','签到状态',lesson.annual_fee_class?'本次扣课':'剩余课时','操作']){const cell=node('th',label);cell.scope='col';headRow.append(cell);}head.append(headRow);const body=node('tbody');
 const entries=[];
 for(const student of data.students){const row=node('tr'),name=node('td',undefined,'student-name');name.textContent=student.name;const status=node('td'),[label,className]=attendanceLabel(student);status.append(node('span',label,className));const balance=node('td',lesson.annual_fee_class?'0 课时':teacherLessonHours(student.balance_units),lesson.annual_fee_class?'annual-fee-attendance':undefined),operations=node('td'),buttons=node('div',undefined,'attendance-actions');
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
    if(webFaceEnabled()){
     const starts=new Date(lesson.starts_at*1000);
     const now=Date.now(),before=now<starts.getTime();
     if(lesson.flexible_checkin){
      face.disabled=before||now>=lesson.ends_at*1000;
      if(face.disabled)face.title=before?'周末签到尚未开放':'周末签到已结束';
     }else{
      const wrongDay=chinaDateKey(starts)!==chinaToday();
      face.disabled=wrongDay||before;
      if(face.disabled)face.title=wrongDay?'仅限上课当天人脸签到':'课程开始后才能人脸签到';
     }
    }
    buttons.append(face);
   }
   const leave=button('请假',()=>openTeacherLeave(student),'secondary');
   leave.dataset.action='leave';leave.dataset.studentId=student.student_id;buttons.append(leave);
  }
  const canTransfer=student.student_active&&student.enrolled_in_class&&lesson.campus_id&&lesson.state==='scheduled';
  if(canTransfer&&student.expected&&student.status==='missing'&&!student.temporary_transfer_from){
   const move=button('临时调班',()=>openTemporaryTransfer(student,lesson),'secondary');
   move.setAttribute('aria-label','为'+student.name+'临时调班');buttons.append(move);
  }
  if(canTransfer&&student.temporary_transfer_to&&student.temporary_target_can_undo&&Date.now()<student.temporary_target_ends_at*1000){
   let undoRef;
   const undo=button('撤回临时调班',()=>undoTemporaryTransfer(student,lesson,undo,undoRef??=runtimeRequestRef()),'secondary');
   undo.setAttribute('aria-label','撤回'+student.name+'的临时调班');buttons.append(undo);
  }
  if(!buttons.childElementCount)buttons.append(node('span','无需操作','muted'));
  operations.append(buttons);row.append(name,status,balance,operations);body.append(row);
  entries.push({row,name:student.name,status:student.expected||student.status==='arrived'?student.status:null});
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
}
function temporaryTransferPath(lesson,student){
 return '/v1/teacher/lessons/'+encodeURIComponent(lesson.id)+'/students/'+encodeURIComponent(student.student_id);
}
function openTemporaryTransfer(student,lesson){
 const dialog=$('device-dialog'),content=directoryDialog('临时调班 · '+student.name);
 const originPanel=$('main').querySelector('.teacher-roster');
 const form=node('form',undefined,'directory-form'),day=field(form,'目标课次日期','date');
 day.min=chinaToday();day.value=[day.min,chinaDateKey(new Date(lesson.starts_at*1000))].sort()[1];
 const target=staffSelect(form,'目标课次',[]);
 const feedback=node('p','', 'hint');feedback.setAttribute('role','status');
 const dateHelp=node('p','可以选择今天或之后的日期，只显示尚未结束的课次。','hint');
 dateHelp.id='temporary-transfer-date-help';day.setAttribute('aria-describedby',dateHelp.id);
 day.parentElement.after(dateHelp);
 form.append(node('p','只转移这一次的签到名额。学生签到后按原课次的规则扣课。','hint'),feedback);
 const submit=node('button','确认临时调班');submit.type='submit';submit.disabled=true;
 form.append(submit);content.append(form);if(!dialog.open)dialog.showModal();day.focus();
 const command=directoryCommandState(form),path=temporaryTransferPath(lesson,student);
 let generation=0,requestedDay=null,saving=false;
 const active=()=>dialog.open&&form.isConnected;
 const update=()=>{submit.disabled=saving||!target.value;};
 async function readOptions(){
  const selectedDay=day.value;
  if(selectedDay===requestedDay)return;
  requestedDay=selectedDay;
  const request=++generation;
  target.disabled=true;target.replaceChildren(new Option('请选择课次',''));update();
  feedback.textContent='正在查找可调入课次…';
  if(!selectedDay||!day.validity.valid){feedback.textContent='请选择今天或之后的日期。';return;}
  try{
   const {items}=await api(path+'/temporary-transfer-options?'+new URLSearchParams({date:selectedDay}));
   if(request!==generation||!active())return;
   for(const item of items){
    const times=item.flexible_checkin?flexibleCheckinLabel(item):lessonTime(item.starts_at)+'–'+lessonTime(item.ends_at);
    target.append(new Option(times+' · '+item.class_name+(item.teacher_names?' · '+item.teacher_names:''),item.id));
   }
   target.disabled=!items.length;
   feedback.textContent=items.length?'':'这一天没有可调入的课次。';
  }catch(error){if(request===generation&&active()){requestedDay=null;feedback.textContent=error.message;}}
 }
 day.addEventListener('input',readOptions);day.addEventListener('change',readOptions);target.addEventListener('change',update);
 form.addEventListener('submit',async event=>{
  event.preventDefault();
  if(saving||!target.value)return;
  const payload=command({target_lesson_id:target.value,command_ref:''});
  saving=true;day.disabled=target.disabled=true;update();feedback.textContent='正在保存…';
  try{
   const result=await api(path+'/temporary-transfer',payload);
   if(!active())return;
   dialog.close();notify(student.name+'本节已调到'+result.target_class_name);
   await teacherLesson(lesson.id,originPanel).catch(()=>notify('已保存临时调班，请刷新课堂名单'));
  }catch(error){if(active())feedback.textContent=error.message;}
  finally{
   if(active()){saving=false;day.disabled=target.disabled=false;update();}
  }
 });
 readOptions();
}
async function undoTemporaryTransfer(student,lesson,control,commandRef){
 if(control.disabled)return;
 control.disabled=true;
 try{
  await api(temporaryTransferPath(lesson,student)+'/temporary-transfer/undo',{command_ref:commandRef});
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
