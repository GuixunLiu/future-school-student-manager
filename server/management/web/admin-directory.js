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
 else if(receipt.kind==='teacher')panel.append(node('p',result.class_name+' · '+((result.teacher_names||[]).join('、')||'未安排教师')),node('p','已调整未处理未来课次 '+result.future_lessons_updated+' 节；保留已有签到处理的课次 '+result.processed_future_lessons_retained+' 节。'));
 else if(receipt.kind==='course')panel.append(node('p',result.name+' · 标准单价 '+(result.unit_price_cents/100).toFixed(2)+' 元 / 课时 · '+(result.active?'启用':'已停用')),node('p','调价只影响后续默认报价；历史续费金额与成交单价快照保持不变。'));
 else {
  panel.append(node('p',result.name+' · '+result.course_name));
  if(result.first_lesson_date)panel.append(button('查看首节课 · '+result.first_lesson_date,()=>goWorkbenchSection('schedule',{
   action:()=>{adminScheduleView='daily';return adminScheduleDashboard(result.first_lesson_date);},
  }),'secondary'));
 }
 panel.append(node('p','历史签到、课时余额和课时流水均未改变，操作已记录审计。','hint'));return panel;
}
function directoryTable(headers){const table=node('table'),head=node('thead'),row=node('tr');for(const title of headers)row.append(node('th',title));head.append(row);table.append(head,node('tbody'));const scroll=node('div',undefined,'table-scroll');scroll.append(table);return{table,body:table.querySelector('tbody'),scroll};}
function canCreateDirectoryCourse(){
 return hasStaffRole('campus_admin')||(hasStaffRole('admin')&&!hasStaffRole('account_admin'));
}
async function adminDirectoryDashboard(view='students',receipt=null){
 const readOnly=hasStaffRole('owner'),canCreateCourse=canCreateDirectoryCourse();
 const [studentData,classData,teacherData,courseData]=await Promise.all([api('/v1/admin/students'),api('/v1/admin/classes'),api('/v1/admin/teachers'),api('/v1/admin/courses')]);adminIdentity();const students=studentData.items,classes=classData.items,teachers=teacherData.items,courses=courseData.items;
 const heading=node('div',undefined,'runtime-summary'),copy=node('div');copy.append(node('h1',readOnly?'学生、课程与班级':'学生、课程与班级管理'));
 const actions=node('div',undefined,'toolbar');
 actions.append(workbenchHomeButton(),button('刷新',()=>adminDirectoryDashboard(view),'secondary'));
 if(!readOnly){
  if(view==='students'&&hasStaffRole('campus_admin'))actions.append(button('纳新登记',()=>goWorkbenchSection('enrollment')));
  if(view==='classes')actions.append(button('新建班级',()=>openDirectoryClass(null,courses,teachers)));
  if(view==='courses'&&canCreateCourse)actions.append(button('新建课程',()=>openDirectoryCourse(null)));
 }
 heading.append(copy,actions);
 const tabs=node('nav',undefined,'directory-tabs');tabs.setAttribute('aria-label','基础资料视图');
 for(const [key,label] of [['students','学生档案'],['classes','班级管理'],['courses','课程管理'],['teachers','任课关系']]){
  const tab=button(label,()=>{if(key!==view)return goWorkbenchSection('directory',{action:()=>adminDirectoryDashboard(key)});},key===view?'':'secondary');
  tab.setAttribute('aria-pressed',String(key===view));tab.dataset.view=key;tabs.append(tab);
 }
 const filter=node('section',undefined,'panel directory-filter'),label=node('label','搜索'),search=node('input');search.type='search';search.placeholder=view==='students'?'姓名、学号或班级':view==='courses'?'课程名称或内容':view==='classes'?'班级、课程或教师':'班级或教师';search.setAttribute('aria-label','搜索基础资料');label.append(search);filter.append(label);
 const content=node('section',undefined,'panel directory-panel'),sections=[heading];const done=directoryReceipt(receipt);if(done)sections.push(done);sections.push(tabs,filter,content);
 function render(){const query=search.value.trim().toLowerCase();content.replaceChildren();if(view==='students'){
  const visible=students.filter(item=>!query||[item.name,item.external_ref,...(item.class_names||[])].some(value=>String(value).toLowerCase().includes(query))),table=directoryTable(['学生 / 学号','当前班级','学籍','剩余课时','人脸','操作']);if(!visible.length){content.append(node('div','没有符合条件的学生','empty'));return;}for(const item of visible){const row=node('tr'),identity=node('td');identity.append(studentIdentityLine(item,node('strong',item.name)),node('small',item.external_ref));const operations=node('td',undefined,'directory-actions'),edit=button('编辑 / 多班 / 退班',()=>openDirectoryStudent(item,classes),'secondary');edit.dataset.action='edit-student';edit.dataset.studentId=item.id;operations.append(item.editable===false?node('span','跨校区资料由管理员处理','hint'):edit);if(item.balance_units!=null&&(hasStaffRole('account_admin')||(hasStaffRole('campus_admin')&&item.editable!==false)))operations.append(button(hasStaffRole('account_admin')?'调整课时':'申请调课时',()=>openBalanceAdjustment(item),'secondary'));row.append(identity,node('td',(item.class_names||[]).join('、')||'未分班'),node('td',item.active?'在读':'已停用',item.active?'badge arrived':'badge late'),node('td',teacherLessonHours(item.balance_units)),node('td',item.face_registered?'已录入':'未录入'),operations);table.body.append(row);}content.append(table.scroll);
 }else if(view==='courses'){
  const visible=courses.filter(item=>!query||[item.name,item.content].some(value=>value.toLowerCase().includes(query))),table=directoryTable(['课程 / 内容','标准单价','教师课时费','状态','关联班级','操作']);
  if(!visible.length){
   const message=query?'没有符合条件的课程':canCreateCourse?'暂无课程，可点「新建课程」添加。':'暂无课程。课程由校区管理员创建。';
   content.append(node('div',message,'empty'));return;
  }
  for(const item of visible){const row=node('tr'),identity=node('td');identity.append(node('strong',item.name),node('small',item.content));const operations=node('td'),edit=button('编辑 / 调价 / 停用',()=>openDirectoryCourse(item),'secondary');edit.dataset.action='edit-course';edit.dataset.courseId=item.id;if(!hasStaffRole('campus_admin'))operations.append(edit,button('调整课时费',()=>openCourseTeachingFee(item),'secondary'));else if(item.class_count>0)operations.append(button('申请调整课时费',()=>openCourseTeachingFee(item,true),'secondary'));row.append(identity,node('td',(item.unit_price_cents/100).toFixed(2)+' 元 / 课时'),node('td',courseRateLabel(item)),node('td',item.active?'启用':'已停用',item.active?'badge arrived':'badge late'),node('td',item.class_count+' 个'),operations);table.body.append(row);}content.append(table.scroll);
 }else if(view==='classes'){
  const visible=classes.filter(item=>!query||[item.name,item.course_name,directoryTeacherNames(item,teachers)].some(value=>value.toLowerCase().includes(query))),table=directoryTable(['班级 / 课程','在读 / 总人数','任课教师','资料版本','操作']);if(!visible.length){content.append(node('div','没有符合条件的班级','empty'));return;}for(const item of visible){const row=node('tr'),identity=node('td');identity.append(node('strong',item.name),node('small',item.course_name));const operations=node('td',undefined,'directory-actions'),edit=button('编辑班级',()=>openDirectoryClass(item,courses),'secondary'),assign=button('设置任课',()=>openDirectoryTeacher(item,teachers),'secondary');edit.dataset.action='edit-class';edit.dataset.classId=item.id;operations.append(edit,assign);if(hasStaffRole('account_admin'))operations.append(button('核对校区归属',()=>openClassCampus(item),'secondary'));row.append(identity,node('td',item.active_student_count+' / '+item.student_count),node('td',directoryTeacherNames(item,teachers)),node('td','v'+item.version),operations);table.body.append(row);}content.append(table.scroll);
 }else{
  const visible=classes.filter(item=>!query||[item.name,directoryTeacherNames(item,teachers)].some(value=>value.toLowerCase().includes(query))),table=directoryTable(['班级 / 课程','当前任课','未来课次处理规则','操作']);if(!visible.length){content.append(node('div','没有符合条件的班级','empty'));return;}for(const item of visible){const row=node('tr'),identity=node('td');identity.append(node('strong',item.name),node('small',item.course_name));const operations=node('td'),assign=button('交接任课',()=>openDirectoryTeacher(item,teachers),'secondary');assign.dataset.action='assign-teacher';assign.dataset.classId=item.id;operations.append(assign);row.append(identity,node('td',directoryTeacherNames(item,teachers)),node('td','仅调整未开始且无签到处理的课次'),operations);table.body.append(row);}content.append(table.scroll);
 }}
 function renderDirectory(){
  render();
  if(readOnly&&ownerManagesOrganization()&&view==='classes'){
   for(const row of content.querySelectorAll('tbody tr')){
    const actions=row.lastElementChild,edit=actions.querySelector('[data-class-id]');
    const item=classes.find(item=>item.id===edit?.dataset.classId);
    actions.replaceChildren();
    if(item&&!item.campus_id)actions.append(button('核对校区归属',()=>openClassCampus(item),'secondary'));
   }
  }else if(readOnly&&!(ownerManagesOrganization()&&view==='courses')){
   for(const row of content.querySelectorAll('tr'))row.lastElementChild.remove();
  }
  workbenchRecordCards(content.querySelector('table'));
 }
 search.addEventListener('input',renderDirectory);renderDirectory();$('main').replaceChildren(...sections);
}

function directoryDialog(titleText){const content=$('dialog-content');content.replaceChildren();const title=node('h2',titleText);title.id='dialog-title';content.append(title);$('device-dialog').scrollTop=0;return content;}
function directoryCommandState(form){let serialized='',reference='';return payload=>{const current=JSON.stringify({...payload,command_ref:undefined});if(current!==serialized){serialized=current;reference=runtimeRequestRef();}return{...payload,command_ref:reference};};}
function directoryConflict(error,view){if(error.status===409){$('device-dialog').close();adminDirectoryDashboard(view).then(()=>notify(error.message)).catch(showError);return true;}return false;}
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
  catch(error){if(!directoryConflict(error,'students'))showError(error);}finally{if(submit.isConnected)submit.disabled=false;}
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
  content.append(node('p',canCreateCourse?'当前没有启用课程。请先新建课程，或请系统管理员启用已有课程。':'当前没有启用课程。校区管理员可新建课程，系统管理员可启用已有课程。','hint'));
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
 const regularSchedule=item?null:directoryRegularSchedule(form,teachers,campus);
 const reasonLabel=node('label','操作原因'),reason=node('textarea');
 reason.required=true;reason.maxLength=200;reason.className='directory-reason';
 reason.placeholder=item?'例如：核对班级名称与课程':'例如：新学期建班';
 reasonLabel.append(reason);form.append(reasonLabel);
 if(item)form.append(node('p','班级名称与课程只影响后续展示和业务归属，不改写历史签到、课次归属或课时账本。课程价格调整请到课程管理中核对。','hint'));
 const submit=node('button',item?'保存班级资料':'创建班级');submit.type='submit';form.append(submit);content.append(form);if(!$('device-dialog').open)$('device-dialog').showModal();const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();
  const values={name:name.value.trim(),course_id:course.value,reason:reason.value.trim(),command_ref:''};
  if(item)values.expected_version=item.version;
  if(campus)values.campus_id=campus.value;
  if(regularSchedule){values.schedule=regularSchedule();if(!values.schedule)return;}
  const payload=command(values);submit.disabled=true;
  try{
   const result=await api(item?'/v1/admin/classes/'+encodeURIComponent(item.id):'/v1/admin/classes',payload,item?'PUT':'POST');
   $('device-dialog').close();
   await adminDirectoryDashboard('classes',{kind:'class',result});
   notify(item?'班级资料已保存':'班级已创建，课表已更新');
  }catch(error){if(!item||!directoryConflict(error,'classes'))showError(error);}
  finally{if(submit.isConnected)submit.disabled=false;}
 });
}
function openDirectoryTeacher(item,teachers){
 const content=directoryDialog('设置任课 · '+item.name),form=node('form',undefined,'directory-form'),teacherLabel=node('label','任课教师（可多选）'),teacher=node('select');teacher.setAttribute('aria-label','任课教师');teacher.multiple=true;teacher.size=Math.min(6,Math.max(2,teachers.length));for(const person of teachers){const option=node('option',person.display_name+' · '+person.login);option.value=person.id;option.selected=(item.teacher_ids||[]).includes(person.id);teacher.append(option);}teacherLabel.append(teacher);form.append(teacherLabel,node('p','可授权两名教师轮流授课；具体某节课以排课模板或课次教师为准。全部取消选择可清空班级授权。','hint'));
 content.append(node('p','当前任课：'+directoryTeacherNames(item,teachers)));
 const reasonLabel=node('label','交接原因'),reason=node('textarea');reason.required=true;reason.maxLength=200;reason.className='directory-reason';reason.placeholder='例如：两名教师隔周轮流授课';reasonLabel.append(reason);form.append(reasonLabel,node('p','保存后，所选教师获得本班授权。无排课模板的未处理未来课次由首位教师授课；有模板的课次仍按模板教师归属。已开始或已有签到处理的课次保留原教师，不删除历史。','hint'));
 const checkLabel=node('label',undefined,'check directory-confirm'),check=node('input');check.type='checkbox';check.required=true;checkLabel.append(check,node('span','已核对班级、任课教师和已有签到处理的课次保留规则'));form.append(checkLabel);const submit=node('button','确认任课设置');submit.type='submit';form.append(submit);content.append(form);if(!$('device-dialog').open)$('device-dialog').showModal();const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{event.preventDefault();const payload=command({teacher_ids:[...teacher.selectedOptions].map(option=>option.value),expected_version:item.version,reason:reason.value.trim(),command_ref:''});submit.disabled=true;try{const result=await api('/v1/admin/classes/'+encodeURIComponent(item.id)+'/teacher',payload,'PUT');$('device-dialog').close();await adminDirectoryDashboard('teachers',{kind:'teacher',result});notify('任课关系已保存；历史课次与课时账本未改变');}catch(error){if(!directoryConflict(error,'teachers'))showError(error);}finally{if(submit.isConnected)submit.disabled=false;}});
}
