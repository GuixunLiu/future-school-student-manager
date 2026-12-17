'use strict';
function entryLessonSummary(data,{preview=false,teacher=false}={}){
 const box=node('div',undefined,'entry-plan');
 const rows=data.lesson_details||[],next=rows.find(row=>!row.reason);
 const count=rows.filter(row=>!row.reason).length;
 const title=preview?'预计加入':'已加入';
 const text=!rows.length?(preview?'暂无未结束的课次，入班后等待排课。':'已入班，暂无可加入的课次，请留意后续排课。'):
  title+' '+count+' 节课'+(next?.ongoing?' · 正在上课':'');
 box.append(node('strong',text));
 if(!rows.length)return box;
 if(next)box.append(node('span',(next.ongoing?'本节':'首节')+' · '+monthlyTime(next.starts_at)+' · '+(next.teacher_names||'教师待确认')));
 const labels={manual:'手动排课，需单独核对',started:'已开课，纳新不自动补入',cancelled:'已取消',
  before_entry:'早于入班时间',not_automatic:'未开启自动扣课',no_charge_rule:'缺少扣课规则',mixed_charge_rule:'班内扣课规则不一致'};
 const skipped=rows.filter(row=>row.reason&&row.reason!=='cancelled');
 if(skipped.length)box.append(node('span',skipped.length+' 节未自动加入 · '+(labels[skipped[0].reason]||'请核对明细')));
 const list=node('details');
 list.append(node('summary','查看 '+rows.length+' 节课次明细'));
 for(const row of rows){
  const line=node('p');
  line.append(node('span',monthlyTime(row.starts_at)+' · '+(row.teacher_names||'教师待确认')),
   node('span',row.reason?'未加入 · '+(labels[row.reason]||'待核对'):title,row.reason?'muted':''));
  list.append(line);
 }
 if(teacher&&data.skipped_lessons)list.append(node('p','扣课规则需要校区管理员核对。'));
 box.append(list);
 if(!preview&&next&&(!teacher||next.assigned)&&!hasStaffRole('performance_reviewer')){
  box.append(button('查看'+(next.ongoing?'本':'首')+'节名单',async()=>{
   if(teacher)await openWorkbenchDetail(()=>teacherLesson(next.id,null,data.student_id),{section:'students'});
   else await openCancelledLesson(next,true,data.student_id);
  },'secondary'));
 }
 return box;
}

function previewEntryLessons(form,select,{teacher=false,campusId=null}={}){
 const host=node('div',undefined,'enrollment-wide entry-preview');
 host.setAttribute('aria-live','polite');
 form.append(host);
 let version=0;
 async function load(){
  const revision=++version;
  host.replaceChildren();
  if(!select.value)return;
  const query=new URLSearchParams({class_id:select.value,...(campusId?{campus_id:campusId}:{})});
  host.append(node('p','正在查看班级课次…'));
  try{
   const data=await api('/v1/'+(teacher?'teacher':'admin')+'/enrollment-preview?'+query);
   if(version===revision&&form.isConnected)host.replaceChildren(entryLessonSummary(data,{teacher,preview:true}));
  }catch{
   if(version===revision&&form.isConnected)host.replaceChildren(node('p','暂时无法预览，保存后请核对实际名单。'),button('重试预览',load,'secondary'));
  }
 }
 select.addEventListener('change',load);load();
}

function locateEntryStudent(row){
 if(!row){notify('当前名单已变化，未找到该学生，请核对班级。');return;}
 row.tabIndex=-1;row.focus({preventScroll:true});row.scrollIntoView({block:'center'});
}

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
function receiptDate(form,occurred){
 const date=field(form,'收款日期','date');
 date.max=chinaToday();
 if(occurred){
  let edited=false;
  date.value=occurred.value.slice(0,10);
  date.addEventListener('input',()=>{edited=true;});
  occurred.addEventListener('input',()=>{if(!edited)date.value=occurred.value.slice(0,10);});
 }
 date.addEventListener('input',()=>date.setCustomValidity(date.value>date.max?'收款日期不能晚于今天':''));
 return date;
}

// Keep the exact submitted contents in this form only. Recovery never writes.
function registrationWriter(form,path,{method='POST',sourceRef}={}){
 let lastKey='',request=null,unresolved=false;
 const receiptRef=()=>sourceRef??request.source_ref;
 const session=identity,context=workbenchRoute;
 const progress=node('p','','registration-progress');
 progress.setAttribute('role','status');form.before(progress);
 const current=()=>session===identity&&context===workbenchRoute&&form.isConnected;
 async function send(check){
  if(!current())throw Error('工作台已切换，请核对原登记记录。');
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),check?10000:20000);
  try{return await api(path+(check?'/check':''),request,check?'POST':method,workbenchRole,workbenchCampus,controller.signal);}
  finally{clearTimeout(timer);}
 }
 async function recover(){
  progress.textContent='正在按原操作编号核对入账结果…';
  let result;
  try{result=await send(true);}
  catch{throw Error('暂时无法确认是否入账，请保留本页，网络恢复后再次点击确认查单。原凭证 '+receiptRef()+'。');}
  if(!current())throw Error('工作台已切换，请核对原登记记录。');
  if(result.found===true&&result.receipt?.accepted&&result.receipt.source_ref===receiptRef()){
   unresolved=false;return result.receipt;
  }
  if(result.found!==false)throw Error('未能核对回执，请先查看月报中的原凭证。');
  return null;
 }
 return async payload=>{
  const key=JSON.stringify({...payload,command_ref:undefined});
  form.inert=true;form.setAttribute('aria-busy','true');
  try{
   if(unresolved){
    const prior=await recover();
    if(prior){
     if(key!==lastKey){
      unresolved=true;
      throw Error('上次凭证 '+receiptRef()+' 已入账，当前改动未提交。请查看原单，另办新单请重新进入登记页。');
     }
     return prior;
    }
    if(key!==lastKey)throw Error('上次登记尚未确认。请还原原内容再试，或先去月报核对原凭证 '+receiptRef()+'。');
   }
   if(key!==lastKey){
    request={...payload,command_ref:runtimeRequestRef()};lastKey=key;
   }
   progress.textContent='正在登记，请稍候…';
   try{
    try{return await send(false);}
    catch(error){
     if(error.code!=='shared_registration_source'||!current())throw error;
     if(!window.confirm(error.message+'\n\n凭证 '+request.source_ref+'\n只有确认属于不同业务、金额没有重复计算时，才可继续登记。'))throw Object.assign(Error('已取消登记，请核对收款凭证。'),{cancelled:true});
     request.shared_source_confirmed=true;
     return await send(false);
    }
   }catch(error){
    if(error.cancelled||(error.status>=400&&error.status<500&&error.status!==408))throw error;
    unresolved=true;
    const prior=await recover();
    if(prior)return prior;
    throw Error('暂未查到本笔登记。请保留原内容，再次确认时会先查单，并沿用同一操作编号。');
   }
  }finally{progress.textContent='';form.inert=false;form.removeAttribute('aria-busy');}
 };
}

async function adminEnrollmentDashboard(receipt=null,workbenchDate=null,campusId=null,linked=null,initialClass=null){
 const reviewer=hasStaffRole('performance_reviewer');
 if(!reviewer&&!hasStaffRole('campus_admin'))throw Error('需要校区管理员或绩效审核员身份');
 const options=reviewer?await reviewerRegistrationOptions('enrollment',campusId):null;
 const [data,teachers]=reviewer?[{items:options.classes||[]},{items:options.teachers||[]}]:
  await Promise.all([api('/v1/admin/classes'),api('/v1/admin/teachers')]);adminIdentity();
 const heading=node('div',undefined,'runtime-summary'),copy=node('div');copy.append(node('h1','纳新登记'),node('p','登记本校区新生并建立期初课时。按办理校区和业务日期计奖，需计奖时由独立绩效审核员复核。'));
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
  done.append(node('p','实收 '+monthlyReceipt(receipt.amount_cents)+(receipt.lesson_details?'':' · '+(receipt.lesson_count?
   '已加入 '+receipt.lesson_count+' 节未来课次':'已入班，未自动加入课次，请查看课表。'))));
  if(receipt.lesson_details)done.append(entryLessonSummary(receipt));
  const day=scheduleDateKey(receipt.occurred_at),month=day.slice(0,7);
  done.append(node('p','收款日期 '+(receipt.paid_on||'未记录')+' · 凭证 '+(receipt.source_ref||'未记录')));
  receiptActions.append(button('查看'+registrationMonthLabel(month)+'月报',()=>goWorkbenchSection(reviewer?'registration-month':'monthly',{
   action:reviewer?()=>workbenchEnrollment(day,true,{campusId}):()=>adminMonthlyReport(month),
  })));
  if(!reviewer)receiptActions.append(button('同步后续课次',()=>adminRosterSyncDashboard(receipt.student_id),'secondary'));
  receiptActions.append(button('继续招新',()=>adminEnrollmentDashboard(null,workbenchDate,campusId),'secondary'));done.append(receiptActions);sections.push(done);}
 const panel=node('section',undefined,'panel enrollment-panel'),form=node('form',undefined,'enrollment-form');
 if(!data.items.length){panel.append(node('div','尚未建立班级，不能办理招新入班。','empty'));$('main').replaceChildren(...sections,panel);return;}
 const classLabel=node('label','入班班级'),classSelect=node('select');classSelect.required=true;classSelect.setAttribute('aria-label','入班班级');if(data.items.length>1)classSelect.append(new Option('请选择入班班级',''));for(const item of data.items){const option=node('option',item.name+(item.course_name?' · '+item.course_name:''));option.value=item.id;classSelect.append(option);}classLabel.append(classSelect);form.append(classLabel);
 if(initialClass)classSelect.value=initialClass;
 const name=field(form,'学生姓名');name.maxLength=80;name.autocomplete='off';
 if(linked){
  name.value=linked.source.name;name.readOnly=true;
  classSelect.prepend(new Option('请选择新课程所在班级',''));classSelect.value='';
  form.prepend(node('p','关联原学号 '+linked.source.external_ref+'。本次作为一笔纳新登记，按校区规则计奖。请填写新学号并单独录入该课程课时。已有档案请返回课程账户直接关联。','hint enrollment-wide'));
 }
 previewEntryLessons(form,classSelect,{campusId});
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
 const amount=field(form,'实收金额（元）','number');
 Object.assign(amount,{min:'0',max:'10000000',step:'0.01',inputMode:'decimal'});
 const paymentDay=receiptDate(form,occurred);
 const note=field(form,'零元原因','text');note.maxLength=200;
 const updateNote=()=>{note.required=amount.valueAsNumber===0;note.closest('label').hidden=!note.required;};
 amount.addEventListener('input',updateNote);updateNote();
 const source=field(form,'报名或收款凭证编号');source.maxLength=100;source.placeholder='填写已确认报名单据或收款流水编号';
 const reasonLabel=node('label','入班说明','enrollment-wide'),reason=node('textarea');reason.className='enrollment-reason';reason.required=true;reason.maxLength=200;reason.value='新生入班期初课时';reasonLabel.append(reason);form.append(reasonLabel);
 const confirmation=node('label',undefined,'check renewal-confirmation enrollment-wide'),check=node('input');check.type='checkbox';check.required=true;confirmation.append(check,node('span','已核对学生、学号、入班班级、购买与赠送课时、实收金额和来源编号'));form.append(confirmation);
 const hint=node('p','系统会加入符合条件的未来自动排课名单，不回填历史签到。期初欠课允许填负数。','hint enrollment-wide');form.append(hint);
 const submit=node('button','确认招新并入班');submit.type='submit';form.append(submit);panel.append(form);sections.push(panel);$('main').replaceChildren(...sections);
 const review=node('p','请填写收款信息并核对入班班级','hint enrollment-wide');
 confirmation.before(review);
 previewRegistrationReward(confirmation,campusId,occurred,rule=>{
  if(!rule.enrollment_cents)return '本校区不计纳新奖励';
  const share=Math.floor(rule.enrollment_cents*rule.referral_percent/100);
  const recipient=control=>control.value?control.selectedOptions[0].text:'待选';
  return '推荐 '+recipient(recommended)+' '+teachingFeeMoney(share)+' · 试听 '+recipient(trial)+' '+teachingFeeMoney(rule.enrollment_cents-share);
 });
 for(const type of ['input','change'])form.addEventListener(type,event=>{
  if(event.target===check)return;
  check.checked=false;
  review.textContent=[name.value,classSelect.selectedOptions[0]?.text,occurred.value.slice(0,10),
   '购买 '+credits.paid.value+' + 赠送 '+credits.gift.value,'实收 '+(amount.value||'未填')+' 元',
   '收款 '+paymentDay.value,'推荐 '+recommended.selectedOptions[0]?.text,'试听 '+trial.selectedOptions[0]?.text,source.value].join(' · ');
 });
 attachFormIssues(form);
 const clearDraft=trackWorkbenchForm(form);
 const write=registrationWriter(form,'/v1/admin/students');
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(submit.disabled)return;
  const {purchased,gifted,total:opening}=credits.read(),occurredAt=Math.floor(Date.parse(occurred.value+':00+08:00')/1000);
  if(!Number.isSafeInteger(purchased)||purchased < -1000000||purchased>10000000){credits.paid.setCustomValidity('请输入有效的购买课时');credits.paid.reportValidity();return;}
  if(!Number.isSafeInteger(gifted)||gifted<0||opening>10000000){credits.gift.setCustomValidity('请核对赠送课时和期初入账合计');credits.gift.reportValidity();return;}
  if(!Number.isFinite(occurredAt)){occurred.setCustomValidity('请选择有效的业务发生时间');occurred.reportValidity();return;}occurred.setCustomValidity('');
  const payload={class_id:classSelect.value,name:name.value.trim(),grade:grade.value.trim(),contact:contact.value.trim(),
   ...(reviewer?{campus_id:campusId}:{}),
   ...(linked?{linked_student_id:linked.source.id,account_version:linked.version}:{}),
   paid_on:paymentDay.value,amount_cents:Math.round(amount.valueAsNumber*100),...(note.required?{payment_note:note.value.trim()}:{}),
   recommended_teacher_id:recommended.value,trial_teacher_id:trial.value,
   external_ref:external.value.trim(),opening_units:opening,gifted_units:gifted,occurred_at:occurredAt,source_ref:source.value.trim(),reason:reason.value.trim(),command_ref:''};
  if(!payload.name){name.setCustomValidity('请填写学生姓名');name.reportValidity();return;}name.setCustomValidity('');if(!payload.external_ref){external.setCustomValidity('请填写学生学号');external.reportValidity();return;}external.setCustomValidity('');
  if(!payload.source_ref){source.setCustomValidity('请填写业务来源编号');source.reportValidity();return;}source.setCustomValidity('');if(!payload.reason){reason.setCustomValidity('请填写入班说明');reason.reportValidity();return;}reason.setCustomValidity('');
  submit.disabled=true;
  try{
   const result=await write(payload);
   if(!form.isConnected)return;
   clearDraft();
   try{await adminEnrollmentDashboard(result,workbenchDate,campusId);}
   catch{
    form.inert=true;
    showError(Error('凭证 '+result.source_ref+' 已入账，回执页面刷新失败，请在月报查看。'));return;
   }
   notify((result.duplicate?'该新生已登记，未重复建档。':'招新成功，')+result.name+' 已加入 '+result.class_name+'，期初 '+teacherLessonHours(result.balance_units));
  }catch(error){if(form.isConnected)showError(error);}
  finally{submit.disabled=false;}
 });
 for(const input of [name,external,occurred,source,reason])input.addEventListener('input',()=>input.setCustomValidity(''));
}

function fillEnrollmentPayment(item,refresh){
 const dialog=$('device-dialog'),close=$('close-dialog'),context=workbenchRoute,session=identity;
 const content=directoryDialog('仅补录纳新实收'),form=node('form',undefined,'directory-form');
 content.append(node('p',[item.student_name,item.campus_name,item.class_name||item.course_name,scheduleDateKey(item.occurred_at)].filter(Boolean).join(' · ')),
  node('p','原凭证 · '+item.source_ref),
  node('p','只补实收和收款日期，仍按原业务日期归月。课时、入班、奖励不变。','hint'));
 const amount=field(form,'实收金额（元）','number'),paymentDay=receiptDate(form),note=field(form,'核对凭证与补录原因');
 attachFormIssues(form);
 Object.assign(amount,{min:'0',max:'10000000',step:'0.01',inputMode:'decimal'});note.maxLength=200;
 const submit=node('button','确认补录金额'),error=node('p',undefined,'error');
 submit.type='submit';note.closest('label').classList.add('payment-note');
 error.setAttribute('role','alert');error.hidden=true;
 const preview=node('p',undefined,'hint');preview.setAttribute('role','status');
 function update(){
  note.setCustomValidity(note.value&&!note.value.trim()?'请填写凭证和补录原因':'');
  preview.textContent=amount.value&&amount.validity.valid?
   (amount.valueAsNumber===0?'将登记为零元，请在补录原因中说明。':'本次实收 '+monthlyReceipt(Math.round(amount.valueAsNumber*100)))+
   (paymentDay.value?' · 收款日 '+paymentDay.value:''):'请按原收款凭证填写，未知金额请留待核实。';
 }
 form.addEventListener('input',update);update();
 form.append(preview,error,submit);content.append(form);
 const write=registrationWriter(form,'/v1/workbench/enrollment/'+encodeURIComponent(item.id)+'/payment',
  {method:'PUT',sourceRef:item.source_ref});
 const current=()=>session===identity&&context===workbenchRoute&&dialog.open;
 function guard(event){
  if(!form.isConnected||!current())return;
  if(submit.disabled||([amount,paymentDay,note].some(control=>control.value)&&
     !window.confirm('关闭会丢失填写内容。若提交后网络中断，请取消关闭并核对原单。确定关闭吗？'))){
   event.preventDefault();event.stopImmediatePropagation();
  }
 }
 close.addEventListener('click',guard,true);dialog.addEventListener('cancel',guard);
 dialog.addEventListener('close',()=>{
  close.removeEventListener('click',guard,true);dialog.removeEventListener('cancel',guard);
 },{once:true});
 dialog.showModal();amount.focus();
 form.onsubmit=async e=>{
  e.preventDefault();if(submit.disabled)return;submit.disabled=true;error.hidden=true;error.textContent='';
  try{
   const saved=await write({amount_cents:Math.round(amount.valueAsNumber*100),paid_on:paymentDay.value,note:note.value.trim()});
   if(!current()||!form.isConnected)return;
   const receipt=directoryDialog('已补录实收'),status=node('p','正在刷新明细…');
   status.setAttribute('role','status');
   receipt.append(node('p',item.student_name+' · 原凭证 '+saved.source_ref),
    node('p','实收 '+monthlyReceipt(saved.amount_cents)+' · 收款日 '+saved.paid_on,'hint'),
    node('p','本次未增加课时，也未重复计奖。'),status);
   close.focus();
   const retry=button('重新刷新明细',reload,'secondary');
   async function reload(){
    retry.disabled=true;
    try{await refresh();status.textContent='明细已刷新。';retry.remove();}
    catch{status.textContent='补录已成功，明细刷新失败。无需再次补录。';receipt.append(retry);}
    finally{retry.disabled=false;}
   }
   await reload();
  }catch(err){error.textContent=err.message;error.hidden=false;error.tabIndex=-1;error.focus();}
  finally{submit.disabled=false;}
 };
}

function registrationRate(rates,date,campusId){
 return rates?.find(row=>(!campusId||row.campus_id===campusId)&&row.starts_on<=date);
}
function previewRegistrationReward(anchor,campusId,occurred,describe){
 const hint=node('p','正在查询本校区奖励标准…','hint enrollment-wide');
 anchor.before(hint);
 const update=rates=>{
  const date=occurred.value.slice(0,10),rule=registrationRate(rates,date,campusId);
  hint.textContent=!date?'选择业务日期后可查看预计奖励。':!rule?'该日期未设置校区奖励规则，请联系老板核对。':
   '预计奖励 · '+describe(rule)+'（按业务日期核算，最终以入账记录为准）';
 };
 api('/v1/workbench/registration-rates'+(campusId?'?campus_id='+encodeURIComponent(campusId):'')).then(({items})=>{
  if(!hint.isConnected)return;
  update(items);
  for(const type of ['input','change'])anchor.closest('form').addEventListener(type,()=>update(items));
 }).catch(()=>{hint.textContent='奖励标准暂时无法载入，请刷新核对。';});
}
