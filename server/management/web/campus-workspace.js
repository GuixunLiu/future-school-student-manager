'use strict';
const staffRoleNames={owner:'老板',account_admin:'系统管理员',campus_admin:'校区管理员',performance_reviewer:'绩效审核员'};
const feeReviewStatus={submitted:'待审核',returned:'已退回',approved:'审核通过',settled:'已确认结算'};
const hasStaffRole=role=>identity.roles.includes(role);
const usesOwnerDuties=()=>identity?.owner_manages_operations===true;
const ownerManagesOrganization=()=>usesOwnerDuties()&&hasStaffRole('owner');

function campusHeading(title,description){
 const heading=node('div',undefined,'runtime-summary teacher-heading'),copy=node('div');
 copy.append(node('h1',title),node('p',description));heading.append(copy);return heading;
}

async function ownerStaffDashboard(){
 const readOnly=hasStaffRole('owner')&&!ownerManagesOrganization();
 const endpoint=hasStaffRole('owner')?'/v1/owner/staff-access':'/v1/admin/staff-access';
 const [staff,campuses]=await Promise.all([api(endpoint),api('/v1/admin/campuses')]);
 adminIdentity();
 const heading=campusHeading(readOnly?'身份与操作记录':'管理权限','校区管理员管理绑定校区，绩效审核员可核对全部校区的课时费。');
 const actions=node('div',undefined,'toolbar teacher-actions');
 actions.append(button('返回工作台',dashboard,'secondary'),button('操作记录',ownerAccessAudit,'secondary'));
 if(ownerManagesOrganization())actions.append(button('校区奖励规则',()=>openRewardRules().catch(showError),'secondary'));
 if(!readOnly)actions.append(button('分配管理权限',()=>openStaffAccess(null,campuses.items)));
 heading.append(actions);
 const section=node('section',undefined,'panel'),list=node('div',undefined,'device-list');
 for(const item of staff.items){
  const row=node('article',undefined,'item');
  const scope=[item.campus_name,...(item.additional_campus_ids||[]).map(id=>campuses.items.find(c=>c.id===id)?.name)].filter(Boolean);
  row.append(node('h2',item.display_name),node('p',[item.login,staffRoleNames[item.role]||'未分配管理权限',scope.join('、')].filter(Boolean).join(' · ')));
  if(!readOnly&&item.role!=='owner'&&item.editable!==false){
   row.append(button('调整权限',()=>openStaffAccess(item,campuses.items),'secondary'));
  }
  list.append(row);
 }
 section.append(list);$('main').replaceChildren(heading,section);
}

async function ownerAccessAudit(){
 const {items}=await api('/v1/owner/access-audit');
 const names={staff_owner_provisioned:'启用老板账号',staff_access_set:'调整管理权限',class_campus_assigned:'确认校区归属',
  account_admin_retired:'停用旧系统管理员身份',
  course_teaching_fee_changed:'调整课程费率',course_fee_proposed:'申请费率',course_fee_proposal_approved:'批准费率',
  course_fee_proposal_returned:'退回费率',teaching_fees_submitted:'提交课时费审核',teaching_fees_returned:'退回课时费',
  teaching_fees_approved:'课时费审核通过',teaching_fees_settled:'确认月度结算',lesson_substitution_changed:'调整代课',
  student_class_approved:'确认学生调班',student_class_rejected:'退回调班申请',
  cross_campus_lesson_approved:'确认跨校区代课',cross_campus_lesson_rejected:'退回跨校区代课',
  teacher_account_approved:'开通教师账号',teacher_account_rejected:'退回教师开户申请',payroll_published:'发放工资单',
  workbench_configured:'修改填报设置',workbench_submitted:'提交工作材料',workbench_approved:'审核工作材料',
  workbench_returned:'退回工作材料',workbench_published:'发布 KPI',workbench_renewal_supplemented:'补填续费资料',
  reward_adjustment_requested:'申请调整奖励',reward_adjustment_withdrawn:'撤回奖励调整',
  reward_adjustment_approved:'通过奖励调整',reward_adjustment_rejected:'驳回奖励调整',
  enrollment_bonus_confirmed:'确认纳新奖励',enrollment_bonus_excluded:'排除纳新奖励'};
 const heading=campusHeading('操作记录','最近 100 条管理操作。');
 heading.append(button('返回权限管理',ownerStaffDashboard,'secondary'));
 const section=node('section',undefined,'panel teaching-fee-list');
 for(const item of items){
  const row=node('article',undefined,'item');
  row.append(node('strong',names[item.action]),node('p',scheduleDateKey(item.created_at)+' '+lessonTime(item.created_at)+' · '+(item.operator||'系统')));
  if(item.reason)row.append(node('p',item.reason));
  section.append(row);
 }
 if(!items.length)section.append(node('p','暂无操作记录。'));
 $('main').replaceChildren(heading,section);
}

function openStaffAccess(item,campuses){
 const content=directoryDialog(item?'调整管理权限':'分配管理权限'),form=node('form',undefined,'directory-form');
 const loginField=field(form,'登录账号');loginField.maxLength=64;
 if(item){loginField.value=item.login;loginField.readOnly=true;}
 const roleLabel=node('label','身份'),role=node('select');
 role.setAttribute('aria-label','身份');
 if(!usesOwnerDuties())role.append(new Option('系统管理员','account_admin'));
 role.append(new Option('校区管理员','campus_admin'),new Option('绩效审核员','performance_reviewer'),new Option('撤销管理权限',''));
 role.value=item?.role||'campus_admin';roleLabel.append(role);form.append(roleLabel);
 const campus=campusField(form,campuses,item?.campus_id||'','主管理校区');
 const extraPanel=node('fieldset',undefined,'class-options directory-confirm'),extras=[];
 extraPanel.append(node('legend','同时管理的校区'));
 for(const entry of campuses){
  const label=node('label'),choose=node('input');
  choose.type='checkbox';choose.value=entry.id;choose.checked=(item?.additional_campus_ids||[]).includes(entry.id);
  label.append(choose,node('span',entry.name));extraPanel.append(label);extras.push(choose);
 }
 form.append(extraPanel);
 function updateCampus(){
  const needed=role.value==='campus_admin';campus.disabled=!needed;campus.parentElement.hidden=!needed;
  extraPanel.hidden=!needed||extras.every(choice=>choice.value===campus.value);
  for(const choice of extras){
   const allowed=needed&&choice.value!==campus.value;
   choice.disabled=!allowed;choice.parentElement.hidden=!allowed;
  }
 }
 role.addEventListener('change',updateCampus);campus.addEventListener('change',updateCampus);updateCampus();
 let name;
 if(!item){
  form.append(node('p','为已有账号分配身份时，保留原密码。创建新管理账号时，请填写姓名。新账号将生成 24 小时有效的一次性激活码。','hint'));
  name=field(form,'姓名');name.required=false;name.maxLength=80;

 }
 const reason=scheduleReason(form,'操作原因','例如：负责北校区日常教务');
 const submit=node('button','保存权限');submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{
   const selected=extras.filter(choice=>!choice.disabled&&choice.checked).map(choice=>choice.value);
   const saved=await api('/v1/admin/staff-access',{
    login:loginField.value.trim(),user_id:item?.id||null,role:role.value||null,
    campus_id:campus.disabled?null:campus.value,display_name:name?.value.trim()||null,
    additional_campus_ids:item||selected.length?selected:null,
    reason:reason.value.trim()},'PUT');
   $('device-dialog').close();presentActivation(saved);await ownerStaffDashboard();notify('管理权限已更新');
  }catch(error){showError(error);}finally{submit.disabled=false;}
 });
}

async function openClassCampus(item){
 const {items}=await api('/v1/admin/campuses');
 if(!items.length){notify('请先在账号管理中创建校区');return;}
 const content=directoryDialog('核对校区归属 · '+item.name),form=node('form',undefined,'directory-form');
 const campus=campusField(form,items,item.campus_id||'','班级校区');
 if(item.campus_id)campus.disabled=true;
 const label=node('label',undefined,'check directory-confirm'),history=node('input');history.type='checkbox';
 label.append(history,node('span','已核对，尚未归属的历史课次也属于这个校区'));form.append(label);
 const reason=scheduleReason(form,'归属依据','例如：已核对班级及历史课表');
 const submit=node('button','保存校区归属');submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{
   await api('/v1/owner/classes/'+encodeURIComponent(item.id)+'/campus',{
    campus_id:campus.value,include_history:history.checked,reason:reason.value.trim()
   },'PUT');
   $('device-dialog').close();await adminDirectoryDashboard('classes');notify('校区归属已保存');
  }catch(error){showError(error);}finally{submit.disabled=false;}
 });
}

function renderFeeSnapshot(data){
 const section=node('section',undefined,'panel');
 section.append(node('h2',data.start+' 至 '+data.end),node('p','合计 '+teachingFeeMoney(data.total_cents)));
 if(!data.items.length)section.append(node('p','本期没有授课记录。','hint'));
 for(const item of data.items){
  const list=node('ul');
  for(const lesson of item.lessons){
   const rate=lesson.rate_cents===null?'费率待核算':teachingFeeMoney(lesson.rate_cents)+' × '+lesson.arrived_count+' = '+teachingFeeMoney(lesson.total_cents);
   list.append(node('li',scheduleDateKey(lesson.starts_at)+' '+lessonTime(lesson.starts_at)+' · '+lesson.class_name+
    (lesson.is_substitute?'（代课）':'')+' · '+lesson.duration_minutes+' 分钟 · 实到 '+lesson.arrived_count+' 人 · '+rate));
  }
  const details=node('details');details.append(node('summary',item.display_name+' · '+teachingFeeMoney(item.total_cents)),list);section.append(details);
 }
 return section;
}

async function feeReviewDashboard(){
 const data=await api('/v1/fee-reviews?include_snapshots=false'),reviewer=hasStaffRole('performance_reviewer');
 managementIdentity();
 mountWorkbenchNavigation();
 const heading=campusHeading('课时费审核','按周或按月核对各校区课时费。');
 const filters=node('section',undefined,'panel'),form=node('form',undefined,'directory-form');
 const campus=campusField(form,data.campuses,identity.campus_id||data.campuses[0]?.id||'','统计校区');
 const label=node('label','统计周期'),period=node('select');period.append(new Option('按周','week'),new Option('按月','month'));
 label.append(period);form.append(label);
 const date=field(form,'统计日期','date');date.value=chinaToday();
 const submit=node('button','查看绩效明细');submit.type='submit';form.append(submit);filters.append(form);
 if(!data.campuses.length){submit.disabled=true;filters.append(node('p','还没有可用校区。','hint'));}
 const preview=node('div'),list=node('section',undefined,'panel teaching-fee-list');list.append(node('h2','已提交的审核单'));
 if(!data.items.length)list.append(node('p','暂无已提交的审核单。','hint'));
 for(const item of data.items)list.append(feeReviewEntry(item));
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  const query={campus_id:campus.value,period:period.value,date:date.value};
  try{
   const report=await api('/v1/fee-reviews/preview?'+new URLSearchParams(query));
   const panel=renderFeeSnapshot(report);
   if(!reviewer&&!hasStaffRole('owner')&&report.closed&&report.items.length)panel.append(button('提交审核',()=>openFeeDecision(null,'submit',query)));
   preview.replaceChildren(panel);
  }catch(error){showError(error);}finally{submit.disabled=false;}
 });
 $('main').replaceChildren(heading,...(reviewer?[registrationHomePanel()]:[]),filters,preview,list);
}

function feeReviewEntry(item){
 const entry=node('details',undefined,'panel'),body=node('div');
 entry.append(node('summary',item.campus_name+' · '+(item.period==='week'?'周':'月')+' · '+item.period_start+' · '+feeReviewStatus[item.status]),body);
 let loading=false,loaded=false;
 async function loadDetails(){
  if(!entry.open||loading||loaded)return;
  loading=true;
  const status=node('p','正在加载审核明细…','hint');status.setAttribute('role','status');
  body.replaceChildren(status);
  try{
   const data=await api('/v1/fee-reviews/'+encodeURIComponent(item.id));
   if(!entry.isConnected)return;
   if(data.version!==item.version){
    loaded=true;
    body.replaceChildren(node('p','审核单已更新，请刷新列表。','hint'),button('刷新列表',feeReviewDashboard,'secondary'));
    return;
   }
   body.replaceChildren(node('p','最近操作说明：'+item.reason,'hint'),renderFeeSnapshot(data.snapshot));
   if((hasStaffRole('performance_reviewer')||hasStaffRole('account_admin'))&&['submitted','approved'].includes(item.status)){
    if(item.status==='submitted')body.append(button('审核通过',()=>openFeeDecision(item,'approved')));
    body.append(button('退回',()=>openFeeDecision(item,'returned'),'secondary'));
   }
   if((hasStaffRole('account_admin')||(usesOwnerDuties()&&hasStaffRole('performance_reviewer')))&&item.period==='month'&&item.status==='approved'){
    body.append(button('确认月度结算',()=>openFeeDecision(item,'settled')));
   }
   loaded=true;
  }catch(error){
   if(entry.isConnected)body.replaceChildren(node('p',error.message,'hint'),button('重试加载',loadDetails,'secondary'));
  }finally{loading=false;}
 }
 entry.addEventListener('toggle',loadDetails);
 return entry;
}

function openFeeDecision(item,action,query){
 const title={submit:'提交课时费审核',approved:'审核通过',returned:'退回审核单',settled:'确认月度结算'}[action];
 const content=directoryDialog(title),form=node('form',undefined,'directory-form');
 const reason=scheduleReason(form,'操作说明','填写核对依据或退回原因');
 const submit=node('button',title);submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{
   if(action==='submit')await api('/v1/fee-reviews',{...query,reason:reason.value.trim()});
   else await api('/v1/fee-reviews/'+encodeURIComponent(item.id),{action,expected_version:item.version,reason:reason.value.trim()},'PUT');
   $('device-dialog').close();await feeReviewDashboard();notify('审核状态已更新');
  }catch(error){showError(error);}finally{submit.disabled=false;}
 });
}

async function courseFeeProposalDashboard(){
 const {items}=await api('/v1/course-fee-proposals');
 const heading=campusHeading('课程费率申请','审批通过后，课程费率适用于所有使用该课程的校区，从尚未开课的课次起生效。');
 heading.append(button('返回管理',dashboard,'secondary'));
 const list=node('section',undefined,'panel teaching-fee-list');
 if(!items.length)list.append(node('p','暂无费率申请。'));
 for(const item of items){
  const panel=node('article',undefined,'item');
  panel.append(node('h2',item.course_name+' · '+item.campus_name),
   node('p',(item.rate_cents===null?'恢复默认费率':teachingFeeMoney(item.rate_cents)+' / 人')+' · '+feeReviewStatus[item.status]),
   node('p',item.reason));
  if(item.effective_date)panel.append(node('p','申请生效日期 '+item.effective_date,'hint'));
  if(item.decision_reason)panel.append(node('p','审批说明：'+item.decision_reason,'hint'));
  if((hasStaffRole('account_admin')||ownerManagesOrganization())&&item.status==='submitted'){
   const actions=node('div',undefined,'toolbar');
   actions.append(button('批准费率',()=>openRateDecision(item,'approved')),button('退回申请',()=>openRateDecision(item,'returned'),'secondary'));
   panel.append(actions);
  }
  list.append(panel);
 }
 $('main').replaceChildren(heading,list);
}

function openRateDecision(item,action){
 const title=action==='approved'?'批准费率':'退回申请';
 const content=directoryDialog(title),form=node('form',undefined,'directory-form');
 const reason=scheduleReason(form,'审批说明','填写核对依据或退回原因');
 const submit=node('button',title);submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{
   await api('/v1/course-fee-proposals/'+encodeURIComponent(item.id),{action,reason:reason.value.trim()},'PUT');
   $('device-dialog').close();await courseFeeProposalDashboard();notify('费率申请已处理');
  }catch(error){showError(error);}finally{submit.disabled=false;}
 });
}

async function openRewardRules(){
 const endpoint='/v1/owner/reward-rules',session=token;
 const {items,backups=[]}=await api(endpoint);
 if(token!==session||!ownerManagesOrganization())return;
 const content=directoryDialog('校区奖励规则'),form=node('form',undefined,'directory-form');
 content.append(node('p','按业务日期匹配。已有规则只允许追加未来版本，已登记的奖励不追溯改算。','hint'));
 const campuses=[...new Map(items.map(row=>[row.campus_id,row.name])).entries()];
 if(!campuses.length){notify('请先创建校区');return;}
 const campus=staffSelect(form,'校区',campuses),history=node('div'),start=field(form,'生效日','date');
 const admission=field(form,'每笔纳新奖励（元）','number'),renewal=field(form,'每笔续费奖励（元）','number'),
  percent=field(form,'介绍教师比例（%）','number'),hint=node('p',undefined,'hint');
 for(const input of [admission,renewal])Object.assign(input,{min:'0',max:'1000000',step:'0.01'});
 Object.assign(percent,{min:'0',max:'100',step:'1'});
 const backupPanel=node('section'),backupLabel=node('label','备用复核人'),backup=node('select');
 const saveBackup=button('保存复核人',async()=>{
  if(!campus.value)return;
  saveBackup.disabled=true;
  try{
   await api(endpoint+'/'+encodeURIComponent(campus.value)+'/backup',{user_id:backup.value||null},'PUT');
   for(const row of backups)if(row.campus_id===campus.value)row.selected=row.user_id===backup.value;
   feedback.textContent=backup.value?'已授权，仅限本校区的绩效经办单。':'备用授权已撤销。';
  }catch(err){feedback.textContent=err.message;}finally{saveBackup.disabled=false;}
 },'secondary'),feedback=node('p');feedback.setAttribute('role','status');
 backupLabel.append(backup);backupPanel.append(node('h3','独立复核'),node('p','限本校区管理员代核绩效审核员经办的纳新单。不能自审或审核本人受益的单据。','hint'),backupLabel,saveBackup,feedback);
 const submit=node('button','保存新版本'),error=node('p');error.setAttribute('role','alert');
 function preview(){
  const cents=Math.round(admission.valueAsNumber*100),share=Math.floor(cents*percent.valueAsNumber/100);
  hint.textContent=Number.isFinite(share)?'介绍教师 '+monthlyReceipt(share)+' · 试听教师 '+monthlyReceipt(cents-share)+' · 续费归跟进老师':'不计奖请明确填写 0 元';
 }
 function update(){
  history.replaceChildren();error.textContent='';feedback.textContent='';
  backupPanel.hidden=!campus.value;
  backup.replaceChildren(new Option('不指定',''));
  for(const row of backups.filter(r=>r.campus_id===campus.value))
   backup.append(new Option(row.display_name,row.user_id,false,row.selected));
  const versions=items.filter(r=>r.campus_id===campus.value&&r.starts_on);
  const latest=versions[0];
  for(const r of versions)history.append(node('p',r.starts_on+' 起 · 纳新 '+monthlyReceipt(r.enrollment_cents)+'（介绍老师 '+r.referral_percent+'%） · 续费 '+monthlyReceipt(r.renewal_cents)+' · '+(r.display_name||'初始规则')));
  if(!latest&&campus.value)history.append(node('p','未设置。首次生效日须覆盖该校区最早的待定登记，匹配后会一并处理待定奖励。','hint'));
  start.value='';admission.value=latest?latest.enrollment_cents/100:'';
  renewal.value=latest?latest.renewal_cents/100:'';percent.value=latest?.referral_percent??50;preview();
 }
 campus.onchange=update;form.oninput=preview;update();
 form.append(hint,error,submit);content.append(history,form,backupPanel);
 const dialog=$('device-dialog');if(!dialog.open)dialog.showModal();
 form.onsubmit=async e=>{
  e.preventDefault();if(submit.disabled)return;
  if(!window.confirm(campus.selectedOptions[0].text+' · '+start.value+' 起\n'+hint.textContent+' '+renewal.value+' 元\n确认保存该版本？'))return;
  submit.disabled=true;
  try{
   await api(endpoint,{campus_id:campus.value,starts_on:start.value,enrollment_cents:Math.round(admission.valueAsNumber*100),
    renewal_cents:Math.round(renewal.valueAsNumber*100),referral_percent:percent.valueAsNumber});
   dialog.close();notify('新规则已保存');
  }catch(err){error.textContent=err.message;}finally{submit.disabled=false;}
 };
}
