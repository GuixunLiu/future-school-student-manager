'use strict';
const $=id=>document.getElementById(id);
let token='',identity=null,accountIdentity=null,workbenchRole=null,workbenchCampus=null,noticeTimer;
const workbenchIdentities={
 teacher:['教师','查看课表、学生名单，办理签到和填报'],
 campus_admin:['校区管理员','管理本校区的课表、班级、纳新和设备'],
 performance_reviewer:['绩效审核员','审核课时费、发布 KPI 和工资明细'],
 owner:['老板','查看全校报表和工资，管理账号与校区'],
 account_admin:['系统管理员','管理账号和系统设置'],
 admin:['管理员','管理账号和教务'],
};
const deviceCommands=new Map();
function runtimeRequestRef(){const bytes=new Uint8Array(16);crypto.getRandomValues(bytes);return Array.from(bytes,byte=>byte.toString(16).padStart(2,'0')).join('');}
function webFaceEnabled(){return identity?.web_face_enabled===true;}
function hourUnitScale(){return identity?.web_hour_unit_scale===100?100:1;}
function lessonHours(units){return units==null?null:units/hourUnitScale();}
function teacherLessonHours(units){return units==null?'待核对':String(lessonHours(units))+' 课时';}
function lessonUnits(value){
 if(!/^-?\d+(?:\.\d{1,2})?$/.test(String(value)))return NaN;
 const scaled=Number(value)*hourUnitScale(),rounded=Math.round(scaled);
 return Number.isSafeInteger(rounded)&&Math.abs(scaled-rounded)<1e-7?rounded:NaN;
}
function hourInput(input,min,max){input.min=String(min/hourUnitScale());input.max=String(max/hourUnitScale());input.step=String(1/hourUnitScale());input.inputMode='decimal';}
function registrationHours(total,gifted){
 if(total==null)return '—';
 if(gifted==null)return '合计 '+teacherLessonHours(total);
 const paid=total-gifted;
 const purchase=paid<0?'期初欠课 '+teacherLessonHours(-paid):'购买 '+teacherLessonHours(paid);
 return purchase+' · 赠送 '+teacherLessonHours(gifted)+' · 合计 '+teacherLessonHours(total);
}
function registrationCreditInputs(form,paidLabel,min,max,initialPaid=''){
 const paid=field(form,paidLabel,'number'),gift=field(form,'赠送课时','number');
 hourInput(paid,min,max);hourInput(gift,0,max);
 paid.value=initialPaid;gift.required=false;gift.placeholder='0';
 const summary=node('p',undefined,'hint');summary.setAttribute('role','status');
 const read=()=>{
  const purchased=lessonUnits(paid.value||'0'),gifted=lessonUnits(gift.value||'0');
  return {purchased,gifted,total:purchased+gifted};
 };
 function update(){
  paid.setCustomValidity('');gift.setCustomValidity('');
  const {total,gifted}=read();summary.textContent=Number.isSafeInteger(total)&&gifted>=0?registrationHours(total,gifted):'';
 }
 paid.addEventListener('input',update);gift.addEventListener('input',update);update();form.append(summary);
 return {paid,gift,summary,read};
}
function deviceCommand(kind,deviceId){const key=kind+':'+deviceId;if(!deviceCommands.has(key))deviceCommands.set(key,runtimeRequestRef());return{key,command_ref:deviceCommands.get(key)};}
function node(tag,text,className){const element=document.createElement(tag);if(text!==undefined)element.textContent=text;if(className)element.className=className;return element;}
function button(text,action,kind=''){const element=node('button',text,kind);element.type='button';element.addEventListener('click',()=>Promise.resolve().then(action).catch(showError));return element;}
function field(form,title,type='text'){const label=node('label',title),input=node('input');input.type=type;input.required=true;label.append(input);form.append(label);return input;}
function announceWorkbench(text){$('workbench-status').textContent=text;}
function notify(text){
 clearTimeout(noticeTimer);
 const notice=$('notice');notice.textContent=text;
 noticeTimer=setTimeout(()=>{notice.textContent='';},6000);
}
function showError(error){notify(error.message||'操作未完成，请刷新后核对');}
function runtimeAuthHeaders(role=workbenchRole,campus=workbenchCampus){
 return token?{Authorization:'Bearer '+token,...(role?{'X-Workbench-Role':role}:{}),
  ...(role==='campus_admin'&&campus?{'X-Workbench-Campus':campus}:{})}:{};
}
const studentAvatarObservers=new WeakMap();
const studentAvatarObserver=typeof IntersectionObserver==='function'?new IntersectionObserver(entries=>{
 for(const {target,isIntersecting} of entries){
  if(!isIntersecting&&!target.isConnected){studentAvatarObserver.unobserve(target);continue;}
  if(isIntersecting){
   studentAvatarObserver.unobserve(target);
   studentAvatarObservers.get(target)?.();
   studentAvatarObservers.delete(target);
  }
 }
}):null;
if(studentAvatarObserver){
 const cleanup=new MutationObserver(records=>{
  function release(line){
   if(line.isConnected||!studentAvatarObservers.has(line))return;
   studentAvatarObserver.unobserve(line);studentAvatarObservers.delete(line);
  }
  for(const record of records)for(const removed of record.removedNodes){
   if(removed.nodeType!==Node.ELEMENT_NODE||removed.isConnected)continue;
   release(removed);
   removed.querySelectorAll('.student-identity-line').forEach(release);
  }
 });
 for(const element of [$('main'),$('dialog-content')])cleanup.observe(element,{childList:true,subtree:true});
}
function studentIdentityLine(student,label,context){
 if(!student.face_avatar)return label;
 const line=node('span',undefined,'student-identity-line');line.append(label);
 const studentId=student.student_id||student.id;
 const query=new URLSearchParams(context).toString();
 const path='/v1/students/'+encodeURIComponent(studentId)+'/avatar'+(query?'?'+query:'');
 const session=[token,workbenchRole,workbenchCampus],headers=runtimeAuthHeaders();
 const current=()=>line.isConnected&&token===session[0]&&workbenchRole===session[1]&&workbenchCampus===session[2];
 async function load(){
  if(!current())return;
  try{
   const response=await fetch(path,{headers,cache:'no-store'});
   if(!response.ok||response.headers.get('Content-Type')!=='image/png')return;
   const portrait=await response.blob();
   if(!current())return;
   const image=node('img',undefined,'student-list-avatar'),source=URL.createObjectURL(portrait);
   image.alt='';image.width=image.height=32;
   image.onload=()=>{URL.revokeObjectURL(source);if(current())line.prepend(image);};
   image.onerror=()=>URL.revokeObjectURL(source);
   image.src=source;
  }catch(_){/* Keep the student's name available when the image cannot load. */}
 }
 if(studentAvatarObserver){studentAvatarObservers.set(line,load);studentAvatarObserver.observe(line);}
 else requestAnimationFrame(load);
 return line;
}
async function api(path,body,method,role=workbenchRole,campus=workbenchCampus){const response=await fetch(path,{method:method||(body===undefined?'GET':'POST'),headers:{...runtimeAuthHeaders(role,campus),...(body!==undefined?{'Content-Type':'application/json'}:{})},body:body===undefined?undefined:JSON.stringify(body),cache:'no-store'});let data;try{data=await response.json();}catch{data=null;}if(!response.ok||!data){if(response.status===401&&token)login();const error=Error(data?.error?.message||'服务暂时不可用，请稍后重试（'+response.status+'）');error.status=response.status;error.code=data?.error?.code;throw error;}return data;}
function login(){
 token='';identity=accountIdentity=workbenchRole=workbenchCampus=null;$('identity').replaceChildren();$('device-dialog').close();
 document.body.classList.remove('choosing-workbench-role');
 mountWorkbenchNavigation();
 const panel=node('section',undefined,'panel login'),form=node('form');panel.append(node('h1','登录统一工作台'));
 const account=field(form,'账号'),password=field(form,'密码','password');account.autocomplete='username';password.autocomplete='current-password';
 const passwordField=password.closest('label'),passwordRow=node('div',undefined,'login-password-row');
 const reveal=button('显示密码',()=>{
  const visible=password.type==='password';password.type=visible?'text':'password';
  reveal.textContent=visible?'隐藏密码':'显示密码';
 },'secondary login-password-toggle');
 reveal.setAttribute('aria-controls','login-password');password.id='login-password';passwordField.classList.add('login-password-label');
 passwordField.after(passwordRow);passwordRow.append(passwordField,reveal);
 const submit=node('button','登录'),errorMessage=node('p',undefined,'workbench-form-error');
 errorMessage.setAttribute('role','alert');submit.type='submit';form.append(errorMessage,submit);panel.append(form);$('main').replaceChildren(panel);
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;errorMessage.textContent='';
  try{
   const result=await api('/v1/auth/login',{login:account.value.trim(),password:password.value});
   password.value='';token=result.access_token;accountIdentity=await api('/v1/me');
   const roles=availableWorkbenchRoles();
   if(roles.length>1)chooseWorkbenchRole();
   else if(roles.length===1)await activateWorkbenchRole(roles[0]);
   else throw Error('当前账号尚未分配工作台权限');
  }catch(error){
   if(errorMessage.isConnected){errorMessage.textContent=error.message;if(error.status===401)password.focus();}
   else showError(error);
  }finally{submit.disabled=false;}
 });
}
function availableWorkbenchRoles(){
 const person=accountIdentity||identity,roles=person?.roles||[],campuses=person?.campus_admin_choices||[];
 return Object.keys(workbenchIdentities).filter(role=>roles.includes(role)&&!(role==='admin'&&roles.includes('account_admin')))
  .flatMap(role=>role==='campus_admin'&&campuses.length?
   campuses.map(campus=>({role,campus:campus.id,title:campuses.length>1?campus.name+'管理员':null})):
   [{role,campus:null,title:null}]);
}
async function activateWorkbenchRole({role,campus}){
 const session=token,previousIdentity=identity,previousRole=workbenchRole,previousCampus=workbenchCampus;
 const selected=await api('/v1/me',undefined,undefined,role,campus);
 if(!session||session!==token)return;
 identity=selected;workbenchRole=role;workbenchCampus=role==='campus_admin'?selected.campus_id||null:null;
 try{
  await openWorkbenchPage(async()=>{
   await openWorkbenchHome();
   document.body.classList.remove('choosing-workbench-role');
  });
  managementIdentity();mountWorkbenchNavigation();
 }catch(error){
  if(session===token){identity=previousIdentity;workbenchRole=previousRole;workbenchCampus=previousCampus;managementIdentity();mountWorkbenchNavigation();}
  throw error;
 }
}
function chooseWorkbenchRole(switching=false){
 const dialog=$('device-dialog');
 const panel=switching?directoryDialog('切换身份'):node('section',undefined,'panel workbench-role-picker');
 if(!switching)panel.append(node('h1','选择工作身份'));
 const list=node('div',undefined,'workbench-role-choices'),error=node('p',undefined,'error');
 error.setAttribute('role','alert');error.hidden=true;
 const choices=[];
 let opening=false;
 const closeControl=$('close-dialog');
 for(const option of availableWorkbenchRoles()){
  const {role,campus}=option,[defaultTitle,description]=workbenchIdentities[role],title=option.title||defaultTitle;
  const active=role===workbenchRole&&(!campus||campus===workbenchCampus);
  const control=button(title,async()=>{
   if(opening)return;
   if(active){dialog.close();return;}
   opening=true;choices.forEach(item=>{item.disabled=true;});error.hidden=true;
   if(switching)closeControl.disabled=true;
   try{
    await activateWorkbenchRole(option);
    if(switching){dialog.close();$('main').querySelector('h1')?.focus();}
   }catch(problem){error.textContent=problem.message;error.hidden=false;}
   finally{
    opening=false;choices.forEach(item=>{item.disabled=false;});
    if(switching)closeControl.disabled=false;
   }
  },'secondary workbench-role-choice');
  control.setAttribute('aria-label',title);
  control.append(node('small',active?'当前身份 · '+description:description));
  list.append(control);choices.push(control);
 }
 panel.append(list,error);
 if(switching){
  const onCancel=event=>{if(opening)event.preventDefault();};
  dialog.addEventListener('cancel',onCancel);
  dialog.addEventListener('close',()=>dialog.removeEventListener('cancel',onCancel),{once:true});
  dialog.showModal();
 }
 else{
  document.body.classList.add('choosing-workbench-role');
  managementIdentity();$('main').replaceChildren(panel);
  const title=panel.querySelector('h1');title.tabIndex=-1;title.focus();
 }
}
function openWorkbenchHome(){
 if(hasStaffRole('teacher'))return teacherDashboard(chinaToday());
 if(['owner','account_admin','campus_admin','performance_reviewer','admin'].some(hasStaffRole))return dashboard();
 throw Error('当前账号尚未分配工作台权限');
}
function managementIdentity(){
 const person=identity||accountIdentity;
 if(!person)return;
 const name=person.profile_display_name||person.display_name,role=workbenchIdentities[workbenchRole]?.[0];
 if(!identity){$('identity').replaceChildren(node('span',name),button('退出',logout,'secondary'));return;}
 const account=node('details',undefined,'workbench-account'),summary=node('summary');
 summary.setAttribute('aria-label','账号菜单 · '+name);
 const avatar=node('span',role?.slice(0,1)||name.slice(0,1),'workbench-avatar');
 avatar.setAttribute('aria-hidden','true');
 summary.append(avatar,node('span',[name,role].filter(Boolean).join(' · '),'workbench-account-name'));
 const controls=node('div',undefined,'workbench-account-actions');
 controls.append(button('个人资料',()=>goWorkbenchSection('profile',{close:()=>{account.open=false;}}),'secondary profile-open'));
 if(availableWorkbenchRoles().length>1)controls.append(button('切换身份',()=>{
  if(!confirmWorkbenchLeave())return;
  account.open=false;chooseWorkbenchRole(true);
 },'secondary'));
 controls.append(button('退出',()=>{if(confirmWorkbenchLeave())return logout();},'secondary'));
 account.append(summary,controls);$('identity').replaceChildren(account);
}

async function personalProfilePage(){
 const session=token;
 const profile=await api('/v1/me/profile');
 if(!session||session!==token)return;
 const heading=campusHeading('个人资料','登录账号 '+profile.login+' · 登记姓名 '+profile.registered_name);
 heading.append(workbenchHomeButton());
 const layout=node('div',undefined,'personal-profile-layout');
 const details=node('section',undefined,'panel personal-profile-panel'),detailsForm=node('form');
 details.append(node('h2','基本资料'),detailsForm);
 const displayName=field(detailsForm,'显示姓名');
 displayName.maxLength=80;displayName.value=profile.display_name;
 const birthday=field(detailsForm,'出生日期','date');
 birthday.value=profile.birth_date||'';birthday.max=chinaToday();birthday.required=false;
 const detailsStatus=node('p',undefined,'hint'),save=node('button','保存资料');
 detailsStatus.setAttribute('role','status');save.type='submit';detailsForm.append(save,detailsStatus);
 detailsForm.addEventListener('submit',async event=>{
  event.preventDefault();
  if(save.disabled)return;
  save.disabled=true;detailsStatus.textContent='正在保存…';
  try{
   const fresh=await api('/v1/me/profile',{display_name:displayName.value.trim(),birth_date:birthday.value||null,
    revision:profile.revision},'PUT');
   if(!token||token!==session)return;
   profile.revision=fresh.revision;displayName.value=fresh.display_name;
   if(identity)identity.profile_display_name=fresh.display_name;
   if(accountIdentity)accountIdentity.profile_display_name=fresh.display_name;
   managementIdentity();detailsStatus.textContent='资料已保存。';
  }catch(error){detailsStatus.textContent=error.message;}
  finally{save.disabled=false;}
 });
 const security=node('section',undefined,'panel personal-profile-panel'),passwordForm=node('form');
 security.append(node('h2','修改密码'),node('p','修改成功后，请用新密码重新登录。','hint'),passwordForm);
 const current=field(passwordForm,'当前密码','password'),replacement=field(passwordForm,'新密码','password'),
  confirm=field(passwordForm,'确认新密码','password');
 current.autocomplete='current-password';replacement.autocomplete=confirm.autocomplete='new-password';
 replacement.maxLength=confirm.maxLength=1024;
 const passwordStatus=node('p',undefined,'hint'),change=node('button','修改密码');
 passwordStatus.setAttribute('role','status');change.type='submit';passwordForm.append(change,passwordStatus);
 passwordForm.addEventListener('submit',async event=>{
  event.preventDefault();
  if(change.disabled)return;
  if(replacement.value!==confirm.value){passwordStatus.textContent='两次输入的新密码不一致。';confirm.focus();return;}
  change.disabled=true;passwordStatus.textContent='正在修改…';
  try{
   await api('/v1/me/password',{current_password:current.value,new_password:replacement.value},'PUT');
   passwordForm.reset();
   if(token===session){login();notify('密码已修改，请用新密码登录。');}
  }catch(error){passwordStatus.textContent=error.message;}
  finally{change.disabled=false;}
 });
 layout.append(details,security);$('main').replaceChildren(heading,layout);
}
async function deviceDashboard(){
 const {items:devices}=await api('/v1/admin/devices');
 const needClassNames=devices.some(device=>!device.campus_wide&&device.class_ids?.length);
 const classes=needClassNames?(await api('/v1/admin/classes')).items:[];
 managementIdentity();
 const heading=node('div',undefined,'runtime-summary'),copy=node('div');
 const readOnly=hasStaffRole('owner');
 copy.append(node('h1',readOnly?'平板设备':'平板设备管理'));
 if(!readOnly)copy.append(node('p','开通码 15 分钟内有效，只在生成时显示一次。'));
 const actions=node('div',undefined,'toolbar');
 actions.append(workbenchHomeButton(),button('刷新',deviceDashboard,'secondary'));
 if(!readOnly)actions.append(button('开通新平板',openEnrollment));
 heading.append(copy,actions);
 const list=node('section',undefined,'device-list');
 if(!devices.length)list.append(node('div','尚未开通平板','empty'));
 for(const device of devices){const row=node('article',undefined,'item device-row'),title=node('div');title.append(node('h2',device.name),node('p','设备编号 '+device.id));
  const names=(device.class_ids||[]).map(id=>classes.find(item=>item.id===id)?.name||id),status=node('div',undefined,'device-status'),operations=node('div',undefined,'device-actions');
  status.append(node('span',device.active?'已激活':device.activation_pending?'等待开通':'已停用','badge device-state'));
  if(!readOnly)operations.append(button('重新签发',()=>reissueDevice(device),'secondary'),button('停用',()=>disableDevice(device),'secondary danger'));
  const scope=device.campus_wide?device.campus_name+' · 自动同步本校区班级':'授权班级：'+(names.join('、')||'未授权');
  row.append(title,node('p',scope),status,operations);list.append(row);}
 $('main').replaceChildren(heading,list);
}
async function reissueDevice(device){
 if(!window.confirm('重新签发后，这台设备的旧平板会立即失效。请先上传全部离线签到，再继续。'))return;
 const command=deviceCommand('reissue',device.id),result=await api('/v1/admin/devices/'+encodeURIComponent(device.id)+'/activation',{command_ref:command.command_ref});
 deviceCommands.delete(command.key);if(!result.activation_code)throw Error('开通码不可重复查看，请生成新的重新签发操作');showActivation(result);await deviceDashboard();
}
async function disableDevice(device){
 if(!window.confirm('确认停用“'+device.name+'”？设备令牌和未使用开通码将失效，但课堂、签到和课时数据不会删除。'))return;
 const command=deviceCommand('disable',device.id);await api('/v1/admin/devices/'+encodeURIComponent(device.id)+'/disable',{command_ref:command.command_ref});
 deviceCommands.delete(command.key);notify('设备已停用，业务数据保持不变');await deviceDashboard();
}
async function openEnrollment(){
 const content=directoryDialog('开通新平板'),form=node('form',undefined,'directory-form');
 const automatic=usesOwnerDuties()&&hasStaffRole('campus_admin');
 let campus=null;
 if(automatic){
  form.append(node('p','使用校区　'+identity.campus_name));
 }else{
  const {items:campuses}=await api('/v1/admin/campuses');
  if(!campuses.length)return notify('请先在账号管理中创建校区');
  campus=campusField(form,campuses,campuses.length===1?campuses[0].id:'','使用校区');
 }
 const name=field(form,'平板名称（选填）');name.required=false;name.maxLength=80;name.placeholder='留空时使用校区名称';
 form.append(node('p',automatic?'平板会自动同步本校区的班级和课次。':'平板会自动同步所选校区的班级和课次。','hint'));
 const submit=node('button','生成一次性开通码');submit.type='submit';form.append(submit);content.append(form);
 if(!$('device-dialog').open)$('device-dialog').showModal();
 const command=directoryCommandState(form);
 form.addEventListener('submit',async event=>{
  event.preventDefault();
  const payload=campus?{campus_id:campus.value,command_ref:''}:{command_ref:''};
  const chosenName=name.value.trim();
  if(chosenName)payload.name=chosenName;
  submit.disabled=true;
  try{
   const result=await api('/v1/admin/devices',command(payload));
   if(!result.activation_code)throw Error('开通码不可重复查看，请从平板列表重新签发');
   showActivation(result);
   await deviceDashboard();
  }catch(error){showError(error);}
  finally{if(submit.isConnected)submit.disabled=false;}
 });
}
function showActivation(result){
 const content=directoryDialog('请在平板上输入开通码');
 content.append(node('p',[result.campus_name,result.name,'开通码仅显示一次'].filter(Boolean).join(' · '),'hint'),node('div',result.activation_code,'activation-code'));
 const actions=node('div',undefined,'dialog-actions');actions.append(button('复制开通码',async()=>{try{await navigator.clipboard.writeText(result.activation_code);notify('开通码已复制，请安全交给平板操作人员');}catch(error){showError(error);}}));content.append(actions,node('p','平板路径：设置 → 网页主管理连接 → 使用一次性开通码（新版）；已开通设备请选择“安全换绑”。'));
 if(!$('device-dialog').open)$('device-dialog').showModal();
}
async function logout(){try{await api('/v1/auth/logout',{},undefined,null);}finally{login();}}

function workbenchSections(){
 const owner=hasStaffRole('owner'),campus=hasStaffRole('campus_admin'),accounts=hasStaffRole('account_admin');
 const teacher=hasStaffRole('teacher'),reviewer=hasStaffRole('performance_reviewer');
 const manage=owner||campus||accounts||hasStaffRole('admin'),staff=owner||campus||accounts;
 const sections=[];
 function section(title,icon,entries){
  const available=entries.filter(Boolean).map(([id,label,description,action,keywords=''])=>({id,label,description,action,keywords}));
  if(available.length)sections.push({title,icon,entries:available});
 }
 section('教学与签到','▤',[
  manage&&['schedule',owner?'课表':'课表管理',owner?'按日查看各班课次':'排课、改期与安排代课',()=>adminScheduleDashboard(),'临时调课 调整教师 停课 课程时间'],
  staff&&['substitute','跨校区代课申请','发起或跟进跨校区代课',()=>staffRequestDashboard('cross')],
 ]);
 section('学生与班级','▦',[
  teacher&&['students','我的学生','查看任教班级名单与学生课时',teacherStudentsDashboard,'新生 录入学生 剩余课时 人脸档案'],
  teacher&&identity.wechat_teacher_review_enabled&&['parent-applications','家长绑定申请','核实任教班级的监护人申请',teacherWechatApplications,'微信 我的孩子 审核'],
  manage&&['directory','学生与班级','查学生档案、班级和课程',adminDirectoryDashboard,'建班 新建课程 设置任课 退班 学籍'],
  campus&&['long-absences','长期不来学生','审核教师申请、查看名单和恢复上课',()=>studentLongAbsenceDashboard(true),'停课 暂停 恢复活跃'],
  teacher&&['my-transfers','我的调班申请','跟进本人提交的转班与升级申请',()=>staffRequestDashboard('teacher')],
  teacher&&['my-long-absences','我的长期不来申请','查看本人提交的长期不来申请',()=>studentLongAbsenceDashboard(false),'停课 暂停'],
  staff&&['transfer-requests','学生调班申请','处理校区转班与升级申请',()=>staffRequestDashboard('class')],
 ]);
 section('纳新与续费','▥',[
  (campus||reviewer)&&['enrollment','纳新登记','登记新生及推荐、体验课教师',adminEnrollmentDashboard,'招生 招新 纳新奖励'],
  ((manage&&!owner)||reviewer)&&['renewal','续费登记','为已有学生登记续费',adminRenewalDashboard,'缴费 收费 充值'],
  reviewer&&['registration-month','纳新和续费看板','按月、按校区查看纳新、续费与奖励',()=>monthlyRegistrationBoard(),'报名 续费 招新 奖励'],
  manage&&['monthly','招新续费月报','查看各月招新与续费汇总',()=>adminMonthlyReport()],
 ]);
 section('工作填报与考核','✓',[
  (staff||teacher||reviewer)&&['reports-entry','工作填报','填写材料、审核和查看填报记录',()=>workbenchDashboard(),'工作提交 周报 月报 月计划 截图反馈 填报设置 校区填报负责人'],
  reviewer&&['weekly-plan-leads','周计划负责人','指定各校区的周计划填报人',()=>workbenchWeeklyPlanLeads(chinaToday()),'校区负责人 设置 指定'],
  (teacher||campus||reviewer||owner)&&['kpi','KPI 考核结果',reviewer?'上传、发布和查看各月 KPI':'查看各月 KPI 结果',()=>workbenchKpi(chinaToday()),'绩效分数 历史KPI Excel 榜单'],
 ]);
 section('课时与工资','◷',[
  teacher&&['my-fees','我的课时费','查本人每周或每月课时费',()=>teachingFeesDashboard(false)],
  manage&&['all-fees','教师课时费','查询教师的课时费明细',()=>teachingFeesDashboard(true)],
  (staff||reviewer)&&['review','课时费审核','按校区和周期核对课时费',feeReviewDashboard],
  (staff||(reviewer&&usesOwnerDuties()))&&['balances','课时调整申请','查看学生课时调整进度',balanceRequestsDashboard,'修改课时 审批'],
  staff&&['rates','费率申请','查看课程课时费率及申请',courseFeeProposalDashboard,'设置课时费'],
  (teacher||owner||campus||reviewer)&&['payroll',reviewer?'工资明细与发放':owner?'工资明细':'我的工资单',
   reviewer?'核对并发放工资':'查看已发放的工资单',()=>payrollDashboard(),'薪资 结算'],
 ]);
 section('出勤统计','▥',[
  teacher&&['my-attendance','我的到课率','按周查看本人课堂出勤',()=>teacherWeeklyReport()],
  (staff||reviewer)&&['attendance','教师到课率','按周或按月查看教师出勤',()=>staffPerformanceDashboard(),'应到 实到'],
  manage&&['weekly',campus?'校区周报':'全校周报','查看各周出勤汇总',()=>adminWeeklyReport()],
 ]);
 section('账号与设备','⚙',[
  manage&&['accounts',ownerManagesOrganization()?'账号与校区':owner?'账号信息':'账号管理',ownerManagesOrganization()?'管理账号、校区与身份':'查看人员账号',adminAccountDashboard,'创建教师 创建校区 设置权限'],
  (accounts||ownerManagesOrganization()||(campus&&!usesOwnerDuties()))&&['account-requests','教师开户申请','查看和处理教师开户申请',()=>staffRequestDashboard('accounts')],
  (owner||accounts)&&['permissions',owner&&!ownerManagesOrganization()?'身份与操作记录':'管理权限','查看身份分配与操作记录',ownerStaffDashboard],
  manage&&['devices',owner?'平板设备':'平板设备管理',owner?'查看平板使用状态':'开通平板、生成一次性开通码',deviceDashboard,owner?'签到设备':'注册平板 设备管理 激活码 换绑'],
  manage&&!owner&&['faces','人脸档案','查看学生人脸档案的录入状态',adminFaceDashboard,'重新录入人脸'],
 ]);
 return sections;
}

let navigationIdentity=null,resetWorkbenchDrawer=null,dashboardClock,workbenchRoute=null;
const workbenchMobile=matchMedia('(max-width: 879px)');
async function openWorkbenchPage(action){
 const headingBefore=$('main').querySelector('h1');
 await action();
 const heading=$('main').querySelector('h1');
 if(heading&&heading!==headingBefore){
  updateWorkbenchLocation();
  heading.tabIndex=-1;
  heading.focus();
 }
}
function focusWorkbenchContent(){
 const target=$('main').querySelector('h1')||$('main');
 target.tabIndex=-1;target.focus();
}
function confirmWorkbenchLeave(){
 if($('main').querySelector('form[aria-busy="true"]')){notify('正在保存，请稍候。');return false;}
 return !$('main').querySelector('[data-workbench-draft="dirty"]')||window.confirm('此页有未保存的更改。要离开吗？');
}
function trackWorkbenchForm(form){
 const fields=[...form.elements].filter(field=>field.matches('input,select,textarea'));
 const snapshot=()=>JSON.stringify(fields.map(field=>field.type==='checkbox'||field.type==='radio'?field.checked:field.value));
 let saved=snapshot();
 const update=()=>{form.dataset.workbenchDraft=snapshot()===saved?'clean':'dirty';};
 form.addEventListener('input',update);form.addEventListener('change',update);
 return ()=>{saved=snapshot();update();};
}
function workbenchRouteState(context,id,index,detail=false){
 return {scope:context.scope,id,index,detail};
}
function workbenchHomeButton(){return button('返回工作台',()=>goWorkbenchSection('home'),'secondary workbench-desktop-home');}
function openWorkbenchDetail(action,{section=workbenchRoute?.state.id,previous}={}){
 return goWorkbenchSection(section,{action,previous,detail:true});
}
function returnFromWorkbenchDetail(fallback,{refreshPrevious}={}){
 const context=workbenchRoute;
 if(context?.state.detail){
  if(refreshPrevious)context.visits.set(context.state.index-1,refreshPrevious);
  return history.back();
 }
 if(confirmWorkbenchLeave())return openWorkbenchPage(fallback);
}
function rememberWorkbenchPage(id,render){
 const context=workbenchRoute;
 if(context?.state.id===id)context.visits.set(context.state.index,render);
}
async function goWorkbenchSection(id,{close,restore,action,previous,detail=false}={}){
 const context=workbenchRoute,entry=context?.entries.get(id);
 if(!entry||context.opening||(!restore&&!confirmWorkbenchLeave()))return false;
 const current=context.state;
 const render=restore?context.visits.get(restore.index):action||entry.action;
 if(!render)return false;
 context.opening=true;
 try{
  close?.();
  await openWorkbenchPage(render);
  if(context!==workbenchRoute)return false;
  if(restore)context.state=restore;
  else{
   if(previous)context.visits.set(current.index,previous);
   if(detail||current.detail||current.id!==id){
    context.state=workbenchRouteState(context,id,current.index+1,detail);
    for(const index of context.visits.keys())if(index>current.index)context.visits.delete(index);
    history.pushState({workbench:context.state},'');
   }
   context.visits.set(context.state.index,render);
  }
  updateWorkbenchLocation();
  return true;
 }finally{context.opening=false;}
}
async function restoreWorkbenchSection(event){
 const context=workbenchRoute,target=event.state?.workbench;
 if(!context)return;
 if(target?.scope!==context.scope){
  history.replaceState({workbench:context.state},'');return;
 }
 const delta=context.state.index-target.index;
 if(!delta)return;
 try{
  if(!context.opening&&confirmWorkbenchLeave()&&await goWorkbenchSection(target.id,{restore:target}))return;
 }catch(error){showError(error);}
 if(context===workbenchRoute)history.go(delta);
}
function workbenchLink(entry,close){
 const link=button(entry.label,()=>goWorkbenchSection(entry.id,{close}),'workbench-menu-link');
 link.dataset.workbenchPage=entry.id;
 return link;
}
function mountWorkbenchNavigation(){
 const nav=$('workbench-navigation'),topbar=$('workbench-topbar'),tabs=$('workbench-tabs');
 if(navigationIdentity===identity)return;
 resetWorkbenchDrawer?.();resetWorkbenchDrawer=null;
 navigationIdentity=identity;
 nav.hidden=topbar.hidden=tabs.hidden=!identity;
 $('workbench-skip').hidden=!identity;
 document.body.classList.toggle('has-workbench-navigation',Boolean(identity));
 nav.replaceChildren();topbar.replaceChildren();tabs.replaceChildren();
 if(!identity){workbenchRoute=null;history.replaceState(null,'');return;}
 const sections=workbenchSections();
 const homeEntry={id:'home',label:'今日工作台',action:openWorkbenchHome};
 const reminderEntry={id:'reminders',label:'消息提醒',action:workbenchReminders};
 const routes=new Map([homeEntry,reminderEntry,{id:'profile',label:'个人资料',action:personalProfilePage},
  ...sections.flatMap(section=>section.entries)].map(entry=>[entry.id,entry]));
 workbenchRoute={scope:runtimeRequestRef(),entries:routes,opening:false,visits:new Map([[0,homeEntry.action]])};
 workbenchRoute.state=workbenchRouteState(workbenchRoute,'home',0);
 history.replaceState({workbench:workbenchRoute.state},'');
 const home=workbenchLink(homeEntry,leaveMenu);
 home.classList.add('workbench-nav-home');
 const toggle=button('菜单',()=>setDrawer(!drawerOpen),'secondary workbench-drawer-toggle');
 toggle.prepend(workbenchIcon('☰'));
 toggle.setAttribute('aria-label','功能菜单');toggle.setAttribute('aria-controls',nav.id);
 const crumb=node('div',undefined,'workbench-crumb'),pageName=node('b');
 const separator=node('span','/');separator.setAttribute('aria-hidden','true');
 const back=button('‹',()=>history.back(),'secondary workbench-page-back');
 back.id='workbench-page-back';back.hidden=true;back.setAttribute('aria-label','返回上一页');
 pageName.id='workbench-page-name';crumb.append(node('span','工作空间','workbench-breadcrumb-root'),separator,pageName);topbar.append(toggle,back,crumb);
 const brand=node('div',undefined,'workbench-sidebar-brand'),brandName=node('div');
 brandName.append(node('strong','未来学校'),node('small','教务运营工作台'));
 const close=button('×',()=>setDrawer(false,true),'secondary workbench-drawer-close');
 close.setAttribute('aria-label','关闭菜单');
 const logo=node('img',undefined,'workbench-sidebar-logo');logo.src='/future-school-logo.png';logo.alt='';
 brand.append(logo,brandName,close);
 const campus=identity.campus_name||(hasStaffRole('teacher')?identity.teacher_campus_name:'')||'全部校区';
 const panel=node('div',undefined,'workbench-menu');panel.id='workbench-menu';
 const searchLabel=node('label','搜索功能','workbench-menu-search'),search=node('input');
 search.type='search';search.placeholder='例如：'+(hasStaffRole('campus_admin')?'课表、开通码':
  hasStaffRole('performance_reviewer')?'KPI、工资':hasStaffRole('teacher')?'临时调班、剩余课时':'课表、账号');
 search.autocomplete='off';searchLabel.append(search);
 const results=node('div',undefined,'workbench-menu-groups'),empty=node('p','没有匹配的功能，试试其他关键词。','workbench-menu-empty');
 empty.setAttribute('role','status');empty.hidden=true;
 const groupNodes=sections.map(({title,icon,entries},index)=>{
  const group=node('details',undefined,'workbench-menu-group'),list=node('ul'),label=node('summary');
  label.append(workbenchIcon(icon),node('span',title));group.open=index<2;
  const links=entries.map(entry=>{
   const row=node('li');row.append(workbenchLink(entry,leaveMenu));list.append(row);
   return {row,text:[title,entry.label,entry.description,entry.keywords].join(' ').toLocaleLowerCase()};
  });
  group.append(label,list);results.append(group);
  return {group,links,wasOpen:group.open};
 });
 let drawerOpen=false,searching=false;
 const filter=()=>{
  const terms=search.value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const homeTerms=hasStaffRole('teacher')?'今日工作台 首页 我的课堂 课程 课表 签到 人脸 请假 临时调班':'今日工作台 首页';
  home.hidden=!terms.every(term=>homeTerms.includes(term));
  for(const item of groupNodes){
   const {group,links}=item;
   if(terms.length&&!searching)item.wasOpen=group.open;
   for(const {row,text} of links)row.hidden=!terms.every(term=>text.includes(term));
   group.hidden=links.every(({row})=>row.hidden);
   if(terms.length)group.open=!group.hidden;
   else if(searching)group.open=item.wasOpen;
  }
  searching=Boolean(terms.length);
  empty.hidden=!home.hidden||groupNodes.some(({group})=>!group.hidden);
 };
 function setDrawer(open,restoreFocus=false){
  drawerOpen=workbenchMobile.matches&&open;
  toggle.setAttribute('aria-expanded',String(drawerOpen));
  $('workbench-backdrop').hidden=!drawerOpen;
  nav.classList.toggle('drawer-open',drawerOpen);
  document.body.classList.toggle('workbench-drawer-open',drawerOpen);
  for(const id of ['workbench-skip','workbench-header','main','workbench-footer','workbench-tabs'])$(id).inert=drawerOpen;
  if(restoreFocus&&workbenchMobile.matches)toggle.focus();
  nav.inert=workbenchMobile.matches&&!drawerOpen;
  if(drawerOpen)close.focus();
 }
 function leaveMenu(){setDrawer(false);search.value='';filter();}
 resetWorkbenchDrawer=()=>setDrawer(false);
 $('workbench-backdrop').onclick=()=>setDrawer(false,true);
 search.addEventListener('input',filter);
 nav.onkeydown=event=>{
  if(!drawerOpen)return;
  if(event.key==='Escape'){event.preventDefault();setDrawer(false,true);return;}
  if(event.key!=='Tab')return;
  const controls=[...nav.querySelectorAll('button,input,summary')].filter(control=>control.getClientRects().length&&!control.disabled);
  const first=controls[0],last=controls.at(-1);
  if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
  else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
 };
 const controls=node('div',undefined,'workbench-nav-controls');
 const reminders=workbenchLink(reminderEntry,leaveMenu);reminders.classList.add('secondary');controls.append(reminders);
 home.prepend(workbenchIcon('▦'));
 panel.append(home,searchLabel,results,empty);nav.append(brand,node('div',campus,'workbench-scope'),panel,controls);
 const shortcuts={
  teacher:[['students','学生','♙'],['reports-entry','填报','▤']],
  performance_reviewer:[['review','课时费','✓'],['reports-entry','填报','▤'],['registration-month','纳新续费','▥']],
  owner:[['weekly','报表','▥'],['accounts','账号','♙']],
  account_admin:[['accounts','账号','♙'],['devices','设备','▣']],
 }[workbenchRole]||[['schedule','课表','▦'],['directory','教务','▤']];
 for(const [key,label,symbol] of [['home',hasStaffRole('teacher')?'课堂':'首页','⌂'],...shortcuts,['reminders','提醒','◷']]){
  if(!routes.has(key))continue;
  const link=workbenchLink({...routes.get(key),label},leaveMenu);
  link.classList.add('workbench-tab');link.prepend(workbenchIcon(symbol));tabs.append(link);
 }
 setDrawer(false);updateWorkbenchLocation();
}

function workbenchIcon(text){
 const icon=node('span',text,'workbench-icon');icon.setAttribute('aria-hidden','true');return icon;
}

function workbenchRecordCards(table){
 if(!table)return;
 table.classList.add('workbench-record-cards');table.setAttribute('role','table');
 const headings=[...table.tHead.rows[0].cells];
 headings.forEach(cell=>{cell.scope='col';cell.setAttribute('role','columnheader');});
 table.tHead.setAttribute('role','rowgroup');table.tHead.rows[0].setAttribute('role','row');
 for(const body of table.tBodies){
  body.setAttribute('role','rowgroup');
  for(const row of body.rows){
   row.setAttribute('role','row');
   for(const [index,cell] of [...row.cells].entries()){
    cell.setAttribute('role','cell');
    if(index===0||cell.querySelector('.workbench-record-label')||!headings[index])continue;
    const label=node('span',headings[index].textContent,'workbench-record-label');
    label.setAttribute('aria-hidden','true');cell.prepend(label);
   }
  }
 }
}

function updateWorkbenchLocation(){
 const title=$('main').querySelector('h1')?.textContent||'';
 document.title=title?title+' · 未来学校':'未来学校 · 统一工作台';
 const page=$('workbench-page-name');
 if(!page)return;
 page.textContent=title;
 const nav=$('workbench-navigation');
 const links=[...nav.querySelectorAll('[data-workbench-page]'),...$('workbench-tabs').querySelectorAll('[data-workbench-page]')];
 const current=$('main').querySelector('.workbench-overview')?'home':workbenchRoute?.state.id;
 $('workbench-page-back').hidden=!workbenchRoute?.state.index;
 for(const link of links){
  const active=link.dataset.workbenchPage===current;
  if(active){
   if(!link.hasAttribute('aria-current'))link.closest('details')?.setAttribute('open','');
   link.setAttribute('aria-current','page');
  }
  else link.removeAttribute('aria-current');
 }
}

function workbenchMetric(label,unit,open){
 const card=open?button('',open,'workbench-metric workbench-metric-action'):node('div',undefined,'workbench-metric');
 const value=node('strong','—'),detail=node('span','加载中…','workbench-metric-detail');
 const amount=node('span',undefined,'workbench-metric-value');
 amount.append(value,node('small',unit));card.append(node('span',label),amount,detail);
 if(open){card.disabled=true;card.setAttribute('aria-haspopup','dialog');}
 return {card,show(number,description){value.textContent=number??'—';detail.textContent=description;}};
}

const LOW_HOURS_LIMIT=10;

function workbenchLowHoursStudents(items){
 const students=new Map();
 for(const item of items){
  const id=item.student_id||item.id;
  if(!id||item.active===false||item.annual_fee_class||item.annual_program_name||item.balance_units==null||
     lessonHours(item.balance_units)>LOW_HOURS_LIMIT)continue;
  if(!students.has(id))students.set(id,{name:item.name,units:item.balance_units,classes:new Set()});
  const student=students.get(id);
  for(const name of item.class_names||[item.class_name])if(name)student.classes.add(name);
 }
 return [...students.values()].sort((a,b)=>a.units-b.units||a.name.localeCompare(b.name,'zh-CN'));
}

function openWorkbenchLowHours(students){
 const content=directoryDialog('课时不足学生');
 content.append(node('p','剩余课时 ≤ '+LOW_HOURS_LIMIT+' 课时 · '+students.length+' 人','workbench-low-hours-summary'));
 if(students.length){
  const list=node('ul',undefined,'workbench-low-hours-list');
  list.tabIndex=0;list.setAttribute('role','list');list.setAttribute('aria-label','课时不足学生名单');
  for(const student of students){
   const row=node('li'),name=node('div');name.append(node('strong',student.name));
   if(student.classes.size)name.append(node('small',[...student.classes].join('、')));
   row.append(name,node('span',teacherLessonHours(student.units),'workbench-low-hours-balance'));list.append(row);
  }
  content.append(list);
 }else content.append(node('p','当前没有符合条件的学生。','workbench-overview-empty'));
 $('device-dialog').showModal();
 const title=$('dialog-title');title.tabIndex=-1;title.focus();
}

function workbenchLessonStatus(lesson,now){
 if(lesson.state!=='scheduled')return '已取消';
 if(now<lesson.starts_at)return '未开始';
 return now<lesson.ends_at?'上课中':'已结束';
}

function workbenchLessons(panel,items,inspect,date){
 clearTimeout(dashboardClock);
 const tabs=node('div',undefined,'workbench-lesson-tabs'),list=node('div',undefined,'workbench-lesson-list');
 let selected='全部';
 const statuses=['全部','上课中','未开始','已结束'];
 if(items.some(item=>item.state!=='scheduled'))statuses.push('已取消');
 const controls=statuses.map(status=>button(status,()=>{selected=status;render(true);},'workbench-text-button'));
 tabs.setAttribute('role','group');tabs.setAttribute('aria-label','按课程状态筛选');tabs.append(...controls);
 const columns=node('div',undefined,'workbench-lesson-row workbench-lesson-columns');
 columns.setAttribute('aria-hidden','true');
 for(const label of ['上课时间','课程 / 班级','任课教师','实到 / 应到','状态',''])columns.append(node('span',label));
 panel.append(tabs,columns,list);
 const rows=items.map(item=>{
  const row=node('article',undefined,'workbench-lesson-row'),title=node('div',undefined,'workbench-lesson-name');
  const open=button('查看签到',()=>hasStaffRole('teacher')?
   openWorkbenchDetail(()=>inspect(item),{previous:()=>teacherDashboard(date)}):inspect(item),'workbench-text-button workbench-lesson-open');
  open.setAttribute('aria-label','查看'+item.class_name+'签到');open.dataset.lessonId=item.id;
  title.append(node('strong',item.class_name),node('small',[item.course_name,item.is_substitute?'临时代课':''].filter(Boolean).join(' · ')));
  const time=item.flexible_checkin?flexibleCheckinLabel(item):lessonTime(item.starts_at)+' – '+lessonTime(item.ends_at);
  const teacher=node('span',undefined,'workbench-lesson-teacher');
  teacher.append(node('span','任课教师 ','workbench-cell-label'),document.createTextNode(item.teacher_names||item.teacher_name||'未安排'));
  const attendance=node('span',undefined,'workbench-lesson-attendance');
  attendance.append(node('span','实到 / 应到 ','workbench-cell-label'),node('span',item.arrived_count+' / '+item.expected_count,'workbench-attendance-display'),
   node('span',`实到 ${item.arrived_count} 人，应到 ${item.expected_count} 人`,'workbench-visually-hidden'));
  attendance.querySelector('.workbench-cell-label').setAttribute('aria-hidden','true');
  attendance.querySelector('.workbench-attendance-display').setAttribute('aria-hidden','true');
  const badge=node('span',undefined,'workbench-lesson-badge');
  row.append(node('time',time),title,teacher,attendance,badge,open);list.append(row);
  return {item,row,open,badge};
 });
 const empty=node('p',items.length?'没有符合筛选条件的课程。':'这一天没有安排课程。','workbench-overview-empty');
 list.append(empty);
 function render(announce=false){
  clearTimeout(dashboardClock);
  if(!panel.isConnected)return;
  const now=Date.now()/1000;
  for(let i=0;i<controls.length;i++)controls[i].setAttribute('aria-pressed',String(statuses[i]===selected));
  let visible=0;
  for(const {item,row,open,badge} of rows){
   const status=workbenchLessonStatus(item,now),show=selected==='全部'||selected===status;
   if(!show&&row.contains(document.activeElement))controls[statuses.indexOf(selected)].focus();
   row.hidden=!show;if(show)visible++;
   const current=status==='上课中';
   if(current)row.setAttribute('aria-current','time');else row.removeAttribute('aria-current');
   open.classList.toggle('workbench-lesson-active',current);
   if(badge.dataset.status!==status){badge.dataset.status=status;badge.textContent=status;}
  }
  empty.hidden=visible>0;columns.hidden=!visible;
  if(announce)announceWorkbench(selected+'，显示 '+visible+' 节课程');
  if(date!==chinaToday())return;
  const boundaries=items.filter(item=>item.state==='scheduled').flatMap(item=>[item.starts_at,item.ends_at]).filter(at=>at>now);
  if(boundaries.length)dashboardClock=setTimeout(render,Math.min(2147483647,Math.ceil((Math.min(...boundaries)-now)*1000)));
 }
 render();
}

function workbenchOverview({date=chinaToday(),loadLessons,inspect,dateControls,shortcuts,balanceEndpoint,sidePanel}){
 const entries=new Map(workbenchSections().flatMap(section=>section.entries).map(entry=>[entry.id,entry]));
 const session=identity,today=date===chinaToday();
 const page=node('div',undefined,'workbench-overview'),header=node('div',undefined,'workbench-overview-heading'),copy=node('div');
 copy.append(node('h1',today?'今日工作台':'工作台'),node('p',teacherDisplayDate.format(new Date(date+'T12:00:00+08:00'))));
 header.append(copy);page.append(header);
 const enrollment=entries.get('enrollment');
 if(enrollment)header.append(button('纳新登记',()=>goWorkbenchSection('enrollment')));
 if(dateControls)header.append(dateControls);
 const metrics=node('div',undefined,'workbench-metrics'),courses=workbenchMetric(today?'今日课程':'当日课程','节');
 const expected=workbenchMetric('应到学生','人次'),pending=workbenchMetric('待处理事项','项');
 let lowHoursStudents=[];
 const low=workbenchMetric('课时不足','人',()=>openWorkbenchLowHours(lowHoursStudents));
 pending.card.classList.add('workbench-metric-pending');
 if(loadLessons)metrics.append(courses.card,expected.card);
 metrics.append(pending.card);if(balanceEndpoint)metrics.append(low.card);
 page.append(metrics);
 const layout=node('div',undefined,'workbench-overview-grid'),side=node('div',undefined,'workbench-overview-side');
 const lessons=node('section',undefined,'workbench-overview-panel'),lessonHead=node('div',undefined,'workbench-panel-heading');
 lessonHead.append(node('h2',today?'今日课程':'当日课程'));
 if(entries.has('schedule'))lessonHead.append(button('查看完整课表',()=>goWorkbenchSection('schedule',{action:()=>{
  adminScheduleView='daily';return adminScheduleDashboard(date);
 }}),'workbench-text-button'));
 lessons.append(lessonHead);
 const reminders=node('section',undefined,'workbench-overview-panel'),reminderHead=node('div',undefined,'workbench-panel-heading');
 reminderHead.append(node('h2','需要你处理'),button('消息提醒',()=>goWorkbenchSection('reminders'),'workbench-text-button'));
 const reminderBody=node('div');reminders.append(reminderHead,reminderBody);side.append(reminders);
 const quick=node('section',undefined,'workbench-overview-panel workbench-overview-quick'),links=node('div');
 quick.append(node('h2','常用操作'),links);
 for(const id of shortcuts){const entry=entries.get(id);if(entry)links.append(workbenchLink(entry));}
 if(links.childElementCount)side.append(quick);
 if(sidePanel)side.append(sidePanel);
 if(loadLessons)layout.append(lessons);else layout.classList.add('workbench-overview-no-lessons');
 layout.append(side);page.append(layout);$('main').replaceChildren(page);
 const active=()=>page.isConnected&&identity===session;
 const status=text=>{const message=node('p',text,'workbench-overview-empty');message.setAttribute('role','status');return message;};
 if(loadLessons){
  const loading=status('正在加载课程…');lessons.append(loading);
  Promise.resolve().then(loadLessons).then(items=>{
   if(!active())return;
   const scheduled=items.filter(item=>item.state==='scheduled');
   courses.show(scheduled.length,items.length===scheduled.length?'已安排':(items.length-scheduled.length)+' 节已取消');
   expected.show(scheduled.reduce((sum,item)=>sum+item.expected_count,0),'按课次汇总');
   loading.remove();workbenchLessons(lessons,items,inspect,date);
  }).catch(()=>{
   if(active()){loading.textContent='暂时无法读取课程。';courses.show(null,'暂不可用');expected.show(null,'暂不可用');}
  });
 }
 reminderBody.append(status('正在加载待办…'));
 Promise.allSettled(reminderSources(chinaToday()).map(async source=>source.read(await api(source.endpoint)))).then(results=>{
  if(!active())return;
  const available=results.flatMap(result=>result.status==='fulfilled'?result.value:[]),partial=results.some(result=>result.status==='rejected');
  pending.show(partial&&!available.length?null:available.length,partial?'部分提醒暂不可用':'按提醒类别统计');
  reminderBody.replaceChildren();
  for(const item of available.slice(0,3)){
   const row=node('div',undefined,'workbench-todo'),copy=node('div');
   const open=button('查看',()=>openWorkbenchReminder(item),'workbench-text-button');open.setAttribute('aria-label','查看'+item.title);
   copy.append(node('strong',item.title),node('p',item.detail));row.append(workbenchIcon('◷'),copy,open);reminderBody.append(row);
  }
  if(!available.length)reminderBody.append(status(partial?'暂时无法读取待办。':'当前没有需要处理的事项。'));
 });
 if(balanceEndpoint){
  api(balanceEndpoint).then(({items})=>{
   if(!active())return;
   lowHoursStudents=workbenchLowHoursStudents(items);
   low.show(lowHoursStudents.length,'剩余课时 ≤ '+LOW_HOURS_LIMIT+' 课时 · 查看名单 →');
   low.card.disabled=false;
  }).catch(()=>{if(active())low.show(null,'暂时无法读取课时余额');});
 }
}

async function dashboard(){
 managementIdentity();mountWorkbenchNavigation();
 const date=chinaToday(),owner=hasStaffRole('owner'),campus=hasStaffRole('campus_admin'),reviewer=hasStaffRole('performance_reviewer');
 workbenchOverview({date,
  loadLessons:reviewer?null:async()=> (await api('/v1/admin/lessons?date='+encodeURIComponent(date))).items,
  inspect:item=>openCancelledLesson(item,true),balanceEndpoint:reviewer?null:'/v1/admin/students',
  shortcuts:reviewer?['reports-entry','review','payroll','registration-month']:owner?['attendance','payroll','accounts']:
   campus?['schedule','directory','reports-entry','renewal']:['accounts','directory','schedule'],
 });
}

workbenchMobile.addEventListener('change',()=>resetWorkbenchDrawer?.());
window.addEventListener('popstate',restoreWorkbenchSection);
window.addEventListener('beforeunload',event=>{
 if($('main').querySelector('[data-workbench-draft="dirty"],form[aria-busy="true"]')){event.preventDefault();event.returnValue=true;}
});
$('workbench-skip').addEventListener('click',event=>{event.preventDefault();focusWorkbenchContent();});
new MutationObserver(updateWorkbenchLocation).observe($('main'),{childList:true});
document.addEventListener('pointerdown',event=>{
 const account=$('identity').querySelector('.workbench-account[open]');
 if(account&&!account.contains(event.target))account.open=false;
});
document.addEventListener('keydown',event=>{
 if(event.key!=='Escape')return;
 const account=$('identity').querySelector('.workbench-account[open]');
 if(account?.contains(document.activeElement)){event.preventDefault();account.open=false;account.querySelector('summary').focus();}
});
$('close-dialog').addEventListener('click',()=>$('device-dialog').close());
$('close-sheet').addEventListener('click',()=>$('close-dialog').click());
new MutationObserver(()=>{$('close-sheet').disabled=$('close-dialog').disabled;})
 .observe($('close-dialog'),{attributes:true,attributeFilter:['disabled']});
$('device-dialog').addEventListener('close',()=>FaceEngine.stop());
login();
