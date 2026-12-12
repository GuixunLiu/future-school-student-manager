'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),{chromium}=require('playwright');
const assets=path.resolve(__dirname,'../management/web'),origin='http://192.0.2.12:8080';
async function scenario(browser,role){
 const page=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
 page.setDefaultTimeout(8000);
 const errors=[],writes=[],requests=[];let units=3500,staffRole=null,reviewStatus='submitted',payrollReleased=false;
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
 const registration={month:'2026-11',campuses:campus,enrollments:[],renewals:[],summary:{pending_enrollment_bonuses:0}};
 const snapshot={start:'2026-10-01',end:'2026-10-31',total_cents:900,items:[{display_name:'虚构教师',total_cents:900,lessons:[{starts_at:1791000000,class_name:'虚构班',duration_minutes:90,arrived_count:3,rate_cents:300,total_cents:900}]}]};
 page.on('pageerror',error=>errors.push(error.message));
 await page.route(origin+'/**',async route=>{
  const request=route.request(),name=new URL(request.url()).pathname;requests.push(name);
  if(name==='/v1/students/s/avatar'){
   assert.equal(request.headers().authorization,'Bearer fiction');
   assert.equal(request.headers()['x-workbench-role'],'teacher');
   const query=new URL(request.url()).searchParams;
   assert.ok(query.get('lesson_id')==='teacher-lesson'||['c','c2'].includes(query.get('class_id')));
   return route.fulfill({contentType:'image/png',path:path.join(assets,'future-school-logo.png')});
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
    display_name:body.display_name,login:body.login,version:0
   }});
   if(name==='/v1/fee-reviews/review')reviewStatus=body.action;
   if(name==='/v1/payroll')payrollReleased=true;
   return route.fulfill({json:{ok:true}});
  }
  const replies={
   '/v1/auth/login':{access_token:'fiction'},
   '/v1/me':role==='dual'&&request.headers()['x-workbench-role']==='teacher'?
    {...identity,campus_id:'south',campus_name:'虚构南校区'}:identity,
   '/v1/admin/students':{items:[{id:'s',name:'虚构学生',external_ref:'fiction-student',active:true,class_ids:['c'],class_names:['虚构班'],balance_units:units,balance_revision:1}]},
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
   '/v1/workbench':{tasks:[],progress:[],records:role==='teacher'?[{id:'training',kind:'training',title:'示例培训材料',period_key:'2026-11-09',author:'虚构操作员',campus_name:'虚构南校区',status:'draft'}]:[]},
   '/v1/workbench/enrollment':registration,
   '/v1/workbench/registration-options':{campuses:campus},
   '/v1/workbench/forms':{kind:'training',period:'2026-11-09',editable:true,status:'draft',deadline:null,teacher_options:[],rows:[{}],
    form:{title:'培训记录',fields:[{key:'progress',label:'培训内容',type:'text'}],repeated:true,pictures:false}},
   '/v1/admin/class-requests':{items:[]},
   '/v1/admin/cross-campus-requests':{items:[]},
   '/v1/admin/teacher-account-requests':{items:[]},
   '/v1/teacher/class-requests':{items:[]},
   '/v1/fee-reviews':{campuses:campus,items:[{id:'review',campus_name:'虚构北校区',period:'month',period_start:'2026-10-01',status:reviewStatus,version:1,reason:'虚构月度审核'}]},
   '/v1/fee-reviews/review':{version:1,snapshot},
   '/v1/teacher/lessons':{date:new URL(request.url()).searchParams.get('date'),items:
    new URL(request.url()).searchParams.get('date')===teacherLessonDate?[teacherLessonItem]:[]},
   '/v1/teacher/lessons/teacher-lesson':{lesson:teacherLessonItem,students:[{...student,expected:true,status:'missing',face_registered:true}]},
   '/v1/teacher/students':{items:role==='teacher'?teacherRoster:[student]},
   '/v1/teacher/students/s/class-options':{student:{name:'虚构学生',version:2,balance_units:3500},deductions:[],
    classes:[{id:'advanced',name:'虚构进阶班',course_name:'虚构课程'}]},
   '/v1/payroll':payrollReleased?{month:'2026-10',months:['2026-10'],total_cents:1100,items:[
    {display_name:'虚构教师',final_cents:1100,fee_cents:900,adjustment_cents:200,snapshot:{lessons:[]},published_at:1791000000}
   ]}:{month:null,months:[],items:[],total_cents:0},
   '/v1/payroll/preview':{month:'2026-10',closed:true,published:false,source_digest:'a'.repeat(64),items:[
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
  await page.getByLabel('账号',{exact:true}).fill('fiction');await page.getByLabel('密码',{exact:true}).fill('fixture');
  await page.getByRole('button',{name:'登录',exact:true}).click();
  if(role==='dual')await page.getByRole('button',{name:'校区管理员',exact:true}).click();
  if(role==='campus'){
   const menu=page.getByRole('button',{name:'功能菜单',exact:true});
   const agenda=page.locator('.workbench-lesson-list');
   await agenda.getByRole('button',{name:'查看虚构在上课班签到'}).waitFor();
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
   await tabs.getByRole('button',{name:'教务',exact:true}).click();
   await page.getByRole('heading',{name:'学生、课程与班级管理'}).waitFor();
   assert.equal(await tabs.getByRole('button',{name:'教务',exact:true}).getAttribute('aria-current'),'page');
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
   if(process.env.WORKBENCH_SCREENSHOTS)await page.screenshot({path:path.join(process.env.WORKBENCH_SCREENSHOTS,'records-mobile.png')});
   await page.getByRole('button',{name:'编辑 / 多班 / 退班',exact:true}).click();
   const picker=page.getByRole('dialog');
   const classSearch=picker.getByRole('searchbox',{name:'搜索班级'});
   await classSearch.fill('无匹配');
   await picker.getByText('已选 1 个班级 · 没有匹配的班级',{exact:true}).waitFor();
   await classSearch.clear();
   assert.equal(await picker.getByRole('checkbox',{name:'虚构班 · 虚构课程'}).isChecked(),true);
   if(process.env.WORKBENCH_SCREENSHOTS)await page.screenshot({path:path.join(process.env.WORKBENCH_SCREENSHOTS,'class-picker-mobile.png')});
   await picker.getByRole('button',{name:'关闭弹窗',exact:true}).click();
   if(process.env.WORKBENCH_SCREENSHOTS){
    await page.setViewportSize({width:1440,height:900});
    await page.screenshot({path:path.join(process.env.WORKBENCH_SCREENSHOTS,'records-desktop.png')});
    await page.setViewportSize({width:390,height:844});
   }
   const directoryTabs=page.getByRole('navigation',{name:'基础资料视图'});
   assert.equal(await page.getByRole('button',{name:'新建班级',exact:true}).count(),0);
   await directoryTabs.getByRole('button',{name:'班级管理'}).click();
   await page.getByRole('button',{name:'新建班级',exact:true}).waitFor();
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
   const home=tabs.getByRole('button',{name:'首页',exact:true});
   await confirmAction(home,false);
   assert.equal(await newStudent.inputValue(),'虚构未登记学生');
   await confirmAction(home,true);
   await page.getByRole('heading',{name:'今日工作台'}).waitFor();
   assert.deepEqual(writes,[]);
  }
  if(role==='teacher'){
   const lowHours=page.getByRole('button',{name:/课时不足.*查看名单/});
   await lowHours.focus();await page.keyboard.press('Enter');
   const lowDialog=page.getByRole('dialog',{name:'课时不足学生'});
   await lowDialog.getByText('剩余课时 ≤ 10 课时 · 2 人',{exact:true}).waitFor();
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
   await page.getByRole('button',{name:'查看当周和当月',exact:true}).click();
   await page.waitForFunction(()=>!document.querySelector('.workbench-filter button').disabled);
   const authorFilter=page.getByLabel('提交人',{exact:true});
   await authorFilter.fill('虚构操作员');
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
   await materials.getByRole('button',{name:'查看',exact:true}).click();
   await draft.fill('待保存的培训记录');
   const reminders=tabs.getByRole('button',{name:'提醒',exact:true});
   await confirmAction(reminders,false);
   assert.equal(await draft.inputValue(),'待保存的培训记录');
   await confirmAction(reminders,true);
   await page.getByRole('heading',{name:'消息提醒',exact:true}).waitFor();
   assert.deepEqual(writes,[]);
   await openFeature('我的学生');
   const roster=page.getByRole('table',{name:'任课班级学生名单'});
   await roster.locator('.student-list-avatar').first().waitFor();
   const studentWithoutAvatar=roster.getByRole('row').filter({hasText:'虚构低余额学生'});
   assert.equal(await studentWithoutAvatar.locator('.student-list-avatar').count(),0);
   await page.getByRole('row').filter({has:page.getByRole('cell',{name:'虚构学生',exact:true})})
    .filter({has:page.getByRole('cell',{name:'虚构班',exact:true})}).getByRole('button',{name:'调班',exact:true}).click();
   const dialog=page.locator('#device-dialog');
   await dialog.getByRole('heading',{name:'虚构学生 · 调班',exact:true}).waitFor();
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
   assert.deepEqual(errors,[]);
   return;
  }
  if(role==='reviewer'){
   const tabs=page.getByRole('navigation',{name:'常用页面'});
   await page.setViewportSize({width:320,height:780});
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
   await tabs.getByRole('button',{name:'纳新续费',exact:true}).click();
   await page.getByRole('heading',{name:'纳新和续费月度看板',exact:true}).waitFor();
   await page.getByLabel('校区',{exact:true}).selectOption('south');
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
   await page.getByLabel('已核对本月课时费、纳新和续费奖励、调整金额及收件人',{exact:true}).check();
   await page.getByRole('button',{name:'确认发放工资单',exact:true}).click();
   await page.getByText('工资单已发放',{exact:true}).waitFor();
   await page.getByRole('heading',{name:'工资明细',exact:true}).waitFor();
   assert.equal(writes[0].path,'/v1/payroll');
   assert.deepEqual(writes[0].body.adjustments,[{teacher_id:'t',cents:200,reason:'虚构奖金'}]);
   assert.deepEqual(errors,[]);
   return;
  }
  if(role==='owner'){
   await page.getByRole('heading',{name:'今日工作台',exact:true}).waitFor();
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
   assert.equal(await dialog.getByLabel('新密码',{exact:true}).getAttribute('minlength'),null);
   assert.equal(await dialog.getByLabel('再次输入新密码',{exact:true}).getAttribute('required'),null);
   await dialog.getByRole('button',{name:'确认创建教师账号',exact:true}).click();
   await page.getByRole('heading',{name:'教师账号已创建',exact:true}).waitFor();
   assert.equal(writes.find(item=>item.path==='/v1/admin/accounts').body.password,'');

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
   await page.evaluate(()=>dashboard());
  }
  const administrator=role==='account_admin';
  await openFeature('学生与班级');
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
 try{for(const role of ['owner','campus','dual','account_admin','teacher','reviewer'])await scenario(browser,role);console.log('PASS mobile workspaces, student class request and payroll publication');}
 finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
