'use strict';
function reviewerRegistrationOptions(kind,campusId){
 return api('/v1/workbench/registration-options?'+new URLSearchParams({kind,...(campusId?{campus_id:campusId}:{})}));
}
function reviewerRegistrationCampus(campuses,campusId,open){
 const panel=node('section',undefined,'panel'),form=node('form',undefined,'toolbar');
 const label=node('label','办理校区'),select=node('select');
 select.setAttribute('aria-label','办理校区');select.required=true;
 select.append(new Option('请选择校区',''));
 for(const campus of campuses)select.append(new Option(campus.name,campus.id));
 select.value=campusId||'';label.append(select);
 const submit=node('button','选择校区');submit.type='submit';form.append(label,submit);panel.append(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(submit.disabled)return;
  select.disabled=submit.disabled=true;
  try{await open(select.value);}catch(error){showError(error);}finally{select.disabled=submit.disabled=false;}
 });
 return panel;
}
async function adminEnrollmentDashboard(receipt=null,workbenchDate=null,campusId=null){
 const reviewer=hasStaffRole('performance_reviewer');
 if(!reviewer&&!hasStaffRole('campus_admin'))throw Error('需要校区管理员或绩效审核员身份');
 const options=reviewer?await reviewerRegistrationOptions('enrollment',campusId):null;
 const [data,teachers]=reviewer?[{items:options.classes||[]},{items:options.teachers||[]}]:
  await Promise.all([api('/v1/admin/classes'),api('/v1/admin/teachers')]);adminIdentity();
 const heading=node('div',undefined,'runtime-summary'),copy=node('div');copy.append(node('h1','纳新登记'),node('p','登记本校区新生并建立期初课时。录入后由绩效审核员核对纳新奖励。'));
 if(reviewer&&campusId)copy.append(node('p','当前办理校区 · '+options.campuses.find(campus=>campus.id===campusId).name));
 const previous=()=>adminEnrollmentDashboard(null,workbenchDate,campusId);
 const actions=node('div',undefined,'toolbar');actions.append(workbenchHomeButton(),
  button('续费登记',()=>goWorkbenchSection('renewal',{action:()=>adminRenewalDashboard(campusId,workbenchDate),previous}),'secondary'),
  button(reviewer?'月度看板':'招新续费月报',()=>goWorkbenchSection(reviewer?'registration-month':'monthly',{
   action:reviewer?()=>monthlyRegistrationBoard(workbenchDate||chinaToday()):undefined,previous,
  }),'secondary'));
 heading.append(copy,actions);
 const sections=[heading];
 if(reviewer){
  sections.push(reviewerRegistrationCampus(options.campuses,campusId,next=>goWorkbenchSection('enrollment',{
   action:()=>adminEnrollmentDashboard(null,workbenchDate,next),
  })));
  if(!campusId){$('main').replaceChildren(...sections);return;}
 }
 if(receipt){const done=node('section',undefined,'panel enrollment-receipt'),receiptActions=node('div',undefined,'toolbar');done.append(node('h2','招新登记完成'),node('p',receipt.name+'（'+receipt.external_ref+'）已加入“'+receipt.class_name+'”，期初余额 '+teacherLessonHours(receipt.balance_units)+'。'),node('p','学生编号：'+receipt.student_id));
  done.append(node('p',registrationHours(receipt.opening_units??receipt.balance_units,receipt.gifted_units)));
  if(!reviewer)receiptActions.append(button('同步后续课次',()=>adminRosterSyncDashboard(receipt.student_id)));
  receiptActions.append(button('继续招新',()=>adminEnrollmentDashboard(null,workbenchDate,campusId),'secondary'));done.append(receiptActions);sections.push(done);}
 const panel=node('section',undefined,'panel enrollment-panel'),form=node('form',undefined,'enrollment-form');
 if(!data.items.length){panel.append(node('div','尚未建立班级，不能办理招新入班。','empty'));$('main').replaceChildren(...sections,panel);return;}
 const classLabel=node('label','入班班级'),classSelect=node('select');classSelect.required=true;classSelect.setAttribute('aria-label','入班班级');for(const item of data.items){const option=node('option',item.name+(item.course_name?' · '+item.course_name:''));option.value=item.id;classSelect.append(option);}classLabel.append(classSelect);form.append(classLabel);
 const name=field(form,'学生姓名');name.maxLength=80;name.autocomplete='off';
 const grade=field(form,'年级'),contact=field(form,'联系电话','tel');
 grade.maxLength=contact.maxLength=40;
 const external=field(form,'学生学号');external.maxLength=80;external.placeholder='机构内唯一学号';external.autocomplete='off';
 const choices=teachers.items.filter(item=>item.active!==false).map(item=>[item.id,item.display_name]);
 if(!choices.length){
  panel.append(node('p','请先为校区开通教师账号，再登记新生。','empty'));
  $('main').replaceChildren(...sections,panel);return;
 }
 const recommended=staffSelect(form,'推荐教师',choices),trial=staffSelect(form,'体验课教师',choices);
 const credits=registrationCreditInputs(form,'购买课时（欠课填负数）',-1000000,10000000,'0');
 credits.summary.classList.add('enrollment-wide');
 const occurred=field(form,'业务发生时间（北京时间）','datetime-local');occurred.value=chinaDateTimeLocal();
 const source=field(form,'报名或收款凭证编号');source.maxLength=100;source.placeholder='填写已确认报名单据或收款流水编号';
 const reasonLabel=node('label','入班说明','enrollment-wide'),reason=node('textarea');reason.className='enrollment-reason';reason.required=true;reason.maxLength=200;reason.value='新生入班期初课时';reasonLabel.append(reason);form.append(reasonLabel);
 const confirmation=node('label',undefined,'check renewal-confirmation enrollment-wide'),check=node('input');check.type='checkbox';check.required=true;confirmation.append(check,node('span','已核对学生、学号、入班班级、购买与赠送课时和来源编号'));form.append(confirmation);
 const hint=node('p','只建立学生当前班级，不回填历史签到，也不修改已生成课次的应到名单。期初欠课可填负数；本操作不记录金额。','hint enrollment-wide');form.append(hint);
 const submit=node('button','确认招新并入班');submit.type='submit';form.append(submit);panel.append(form);sections.push(panel);$('main').replaceChildren(...sections);
 const clearDraft=trackWorkbenchForm(form);
 let previousPayload='',commandRef='';
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(submit.disabled)return;
  const {purchased,gifted,total:opening}=credits.read(),occurredAt=Math.floor(Date.parse(occurred.value+':00+08:00')/1000);
  if(!Number.isSafeInteger(purchased)||purchased < -1000000||purchased>10000000){credits.paid.setCustomValidity('请输入有效的购买课时');credits.paid.reportValidity();return;}
  if(!Number.isSafeInteger(gifted)||gifted<0||opening>10000000){credits.gift.setCustomValidity('请核对赠送课时和期初入账合计');credits.gift.reportValidity();return;}
  if(!Number.isFinite(occurredAt)){occurred.setCustomValidity('请选择有效的业务发生时间');occurred.reportValidity();return;}occurred.setCustomValidity('');
  const payload={class_id:classSelect.value,name:name.value.trim(),grade:grade.value.trim(),contact:contact.value.trim(),
   ...(reviewer?{campus_id:campusId}:{}),
   recommended_teacher_id:recommended.value,trial_teacher_id:trial.value,
   external_ref:external.value.trim(),opening_units:opening,gifted_units:gifted,occurred_at:occurredAt,source_ref:source.value.trim(),reason:reason.value.trim(),command_ref:''};
  if(!payload.name){name.setCustomValidity('请填写学生姓名');name.reportValidity();return;}name.setCustomValidity('');if(!payload.external_ref){external.setCustomValidity('请填写学生学号');external.reportValidity();return;}external.setCustomValidity('');
  if(!payload.source_ref){source.setCustomValidity('请填写业务来源编号');source.reportValidity();return;}source.setCustomValidity('');if(!payload.reason){reason.setCustomValidity('请填写入班说明');reason.reportValidity();return;}reason.setCustomValidity('');
  const serialized=JSON.stringify({...payload,command_ref:undefined});if(serialized!==previousPayload){commandRef=runtimeRequestRef();previousPayload=serialized;}payload.command_ref=commandRef;submit.disabled=true;form.setAttribute('aria-busy','true');
  try{const result=await api('/v1/admin/students',payload);clearDraft();await adminEnrollmentDashboard(result,workbenchDate,campusId);notify((result.duplicate?'该新生已登记，未重复建档。':'招新成功：')+result.name+' 已加入 '+result.class_name+'，期初 '+teacherLessonHours(result.balance_units));}
  catch(error){showError(error);}finally{submit.disabled=false;form.removeAttribute('aria-busy');}
 });
 for(const input of [name,external,occurred,source,reason])input.addEventListener('input',()=>input.setCustomValidity(''));
}
