'use strict';
let adminStudents=[],adminClasses=[],adminCourses=[],renewalTeachers=[];
function chinaDateTimeLocal(value=new Date()){
 const parts=new Intl.DateTimeFormat('en-US',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).formatToParts(value),values={};
 for(const part of parts)values[part.type]=part.value;
 return values.year+'-'+values.month+'-'+values.day+'T'+values.hour+':'+values.minute;
}
function renewalStudentRows(items,reviewerCampusId,workbenchDate){
 const body=node('tbody');
 if(!items.length){const row=node('tr'),cell=node('td','没有符合条件的在读学生');cell.colSpan=5;cell.className='empty';row.append(cell);body.append(row);return body;}
 for(const student of items){
  const row=node('tr'),name=node('td',undefined,'student-name');name.textContent=student.name;
  const balance=node('td',teacherLessonHours(student.balance_units),'renewal-balance');if(student.balance_units!=null)balance.append(node('small','余额版本 '+student.balance_revision,'revision'));
  const operations=node('td',undefined,'roster-operation'),renew=button('续费登记',()=>openAdminRenewal(student.id,reviewerCampusId,workbenchDate));
  renew.disabled=student.balance_units==null;renew.title=renew.disabled?'请先核对期初课时':'';renew.dataset.action='renew';renew.dataset.studentId=student.id;operations.append(renew);
  if(!reviewerCampusId){const sync=button('同步课次',()=>adminRosterSyncDashboard(student.id),'secondary');sync.dataset.action='sync-roster';sync.dataset.studentId=student.id;operations.append(sync);}
  row.append(name,node('td',student.external_ref||'—'),node('td',(student.class_names||[]).join('、')||'未分班'),balance,operations);body.append(row);
 }
 return body;
}
function renewalCourses(student){const courses=new Map();for(const item of adminClasses){const course=adminCourses.find(row=>row.id===item.course_id&&row.active);if((student.class_ids||[]).includes(item.id)&&course&&!courses.has(course.id))courses.set(course.id,course);}return [...courses.values()];}
function renewalReceiptPanel(receipt,reviewerCampusId,workbenchDate){
 const day=scheduleDateKey(receipt.occurred_at),month=day.slice(0,7),reviewer=hasStaffRole('performance_reviewer');
 const panel=node('section',undefined,'panel enrollment-receipt');panel.setAttribute('role','status');
 panel.append(node('h2',receipt.duplicate?'该笔续费已登记':'续费已入账'),
  node('p',receipt.student_name+' · '+receipt.course_name),
  node('p',registrationHours(receipt.units_added,receipt.gifted_units)),
  node('p','实收 '+teachingFeeMoney(receipt.amount_cents)+' · 剩余 '+teacherLessonHours(receipt.balance_units)),
  node('p','收款日期 '+(receipt.paid_on||'未记录')+' · 凭证 '+receipt.source_ref),
  node('p','业务日期 '+day+'，计入 '+registrationMonthLabel(month)+' 月报。'),
  button('查看'+registrationMonthLabel(month)+'月报',()=>goWorkbenchSection(reviewer?'registration-month':'monthly',{
   action:reviewer?()=>workbenchEnrollment(day,true,{campusId:receipt.campus_id||reviewerCampusId}):()=>adminMonthlyReport(month),
   previous:()=>adminRenewalDashboard(reviewerCampusId,workbenchDate,receipt),
  }),'secondary'));
 return panel;
}
async function adminRenewalDashboard(reviewerCampusId=null,workbenchDate=null,receipt=null){
 const reviewer=hasStaffRole('performance_reviewer');
 const options=reviewer?await reviewerRegistrationOptions('renewal',reviewerCampusId):null;
 if(reviewer){
  adminStudents=options.students||[];adminClasses=options.classes||[];renewalTeachers=options.teachers||[];
  adminCourses=adminClasses.map(item=>({id:item.course_id,name:item.course_name,active:item.course_active,unit_price_cents:item.unit_price_cents}));
 }else{
  const [data,classData,courseData,teacherData]=await Promise.all([api('/v1/admin/students'),api('/v1/admin/classes'),api('/v1/admin/courses'),api('/v1/admin/teachers')]);
  adminStudents=data.items;adminClasses=classData.items;adminCourses=courseData.items;renewalTeachers=teacherData.items;
 }
 adminIdentity();
 const heading=node('div',undefined,'runtime-summary'),copy=node('div');copy.append(node('h1','续费登记'),node('p','先搜索学生，再选择续费课程，填写课时和实收金额。'));
 if(reviewer&&reviewerCampusId)copy.append(node('p','当前办理校区 · '+options.campuses.find(campus=>campus.id===reviewerCampusId).name));
 const actions=node('div',undefined,'toolbar');actions.append(workbenchHomeButton());
 if(reviewer||hasStaffRole('campus_admin'))actions.append(button('纳新登记',()=>goWorkbenchSection('enrollment',{
  action:()=>adminEnrollmentDashboard(null,workbenchDate,reviewerCampusId),previous:()=>adminRenewalDashboard(reviewerCampusId,workbenchDate),
 }),'secondary'));
 actions.append(button(reviewer?'月度看板':'招新续费月报',()=>goWorkbenchSection(reviewer?'registration-month':'monthly',{
  action:reviewer?()=>monthlyRegistrationBoard(workbenchDate||chinaToday()):undefined,previous:()=>adminRenewalDashboard(reviewerCampusId,workbenchDate),
 }),'secondary'));
 actions.append(button('刷新',()=>adminRenewalDashboard(reviewerCampusId,workbenchDate),'secondary'));heading.append(copy,actions);
 const sections=[heading];
 if(receipt)sections.push(renewalReceiptPanel(receipt,reviewerCampusId,workbenchDate));
 if(reviewer){
  sections.push(reviewerRegistrationCampus(options.campuses,reviewerCampusId,next=>goWorkbenchSection('renewal',{
   action:()=>adminRenewalDashboard(next,workbenchDate),
  })));
  if(!reviewerCampusId){$('main').replaceChildren(...sections);return;}
 }
 const filter=node('section',undefined,'panel teacher-filter'),label=node('label','搜索学生'),search=node('input');search.type='search';search.placeholder='姓名、学号或班级';search.setAttribute('aria-label','搜索续费学生');label.append(search);filter.append(label,node('p','仅显示在读学生。金额按元录入、按整数分保存；微信发送尚未启用，已绑定家长只会生成待发送任务。','weekly-note'));
 const table=node('table'),head=node('thead'),headRow=node('tr');for(const title of ['学生','学号','当前班级','剩余课时','操作'])headRow.append(node('th',title));head.append(headRow);
 const active=()=>adminStudents.filter(item=>item.active),applyFilter=()=>{const query=search.value.trim().toLocaleLowerCase();const matches=active().filter(item=>!query||[item.name,item.external_ref,...(item.class_names||[])].some(value=>String(value||'').toLocaleLowerCase().includes(query)));table.replaceChildren(head,renewalStudentRows(matches,reviewerCampusId,workbenchDate));workbenchRecordCards(table);};
 search.addEventListener('input',applyFilter);table.append(head,renewalStudentRows(active(),reviewerCampusId,workbenchDate));const scroll=node('div',undefined,'table-scroll');scroll.append(table);const panel=node('section',undefined,'panel renewal-panel');panel.append(scroll);
 $('main').replaceChildren(...sections,filter,panel);
}
function openAdminRenewal(studentId,reviewerCampusId,workbenchDate){
 const student=adminStudents.find(item=>item.id===studentId&&item.active);if(!student)throw Error('学生资料已变化，请刷新后重新选择');
 if(student.balance_units==null)throw Error('期初课时待核对，请先由管理员核实余额');
 const courses=renewalCourses(student),content=directoryDialog('为学生办理续费');
 const summary=node('div',undefined,'renewal-form-summary');summary.append(node('strong',student.name+' · '+(student.external_ref||'无学号')),node('p',(student.class_names||[]).join('、')+' · 页面余额 '+teacherLessonHours(student.balance_units)),node('p','最终入账以服务器锁定的最新余额为准；历史续费单价不受以后调价影响。'));content.append(summary);
 const form=node('form',undefined,'workbench-grouped-form'),courseLabel=node('label','续费课程'),course=node('select');course.required=true;course.setAttribute('aria-label','续费课程');if(courses.length>1)course.append(new Option('请选择续费课程',''));for(const item of courses){const option=node('option',item.name);option.value=item.id;course.append(option);}courseLabel.append(course);form.append(courseLabel);
 const campusLabel=node('label','收费校区'),campus=node('select');campusLabel.append(campus);form.append(campusLabel);
 function updateCampus(){
  const eligible=adminClasses.filter(row=>(student.class_ids||[]).includes(row.id)&&row.course_id===course.value),options=new Map();
  for(const row of eligible)if(row.campus_id)options.set(row.campus_id,row.campus_name||row.name);
  campus.replaceChildren();if(options.size>1)campus.append(new Option('请选择收费校区',''));for(const [id,label] of options)campus.append(new Option(label,id));
  campus.required=options.size>1;campusLabel.hidden=options.size<=1;
 }
 course.addEventListener('change',updateCampus);updateCampus();
 const credits=registrationCreditInputs(form,'购买课时',0,11000000,'0');
 const price=field(form,'成交单价（元 / 课时）','number');price.min='0';price.max='1000000';price.step='0.01';price.required=true;price.inputMode='decimal';
 const amount=field(form,'实收金额（元）','number');amount.min='0';amount.max='1000000';amount.step='0.01';amount.required=true;amount.inputMode='decimal';
 const followupLabel=node('label','跟进老师'),followup=node('select');
 followup.setAttribute('aria-label','跟进老师');
 followupLabel.append(followup);form.append(followupLabel);
 const followupHint=node('p','跟进老师按收费校区和业务日期适用的规则计奖。','hint');form.append(followupHint);
 const occurred=field(form,'业务发生时间（北京时间）','datetime-local');occurred.value=chinaDateTimeLocal();
 const reportMonth=node('p',undefined,'hint');reportMonth.setAttribute('role','status');
 function showReportMonth(){
  const month=occurred.value.slice(0,7);
  reportMonth.textContent=month?'本笔计入 '+registrationMonthLabel(month)+' 月报。':'';
 }
 showReportMonth();
 const paymentDay=receiptDate(form,occurred);
 const source=field(form,'业务来源编号');source.maxLength=100;source.placeholder='例如：收费单据或业务流水编号';
 const reasonLabel=node('label','续费说明'),reason=node('textarea');reason.className='renewal-reason';reason.required=true;reason.maxLength=200;reason.value='续费课时入账';reasonLabel.append(reason);form.append(reasonLabel);
 const confirmation=node('label',undefined,'check renewal-confirmation'),check=node('input');check.type='checkbox';check.required=true;confirmation.append(check,node('span','已核对学生、课程、购买与赠送课时、实收金额、成交单价和业务来源编号'));form.append(confirmation);
 const confirmationHint=node('p','确认后增加学生课时，保存本笔收款和课程信息。','hint');
 const submit=node('button','确认续费并入账'),errorMessage=node('p',undefined,'workbench-inline-error');
 errorMessage.setAttribute('role','alert');submit.type='submit';submit.disabled=!courses.length;
 function group(title,...fields){const section=node('fieldset');section.append(node('legend',title),...fields);return section;}
 form.append(group('课程与金额',courseLabel,campusLabel,credits.paid.closest('label'),credits.gift.closest('label'),credits.summary,
  price.closest('label'),amount.closest('label')),
  group('经办信息',followupLabel,followupHint,occurred.closest('label'),paymentDay.closest('label'),reportMonth,source.closest('label'),reasonLabel),
  confirmation,confirmationHint,errorMessage);
 const footer=node('div',undefined,'renewal-submit-bar');footer.append(submit);form.append(footer);
 content.append(form);
 attachFormIssues(form);
 const write=registrationWriter(form,'/v1/admin/renewals');
 let amountTouched=false;
 const review=node('p',undefined,'hint renewal-confirmation');confirmation.before(review);
 function previewPayment(event){
  if(event.target===check)return;
  check.checked=false;
  const {purchased,gifted,total}=credits.read();
  review.textContent=[student.name,course.selectedOptions[0]?.text,campus.selectedOptions[0]?.text,occurred.value.slice(0,10),
   '购买 '+credits.paid.value+' + 赠送 '+credits.gift.value,
   Number.isSafeInteger(total)?'余额 '+teacherLessonHours(student.balance_units)+' → '+teacherLessonHours(student.balance_units+total):'请核对课时',
   amount.value?'实收 '+amount.value+' 元':'待填写实收','收款 '+paymentDay.value,source.value,amount.valueAsNumber>0?followup.selectedOptions[0]?.text:'无跟进奖励'].filter(Boolean).join(' · ');
 }
 for(const type of ['input','change'])form.addEventListener(type,previewPayment);
 function selectedCourse(){return courses.find(item=>item.id===course.value);}
 function defaultPrice(){const item=selectedCourse();price.value=item?(item.unit_price_cents/100).toFixed(2):'';if(!amountTouched)defaultAmount();}
 function updateFollowup(){followup.required=amount.valueAsNumber>0;followup.disabled=!followup.required;}
 let teacherRequest=0;
 async function listFollowupTeachers(){
  const request=++teacherRequest,chosen=followup.value,selected=campus.value;
  let options=renewalTeachers;
  if(selected&&!hasStaffRole('performance_reviewer')){
   followup.replaceChildren(new Option('正在加载跟进老师…',''));
   try{
    const data=await api('/v1/admin/teachers?campus_id='+encodeURIComponent(selected));
    if(request!==teacherRequest||!form.isConnected)return;
    options=data.items||[];
   }catch(error){
    if(request!==teacherRequest||!form.isConnected)return;
    followup.replaceChildren(new Option('加载失败，请重试',''));
    followupHint.replaceChildren(node('span',error.message),button('重试加载跟进老师',listFollowupTeachers,'secondary'));
    return;
   }
  }
  const teachers=options.filter(teacher=>!selected||teacher.campus_id===selected);
  followupHint.textContent=teachers.length?'可选择本校区及长期在本校区任教的老师。奖励按收费校区和业务日期核算。':'当前没有可选的跟进老师，请核对收费校区及任课关系。';
  followup.replaceChildren(new Option('请选择跟进老师',''));
  for(const teacher of teachers){
   const duplicated=teachers.some(other=>other.id!==teacher.id&&other.display_name===teacher.display_name);
   followup.append(new Option(duplicated?teacher.display_name+'（'+teacher.login+'）':teacher.display_name,teacher.id));
  }
  if(teachers.some(teacher=>teacher.id===chosen))followup.value=chosen;
 }
 function defaultAmount(){if(!selectedCourse()||!price.value){amount.value='';updateFollowup();return;}const paid=lessonHours(credits.read().purchased),unitPrice=Number(price.value);if(Number.isFinite(paid)&&paid>=0&&Number.isFinite(unitPrice))amount.value=(paid*unitPrice).toFixed(2);updateFollowup();}
 course.addEventListener('change',()=>{amountTouched=false;amount.setCustomValidity('');price.setCustomValidity('');defaultPrice();listFollowupTeachers().catch(error=>showError(error));});
 campus.addEventListener('change',()=>{listFollowupTeachers().catch(error=>showError(error));});
 credits.paid.addEventListener('input',()=>{amount.setCustomValidity('');if(!amountTouched)defaultAmount();});
 price.addEventListener('input',()=>{price.setCustomValidity('');if(!amountTouched)defaultAmount();});
 amount.addEventListener('input',()=>{amountTouched=true;amount.setCustomValidity('');updateFollowup();});
 defaultPrice();listFollowupTeachers().catch(error=>showError(error));updateFollowup();
 previewRegistrationReward(confirmation,reviewerCampusId,occurred,rule=>{
  if(!rule.renewal_cents)return '本校区不计续费奖励';
  if(!amount.value)return '请填写实收金额';
  if(amount.valueAsNumber===0)return '零元续费不计奖';
  return '跟进 '+(followup.value?followup.selectedOptions[0].text:'待选')+' '+teachingFeeMoney(rule.renewal_cents);
 });
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(submit.disabled)return;errorMessage.textContent='';
  const {purchased,gifted,total:added}=credits.read();
  const occurredAt=Math.floor(Date.parse(occurred.value+':00+08:00')/1000),amountCents=Math.round(Number(amount.value)*100),priceCents=Math.round(Number(price.value)*100);
  if(!Number.isSafeInteger(purchased)||purchased<0){credits.paid.setCustomValidity('请输入有效的购买课时');credits.paid.reportValidity();return;}
  if(!Number.isSafeInteger(gifted)||gifted<0||added<1||added>11000000){credits.gift.setCustomValidity('请核对赠送课时，购买和赠送的合计须大于 0 且在允许范围内');credits.gift.reportValidity();return;}
  if(!Number.isFinite(occurredAt)){occurred.setCustomValidity('请选择有效的业务发生时间');occurred.reportValidity();return;}occurred.setCustomValidity('');
  if(!/^\d+(?:\.\d{1,2})?$/.test(amount.value)||!Number.isSafeInteger(amountCents)||amountCents<0||amountCents>100000000){amount.setCustomValidity('实收金额须为 0 至 1000000 元，最多两位小数');amount.reportValidity();return;}amount.setCustomValidity('');
  if(purchased===0&&amountCents>0){amount.setCustomValidity('全部为赠送课时时，实收金额应为 0 元');amount.reportValidity();return;}
  if(!/^\d+(?:\.\d{1,2})?$/.test(price.value)||!Number.isSafeInteger(priceCents)||priceCents<0||priceCents>100000000){price.setCustomValidity('成交单价须为 0 至 1000000 元，最多两位小数');price.reportValidity();return;}price.setCustomValidity('');
  const payload={paid_on:paymentDay.value,student_id:student.id,course_id:course.value,...(campus.value?{campus_id:campus.value}:{}),units_added:added,gifted_units:gifted,amount_cents:amountCents,unit_price_cents:priceCents,occurred_at:occurredAt,source_ref:source.value.trim(),reason:reason.value.trim(),command_ref:''};
  if(reviewerCampusId)payload.campus_id=reviewerCampusId;
  if(amountCents>0)payload.followup_teacher_id=followup.value;
  if(!payload.course_id){course.setCustomValidity('学生当前没有可续费课程');course.reportValidity();return;}course.setCustomValidity('');
  if(!payload.source_ref){source.setCustomValidity('请填写业务来源编号');source.reportValidity();return;}source.setCustomValidity('');if(!payload.reason){reason.setCustomValidity('请填写续费说明');reason.reportValidity();return;}reason.setCustomValidity('');
  submit.disabled=true;
  const dialog=$('device-dialog'),close=$('close-dialog'),hold=event=>event.preventDefault();
  dialog.addEventListener('cancel',hold);close.disabled=true;
  try{
   const result=await write(payload);
   if(!dialog.open||!form.isConnected)return;
   dialog.close();
   const receipt={...result,student_name:student.name,occurred_at:result.occurred_at??occurredAt,units_added:result.units_added??added};
   await adminRenewalDashboard(reviewerCampusId,workbenchDate,receipt).catch(()=>{
    notify('续费已入账，计入 '+registrationMonthLabel(scheduleDateKey(receipt.occurred_at).slice(0,7))+'。请刷新查看。');
   });
  }catch(error){
   if(form.isConnected&&dialog.open){errorMessage.textContent=error.message||'续费未完成，请重试。';errorMessage.tabIndex=-1;errorMessage.focus();}
   else showError(error);
  }finally{dialog.removeEventListener('cancel',hold);close.disabled=false;submit.disabled=false;}
 });
 occurred.addEventListener('input',()=>{occurred.setCustomValidity('');showReportMonth();});source.addEventListener('input',()=>source.setCustomValidity(''));reason.addEventListener('input',()=>reason.setCustomValidity(''));
 if(!$('device-dialog').open)$('device-dialog').showModal();credits.paid.focus();
}
