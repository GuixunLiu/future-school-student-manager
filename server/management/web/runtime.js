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
function deviceCommand(kind,deviceId){const key=kind+':'+deviceId;if(!deviceCommands.has(key))deviceCommands.set(key,runtimeRequestRef());return{key,command_ref:deviceCommands.get(key)};}
function node(tag,text,className){const element=document.createElement(tag);if(text!==undefined)element.textContent=text;if(className)element.className=className;return element;}
function button(text,action,kind=''){const element=node('button',text,kind);element.type='button';element.addEventListener('click',()=>Promise.resolve().then(action).catch(showError));return element;}
function field(form,title,type='text'){const label=node('label',title),input=node('input');input.type=type;input.required=true;label.append(input);form.append(label);return input;}
function notify(text){clearTimeout(noticeTimer);$('notice').textContent=text;$('notice').style.display='block';noticeTimer=setTimeout(()=>$('notice').style.display='none',6000);}
function showError(error){notify(error.message||'操作未完成，请刷新后核对');}
function runtimeAuthHeaders(role=workbenchRole,campus=workbenchCampus){
 return token?{Authorization:'Bearer '+token,...(role?{'X-Workbench-Role':role}:{}),
  ...(role==='campus_admin'&&campus?{'X-Workbench-Campus':campus}:{})}:{};
}
async function api(path,body,method,role=workbenchRole,campus=workbenchCampus){const response=await fetch(path,{method:method||(body===undefined?'GET':'POST'),headers:{...runtimeAuthHeaders(role,campus),...(body!==undefined?{'Content-Type':'application/json'}:{})},body:body===undefined?undefined:JSON.stringify(body),cache:'no-store'});let data;try{data=await response.json();}catch{data=null;}if(!response.ok||!data){if(response.status===401&&token)login();const error=Error(data?.error?.message||'服务暂时不可用，请稍后重试（'+response.status+'）');error.status=response.status;error.code=data?.error?.code;throw error;}return data;}
function login(){
 token='';identity=accountIdentity=workbenchRole=workbenchCampus=null;$('identity').replaceChildren();$('device-dialog').close();
 document.body.classList.remove('choosing-workbench-role');
 mountWorkbenchNavigation();
 const panel=node('section',undefined,'panel login'),form=node('form');panel.append(node('h1','登录统一工作台'));
 const account=field(form,'账号'),password=field(form,'密码','password');account.autocomplete='username';password.autocomplete='current-password';
 const submit=node('button','登录');submit.type='submit';form.append(submit);panel.append(form);$('main').replaceChildren(panel);
 form.addEventListener('submit',async event=>{
  event.preventDefault();submit.disabled=true;
  try{
   const result=await api('/v1/auth/login',{login:account.value.trim(),password:password.value});
   password.value='';token=result.access_token;accountIdentity=await api('/v1/me');
   const roles=availableWorkbenchRoles();
   if(roles.length>1)chooseWorkbenchRole();
   else if(roles.length===1)await activateWorkbenchRole(roles[0]);
   else throw Error('当前账号尚未分配工作台权限');
  }catch(error){showError(error);}finally{submit.disabled=false;}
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
 if(['owner','account_admin','campus_admin'].some(hasStaffRole))return dashboard();
 if(hasStaffRole('performance_reviewer'))return feeReviewDashboard();
 if(hasStaffRole('teacher'))return teacherDashboard();
 if(hasStaffRole('admin'))return dashboard();
 throw Error('当前账号尚未分配工作台权限');
}
function managementIdentity(){
 const person=identity||accountIdentity;
 if(!person)return;
 const name=[person.profile_display_name||person.display_name,workbenchIdentities[workbenchRole]?.[0],person.campus_name].filter(Boolean).join(' · ');
 const controls=[node('span',name)];
 if(identity)controls.push(button('个人资料',()=>openWorkbenchPage(personalProfilePage),'secondary profile-open'));
 controls.push(button('退出',logout,'secondary'));
 $('identity').replaceChildren(...controls);
}

async function personalProfilePage(){
 const session=token;
 const profile=await api('/v1/me/profile');
 if(!session||session!==token)return;
 const heading=campusHeading('个人资料','登录账号 '+profile.login+' · 登记姓名 '+profile.registered_name);
 heading.append(button('返回工作台',()=>openWorkbenchPage(openWorkbenchHome),'secondary'));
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
 actions.append(button('返回工作台',dashboard,'secondary'),button('刷新',deviceDashboard,'secondary'));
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
 function section(title,entries){
  const available=entries.filter(Boolean).map(([id,label,description,action,keywords=''])=>({id,label,description,action,keywords}));
  if(available.length)sections.push({title,entries:available});
 }
 section('教学与签到',[
  teacher&&['classroom','我的课堂','看课表、给学生签到或临时调班',()=>teacherDashboard(),'补课 请假 人脸签到 录入人脸'],
  manage&&['schedule',owner?'课表':'课表管理',owner?'按日查看各班课次':'排课、改期与安排代课',()=>adminScheduleDashboard(),'临时调课 调整教师 停课 课程时间'],
  staff&&['substitute','跨校区代课申请','发起或跟进跨校区代课',()=>staffRequestDashboard('cross')],
 ]);
 section('学生与班级',[
  teacher&&['students','我的学生','查看任教班级名单与学生课时',teacherStudentsDashboard,'新生 录入学生 剩余课时 人脸档案'],
  teacher&&identity.wechat_teacher_review_enabled&&['parent-applications','家长绑定申请','核实任教班级的监护人申请',teacherWechatApplications,'微信 我的孩子 审核'],
  manage&&['directory','学生与班级','查学生档案、班级和课程',adminDirectoryDashboard,'建班 新建课程 设置任课 退班 学籍'],
  campus&&['long-absences','长期不来学生','审核教师申请、查看名单和恢复上课',()=>studentLongAbsenceDashboard(true),'停课 暂停 恢复活跃'],
  teacher&&['my-transfers','我的调班申请','跟进本人提交的转班与升级申请',()=>staffRequestDashboard('teacher')],
  staff&&['transfer-requests','学生调班申请','处理校区转班与升级申请',()=>staffRequestDashboard('class')],
  (campus||reviewer)&&['enrollment','纳新登记','登记新生及推荐、体验课教师',adminEnrollmentDashboard,'招生 纳新奖励'],
  ((manage&&!owner)||reviewer)&&['renewal','续费登记','为已有学生登记续费',adminRenewalDashboard,'缴费 收费 充值'],
 ]);
 section('填报与考核',[
  (staff||teacher||reviewer)&&['reports-entry',staff&&!teacher&&!reviewer?'查看填报':'工作提交','周报、月报与工作反馈',()=>workbenchDashboard(),'截图反馈 填报设置 校区填报负责人'],
  reviewer&&['weekly-plan-leads','周计划负责人','指定各校区的周计划填报人',()=>workbenchWeeklyPlanLeads(chinaToday()),'校区负责人 设置 指定'],
  reviewer&&['registration-month','纳新和续费看板','按月、按校区查看纳新、续费与奖励',()=>monthlyRegistrationBoard(),'报名 续费 招新 奖励'],
  (teacher||campus||reviewer||owner)&&['kpi','KPI 考核结果',reviewer?'上传、发布和查看各月 KPI':'查看各月 KPI 结果',()=>workbenchKpi(chinaToday()),'绩效分数 历史KPI Excel 榜单'],
 ]);
 section('课时与工资',[
  teacher&&['my-fees','我的课时费','查本人每周或每月课时费',()=>teachingFeesDashboard(false)],
  manage&&['all-fees','教师课时费','查询教师的课时费明细',()=>teachingFeesDashboard(true)],
  (staff||reviewer)&&['review','课时费审核','按校区和周期核对课时费',feeReviewDashboard],
  (staff||(reviewer&&usesOwnerDuties()))&&['balances','课时调整申请','查看学生课时调整进度',balanceRequestsDashboard,'修改课时 审批'],
  staff&&['rates','费率申请','查看课程课时费率及申请',courseFeeProposalDashboard,'设置课时费'],
  (teacher||owner||campus||reviewer)&&['payroll',reviewer?'工资明细与发放':owner?'工资明细':'我的工资单',
   reviewer?'核对并发放工资':'查看已发放的工资单',()=>payrollDashboard(),'薪资 结算'],
 ]);
 section('统计报表',[
  teacher&&['my-attendance','我的到课率','按周查看本人课堂出勤',()=>teacherWeeklyReport()],
  (staff||reviewer)&&['attendance','教师到课率','按周或按月查看教师出勤',()=>staffPerformanceDashboard(),'应到 实到'],
  manage&&['weekly',campus?'校区周报':'全校周报','查看各周出勤汇总',()=>adminWeeklyReport()],
  manage&&['monthly','招新续费月报','查看各月招新与续费汇总',()=>adminMonthlyReport()],
 ]);
 section('账号与设备',[
  manage&&['accounts',ownerManagesOrganization()?'账号与校区':owner?'账号信息':'账号管理',ownerManagesOrganization()?'管理账号、校区与身份':'查看人员账号',adminAccountDashboard,'创建教师 创建校区 设置权限'],
  (owner||accounts)&&['permissions',owner&&!ownerManagesOrganization()?'身份与操作记录':'管理权限','查看身份分配与操作记录',ownerStaffDashboard],
  manage&&['devices',owner?'平板设备':'平板设备管理',owner?'查看平板使用状态':'开通平板、生成一次性开通码',deviceDashboard,owner?'签到设备':'注册平板 设备管理 激活码 换绑'],
  manage&&!owner&&['faces','人脸档案','查看学生人脸档案的录入状态',adminFaceDashboard,'重新录入人脸'],
 ]);
 return sections;
}

let navigationIdentity=null,closeWorkbenchMenu=null;
async function openWorkbenchPage(action){
 const headingBefore=$('main').querySelector('h1');
 await action();
 const heading=$('main').querySelector('h1');
 if(heading&&heading!==headingBefore){
  heading.tabIndex=-1;
  heading.focus();
 }
}
function workbenchLink(entry,close){
 const link=button(entry.label,async()=>{close?.();await openWorkbenchPage(entry.action);},'workbench-menu-link');
 const description=node('small',entry.description);
 description.id=(close?'workbench-menu-':'workbench-shortcut-')+entry.id;
 link.setAttribute('aria-label',entry.label);
 link.setAttribute('aria-describedby',description.id);
 link.append(description);
 return link;
}
function mountWorkbenchNavigation(){
 const nav=$('workbench-navigation');
 if(navigationIdentity===identity)return;
 navigationIdentity=identity;
 closeWorkbenchMenu=null;
 nav.hidden=!identity;
 nav.replaceChildren();
 if(!identity)return;
 const sections=workbenchSections();
 const bar=node('div',undefined,'workbench-nav-bar');
 const home=button('工作台首页',()=>{close();return openWorkbenchPage(openWorkbenchHome);},'workbench-nav-home');
 const toggle=button('功能菜单',()=>{if(panel.hidden)open();else close(true);},'workbench-nav-toggle');
 const panel=node('div',undefined,'workbench-menu');panel.id='workbench-menu';panel.hidden=true;
 const searchLabel=node('label','搜索功能','workbench-menu-search'),search=node('input');
 search.type='search';search.placeholder='例如：'+(hasStaffRole('campus_admin')?'课表、开通码':
  hasStaffRole('performance_reviewer')?'KPI、工资':hasStaffRole('teacher')?'临时调班、剩余课时':'课表、账号');
 search.autocomplete='off';searchLabel.append(search);
 const results=node('div',undefined,'workbench-menu-groups'),empty=node('p','没有匹配的功能，试试其他关键词。','workbench-menu-empty');
 empty.setAttribute('role','status');empty.hidden=true;
 const groupNodes=sections.map(({title,entries})=>{
  const group=node('section',undefined,'workbench-menu-group'),list=node('ul');
  const links=entries.map(entry=>{
   const row=node('li');row.append(workbenchLink(entry,()=>close(true)));list.append(row);
   return {row,text:[title,entry.label,entry.description,entry.keywords].join(' ').toLocaleLowerCase()};
  });
  group.append(node('h2',title),list);results.append(group);
  return {group,links};
 });
 const filter=()=>{
  const terms=search.value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  for(const {group,links} of groupNodes){
   for(const {row,text} of links)row.hidden=!terms.every(term=>text.includes(term));
   group.hidden=links.every(({row})=>row.hidden);
  }
  empty.hidden=groupNodes.some(({group})=>!group.hidden);
 };
 function open(){panel.hidden=false;toggle.setAttribute('aria-expanded','true');}
 function close(restoreFocus=false){
  if(panel.hidden)return;
  panel.hidden=true;toggle.setAttribute('aria-expanded','false');
  if(restoreFocus)toggle.focus();
  search.value='';filter();
 }
 closeWorkbenchMenu=close;
 toggle.setAttribute('aria-expanded','false');toggle.setAttribute('aria-controls',panel.id);
 search.addEventListener('input',filter);
 nav.onkeydown=event=>{if(event.key==='Escape'&&!panel.hidden){event.preventDefault();close(true);}};
 nav.onfocusout=event=>{if(event.relatedTarget&&!nav.contains(event.relatedTarget))close();};
 const controls=node('div',undefined,'workbench-nav-controls');
 if(availableWorkbenchRoles().length>1)controls.append(button('切换身份',()=>{close();chooseWorkbenchRole(true);},'secondary workbench-nav-switch'));
 controls.append(button('消息提醒',()=>{close();return openWorkbenchPage(workbenchReminders);},'secondary workbench-nav-reminders'));
 controls.append(toggle);bar.append(home,controls);panel.append(searchLabel,results,empty);nav.append(bar,panel);
}

async function dashboard(){
 managementIdentity();mountWorkbenchNavigation();
 const owner=hasStaffRole('owner'),campus=hasStaffRole('campus_admin');
 const heading=node('h1',owner?'老板工作台':'管理工作台');
 const entries=workbenchSections().flatMap(section=>section.entries);
 const shortcuts=owner?['attendance','payroll','accounts']:campus?['schedule','directory','enrollment','devices']:['accounts','directory','schedule'];
 const quick=node('section',undefined,'workbench-quick');
 const title=node('h2','常用任务'),list=node('ul');
 for(const id of shortcuts){
  const entry=entries.find(item=>item.id===id);
  if(entry){const row=node('li');row.append(workbenchLink(entry));list.append(row);}
 }
 quick.append(title,list);$('main').replaceChildren(heading,quick);
}

document.addEventListener('pointerdown',event=>{if(!$('workbench-navigation').contains(event.target))closeWorkbenchMenu?.();});
$('close-dialog').addEventListener('click',()=>$('device-dialog').close());
$('device-dialog').addEventListener('close',()=>FaceEngine.stop());
login();
