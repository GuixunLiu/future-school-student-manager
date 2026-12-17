'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),{chromium}=require('playwright');
const assets=path.resolve(__dirname,'../management/web'),origin='http://192.0.2.12:8080';
async function cameraScenario(browser){
 const page=await browser.newPage({viewport:{width:393,height:852},isMobile:true,hasTouch:true});
 page.setDefaultTimeout(6000);
 try{
  await page.route('https://school.example/**',route=>{
   const name=new URL(route.request().url()).pathname;
   const file=path.join(assets,name==='/runtime'?'runtime.html':path.basename(name));
   if(!fs.existsSync(file)||!fs.statSync(file).isFile())return route.fulfill({status:404,body:''});
   return route.fulfill({path:file});
  });
  await page.goto('https://school.example/runtime');
  await page.evaluate(()=>{
   const fake={mode:'denied',opened:0,stopped:0};
   window.cameraTest=fake;
   FaceEngine.prepare=async()=>{};
   Object.defineProperty(navigator,'mediaDevices',{value:{getUserMedia:async options=>{
    if(fake.mode==='denied')throw new DOMException('mock','NotAllowedError');
    const rear=options.video.facingMode.exact==='environment';
    if(fake.mode==='front-only'&&rear)throw new DOMException('mock','NotFoundError');
    fake.opened++;
    const track={stop:()=>fake.stopped++,getSettings:()=>({facingMode:rear?'environment':'user'})};
    return {getTracks:()=>[track],getVideoTracks:()=>[track]};
   }}});
   openStudentFaceCapture({title:'模拟镜头',message:'不接触实际相机',submitLabel:'模拟核验'});
   const video=document.querySelector('#device-dialog video');
   Object.defineProperty(video,'srcObject',{value:null,writable:true});video.play=async()=>{};
  });
  const front=page.getByText('打开前置摄像头',{exact:true}),rear=page.getByText('打开后置摄像头',{exact:true});
  await front.click();await page.getByText(/摄像头权限未开启/).waitFor();
  await page.evaluate(()=>window.cameraTest.mode='front-only');
  await front.click();await page.getByText(/摄像头已就绪/).waitFor();
  await rear.click();await page.getByText(/已恢复前置摄像头/).waitFor();
  await page.evaluate(()=>window.cameraTest.mode='both');await rear.click();
  await page.waitForFunction(()=>document.querySelector('#device-dialog video').dataset.facingMode==='environment');
  await page.getByRole('button',{name:'关闭',exact:true}).click();
  await page.waitForFunction(()=>window.cameraTest.stopped===3);
  assert.equal(await page.evaluate(()=>window.cameraTest.opened),3);
 }finally{await page.close();}
}
async function scenario(browser,role){
 const page=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
 page.setDefaultTimeout(8000);
 const errors=[],writes=[],requests=[],followups=[];let units=3500,staffRole=null,reviewStatus='submitted',payrollReleased=false;
 const roles=role==='owner'?['owner']:role==='account_admin'?['account_admin','admin']:role==='dual'?['teacher','campus_admin']:
  role==='teacher'?['teacher']:role==='reviewer'?['performance_reviewer']:['campus_admin'];
 const organizationWide=role==='owner'||role==='account_admin';
 const identity={display_name:'虚构操作员',roles,campus_id:organizationWide?null:'north',campus_name:organizationWide?null:'虚构北校区',teacher_campus_name:'虚构南校区',web_hour_unit_scale:100,web_face_enabled:role==='teacher'};
 const campus=[{id:'north',name:'虚构北校区'},{id:'south',name:'虚构南校区'}];
 const student={student_id:'s',name:'虚构学生',class_id:'c',class_name:'虚构班',balance_units:1000,face_avatar:true};
 const teacherRoster=[student,{...student,class_id:'c2',class_name:'虚构另一班'},
  {...student,student_id:'low',name:'虚构低余额学生',balance_units:450,face_avatar:false},
  {...student,student_id:'over',name:'虚构超出门槛学生',balance_units:1001,face_avatar:false},
  {...student,student_id:'unknown',name:'虚构待核对学生',balance_units:null,face_avatar:false}];
 const now=Math.floor(Date.now()/1000);
 const campusLessons=[
  {id:'ongoing',class_name:'虚构在上课班',course_name:'虚构编程课',teacher_names:'虚构任课教师',state:'scheduled',starts_at:now-1800,ends_at:now+1800,expected_count:8,arrived_count:7},
  {id:'later',class_name:'虚构稍后开课班',course_name:'虚构数学课',teacher_names:'虚构任课教师',state:'scheduled',starts_at:now+3600,ends_at:now+5400,expected_count:4,arrived_count:0},
 ];
 const teacherLessonDate='2026-11-17';
 const teacherCheckinOpens=Date.parse(teacherLessonDate+'T09:30:00+08:00')/1000;
 const teacherLessonItem={...campusLessons[0],id:'teacher-lesson',class_name:'虚构教师签到课',
  starts_at:teacherCheckinOpens+1800,ends_at:teacherCheckinOpens+7200,checkin_opens_at:teacherCheckinOpens,
  checkin_closes_at:Date.parse('2026-11-18T00:00:00+08:00')/1000};
 const registration={month:'2026-11',campuses:campus,reviewer:true,
  rates:[{campus_id:'south',starts_on:'2026-01-01',enrollment_cents:0,renewal_cents:0,referral_percent:50}],
  enrollments:[{id:'missing',student_name:'待补实收学生',campus_id:'north',campus_name:'虚构北校区',amount_cents:null,occurred_at:teacherCheckinOpens},
   {id:'known',student_name:'已录实收学生',campus_id:'north',campus_name:'虚构北校区',amount_cents:10000,paid_on:'2026-11-15',occurred_at:teacherCheckinOpens}],
  renewals:[{student_name:'虚构旧单',campus_id:'south',campus_name:'虚构南校区',amount_cents:20000,occurred_at:teacherCheckinOpens,renewal_bonus_cents:5000,historical:true},
   {student_name:'虚构旧单月份',campus_id:'south',amount_cents:20000,occurred_at:teacherCheckinOpens,renewal_bonus_cents:5000,historical:true,month_only:true}],summary:{pending_enrollment_bonuses:0}};
 const snapshot={start:'2026-10-01',end:'2026-10-31',total_cents:900,items:[{display_name:'虚构教师',total_cents:900,lessons:[{starts_at:1791000000,class_name:'虚构班',duration_minutes:90,arrived_count:3,rate_cents:300,total_cents:900}]}]};
 const draftCalls=[];
 let checkAutosave=false,kpiAttempts=0,feedbackDraft=null;
 page.on('pageerror',error=>errors.push(error.message));
 await page.route(origin+'/**',async route=>{
  const request=route.request(),name=new URL(request.url()).pathname;requests.push(name);
  if(name==='/v1/teacher/students'&&request.method()==='POST'){
   writes.push({path:name,body:request.postDataJSON()});
   return route.fulfill({json:{...student,lesson_details:[{id:'teacher-lesson',starts_at:now,ongoing:true,assigned:true,teacher_names:'虚构老师'}]}});
  }
  if(name==='/v1/admin/accounts/t/handoff')return route.fulfill({json:{
   active:true,version:1,blocked:true,duties:[],substitutes:[],outside:1,
   classes:[{id:'c',name:'虚构待交接班',future:3,bindings:2,has_template:true}]}});
  if(role==='reviewer'&&name==='/v1/workbench/forms'){
   if(request.method()==='PUT'){
    feedbackDraft=request.postDataJSON();
    return route.fulfill({json:{id:'feedback-test',revision:1}});
   }
   return route.fulfill({json:{kind:'feedback_statistics',period:'2026-11-09',editable:true,
    revision:feedbackDraft?1:0,status:feedbackDraft?'draft':null,deadline:null,teacher_options:[],
    rows:feedbackDraft?.rows||[{}],feedback_teachers:[],feedback_sources:campus.map((c,i)=>({
     teacher:'虚构跨校老师',teacher_id:'t',campus_id:c.id,campus_name:c.name,source_key:c.id,
     pictures:[],leaves:i,lessons:[{class_name:'虚构班',starts_at:now,leaves:i}]})),
    form:{title:'反馈截图数据统计',repeated:true,fields:[
     {key:'group_feedback',type:'count',label:'班级群反馈个数'},
     {key:'private_feedback',type:'count',label:'家长私聊个数'}]}}});
  }
  if(name==='/v1/workbench/kpi')return route.fulfill({json:{months:[],month:'2026-10',can_publish:true}});
  if(name==='/v1/workbench/kpi-import'){
   if(!kpiAttempts++)return route.fulfill({status:422,json:{error:{message:'需核对',issues:[
    {sheet:'工作表1',row:4,column:'B/C',value:'虚构老师',message:'请核对姓名'},
    {sheet:'工作表1',row:8,column:'S',value:'未知',message:'请核对分数'}]}}});
   return route.fulfill({json:{month:'2026-10',revision:1,previous_at:now,columns:['KPI分数','考核档','排名'],
    items:campus.map(c=>({name:'虚构老师',campus_id:c.id,campus:c.name,values:['88','A','1'],campus_average:'88.00'})),
    changes:[{kind:'变更',campus:'虚构北校区',name:'虚构老师',before:'86',after:'88'}]}});
  }
  if(name==='/v1/admin/classes'&&request.method()==='POST'){
   const input=request.postDataJSON();
   assert.equal(input.schedule.end_time,'11:30');
   return route.fulfill({json:{class_id:'c',name:input.name,course_name:'虚构课程',first_lesson_date:input.schedule.first_date}});
  }
  if(name==='/v1/admin/classes/preview'){
   assert.equal(request.postDataJSON().schedule.teacher_id,'t');
   return route.fulfill({json:{items:['01','08','15','22'].map(d=>({date:'2099-01-'+d,teachers:['虚构教师'],conflicts:[]}))}});
  }
  if(name==='/v1/low-hours/teacher'){
   if(request.method()==='POST'){
    const input=request.postDataJSON();
    assert.equal(input.student_id,'low');assert.equal(input.teacher_id,'t');assert.equal(input.state,'callback');
    followups.push({...input,id:'new',teacher_name:'虚构教师',created_at:now,due:true});
    return route.fulfill({json:{id:'new',duplicate:false}});
   }
   return route.fulfill({json:{today:'2026-11-17',items:[{student_id:'low',balance_revision:1,history:followups,
    choices:[{class_id:'c',class_name:'虚构班',teacher_name:'虚构教师',teacher_id:'t'}]}]}});
  }
  if(name==='/v1/owner/campus-overview'){
   assert.equal(role,'owner');
   return route.fulfill({json:{month:'2026-12',previous:'2026-11',items:[
    {id:'north',name:'虚构北校区',current_period:true,expected:10,arrived:9,enrolled:10000,renewed:8000},
    {id:'north',name:'虚构北校区',current_period:false,expected:0,arrived:0,enrolled:0,renewed:10000}]}});
  }
  if(name==='/v1/admin/students/s/avatar-consent'){
   assert.equal(request.headers()['x-workbench-role'],'campus_admin');
   if(request.method()==='PUT'){
    assert.deepEqual(request.postDataJSON(),{profile_id:'fp',revision:1,action:'grant',reference:'consent-001'});
    return route.fulfill({json:{enabled:true}});
   }
   return route.fulfill({json:{profile_id:'fp',revision:1,reference:null,stored:false}});
  }
  if(name==='/v1/students/s/avatar'){
   assert.equal(request.headers().authorization,'Bearer fiction');
   assert.equal(request.headers()['x-workbench-role'],'teacher');
   const query=new URL(request.url()).searchParams;
   assert.ok(query.get('lesson_id')==='teacher-lesson'||['c','c2'].includes(query.get('class_id')));
   return route.fulfill({contentType:'image/png',path:path.join(assets,'future-school-logo.png')});
  }
  if(checkAutosave&&name==='/v1/workbench/forms'){
   if(request.method()==='GET')return route.fulfill({json:{kind:'teacher_plan',period:'2026-11-01',editable:true,status:null,
    deadline:null,teacher_options:[],rows:[{}],revision:0,form:{title:'月计划',fields:[{key:'memo',label:'月计划说明',type:'text'}]}}});
   draftCalls.push(request.postDataJSON());
   if(draftCalls.length===1)return route.fulfill({json:{id:'plan',revision:1,status:'draft'}});
  }
  if(name==='/v1/workbench/forms'&&request.method()==='PUT')return route.fulfill({status:409,json:{error:{message:'虚构保存冲突，请保留输入并重试。'}}});
  if(['POST','PUT'].includes(request.method())&&name!=='/v1/auth/login'){
   const body=request.postDataJSON();writes.push({path:name,body});
   if(name==='/v1/owner/students/s/balance')units=body.units;
   if(name.endsWith('/staff-access'))staffRole=body.role;
   if(name==='/v1/admin/accounts/t/profile')return route.fulfill({json:{
    display_name:body.display_name,login:body.login,version:1,sessions_revoked:0
   }});
   if(name==='/v1/admin/accounts')return route.fulfill({json:{
    display_name:body.display_name,login:body.login,version:0,activation_code:'fixture-activation'
   }});
   if(name==='/v1/fee-reviews/review')reviewStatus=body.action;
   if(name==='/v1/payroll')payrollReleased=true;
   return route.fulfill({json:{ok:true}});
  }
  const replies={
   '/v1/auth/login':{access_token:'fiction'},
   '/v1/me':role==='dual'&&request.headers()['x-workbench-role']==='teacher'?
    {...identity,campus_id:'south',campus_name:'虚构南校区'}:identity,
   '/v1/admin/course-accounts/s':{student_id:'s',version:'test',items:[
    {id:'s',name:'虚构学生',external_ref:'fiction-student',units,linked:true,courses:['虚构课程'],classes:['虚构班'],attended:1,guardian_count:0},
    {id:'s2',name:'虚构学生',external_ref:'fiction-student2',units:100,linked:false,available:true,courses:['虚构课程乙'],classes:['虚构班乙'],attended:0,guardian_count:1}]},
   '/v1/admin/students':{items:[{id:'s',name:'虚构学生',external_ref:'fiction-student',active:true,face_registered:true,class_ids:['c'],class_names:['虚构班'],balance_units:units,balance_revision:1}]},
   '/v1/admin/classes':{items:[{id:'c',name:'虚构班',course_id:'co',campus_id:'north',course_name:'虚构课程',course_active:true}]},
   '/v1/admin/teachers':{items:role==='campus'?[{id:'t',display_name:'虚构教师',active:true}]:[]},
   '/v1/admin/lessons':{items:campusLessons,server_time:now},
   '/v1/admin/lessons/ongoing':{lesson:campusLessons[0],students:[]},
   '/v1/admin/courses':{items:[{id:'co',name:'虚构课程',content:'虚构内容',active:true,unit_price_cents:2000,class_count:1}]},
   '/v1/admin/devices':{items:[]},
   '/v1/admin/campuses':{items:campus},
   '/v1/admin/accounts':{items:[{id:'t',login:'fiction-teacher',display_name:'虚构教师',active:true,
    version:0,staff_role:null,is_teacher:true,editable:true,class_ids:[]}]},
   '/v1/admin/staff-access':{items:[{id:'t',login:'fiction-teacher',display_name:'虚构教师',role:staffRole}]},
   '/v1/owner/access-audit':{items:[]},
   '/v1/owner/staff-access':{items:[{id:'t',login:'fiction-teacher',display_name:'虚构教师',role:staffRole}]},
   '/v1/admin/reports/monthly':{month:'2026-11',month_start:'2026-11-01',month_end:'2026-11-30',generated_at:1,final_period:false,enrollments:[],renewals:[],overall:{new_students:0,renewal_students:0,renewal_events:0,renewal_units:0,renewal_amount_cents:0}},
   '/v1/admin/report-runs':{items:[]},
   '/v1/workbench':{tasks:[],progress:role==='reviewer'?[{campus_name:'虚构北校区',kind:'teacher_monthly_plan',status:'missing',total:2}]:[],records:role==='teacher'?[...Array.from({length:40},(_,i)=>({id:'earlier'+i,kind:'training',title:'其它材料'+i,period_key:'2026-11-09',author:'虚构操作员',campus_name:'虚构南校区',status:'draft'})),{id:'training',kind:'training',title:'示例培训材料',period_key:'2026-11-09',author:'虚构操作员',campus_name:'虚构南校区',status:'draft'}]:[]},
   '/v1/workbench/enrollment':registration,
   '/v1/workbench/registration-rates':{items:[]},
   '/v1/workbench/registration-options':{campuses:campus},
   '/v1/workbench/forms':{kind:'training',period:'2026-11-09',editable:true,status:'draft',deadline:null,teacher_options:[],rows:[{}],
    form:{title:'培训记录',fields:[{key:'progress',label:'培训内容',type:'text'}],repeated:true,pictures:false}},
   '/v1/admin/class-requests':{items:[]},
   '/v1/admin/cross-campus-requests':{items:[]},
   '/v1/admin/teacher-account-requests':{items:[]},
   '/v1/teacher/long-absence-requests':{items:[]},
   '/v1/teacher/long-absence-impact':{effective_week_start:'2026-11-16',impact_key:'version',removed_lesson_ids:['l1'],retained_finalized_lesson_ids:[],
     lessons:[{id:'l1',starts_at:teacherCheckinOpens,status:'missing'},{id:'l2',starts_at:teacherCheckinOpens+86400,status:'leave'}]},
   '/v1/teacher/class-requests':{items:[]},
   '/v1/fee-reviews':{campuses:campus,items:[{id:'review',campus_name:'虚构北校区',period:'month',period_start:'2026-10-01',status:reviewStatus,version:1,reason:'虚构月度审核'}]},
   '/v1/fee-reviews/review':{version:1,snapshot},
   '/v1/teacher/lessons':{date:new URL(request.url()).searchParams.get('date'),items:
    new URL(request.url()).searchParams.get('date')===teacherLessonDate?[teacherLessonItem]:campusLessons},
   '/v1/teacher/lessons/teacher-lesson':{lesson:teacherLessonItem,students:[{...student,expected:true,status:'missing',face_registered:true}]},
   '/v1/teacher/students':{items:role==='teacher'?teacherRoster:[student],enrollment_classes:[{id:'c',name:'虚构班'}]},
   '/v1/teacher/enrollment-preview':{lesson_details:[{id:'teacher-lesson',starts_at:now,ongoing:true,assigned:true,teacher_names:'虚构老师'}]},
   '/v1/teacher/students/s/class-options':{student:{name:'虚构学生',version:2,balance_units:3500},deductions:[],
    classes:[{id:'advanced',name:'虚构进阶班',course_name:'虚构课程'}]},
   '/v1/payroll':payrollReleased?{month:'2026-10',months:['2026-10'],total_cents:1100,items:[
    {display_name:'虚构教师',final_cents:1100,fee_cents:900,adjustment_cents:200,snapshot:{lessons:[]},published_at:1791000000}
   ]}:{month:null,months:[],items:[],total_cents:0},
   '/v1/payroll/preview':{month:'2026-10',closed:true,published:false,source_digest:'a'.repeat(64),campus_checks:[{name:'虚构南校区',status:'approved',reviewed_cents:600,current_cents:900,
    changes:[{before:{teacher:'虚构教师',class_name:'虚构班',starts_at:now,arrived:2,rate:300},after:{teacher:'虚构教师',class_name:'虚构班',starts_at:now,arrived:3,rate:300}}]}],items:[
    {id:'t',display_name:'虚构教师',total_cents:900,unrated_lessons:0}
   ]},
   '/v1/balance-adjustment-requests':{items:[{id:'request',student_name:'虚构学生',campus_name:'虚构北校区',units:3550,previous_units:3500,requested_by_name:'虚构管理员',requested_at:1,reason:'虚构核对',status:'pending',version:1}]}
  };
  if(replies[name])return route.fulfill({json:replies[name]});
  const file=name==='/runtime'?'runtime.html':path.basename(name),target=path.join(assets,file);
  if(fs.existsSync(target)&&fs.statSync(target).isFile())return route.fulfill({path:target,contentType:({'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png'})[path.extname(file)]});
  return route.fulfill({status:404,body:''});
 });
 try{
  const confirmAction=(control,accept)=>Promise.all([
   page.waitForEvent('dialog').then(dialog=>accept?dialog.accept():dialog.dismiss()),
   control.click(),
  ]);
  const openFeature=async name=>{
   await page.getByRole('button',{name:'功能菜单',exact:true}).click();
   await page.getByRole('searchbox',{name:'搜索功能'}).fill(name);
   await page.locator('#workbench-menu').getByRole('button',{name,exact:true}).click();
  };
  await page.goto(origin+'/runtime');
  if(role==='teacher'){
   await page.getByRole('button',{name:'首次登录或重置后激活'}).click();
   await page.getByLabel('一次性激活码',{exact:true}).fill('test-code');
   await page.getByLabel('设置个人密码',{exact:true}).fill('test-next');
   await page.getByRole('button',{name:'返回密码登录'}).click();
   assert.equal(await page.getByLabel('密码',{exact:true}).inputValue(),'');
  }
  await page.getByLabel('账号',{exact:true}).fill('fiction');await page.getByLabel('密码',{exact:true}).fill('fixture');
  await page.getByRole('button',{name:'登录',exact:true}).click();
  if(role==='dual')await page.getByRole('button',{name:'校区管理员',exact:true}).click();
  if(role==='campus'){
   const menu=page.getByRole('button',{name:'功能菜单',exact:true});
   const agenda=page.locator('.workbench-lesson-list');
   await agenda.getByRole('button',{name:'查看虚构在上课班签到'}).waitFor();
   await page.getByText(/今日实到 7 .*应到 12 人次/).waitFor();
   assert.equal(await agenda.locator('[aria-current="time"]').count(),1);
   await page.getByRole('button',{name:'未开始',exact:true}).click();
   assert.equal(await agenda.locator('article:visible').count(),1);
   assert.match(await agenda.textContent(),/虚构稍后开课班/);
   await page.getByRole('button',{name:'全部',exact:true}).click();
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
   await menu.click();
   await page.getByRole('button',{name:'关闭菜单'}).waitFor();
   await page.keyboard.press('Escape');
   assert.equal(await menu.getAttribute('aria-expanded'),'false');
   assert.equal(await menu.evaluate(button=>document.activeElement===button),true);
   if(process.env.WORKBENCH_SCREENSHOTS){
    await page.locator('.workbench-crumb').click();
    await page.screenshot({path:path.join(process.env.WORKBENCH_SCREENSHOTS,'mobile.png'),fullPage:true});
   }
   await page.setViewportSize({width:1440,height:900});
   await page.locator('#workbench-menu').getByRole('button',{name:'今日工作台'}).waitFor();
   assert.equal(await menu.count(),0);
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),1440);
   const skip=page.getByRole('link',{name:'跳到主要内容'});
   await skip.focus();await page.keyboard.press('Enter');
   assert.equal(await page.evaluate(()=>document.activeElement.tagName),'H1');
   assert.match(await agenda.ariaSnapshot(),/实到 7 人，应到 8 人/);
   if(process.env.WORKBENCH_SCREENSHOTS){
    await page.locator('.workbench-crumb').click();
    await page.screenshot({path:path.join(process.env.WORKBENCH_SCREENSHOTS,'desktop.png'),fullPage:true});
   }
   await page.getByRole('button',{name:/课时不足.*查看名单/}).click();
   await page.getByRole('dialog',{name:'课时不足学生'}).getByText('当前没有符合条件的学生。').waitFor();
   await page.getByRole('button',{name:'关闭',exact:true}).click();
   await agenda.getByRole('button',{name:'查看虚构在上课班签到'}).click();
   await page.getByRole('heading',{name:'签到记录 · 虚构在上课班'}).waitFor();
   await page.getByRole('button',{name:'关闭',exact:true}).click();
   await page.setViewportSize({width:390,height:844});
   const tabs=page.getByRole('navigation',{name:'常用页面'});
   const beforeDirectory=requests.length;
   await tabs.getByRole('button',{name:'教务',exact:true}).click();
   await page.getByRole('heading',{name:'学生、课程与班级管理'}).waitFor();
   assert.equal(await tabs.getByRole('button',{name:'教务',exact:true}).getAttribute('aria-current'),'page');
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
   if(process.env.WORKBENCH_SCREENSHOTS)await page.screenshot({path:path.join(process.env.WORKBENCH_SCREENSHOTS,'records-mobile.png')});
   await page.locator('.directory-panel tbody tr').first().waitFor();
   assert.deepEqual(requests.slice(beforeDirectory).filter(r=>r.startsWith('/v1/admin/')),['/v1/admin/students']);
   for(const width of [320,393,1440,390]){
    await page.setViewportSize({width,height:844});
    await page.waitForFunction(w=>innerWidth===w&&document.documentElement.scrollWidth<=w,width);
   }
   const more=page.locator('.directory-panel summary',{hasText:'更多'});
   await more.click();
   await page.keyboard.press('Escape');
   assert.equal(await more.evaluate(e=>!e.parentElement.open&&e===document.activeElement),true);
   await more.click();
   await page.getByRole('button',{name:'头像授权',exact:true}).click();
   await page.getByLabel('监护人同意单独保存头像的凭证编号').fill('consent-001');
   await page.getByRole('button',{name:'确认登记头像授权'}).click();
   await page.getByRole('dialog').waitFor({state:'hidden'});
   await page.evaluate(()=>showActivation({device_id:'sample',activation_code:'SAMPLE',activation_expires_at:Date.now()/1000+899}));
   await page.getByText(/剩余有效时间 14:/).waitFor();
   await page.getByRole('button',{name:'关闭弹窗',exact:true}).click();
   await page.waitForFunction(()=>!document.querySelector('.activation-code')?.textContent);
   await page.evaluate(()=>showActivation({device_id:'sample',activation_code:'SAMPLE',activation_expires_at:1}));
   await page.getByText(/开通码已过期/).waitFor();
   assert.equal(await page.getByRole('button',{name:'复制开通码'}).isDisabled(),true);
   assert.equal(await page.locator('.activation-code').textContent(),'');
   await page.getByRole('button',{name:'关闭弹窗',exact:true}).click();
   await more.click();
   await page.getByRole('button',{name:'课程账户',exact:true}).click();
   await page.getByText('同名待核对 · 1').waitFor();
   await page.getByRole('button',{name:'关闭弹窗',exact:true}).click();
   await page.route(origin+'/v1/admin/classes',route=>route.fulfill({status:503,json:{error:{message:'模拟加载失败'}}}),{times:1});
   const studentRequests=requests.filter(name=>name==='/v1/admin/students').length;
   await page.getByRole('button',{name:'编辑 / 多班 / 退班',exact:true}).click();
   await page.getByText(/班级列表加载失败/).waitFor();
   assert.equal(await page.locator('.directory-panel tbody tr').count(),1);
   await page.getByRole('button',{name:'重试',exact:true}).click();
   assert.equal(requests.filter(name=>name==='/v1/admin/students').length,studentRequests);
   const picker=page.getByRole('dialog');
   const classSearch=picker.getByRole('searchbox',{name:'搜索班级'});
   await classSearch.fill('无匹配');
   await picker.getByText('已选 1 个班级 · 没有匹配的班级',{exact:true}).waitFor();
   await classSearch.clear();
   assert.equal(await picker.getByRole('checkbox',{name:'虚构班 · 虚构课程'}).isChecked(),true);
   await page.setViewportSize({width:844,height:390});
   await page.evaluate(()=>document.documentElement.style.fontSize='200%');
   await picker.getByRole('button',{name:'保存学生资料'}).scrollIntoViewIfNeeded();
   assert.equal(await picker.evaluate(el=>el.scrollWidth<=el.clientWidth+1),true,'横屏大字弹窗');
   await page.evaluate(()=>document.documentElement.style.removeProperty('font-size'));
   await page.setViewportSize({width:390,height:844});
   if(process.env.WORKBENCH_SCREENSHOTS)await page.screenshot({path:path.join(process.env.WORKBENCH_SCREENSHOTS,'class-picker-mobile.png')});
   await page.route(origin+'/v1/admin/students/s',route=>route.fulfill({status:409,json:{error:{code:'student_changed',message:'已更新'}}}),{times:1});
   await picker.getByLabel('学生姓名').fill('待核对姓名');
   await picker.getByLabel('操作原因').fill('模拟冲突');
   await picker.getByRole('button',{name:'保存学生资料'}).click();
   await picker.locator('.conflict-comparison').getByText(/待核对姓名/).waitFor();
   await picker.locator('.conflict-comparison').getByText(/虚构学生/).waitFor();
   await picker.getByText('放弃本次修改，用最新资料重新编辑').click();
   assert.equal(await picker.getByLabel('学生姓名').inputValue(),'虚构学生');
   await picker.getByRole('button',{name:'关闭弹窗',exact:true}).click();
   if(process.env.WORKBENCH_SCREENSHOTS){
    await page.setViewportSize({width:1440,height:900});
    await page.screenshot({path:path.join(process.env.WORKBENCH_SCREENSHOTS,'records-desktop.png')});
    await page.setViewportSize({width:390,height:844});
   }
   const search=page.getByLabel('搜索基础资料',{exact:true});
   await search.fill('不存在的名字');await page.getByText(/没有符合条件的记录/).waitFor();
   await page.getByRole('button',{name:'清除筛选',exact:true}).click();
   await page.getByLabel('筛选班级').selectOption('c');
   const directoryTabs=page.getByRole('navigation',{name:'基础资料视图'});
   let release;
   const hold=new Promise(resolve=>{release=resolve;});
   await page.route(origin+'/v1/admin/courses',async route=>{
    await hold;await route.fulfill({json:{items:[{id:'late',name:'已过期课程',active:true}]}});
   },{times:1});
   const started=page.waitForRequest(origin+'/v1/admin/courses');
   await directoryTabs.getByRole('button',{name:'课程管理'}).click();await started;
   await directoryTabs.getByRole('button',{name:'学生档案'}).click();
   await page.locator('.directory-panel tbody tr').waitFor();
   const late=page.waitForResponse(origin+'/v1/admin/courses');release();await late;
   assert.equal(await page.getByLabel('筛选班级').inputValue(),'c');
   assert.equal(await page.getByText('已过期课程').count(),0);
   assert.equal(await page.getByRole('button',{name:'新建班级',exact:true}).count(),0);
   await directoryTabs.getByRole('button',{name:'班级管理'}).click();
   await page.getByRole('button',{name:'新建班级',exact:true}).click();
   const create=page.getByRole('dialog');
   await create.getByLabel('班级名称').fill('试排班');
   await create.getByLabel('任课教师',{exact:true}).selectOption('t');
   await create.getByLabel('首节课日期').fill('2099-01-01');
   await create.getByLabel('开始时间').fill('09:00');
   await create.getByLabel('结束时间').fill('10:30');
   await create.getByLabel('操作原因').fill('新学期');
   await create.getByRole('button',{name:'预览四周课表'}).click();
   await create.getByRole('button',{name:'确认创建班级'}).waitFor();
   assert.equal(await create.locator('.class-preview-row').count(),4);
   await create.getByLabel('结束时间').fill('11:30');
   assert.equal(await create.getByRole('button',{name:'确认创建班级'}).count(),0);
   await create.getByRole('button',{name:'预览四周课表'}).click();
   await create.getByRole('button',{name:'确认创建班级'}).click();
   await page.getByRole('button',{name:'登记新生到本班'}).waitFor();
   assert.equal(await page.getByRole('button',{name:'新建课程',exact:true}).count(),0);
   await directoryTabs.getByRole('button',{name:'课程管理'}).click();
   await page.getByRole('button',{name:'新建课程',exact:true}).waitFor();
   assert.equal(await page.getByRole('button',{name:'新建班级',exact:true}).count(),0);
   await page.getByRole('button',{name:'返回上一页'}).click();
   await page.getByRole('heading',{name:'今日工作台'}).waitFor();
   await page.goForward();
   await page.getByRole('heading',{name:'学生、课程与班级管理'}).waitFor();
   assert.equal(await directoryTabs.getByRole('button',{name:'课程管理'}).getAttribute('aria-pressed'),'true');
   await tabs.getByRole('button',{name:'首页',exact:true}).click();
   await page.getByRole('heading',{name:'今日工作台'}).waitFor();
   await page.getByRole('button',{name:'纳新登记',exact:true}).click();
   await page.getByRole('heading',{name:'纳新登记',exact:true}).waitFor();
   const newStudent=page.locator('main .enrollment-form').getByLabel('学生姓名',{exact:true});
   await newStudent.fill('虚构未登记学生');
   const paid=page.getByLabel('实收金额（元）',{exact:true});
   await paid.fill('0');
   assert.equal(await page.getByLabel('零元原因',{exact:true}).isVisible(),true);
   await paid.fill('3000');
   assert.equal(await page.getByLabel('零元原因',{exact:true}).isVisible(),false);
   await page.getByText(/实收 3000 元/).waitFor();
   const home=tabs.getByRole('button',{name:'首页',exact:true});
   await confirmAction(home,false);
   assert.equal(await newStudent.inputValue(),'虚构未登记学生');
   await confirmAction(home,true);
   await page.getByRole('heading',{name:'今日工作台'}).waitFor();
   assert.deepEqual(writes,[]);
  }
  if(role==='teacher'){
   await page.getByRole('button',{name:'进入课堂 · 虚构在上课班'}).waitFor();
   await page.locator('.overview-focus').getByText('下一节').waitFor();
   const lowHours=page.getByRole('button',{name:/课时不足.*查看名单/});
   await lowHours.focus();await page.keyboard.press('Enter');
   const lowDialog=page.getByRole('dialog',{name:'课时不足学生'});
   await lowDialog.getByText('剩余课时 ≤ 10 课时 · 2 人',{exact:true}).waitFor();
   await lowDialog.getByLabel('记录跟进 · 虚构低余额学生').click();
   await lowDialog.getByLabel('联系结果').selectOption('callback');
   await lowDialog.getByLabel('下次回访日期（必填）').fill('2026-11-17');
   await lowDialog.getByRole('button',{name:'保存跟进'}).click();
   await lowDialog.getByText(/最近跟进.*约定回访/).waitFor();
   await page.locator('.workbench-overview-side').getByText('课时不足待回访',{exact:true}).waitFor();
   await lowDialog.getByLabel('按剩余课时筛选').selectOption('due');
   assert.equal(await lowDialog.getByRole('listitem').count(),1);
   await lowDialog.getByLabel('按剩余课时筛选').selectOption('all');
   assert.equal(followups.length,1);
   const entries=lowDialog.getByRole('listitem');
   assert.equal(await entries.count(),2);
   assert.match(await entries.nth(0).textContent(),/虚构低余额学生.*4\.5 课时/);
   assert.match(await entries.nth(1).textContent(),/虚构学生.*虚构班、虚构另一班.*10 课时/);
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
   if(process.env.WORKBENCH_SCREENSHOTS)await page.screenshot({path:path.join(process.env.WORKBENCH_SCREENSHOTS,'low-hours-mobile.png')});
   await page.keyboard.press('Escape');
   await lowDialog.waitFor({state:'hidden'});
   assert.equal(await lowHours.evaluate(button=>document.activeElement===button),true);
   assert.deepEqual(writes,[]);
   const tabs=page.getByRole('navigation',{name:'常用页面'});
   await page.clock.install({time:new Date((teacherCheckinOpens-60)*1000)});
   await page.clock.pauseAt(new Date((teacherCheckinOpens-1)*1000));
   await page.locator('#teacher-date-options summary').click();
   await page.getByLabel('课堂日期',{exact:true}).fill(teacherLessonDate);
   await page.getByRole('button',{name:'查看课堂',exact:true}).click();
   await page.getByRole('button',{name:'查看虚构教师签到课签到',exact:true}).click();
   await page.getByRole('heading',{name:'虚构教师签到课',exact:true}).waitFor();
   const avatar=page.locator('.teacher-lesson-roster .student-list-avatar');
   await avatar.waitFor();
   assert.equal(await avatar.getAttribute('alt'),'');
   assert.equal(await avatar.evaluate(image=>image.naturalWidth>0),true);
   const checkinButton=page.getByRole('button',{name:'为虚构学生人脸签到',exact:true});
   assert.equal(await checkinButton.isDisabled(),true);
   assert.equal(await page.locator('.teacher-checkin-reason').textContent(),'09:30 开放签到');
   await page.clock.runFor(1000);
   assert.equal(await checkinButton.isEnabled(),true);
   assert.equal(await page.locator('.teacher-checkin-reason').isHidden(),true);
   await page.getByRole('button',{name:'返回上一页'}).click();
   await page.getByRole('button',{name:'查看虚构教师签到课签到',exact:true}).waitFor();
   assert.equal(await page.locator('#teacher-date-input').inputValue(),teacherLessonDate);
   await page.goForward();
   await page.getByRole('heading',{name:'虚构教师签到课',exact:true}).waitFor();
   await page.getByRole('button',{name:'返回课堂列表'}).click();
   await page.getByRole('button',{name:'查看虚构教师签到课签到',exact:true}).waitFor();
   await tabs.getByRole('button',{name:'填报',exact:true}).click();
   await page.getByLabel('选择日期', {exact:true}).fill('2026-11-19');
   await page.getByRole('button',{name:'查看对应填报周期',exact:true}).click();
   await page.waitForFunction(()=>!document.querySelector('.workbench-filter button').disabled);
   const authorFilter=page.getByLabel('提交人',{exact:true});
   await authorFilter.fill('虚构操作员');
   const nextPage=page.getByRole('button',{name:'下一页',exact:true});
   await nextPage.click();await nextPage.click();
   const materials=page.locator('.workbench-record-cards').filter({hasText:'示例培训材料'});
   await materials.getByRole('button',{name:'查看',exact:true}).click();
   const draft=page.getByRole('textbox',{name:'培训内容'});
   await draft.fill('待保存的培训记录');
   await page.getByRole('button',{name:'保存草稿',exact:true}).click();
   await page.getByRole('alert').filter({hasText:'虚构保存冲突，请保留输入并重试。'}).waitFor();
   assert.equal(await draft.inputValue(),'待保存的培训记录');
   await confirmAction(page.getByRole('button',{name:'返回上一页'}),false);
   await page.waitForFunction(()=>history.state?.workbench?.detail===true);
   assert.equal(await draft.inputValue(),'待保存的培训记录');
   await confirmAction(page.getByRole('button',{name:'返回工作填报'}),true);
   await page.getByRole('heading',{name:'工作填报',exact:true}).waitFor();
   assert.equal(await page.getByLabel('选择日期', {exact:true}).inputValue(),'2026-11-19');
   assert.equal(await authorFilter.inputValue(),'虚构操作员');
   await page.getByText('第 3 / 3 页',{exact:true}).waitFor();
   assert.equal(await materials.getByRole('button',{name:'查看',exact:true}).evaluate(e=>e===document.activeElement),true);
   checkAutosave=true;
   await materials.getByRole('button',{name:'查看',exact:true}).click();
   const memo=page.getByRole('textbox',{name:'月计划说明'});
   await memo.fill('已保存的月计划');await page.clock.runFor(3100);
   await page.getByText(/已自动保存/).waitFor({timeout:8000});
   assert.equal(draftCalls[0].action,'draft');
   assert.equal(draftCalls[0].revision,0);
   await memo.fill('保留这份修改');await page.clock.runFor(3100);
   await page.getByText(/记录已有更新，未覆盖/).waitFor({timeout:8000});
   assert.equal(draftCalls[1].revision,1);
   assert.equal(await memo.inputValue(),'保留这份修改');
   checkAutosave=false;
   await confirmAction(page.getByRole('button',{name:'返回工作填报'}),true);
   await page.getByRole('heading',{name:'工作填报',exact:true}).waitFor();
   await materials.getByRole('button',{name:'查看',exact:true}).click();
   await draft.fill('待保存的培训记录');
   const reminders=tabs.getByRole('button',{name:'提醒',exact:true});
   await confirmAction(reminders,false);
   assert.equal(await draft.inputValue(),'待保存的培训记录');
   await confirmAction(reminders,true);
   await page.getByRole('heading',{name:'消息提醒',exact:true}).waitFor();
   assert.deepEqual(writes,[]);
   await openFeature('我的学生');
   const searchStudent=page.getByRole('searchbox',{name:'搜索学生、学号或班级'});
   await searchStudent.fill('没有这个学生');await page.getByText(/没有匹配结果，请检查任课班级/).waitFor();
   await searchStudent.fill('');
   const roster=page.getByRole('table',{name:'任课班级学生名单'});
   await roster.locator('.student-list-avatar').first().waitFor();
   const studentWithoutAvatar=roster.getByRole('row').filter({hasText:'虚构低余额学生'});
   assert.equal(await studentWithoutAvatar.locator('.student-list-avatar').count(),0);
   await studentWithoutAvatar.getByRole('button',{name:'申请长期不来'}).click();
   const impact=page.getByRole('dialog');
   await impact.getByText(/移出本班 1 节，保留 1 节/).waitFor();
   await impact.getByText('查看受影响课次').click();
   await impact.getByText(/保留 · 请假/).waitFor();
   await impact.getByRole('button',{name:'关闭',exact:true}).click();
   await page.getByRole('row').filter({has:page.getByRole('cell',{name:'虚构学生',exact:true})})
    .filter({has:page.getByRole('cell',{name:'虚构班',exact:true})}).getByRole('button',{name:'长期转班或升级',exact:true}).click();
   const dialog=page.locator('#device-dialog');
   await dialog.getByRole('heading',{name:'虚构学生 · 长期转班或升级',exact:true}).waitFor();
   assert.equal(await dialog.getByRole('button',{name:'保存剩余课时'}).count(),0);
   assert.equal(await dialog.getByRole('button',{name:'申请长期不来'}).count(),0);
   await dialog.getByLabel('申请类型',{exact:true}).selectOption('promotion');
   await dialog.getByLabel('目标班级',{exact:true}).selectOption('advanced');
   await dialog.getByLabel('申请原因',{exact:true}).fill('虚构晋级');
   await dialog.getByRole('button',{name:'提交申请',exact:true}).click();
   await page.getByText('已提交，等待校区管理员确认',{exact:true}).waitFor();
   assert.equal(writes[0].path,'/v1/teacher/class-requests');
   assert.equal(writes[0].body.expected_version,2);
   assert.equal(writes[0].body.target_class_id,'advanced');
   await openFeature('我的学生');
   await page.getByRole('button',{name:'录入学生',exact:true}).click();
   await dialog.getByText(/预计加入 1 节课 · 正在上课/).waitFor();
   await dialog.getByLabel('学生姓名').fill('虚构学生');
   await dialog.getByLabel('学号',{exact:true}).fill('entry-123');
   await dialog.getByLabel('期初剩余课时').fill('10');
   await dialog.getByRole('button',{name:'保存学生'}).click();
   await page.getByRole('button',{name:'查看本节名单'}).click();
   await page.locator('.teacher-lesson-roster tr:focus').waitFor();
   assert.equal(writes.at(-1).path,'/v1/teacher/students');
   assert.deepEqual(errors,[]);
   return;
  }
  if(role==='reviewer'){
   await page.getByRole('button',{name:'查看材料未交齐'}).waitFor();
   const tabs=page.getByRole('navigation',{name:'常用页面'});
   await page.setViewportSize({width:320,height:780});
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
   await tabs.getByRole('button',{name:'纳新续费',exact:true}).click();
   await page.getByRole('heading',{name:'纳新和续费月度看板',exact:true}).waitFor();
   await page.getByText('查看 1 笔未登记实收').click();
   const records=page.locator('.registration-month-records');
   await records.getByText('待补实收学生',{exact:true}).waitFor();
   assert.equal(await records.getByText('已录实收学生',{exact:true}).count(),0);
   await page.getByLabel('只看未登记实收').uncheck();
   await records.getByText('2026-11-15',{exact:true}).waitFor();
   await page.getByLabel('校区',{exact:true}).selectOption('south');
   const comparison=page.locator('details').filter({hasText:'核对奖励差额'});
   await comparison.locator('summary').click();
   await comparison.getByText(/¥-50\.00$/).waitFor();
   await comparison.getByText(/待核对$/).waitFor();
   await page.getByRole('button',{name:'续费登记',exact:true}).click();
   await page.getByRole('heading',{name:'续费登记',exact:true}).waitFor();
   await page.getByRole('button',{name:'返回上一页'}).click();
   await page.getByRole('heading',{name:'纳新和续费月度看板',exact:true}).waitFor();
   assert.equal(await page.getByLabel('校区',{exact:true}).inputValue(),'south');
   await openFeature('工资明细与发放');
   await page.getByRole('button',{name:'核对并发放工资',exact:true}).click();
   await page.getByLabel('虚构教师 工资调整',{exact:true}).fill('2');
   await confirmAction(tabs.getByRole('button',{name:'首页',exact:true}),false);
   assert.equal(await page.getByLabel('虚构教师 工资调整',{exact:true}).inputValue(),'2');
   await page.getByLabel('虚构教师 调整说明',{exact:true}).fill('虚构奖金');
   await page.getByText(/差额 \+¥3\.00/).click();
   await page.getByText(/2 人 × ¥3.00 → 虚构教师 · 3 人/).waitFor();
   await page.getByLabel('差异处理说明').fill('虚构补签已核实');
   await page.getByLabel('已核对本月课时费、纳新和续费奖励、调整金额及收件人',{exact:true}).check();
   await page.getByRole('button',{name:'确认发放工资单',exact:true}).click();
   await page.getByText('工资单已发放',{exact:true}).waitFor();
   await page.getByRole('heading',{name:'工资明细',exact:true}).waitFor();
   assert.equal(writes[0].path,'/v1/payroll');
   assert.deepEqual(writes[0].body.adjustments,[{teacher_id:'t',cents:200,reason:'虚构奖金'}]);
   await page.evaluate(()=>openWorkbenchForm('2026-11-16',{kind:'feedback_statistics'}));
   await page.getByText('按课表生成',{exact:true}).click();
   await page.getByText('重新取数',{exact:true}).waitFor();
   const feedback=page.locator('.feedback-statistics-row:visible');
   assert.equal(await feedback.count(),2);
   assert.equal(await feedback.first().locator('select').inputValue(),'不适用');
   await page.getByLabel('只看待核实').check();
   assert.equal(await feedback.count(),1);
   await feedback.locator('summary').click();
   await feedback.getByText(/虚构班 · 请假 1/).waitFor();
   await feedback.locator('textarea').fill('稍后电话核实');
   await page.getByText('保存草稿',{exact:true}).click();
   await page.locator('#notice').getByText(/草稿已保存/).waitFor();
   assert.equal(feedbackDraft.rows.length,2);
   assert.equal(feedbackDraft.rows[1].absence_contact,'待核实');
   assert.equal(feedbackDraft.rows[1].feedback_note,'稍后电话核实');
   for(const width of [320,390,1440]){
    await page.setViewportSize({width,height:844});
    await page.waitForFunction(w=>innerWidth===w&&document.documentElement.scrollWidth<=w,width);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,'反馈统计 '+width);
   }
   await page.evaluate(()=>workbenchKpi('2026-11-16','2026-10'));
   await page.getByLabel('KPI Excel').setInputFiles({name:'test.xlsx',mimeType:'application/octet-stream',buffer:Buffer.from('mock')});
   const preview=page.getByText('预览总表',{exact:true});
   await preview.click();
   await page.getByText(/第 8 行/).waitFor();
   await page.getByLabel(/查找工作表/).fill('虚构老师');
   assert.equal(await page.locator('.kpi-check-list li').count(),1);
   await preview.click();
   await page.locator('.kpi-changes summary').click();
   await page.getByText(/86 → 88/).waitFor();
   await page.getByLabel('按校区预览').selectOption('north');
   await page.getByAltText('虚构北校区教师 KPI 总表').waitFor();
   await page.getByText('替换本月结果',{exact:true}).click();
   assert.equal(await page.getByLabel('订正原因').evaluate(input=>input.validity.valueMissing),true);
   assert.equal(requests.includes('/v1/workbench/kpi-publish'),false);
   for(const width of [320,390,1440]){
    await page.setViewportSize({width,height:844});
    await page.waitForFunction(w=>innerWidth===w&&document.documentElement.scrollWidth<=w,width);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,'KPI '+width);
   }
   assert.deepEqual(errors,[]);
   return;
  }
  if(role==='owner'){
   await page.getByRole('heading',{name:'今日工作台',exact:true}).waitFor();
   await page.getByText('到课率 90.0%',{exact:true}).waitFor();
   await page.getByText('+¥100.00',{exact:true}).waitFor();
   assert.equal(await page.getByRole('button',{name:'招新登记',exact:true}).count(),0);
   await page.getByRole('button',{name:'账号信息',exact:true}).click();
   await page.getByRole('heading',{name:'账号信息',exact:true}).waitFor();
   for(const name of ['新建教师账号','新建校区','编辑资料','重置密码','停用账号']){
    assert.equal(await page.getByRole('button',{name,exact:true}).count(),0);
   }
   await openFeature('学生与班级');
   await page.getByRole('heading',{name:'学生、课程与班级',exact:true}).waitFor();
   assert.equal(await page.locator('#workbench-menu [data-workbench-page="directory"]').getAttribute('aria-current'),'page');
   assert.equal(await page.getByRole('button',{name:'调整课时',exact:true}).count(),0);
   assert.equal(await page.getByRole('button',{name:'编辑 / 多班 / 退班',exact:true}).count(),0);
   await page.evaluate(()=>ownerStaffDashboard());
   assert.equal(await page.getByRole('button',{name:'调整权限',exact:true}).count(),0);
   assert.equal(await page.getByRole('button',{name:'分配管理权限',exact:true}).count(),0);
   await page.getByRole('button',{name:'操作记录',exact:true}).click();
   await page.getByRole('heading',{name:'操作记录',exact:true}).waitFor();
   await page.evaluate(()=>adminMonthlyReport());
   assert.equal(await page.getByRole('button',{name:'生成该周期新快照',exact:true}).count(),0);
   await page.evaluate(()=>feeReviewDashboard());
   await page.locator('summary').filter({hasText:'虚构北校区 · 月'}).click();
   await page.getByText(/最近操作说明/).waitFor();
   assert.equal(await page.getByRole('button',{name:'审核通过',exact:true}).count(),0);
   assert.deepEqual(writes,[]);
   assert.deepEqual(errors,[]);
   return;
  }
  if(role==='account_admin'){
   await page.getByRole('button',{name:'账号管理',exact:true}).click();
   await page.getByRole('heading',{name:'账号管理',exact:true}).waitFor();
   await page.getByRole('button',{name:'新建校区',exact:true}).click();
   await page.getByLabel('校区名称',{exact:true}).fill('虚构西校区');
   await page.getByRole('button',{name:'保存校区',exact:true}).click();
   await page.getByText('校区已创建',{exact:true}).waitFor();
   assert.deepEqual(writes.find(item=>item.path==='/v1/admin/campuses').body,{name:'虚构西校区'});

   await page.getByRole('button',{name:'新建教师账号',exact:true}).click();
   const dialog=page.locator('#device-dialog');
   await dialog.getByLabel('教师姓名',{exact:true}).fill('虚构新教师');
   await dialog.getByLabel('登录账号',{exact:true}).fill('fiction.new');
   await dialog.getByLabel('常驻校区',{exact:true}).selectOption('north');
   await dialog.getByLabel('创建原因',{exact:true}).fill('虚构入职');
   assert.equal(await dialog.locator('input[type=password]').count(),0);
   await dialog.getByText(/一次性激活码/).waitFor();
   await dialog.getByRole('button',{name:'确认创建教师账号',exact:true}).click();
   assert.equal(await dialog.getByLabel('一次性激活码').inputValue(),'fixture-activation');
   await dialog.getByRole('button',{name:'我已保存，关闭'}).click();
   await page.getByRole('heading',{name:'教师账号已创建',exact:true}).waitFor();
   assert.equal(writes.find(item=>item.path==='/v1/admin/accounts').body.password,undefined);

   await page.getByRole('button',{name:'编辑资料',exact:true}).click();
   await page.getByLabel('姓名',{exact:true}).fill('虚构教师新姓名');
   await page.getByLabel('修改原因',{exact:true}).fill('核对身份');
   await page.getByRole('button',{name:'保存账号资料',exact:true}).click();
   await page.locator('#notice').getByText('账号资料已更新',{exact:true}).waitFor();
   assert.equal(writes.find(item=>item.path==='/v1/admin/accounts/t/profile').body.display_name,'虚构教师新姓名');

   await page.getByRole('button',{name:'身份设置',exact:true}).click();
   await page.getByRole('button',{name:'调整权限',exact:true}).click();
   const roles=await page.getByLabel('身份',{exact:true}).locator('option').evaluateAll(
    options=>options.map(option=>option.value));
   assert.deepEqual(roles,['account_admin','campus_admin','performance_reviewer','']);
   await page.getByLabel('身份',{exact:true}).selectOption('campus_admin');
   await page.getByLabel('主管理校区',{exact:true}).selectOption('north');
   await page.getByLabel('操作原因',{exact:true}).fill('虚构管理任命');
   await page.getByRole('button',{name:'保存权限',exact:true}).click();
   await page.getByText('管理权限已更新',{exact:true}).waitFor();
   const access=writes.find(item=>item.path==='/v1/admin/staff-access').body;
   assert.equal(access.user_id,'t');
   assert.equal(access.role,'campus_admin');
   assert.equal(access.campus_id,'north');
   assert.equal(requests.includes('/v1/owner/staff-access'),false);
   await page.evaluate(()=>openAccountStatus({id:'t',version:1,active:true,display_name:'虚构教师'}));
   const handoff=page.locator('#device-dialog');
   await handoff.getByText('虚构待交接班').waitFor();
   await handoff.getByText(/未来已排 3 节/).waitFor();
   await handoff.getByText(/跨校区职责/).waitFor();
   assert.equal(await handoff.getByText('确认停用账号').count(),0);
   await page.keyboard.press('Escape');
   await page.evaluate(()=>dashboard());
  }
  const administrator=role==='account_admin';
  await openFeature('学生与班级');
  const extraMenu=page.locator('.directory-panel summary',{hasText:'更多'});
  await page.locator('.directory-panel tbody tr').first().waitFor();
  if(await extraMenu.count())await extraMenu.click();
  await page.getByRole('button',{name:administrator?'调整课时':'申请调课时',exact:true}).click();
  await page.getByLabel('调整后的剩余课时',{exact:true}).fill('35.5');
  await page.getByLabel(administrator?'调整原因':'申请原因',{exact:true}).fill('虚构核对');
  await page.getByRole('button',{name:administrator?'确认调整课时':'提交调整申请',exact:true}).click();
  await page.getByText(administrator?'课时已调整并记录流水':'申请已提交，课时余额未改变',{exact:true}).waitFor();
  const adjustment=writes.at(-1).body;
  assert.equal(adjustment.units,3550);assert.equal(adjustment.expected_revision,1);
  assert.match(adjustment.command_ref,/^[a-f0-9]{32}$/);
  assert.equal(units,administrator?3550:3500);
  if(administrator){
   await page.evaluate(()=>feeReviewDashboard());
   await page.locator('summary').filter({hasText:'虚构北校区 · 月'}).click();
   await page.getByRole('button',{name:'审核通过',exact:true}).click();
   await page.getByLabel('操作说明',{exact:true}).fill('老板复核');
   await page.locator('#device-dialog').getByRole('button',{name:'审核通过',exact:true}).click();
   await page.getByText('审核状态已更新',{exact:true}).waitFor();
   assert.equal(reviewStatus,'approved');
  }else{
   await page.evaluate(()=>balanceRequestsDashboard());
   assert.equal(await page.getByRole('button',{name:'批准调整',exact:true}).count(),0);
   await page.evaluate(()=>adminMonthlyReport());
   assert.equal(requests.includes('/v1/admin/report-runs'),false);
   if(role==='dual'){
    await page.evaluate(()=>dashboard());
    const account=page.getByLabel(/账号菜单/);
    await account.click();
    await page.getByRole('button',{name:'切换身份',exact:true}).click();
    await page.getByRole('dialog').getByRole('button',{name:'教师',exact:true}).click();
    await page.getByRole('button',{name:'功能菜单',exact:true}).click();
    await page.locator('.workbench-scope').getByText('虚构南校区',{exact:true}).waitFor();
    await page.keyboard.press('Escape');
    await account.click();
    await page.getByRole('button',{name:'切换身份',exact:true}).click();
    await page.getByRole('dialog').getByRole('button',{name:'校区管理员',exact:true}).click();
    await page.getByRole('button',{name:'功能菜单',exact:true}).click();
    await page.locator('.workbench-scope').getByText('虚构北校区',{exact:true}).waitFor();
    await page.keyboard.press('Escape');
   }
  }
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  assert.deepEqual(errors,[]);
 }finally{await page.close();}
}
(async()=>{
 const options={headless:true};if(process.env.CHROME_PATH)options.executablePath=process.env.CHROME_PATH;
 const browser=await chromium.launch(options);
 try{for(const role of ['owner','campus','dual','account_admin','teacher','reviewer'])await scenario(browser,role);await cameraScenario(browser);console.log('PASS workspaces, lists, camera fallback, class request and payroll publication');}
 finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
