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
 const identity={display_name:'虚构操作员',roles,campus_id:organizationWide?null:'north',campus_name:organizationWide?null:'虚构北校区',teacher_campus_name:'虚构南校区',web_hour_unit_scale:100,web_face_enabled:false};
 const campus=[{id:'north',name:'虚构北校区'},{id:'south',name:'虚构南校区'}];
 const snapshot={start:'2026-10-01',end:'2026-10-31',total_cents:900,items:[{display_name:'虚构教师',total_cents:900,lessons:[{starts_at:1791000000,class_name:'虚构班',duration_minutes:90,arrived_count:3,rate_cents:300,total_cents:900}]}]};
 page.on('pageerror',error=>errors.push(error.message));
 await page.route(origin+'/**',async route=>{
  const request=route.request(),name=new URL(request.url()).pathname;requests.push(name);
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
   '/v1/admin/teachers':{items:[]},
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
   '/v1/fee-reviews':{campuses:campus,items:[{id:'review',campus_name:'虚构北校区',period:'month',period_start:'2026-10-01',status:reviewStatus,version:1,reason:'虚构月度审核'}]},
   '/v1/fee-reviews/review':{version:1,snapshot},
   '/v1/teacher/lessons':{date:'2026-11-16',items:[]},
   '/v1/teacher/students':{items:[{student_id:'s',name:'虚构学生',class_id:'c',class_name:'虚构班',balance_units:3500}]},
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
  const openFeature=async name=>{
   await page.getByRole('button',{name:'功能菜单',exact:true}).click();
   await page.locator('#workbench-menu').getByRole('button',{name,exact:true}).click();
  };
  await page.goto(origin+'/runtime');
  await page.getByLabel('账号',{exact:true}).fill('fiction');await page.getByLabel('密码',{exact:true}).fill('fixture');
  await page.getByRole('button',{name:'登录',exact:true}).click();
  if(role==='dual')await page.getByRole('button',{name:'校区管理员',exact:true}).click();
  if(role==='teacher'){
   await openFeature('我的学生');
   await page.getByRole('button',{name:'课时与调班',exact:true}).click();
   const dialog=page.locator('#device-dialog');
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
   await openFeature('工资明细与发放');
   await page.getByRole('button',{name:'核对并发放工资',exact:true}).click();
   await page.getByLabel('虚构教师 工资调整',{exact:true}).fill('2');
   await page.getByLabel('虚构教师 调整说明',{exact:true}).fill('虚构奖金');
   await page.getByLabel('已核对本月课时费、纳新和续费奖励、调整金额及收件人',{exact:true}).check();
   await page.getByRole('button',{name:'确认发放工资单',exact:true}).click();
   await page.getByText('工资单已发放',{exact:true}).waitFor();
   assert.equal(writes[0].path,'/v1/payroll');
   assert.deepEqual(writes[0].body.adjustments,[{teacher_id:'t',cents:200,reason:'虚构奖金'}]);
   assert.deepEqual(errors,[]);
   return;
  }
  if(role==='owner'){
   await page.getByRole('heading',{name:'老板工作台',exact:true}).waitFor();
   assert.equal(await page.getByRole('button',{name:'招新登记',exact:true}).count(),0);
   await page.getByRole('button',{name:'账号信息',exact:true}).click();
   await page.getByRole('heading',{name:'账号信息',exact:true}).waitFor();
   for(const name of ['新建教师账号','新建校区','编辑资料','重置密码','停用账号']){
    assert.equal(await page.getByRole('button',{name,exact:true}).count(),0);
   }
   await openFeature('学生与班级');
   await page.getByRole('heading',{name:'学生、课程与班级',exact:true}).waitFor();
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
    await page.getByRole('button',{name:'切换身份',exact:true}).click();
    await page.getByRole('dialog').getByRole('button',{name:'教师',exact:true}).click();
    await page.locator('#identity').getByText('虚构操作员 · 教师 · 虚构南校区',{exact:true}).waitFor();
    await page.getByRole('button',{name:'切换身份',exact:true}).click();
    await page.getByRole('dialog').getByRole('button',{name:'校区管理员',exact:true}).click();
    await page.locator('#identity').getByText('虚构操作员 · 校区管理员 · 虚构北校区',{exact:true}).waitFor();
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
