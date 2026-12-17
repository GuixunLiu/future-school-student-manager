'use strict';
function presentActivation(result){
 if(!result?.activation_code)return;
 const panel=directoryDialog('请单独交给账号本人');
 const code=node('input');code.readOnly=true;code.value=result.activation_code;code.setAttribute('aria-label','一次性激活码');
 code.addEventListener('focus',()=>code.select());
 panel.append(node('p',(result.login||'')+' · 一次性激活码'),code,
  node('p','24 小时内有效。请在登录页选择「首次登录或重置后激活」，自行设置密码。关闭后无法再次查看。','hint'),
  button('我已保存，关闭',()=>$('device-dialog').close()));
 const dialog=$('device-dialog');
 const clear=()=>{
  if(dialog.open)return;
  code.value='';code.remove();dialog.removeEventListener('close',clear);
 };
 dialog.addEventListener('close',clear);
 dialog.showModal();
}
function accountReceipt(receipt){
 if(!receipt)return null;
 const result=receipt.result,panel=node('section',undefined,'panel directory-receipt');
 const titles={create:'教师账号已创建',profile:'账号资料已更新',password:'密码已重置',status:result.active?'账号已恢复':'账号已停用'};
 panel.append(node('h2',result.duplicate?'已恢复上次操作结果':titles[receipt.kind]),node('p',result.display_name+' · '+result.login+' · 资料版本 '+result.version));
 if(receipt.kind==='create'){
  panel.append(node('p','教师账号已开通。请到“学生与班级 → 任课关系”分配班级。'));
 }
 else if(receipt.kind==='profile'){
  if(result.sessions_revoked)panel.append(node('p','登录账号已更新，请使用新账号重新登录。'));
 }
 else panel.append(node('p','已撤销 '+result.sessions_revoked+' 个有效网页会话；任课关系、历史签到和课时账本未改变。'));
 if(receipt.kind==='password'||receipt.kind==='create')panel.append(node('p','如未保存激活码，请重新办理重置。','hint'));
 return panel;
}
function accountClassNames(item,classes){return (item.class_ids||[]).map(id=>classes.find(value=>value.id===id)?.name||id).join('、')||'未分配班级';}
function accountOperations(item,desktop=false){
 const operations=node(desktop?'td':'div',undefined,'directory-actions');
 if(item.can_transfer)operations.append(button('设置校区',()=>openTeacherCampus(item),'secondary'));
 if(item.editable===false){
  if(!item.can_transfer)operations.append(node('span','此账号受保护','hint'));
  return operations;
 }
 const reset=button('重置密码',()=>openAccountPassword(item),'secondary');
 const status=button(item.active?'停用账号':'恢复账号',()=>openAccountStatus(item),item.active?'secondary danger':'');
 if(desktop){
  reset.dataset.action='reset-password';reset.dataset.userId=item.id;
  status.dataset.action='change-account-status';status.dataset.userId=item.id;
 }
 if(item.active&&item.class_ids.length)status.textContent='查看交接事项';
 if(!hasStaffRole('campus_admin')||usesOwnerDuties())operations.append(button('编辑资料',()=>openAccountProfile(item),'secondary'));
 if(!usesOwnerDuties()&&!hasStaffRole('campus_admin')&&item.is_teacher!==false)
  operations.append(button('设置校区',()=>openTeacherCampus(item),'secondary'));
 operations.append(reset,status);
 return operations;
}
function loginStatus(item){
 if(!item.active)return '已停用';
 if(item.activation_expires_at)return item.activation_expires_at*1000>Date.now()?'待激活':'激活码过期';
 if(item.password_reset_required||item.password_configured===false)return '待重置';
 return item.legacy_password?'沿用旧密码':'正常';
}
async function adminAccountDashboard(receipt=null){
 const owner=hasStaffRole('owner'),campus=hasStaffRole('campus_admin');
 const readOnly=(owner||campus)&&!usesOwnerDuties(),includeStaff=owner||hasStaffRole('account_admin');
 const [accountData,classData]=await Promise.all([api('/v1/admin/accounts'),api('/v1/admin/classes')]);adminIdentity();const accounts=accountData.items;
 const heading=node('div',undefined,'runtime-summary'),copy=node('div');
 copy.append(node('h1',readOnly?'账号信息':owner?'账号与校区':includeStaff?'账号管理':'教师账号管理'));
 const actions=node('div',undefined,'toolbar');
 actions.append(workbenchHomeButton(),button('学生与班级',()=>goWorkbenchSection('directory'),'secondary'),
  button('刷新',()=>adminAccountDashboard(),'secondary'));
 if(hasStaffRole('account_admin')||ownerManagesOrganization())actions.append(button('身份设置',()=>goWorkbenchSection('permissions'),'secondary'));
 if(hasStaffRole('account_admin')||ownerManagesOrganization()||(campus&&!usesOwnerDuties()))
  actions.append(button('教师开户申请',()=>goWorkbenchSection('account-requests'),'secondary'));
 if(!readOnly){
  if(!owner)actions.append(button('新建教师账号',openAccountCreate));
  if(!campus)actions.append(button('新建校区',openCampusCreate,'secondary'));
 }
 heading.append(copy,actions);
 const filter=node('section',undefined,'panel directory-filter'),label=node('label','搜索账号'),search=node('input');search.type='search';search.placeholder='姓名、登录账号或校区';search.setAttribute('aria-label','搜索账号');label.append(search);filter.append(label);
 filter.classList.add('account-login-filter');
 const statusFilter=node('label','登录状态'),stateSelect=node('select');
 const priority=item=>loginStatus(item)==='沿用旧密码'&&['owner','account_admin','campus_admin','performance_reviewer'].includes(item.staff_role);
 stateSelect.append(new Option('全部账号',''));
 if(accounts.some(priority))stateSelect.append(new Option('优先核对 · 管理及绩效旧账号','priority'));
 for(const state of ['沿用旧密码','待激活','激活码过期','待重置','正常','已停用']){
  const total=accounts.filter(item=>loginStatus(item)===state).length;
  if(total)stateSelect.append(new Option(state+'（'+total+'）',state));
 }
 statusFilter.append(stateSelect);filter.append(statusFilter);
 if(accounts.some(row=>row.active&&row.legacy_password))filter.append(node('p','旧账号表示尚未在升级后改密。请优先通知管理和绩效人员在个人资料中自行改密。忘记密码时分批核验身份并重置登录。','hint'));
 const content=node('section',undefined,'panel directory-panel'),done=accountReceipt(receipt),sections=[heading];if(done)sections.push(done);sections.push(filter,content);
 function render(){
  const query=search.value.trim().toLowerCase(),visible=accounts.filter(item=>!stateSelect.value||(stateSelect.value==='priority'?priority(item):loginStatus(item)===stateSelect.value))
   .filter(item=>!query||item.display_name.toLowerCase().includes(query)||item.login.includes(query)||(item.campus_name||'').toLowerCase().includes(query));
  content.replaceChildren();
  if(!visible.length){content.append(node('div','没有符合条件的账号','empty'));return;}
  const table=directoryTable(['姓名 / 登录账号','任课班级','账号状态','资料版本',...(readOnly?[]:['操作'])]),cards=node('div',undefined,'account-mobile-list');
  for(const item of visible){
   const row=node('tr'),account=node('td'),state=loginStatus(item);
   let classNames='—';
   if(item.is_teacher!==false)classNames=accountClassNames(item,classData.items);
   const role=item.staff_role?staffRoleNames[item.staff_role]:item.is_teacher===false?'未分配身份':'教师';
   const label=[item.login,role,item.campus_name].filter(Boolean).join(' · ');
   account.append(node('strong',item.display_name),node('small',label));
   row.append(account,node('td',classNames),node('td',state,state==='正常'?'badge arrived':'badge late'),node('td','v'+item.version));if(!readOnly)row.append(accountOperations(item,true));table.body.append(row);
   const card=node('article',undefined,'item schedule-mobile-card');
   card.append(node('h3',item.display_name),node('p',label));
   if(item.is_teacher!==false)card.append(node('p','任课班级：'+classNames));
   card.append(node('p',state+' · 资料版本 '+item.version));if(!readOnly)card.append(accountOperations(item));cards.append(card);
  }
  table.scroll.classList.add('schedule-desktop');content.append(table.scroll,cards);
 }
 stateSelect.addEventListener('change',render);search.addEventListener('input',render);render();$('main').replaceChildren(...sections);
}
function accountConflict(error){if(error.status===409){$('device-dialog').close();adminAccountDashboard().then(()=>notify(error.message)).catch(showError);return true;}return false;}
function campusField(form,items,current='',labelText='常驻校区'){
 const label=node('label',labelText),select=node('select');
 select.setAttribute('aria-label',labelText);
 select.required=true;select.append(new Option('请选择校区',''));
 for(const item of items)select.append(new Option(item.name,item.id));
 select.value=current;label.append(select);form.append(label);
 return select;
}
function openCampusCreate(){
 const content=directoryDialog('新建校区'),form=node('form',undefined,'directory-form'),name=field(form,'校区名称');
 name.maxLength=80;
 const submit=node('button','保存校区');submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{await api('/v1/admin/campuses',{name:name.value.trim()});$('device-dialog').close();notify('校区已创建');}
  catch(error){showError(error);}finally{submit.disabled=false;}
 });
}
async function openTeacherCampus(item){
 const {items}=await api('/v1/admin/campuses');
 if(!items.length){notify('请先新建校区');return;}
 const content=directoryDialog('设置常驻校区 · '+item.display_name),form=node('form',undefined,'directory-form');
 const campus=campusField(form,items,item.campus_id||'');
 const submit=node('button','保存常驻校区');submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{await api('/v1/admin/accounts/'+encodeURIComponent(item.id)+'/campus',{campus_id:campus.value},'PUT');
   $('device-dialog').close();await adminAccountDashboard();notify('常驻校区已更新');}
  catch(error){showError(error);}finally{submit.disabled=false;}
 });
}
function accountActivationHint(form){
 form.append(node('p','保存后生成一次性激活码。请单独交给本人，24 小时内激活。','hint'));
}
function openAccountProfile(item){
 const content=directoryDialog('编辑账号 · '+item.display_name),form=node('form',undefined,'directory-form');
 const name=field(form,'姓名'),login=field(form,'登录账号');
 name.value=item.display_name;name.maxLength=80;
 login.value=item.login;login.minLength=3;login.maxLength=64;login.pattern='[a-z0-9][a-z0-9_.\\-]{2,63}';login.autocomplete='off';
 const reason=scheduleReason(form,'修改原因','例如：更正姓名或登录账号');
 form.append(node('p','更改登录账号后，该用户需要重新登录。','hint'));
 const submit=node('button','保存账号资料');submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{
   const payload=command({login:login.value.trim(),display_name:name.value.trim(),expected_version:item.version,
    reason:reason.value.trim(),command_ref:''});
   const result=await api('/v1/admin/accounts/'+encodeURIComponent(item.id)+'/profile',payload,'PUT');
   $('device-dialog').close();await adminAccountDashboard({kind:'profile',result});notify('账号资料已更新');
  }catch(error){if(error.code!=='account_changed'||!accountConflict(error))showError(error);}
  finally{submit.disabled=false;}
 });
}
async function openAccountCreate(){
 const {items}=await api('/v1/admin/campuses');
 if(!items.length){notify('请先新建校区');return;}
 const content=directoryDialog('新建教师账号'),form=node('form',undefined,'directory-form'),name=field(form,'教师姓名'),login=field(form,'登录账号');name.maxLength=80;login.minLength=3;login.maxLength=64;login.pattern='[a-z0-9][a-z0-9_.\\-]{2,63}';login.placeholder='例如：teacher.zhang';login.autocomplete='off';const campus=campusField(form,items,identity.campus_id||'');accountActivationHint(form);const reason=scheduleReason(form,'创建原因','例如：新教师入职，已核对身份');
 const submit=node('button','确认创建教师账号');submit.type='submit';form.append(submit);content.append(form);if(!$('device-dialog').open)$('device-dialog').showModal();const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{event.preventDefault();const payload=command({login:login.value.trim(),display_name:name.value.trim(),campus_id:campus.value,reason:reason.value.trim(),command_ref:''});submit.disabled=true;try{const result=await api('/v1/admin/accounts',payload);$('device-dialog').close();presentActivation(result);delete result.activation_code;await adminAccountDashboard({kind:'create',result});notify('教师账号已创建，请继续分配任课班级');}catch(error){if(!accountConflict(error))showError(error);}finally{if(submit.isConnected)submit.disabled=false;}});
}
function openAccountPassword(item){
 const dialog=$('device-dialog'),content=directoryDialog('重置密码 · '+item.display_name);
 const form=node('form',undefined,'directory-form');
 content.append(node('p','登录账号 '+item.login+' · '+(item.campus_name||'未指定校区'),'hint'));
 form.append(node('p','确认后，该账号所有网页会话将退出，旧激活码立即失效。新码仅显示一次，24 小时内有效。','hint'));
 const reason=scheduleReason(form,'重置原因','例如忘记密码，已核验身份');
 const checkLabel=node('label',undefined,'check directory-confirm'),check=node('input');
 check.type='checkbox';check.required=true;
 checkLabel.append(check,node('span','已核验账号持有人身份，并会单独交付激活码'));form.append(checkLabel);
 const operator=field(form,'你的登录密码','password');
 operator.autocomplete='current-password';operator.maxLength=1024;
 operator.placeholder='请输入经办人本人的密码';
 const submit=node('button','确认重置密码');submit.type='submit';form.append(submit);content.append(form);
 if(!dialog.open)dialog.showModal();
 dialog.addEventListener('close',()=>{operator.value='';},{once:true});
 const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(submit.disabled)return;
  const payload=command({expected_version:item.version,reason:reason.value.trim(),command_ref:''});
  submit.disabled=true;
  try{
   const request=api('/v1/admin/accounts/'+encodeURIComponent(item.id)+'/password',
    {...payload,operator_password:operator.value},'PUT');
   operator.value='';
   const result=await request;
   if(!form.isConnected||!dialog.open)return;
   dialog.close();presentActivation(result);delete result.activation_code;
   await adminAccountDashboard({kind:'password',result});
   notify('已重置登录，旧会话已全部退出');
  }catch(error){
   if(!form.isConnected||!dialog.open)return;
   if(!accountConflict(error)){showError(error);operator.focus();}
  }finally{operator.value='';if(submit.isConnected)submit.disabled=false;}
 });
}
async function openAccountStatus(item){
 const session=identity;
 const impact=item.active?await api('/v1/admin/accounts/'+encodeURIComponent(item.id)+'/handoff'):null;
 if(identity!==session)return;
 if(impact&&(impact.version!==item.version||!impact.active))throw Error('账号状态已更新，请刷新后重新核对。');
 if(impact?.blocked){
  const content=directoryDialog('停用前交接 · '+item.display_name),dialog=$('device-dialog');
  content.append(node('p','完成以下交接后才能停用。已结束的课堂、签到和工资记录保留原归属。','hint'));
  if(impact.outside)content.append(node('p','另有 '+impact.outside+' 项跨校区职责，请联系对应校区负责人处理。'));
  for(const duty of impact.duties)content.append(node('p',duty.name+' · '+duty.kind+(duty.kind==='周计划'?'，请由绩效审核员重新指定负责人。':'，请联系本校区管理员核对填报负责人。')));
  for(const h of impact.handovers||[])content.append(node('p',h.kind+' · '+h.name+' · '+monthlyTime(h.starts_at)));
  for(const lesson of impact.substitutes)content.append(node('p','待完成代课 · '+lesson.name+' · '+chinaDateKey(new Date(lesson.starts_at*1000))+' '+lessonTime(lesson.starts_at)));
  for(const entry of impact.classes){
   const section=node('section',undefined,'handoff-entry');
   section.append(node('h3',entry.name),node('p','未来已排 '+entry.future+' 节 · 家长绑定待审 '+entry.bindings+' 份'));
   if(entry.has_template)section.append(node('p','长期交接将同步固定课表，完成前暂不能停用账号。','hint'));
   if(!hasStaffRole('owner')&&workbenchRoute?.entries.has('directory'))section.append(button('交接任课',async()=>{
    const [classes,teachers]=await Promise.all([api('/v1/admin/classes'),api('/v1/admin/teachers')]);
    if(!section.isConnected||!dialog.open||identity!==session)return;
    const target=classes.items.find(c=>c.id===entry.id);
    if(!target)throw Error('班级已变更，请重新核对。');
    openClassHandover(target,teachers.items,item.id);
   },'secondary'));
   content.append(section);
  }
  if(impact.pending)content.append(node('p','另有 '+impact.pending+' 笔调班、考勤、长期不来或代课申请待处理。'));
  if(workbenchRoute?.entries.has('schedule'))content.append(button('查看排课与代课',()=>{dialog.close();return goWorkbenchSection('schedule');},'secondary'));
  content.append(button('重新核对',()=>openAccountStatus(item)));
  if(!dialog.open)dialog.showModal();
  return;
 }
 const content=directoryDialog((item.active?'停用账号 · ':'恢复账号 · ')+item.display_name),form=node('form',undefined,'directory-form');content.append(node('p','账号 '+item.login,'hint'));if(impact)content.append(node('p','无任课、代课和校区填报职责。'+(impact.pending?'尚有 '+impact.pending+' 笔申请待处理，停用后仍由对应审核人处理。':'')+'确认后立即停用。'));
 const reason=scheduleReason(form,item.active?'停用原因':'恢复原因',item.active?'例如：员工离职，已完成交接':'例如：员工返岗，已核对身份');
 const checkLabel=node('label',undefined,'check directory-confirm'),check=node('input');check.type='checkbox';check.required=true;checkLabel.append(check,node('span',item.active?'确认停用账号并退出其现有网页会话':'确认恢复网页登录'));form.append(checkLabel);const submit=node('button',item.active?'确认停用账号':'确认恢复账号',item.active?'danger':'');submit.type='submit';form.append(submit);content.append(form);if(!$('device-dialog').open)$('device-dialog').showModal();const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{event.preventDefault();const payload=command({active:!item.active,expected_version:item.version,reason:reason.value.trim(),command_ref:''});submit.disabled=true;try{const result=await api('/v1/admin/accounts/'+encodeURIComponent(item.id)+'/status',payload,'PUT');$('device-dialog').close();await adminAccountDashboard({kind:'status',result});notify(result.active?'账号已恢复':'账号已停用，旧会话已全部退出');}catch(error){if(!accountConflict(error))showError(error);}finally{if(submit.isConnected)submit.disabled=false;}});
}
