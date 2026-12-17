'use strict';
// Fictional HTTP fixtures; never connects to an application database.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require('playwright');
const assets=path.resolve(__dirname,'../management/web');
async function verify(browser,scale,mobile){
 const page=await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:960},isMobile:mobile,hasTouch:mobile});
 page.setDefaultTimeout(8000);
 const errors=[],writes=[],checks=[];let balance=35*scale,receipt,firstAttempt;
 page.on('pageerror',error=>errors.push(error.message));
 const student=()=>({id:'s',name:'虚构学生',external_ref:'fiction-s',active:true,class_ids:['c'],class_names:['虚构班'],balance_units:balance,balance_revision:1});
 await page.route('http://192.0.2.10:8080/**',async route=>{
  const request=route.request(),name=new URL(request.url()).pathname;
  if(name==='/v1/refunds/renewal/receipt-1'){
   if(request.method()==='GET')return route.fulfill({json:{name:'虚构学生',month:'2026-11',course:'虚构课',source_ref:'fiction-renew',
     amount_cents:80000,money_left:80000,units:balance,revision:2,paid_left:40*scale,gift_left:6*scale,recoverable:46*scale,bonus:5000}});
   writes.push({path:name,...request.postDataJSON()});return route.fulfill({json:{id:'refund-1',status:'pending'}});
  }
  if(name==='/v1/admin/long-absences/sample/restore-preview'){
   const date=new URL(request.url()).searchParams.get('first_day');
   const today=date==='2026-12-12';
   return route.fulfill({json:{balance_units:12*scale,impact_key:'plan-'+date,ready_count:today?1:0,skipped_count:0,
    ready_lessons:today?[{starts_at:1800000000}]:[],earlier:today?[]:[{starts_at:1800000000}],
    skipped_lessons:[],already_present_lessons:[]}});
  }
  if(name==='/v1/admin/long-absences/sample/restore'){
   const data=request.postDataJSON();writes.push({path:name,...data});
   if(writes.filter(w=>w.path===name).length===1)return route.fulfill({status:409,json:{error:{code:'restore_plan_changed',message:'名单变化，请重新预览'}}});
   return route.fulfill({json:{first_day:data.first_day,class_name:'虚构班',added_future_count:0}});
  }
  if(name==='/bad-response')return route.fulfill({status:502,contentType:'text/html',body:'upstream unavailable'});
  if(name==='/v1/admin/renewals/check'){
   checks.push(request.postDataJSON());
   return route.fulfill({json:{found:!!receipt,receipt}});
  }
  if(name==='/v1/admin/renewals'){
   const submitted=request.postDataJSON();
   if(scale===100&&!submitted.shared_source_confirmed)return route.fulfill({status:409,json:{error:{code:'shared_registration_source',message:'已有纳新凭证'}}});
   if(scale===100&&!mobile&&!firstAttempt){firstAttempt=submitted;return route.fulfill({status:502,body:'unavailable'});}
   const data=request.postDataJSON();writes.push(data);const previous=balance;balance+=data.units_added;
   receipt={...data,accepted:true,previous_balance_units:previous,balance_units:balance,course_name:'虚构课',notification_tasks:0};
   if(mobile&&scale===100)return route.abort();
   return route.fulfill({json:receipt});
  }
  if(request.method()==='POST'&&['/v1/admin/students','/v1/admin/lessons'].includes(name)){
   writes.push({path:name,...request.postDataJSON()});
   return route.fulfill({status:409,json:{error:{message:'虚构提交已捕获，未写入数据库'}}});
  }
  const responses={
   '/v1/workbench/registration-rates':{items:[{campus_id:'north',starts_on:'2026-01-01',enrollment_cents:10000,renewal_cents:5000,referral_percent:50}]},
   '/v1/auth/login':{access_token:'fiction'},
   '/v1/me':{display_name:'虚构管理员',roles:['campus_admin'],campus_id:'north',campus_name:'虚构校区',web_hour_unit_scale:scale,web_face_enabled:false},
   '/v1/admin/classes':{items:[{id:'c',name:'虚构班',campus_id:'north',course_id:'co',course_name:'虚构课',course_active:true}]},
   '/v1/admin/enrollment-preview':{lesson_details:[{id:'entry',starts_at:1800000000,teacher_names:'虚构教师'},
    {id:'manual',starts_at:1800010000,reason:'manual'}]},
   '/v1/admin/lessons/entry':{lesson:{id:'entry',starts_at:1800000000,class_name:'虚构班'},students:[
    {...student(),student_id:'another',name:'同名测试',status:'missing',expected:true},
    {...student(),student_id:'s',name:'同名测试',status:'missing',expected:true}]},
   '/v1/admin/long-absences':{items:[]},
   '/v1/admin/long-absences/sample/restore-options':{today:'2026-12-12',items:[{id:'c',name:'虚构班',course_name:'虚构课程'}]},
   '/v1/admin/devices':{items:[]},'/v1/admin/students':{items:[student(),{id:'pending',name:'待核对学生',active:true,class_ids:[],balance_units:null}]},
   '/v1/admin/courses':{items:[{id:'co',name:'虚构课',content:'测试',active:true,unit_price_cents:2000}]},
   '/v1/admin/teachers':{items:[{id:'t',login:'fiction',display_name:'虚构教师',campus_id:'north',class_ids:['c']}]},
   '/v1/admin/lessons':{items:[],date:'2026-11-16',server_time:1},
   '/v1/admin/schedule-templates':{items:[]},
   '/v1/admin/report-runs':{items:[]},
   '/v1/admin/reports/monthly':{month:'2026-11',month_start:'2026-11-01',month_end:'2026-11-30',generated_at:1,final_period:false,
    receipts:{enrollment_amount_cents:120000,unrecorded_enrollment_amounts:1},
    enrollments:[{id:'unpaid',student_name:'待补单',source_ref:'pending',occurred_at:1,amount_cents:null},
     {id:'old',student_name:'历史单',historical:true,amount_cents:120000,occurred_at:2}],
    overall:{new_students:2,renewal_students:1,renewal_events:1,renewal_units:46*scale,renewal_amount_cents:80000},
    renewals:[{id:'receipt-1',occurred_at:1,student_name:'虚构学生',course_name:'虚构课',units_added:46*scale,gifted_units:6*scale,amount_cents:80000,unit_price_cents:2000}]}
  };
  if(responses[name])return route.fulfill({json:responses[name]});
  const file=name==='/runtime'?'runtime.html':path.basename(name),target=path.join(assets,file);
  if(fs.existsSync(target)&&fs.statSync(target).isFile())return route.fulfill({path:target,contentType:({'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png'})[path.extname(file)]});
  return route.fulfill({status:404,body:''});
 });
 try{
  await page.goto('http://192.0.2.10:8080/runtime');
  await page.getByLabel('账号',{exact:true}).fill('fiction');await page.getByLabel('密码',{exact:true}).fill('fixture');
  await page.getByRole('button',{name:'登录',exact:true}).click();
  if(mobile)await page.getByRole('button',{name:'功能菜单',exact:true}).click();
  await page.getByRole('searchbox',{name:'搜索功能'}).fill('续费登记');
  await page.locator('#workbench-menu').getByRole('button',{name:'续费登记',exact:true}).click();
  await page.locator('.renewal-balance').filter({hasText:'35 课时'}).waitFor();
  assert.equal(await page.locator('[data-action=renew][data-student-id=pending]').isDisabled(),true);
  await page.locator('[data-action=renew][data-student-id=s]').click();
  await page.getByLabel('购买课时',{exact:true}).fill('40');
  await page.getByLabel('赠送课时',{exact:true}).fill('6');
  const split='购买 40 课时 · 赠送 6 课时 · 合计 46 课时';
  await page.getByText(split,{exact:true}).waitFor();
  assert.equal(await page.getByLabel('实收金额（元）',{exact:true}).inputValue(),'800.00');
  await page.getByRole('button',{name:'确认续费并入账',exact:true}).click();
  const errorsPanel=page.locator('.form-issues');
  await errorsPanel.getByRole('button',{name:/跟进老师/}).click();
  assert.equal(await page.getByLabel('跟进老师',{exact:true}).evaluate(el=>document.activeElement===el),true);
  await page.getByLabel('跟进老师',{exact:true}).selectOption('t');
  await errorsPanel.getByRole('button',{name:/跟进老师/}).waitFor({state:'hidden'});
  assert.equal(writes.length,0);
  await page.getByLabel('业务发生时间（北京时间）',{exact:true}).fill('2026-11-05T10:00');
  const payment=page.getByLabel('收款日期',{exact:true});
  assert.equal(await payment.inputValue(),'2026-11-05');
  await payment.fill('2026-10-31');
  await page.getByText('本笔计入 2026年11月 月报。',{exact:true}).waitFor();
  await page.getByText(/预计奖励 · 跟进 虚构教师 ¥50.00/).waitFor();
  await page.getByLabel('业务来源编号',{exact:true}).fill('fiction-renew');
  await page.getByRole('checkbox').check();
  const register=page.getByRole('button',{name:'确认续费并入账',exact:true});
  if(scale===100){
   page.once('dialog',dialog=>dialog.dismiss());
   await register.click();
   await page.getByText(/已取消登记，请核对收款凭证/).first().waitFor();
   assert.equal(checks.length,0);assert.equal(writes.length,0);
   page.once('dialog',async dialog=>{assert.match(dialog.message(),/已有纳新凭证/);await dialog.accept();});
  }
  await register.click();
  if(!mobile&&scale===100){
   await page.getByText(/暂未查到本笔登记/).waitFor();
   assert.equal(writes.length,0);assert.equal(await payment.inputValue(),'2026-10-31');
   await register.click();
  }
  await page.locator('.renewal-balance').filter({hasText:'81 课时'}).waitFor();
  assert.equal(writes.length,1);
  assert.equal(writes[0].paid_on,'2026-10-31');
  if(scale===100){
   assert.equal(writes[0].shared_source_confirmed,true);
   assert.equal(checks.length,mobile?1:2);
   for(const check of checks)assert.deepEqual(check,writes[0]);
   if(firstAttempt)assert.deepEqual(firstAttempt,writes[0]);
  }
  await page.locator('#main').getByText(split,{exact:true}).waitFor();
  assert.equal(writes[0].units_added,46*scale);
  assert.equal(writes[0].gifted_units,6*scale);
  assert.equal(writes[0].amount_cents,80000);
  assert.equal(writes[0].followup_teacher_id,'t');
  assert.equal(writes[0].occurred_at,Date.parse('2026-11-05T10:00:00+08:00')/1000);
  await page.getByRole('button',{name:'查看2026年11月月报',exact:true}).click();
  await page.getByRole('heading',{name:'招新续费月报',exact:true}).waitFor();
  assert.equal(await page.getByLabel('查看月份',{exact:true}).inputValue(),'2026-11');
  await page.getByText('已知实收合计',{exact:true}).waitFor();
  await page.getByText('2000.00',{exact:true}).waitFor();
  await page.getByText('查看 1 笔未登记实收').click();
  assert.equal(await page.getByText('历史单',{exact:false}).count(),0);
  await page.getByText('补录实收',{exact:true}).click();
  assert.equal(await page.getByLabel('收款日期',{exact:true}).inputValue(),'');
  await page.getByRole('button',{name:'关闭',exact:true}).click();
  await page.getByLabel('只看未登记实收').uncheck();
  if(mobile){
   const query=page.getByLabel('搜索续费明细');
   await query.fill('无匹配');
   await page.getByText(/没有符合条件的记录/).waitFor();
   await page.locator('.monthly-table').filter({hasText:'续费明细'}).getByRole('button',{name:'清除筛选'}).click();
   for(const [width,height] of [[320,670],[393,852],[844,390]]){
    await page.setViewportSize({width,height});
    await page.waitForFunction(w=>innerWidth===w&&document.documentElement.scrollWidth<=w,width);
    const fits=await page.getByLabel('查看月份',{exact:true}).evaluate(el=>{
     const box=el.getBoundingClientRect(),parent=el.parentElement.getBoundingClientRect();
     return box.width>=160&&box.left>=parent.left-1&&box.right<=parent.right+1;
    });
    assert.equal(fits,true,'月份控件 '+width);
   }
   await page.setViewportSize({width:390,height:844});
  }
  await page.getByRole('button',{name:'申请退款',exact:true}).click();
  await page.getByLabel('拟退款金额（元）').fill('100');
  await page.getByLabel('收回购买课时').fill('5');
  await page.getByLabel('收回赠送课时').fill('1');
  await page.getByLabel('退款原因').fill('测试部分退款');
  await page.getByText(/81 课时 → 75 课时/).waitFor();
  await page.getByRole('button',{name:'提交绩效复核'}).click();
  await page.getByText('退款申请已提交',{exact:true}).waitFor();
  const refund=writes.find(r=>r.path==='/v1/refunds/renewal/receipt-1');
  assert.deepEqual([refund.amount_cents,refund.purchased_units,refund.gifted_units,balance],[10000,5*scale,scale,81*scale]);
  await page.evaluate(()=>adminEnrollmentDashboard());
  await page.locator('.entry-preview').getByText(/预计加入 1 节课/).waitFor();
  await page.getByText('查看 2 节课次明细').click();
  await page.locator('.entry-preview details').getByText(/手动排课，需单独核对/).waitFor();
  await page.getByLabel('学生姓名',{exact:true}).fill('虚构新生');await page.getByLabel('学生学号',{exact:true}).fill('fiction-new');
  await page.getByLabel('年级',{exact:true}).fill('五年级');await page.getByLabel('联系电话',{exact:true}).fill('01000000000');
  for(const label of ['推荐教师','体验课教师'])await page.getByLabel(label,{exact:true}).selectOption('t');
  await page.getByLabel('购买课时（欠课填负数）',{exact:true}).fill(scale===100?'-1.25':'-1');
  await page.locator('#main').getByLabel('赠送课时',{exact:true}).fill('6');
  await page.locator('#main').getByLabel('实收金额（元）',{exact:true}).fill('0');
  await page.getByLabel('零元原因').fill('测试赠送');
  await page.getByText(/预计奖励 · 推荐 虚构教师 ¥50.00/).waitFor();
  await page.getByLabel('报名或收款凭证编号',{exact:true}).fill('fiction-opening');
  await page.getByRole('checkbox').check();await page.getByRole('button',{name:'确认招新并入班',exact:true}).click();
  await page.locator('.form-problem').filter({hasText:'虚构提交已捕获'}).waitFor();
  const enrollment=writes.find(w=>w.path==='/v1/admin/students');
  assert.equal(enrollment.opening_units,scale===100?475:5);
  assert.equal(enrollment.gifted_units,6*scale);
  assert.equal(enrollment.amount_cents,0);assert.equal(enrollment.payment_note,'测试赠送');
  await page.evaluate(()=>adminEnrollmentDashboard({lesson_count:1,lesson_details:[{id:'entry',starts_at:1800000000,teacher_names:'虚构教师'}],
   name:'同名测试',student_id:'s',class_name:'虚构班',external_ref:'fiction-s',source_ref:'DEMO-001',paid_on:'2026-12-12',amount_cents:300000,occurred_at:1797035400,balance_units:1500}));
  assert.equal(await page.locator('.enrollment-receipt').getByText(/undefined/).count(),0);
  await page.getByRole('button',{name:'查看首节名单'}).click();
  await page.locator('#device-dialog tr:focus').waitFor();
  assert.equal(await page.locator('#device-dialog tbody tr').nth(1).evaluate(el=>el===document.activeElement),true);
  await page.getByRole('dialog').getByRole('button',{name:'关闭',exact:true}).click();
  await page.evaluate(()=>openLongAbsenceRestore({id:'sample',student_name:'虚构同学'}));
  const restore=page.getByRole('dialog'),save=restore.getByRole('button',{name:'确认恢复上课'});
  assert.equal(await save.isDisabled(),true);
  await restore.getByLabel('恢复后的上课班级').selectOption('c');
  await restore.getByText(/预计新增 1 节/).waitFor();
  await restore.getByLabel('复课日期').fill('2026-12-13');
  await restore.getByText(/预计新增 0 节/).waitFor();
  await restore.locator('summary').click();
  await restore.getByText(/早于复课日/).waitFor();
  assert.equal(await restore.evaluate(el=>el.scrollWidth>el.clientWidth+1),false);
  await save.click();
  await restore.getByText(/名单变化，请重新预览/).waitFor();
  assert.equal(await save.isDisabled(),true);
  await restore.getByRole('button',{name:'重新预览'}).click();
  await restore.getByText(/预计新增 0 节/).waitFor();
  await save.click();
  await restore.waitFor({state:'hidden'});
  assert.equal(writes.at(-1).impact_key,'plan-2026-12-13');
  await page.evaluate(()=>adminScheduleDashboard());
  await page.getByLabel('授课教师',{exact:true}).selectOption('t');
  await page.getByLabel('统一扣课课时',{exact:true}).fill(scale===100?'1.5':'1');
  await page.getByRole('checkbox').check();await page.getByRole('button',{name:'确认创建课次',exact:true}).click();
  await page.locator('.form-problem').filter({hasText:'虚构提交已捕获'}).waitFor();
  assert.equal(writes.find(w=>w.path==='/v1/admin/lessons').charge_units,scale===100?150:1);
  await page.evaluate(()=>adminMonthlyReport());
  await page.locator('#main').getByText(split,{exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  const result=await page.evaluate(async()=>{try{await api('/bad-response');return null;}catch(error){return {message:error.message,status:error.status};}});
  assert.deepEqual(result,{message:'服务暂时不可用，请稍后重试（502）',status:502});
  assert.equal(await page.evaluate(()=>lessonUnits('0.001').toString()),'NaN');
  assert.equal(await page.evaluate(()=>lessonUnits('1.001').toString()),'NaN');
  assert.equal(await page.evaluate(()=>lessonUnits('0.29')),scale===100?29:NaN);
  assert.deepEqual(errors,[]);
 }finally{await page.close();}
}
(async()=>{
 const options={headless:true};if(process.env.CHROME_PATH)options.executablePath=process.env.CHROME_PATH;
 const browser=await chromium.launch(options);
 try{for(const mobile of [false,true])for(const scale of [1,100])await verify(browser,scale,mobile);console.log('PASS desktop and mobile renewal, opening hours, lesson charge, monthly report, pending balance and non-JSON errors at both unit scales');}
 finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
