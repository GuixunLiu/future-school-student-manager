'use strict';
// All records are fictional. No network requests leave the test browser.
const {chromium,webkit}=require('playwright-core');
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../management/web');
async function scenario(browser,width,screenshots){
 const page=await browser.newPage({viewport:{width,height:width===320?675:940},isMobile:width<500,hasTouch:width<500});
 const errors=[],writes=[];let campus=false,conflict=true;
 const changes=[],history=[];
 function adjustment(){
  const pending=history.length%2===1;
  return {month:'2026-11',original_cents:10000,history,pending,revision:history.length,
   can_request:campus&&!pending,can_review:!campus&&pending,can_withdraw:campus&&pending};
 }
 const entry={id:'demo',student_name:'示例学员',course_name:'图形化编程',campus_name:'示例校区',campus_id:'demo',
  occurred_at:1795500000,month:'2026-11',amount_cents:360000,paid_on:'2026-11-24',source_ref:'EX-1124',
  operator:'示例管理员',recommended_teacher:'示例老师甲',trial_teacher:'示例老师乙',split_teachers:true,
  status:'pending',award_cents:10000,referral_percent:50,rule_starts_on:'2026-11-01',exchanges:[],review_revision:0};
 page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(4000);
 await page.route('**/*',async route=>{
  const req=route.request(),url=new URL(req.url()),name=url.pathname;
  if(url.hostname!=='localhost')return route.abort();
  if(name==='/v1/workbench/enrollment/demo/bonus'){
   const body=req.postDataJSON();writes.push(body);
   if(body.action==='confirmed'&&conflict){
    conflict=false;return route.fulfill({status:409,json:{error:{code:'bonus_revision_changed',message:'补充资料已更新，请刷新后重新核对'}}});
   }
   if(body.action==='confirmed')Object.assign(entry,{status:'confirmed',cents:10000,reviewed_by:'示例审核员',decided_at:1795500500});
   else {
    entry.exchanges.push({action:body.action,by:campus?'示例管理员':'示例审核员',delegated:campus&&!!entry.needs_handoff,at:1795500100+entry.review_revision*60,note:body.note,revision:++entry.review_revision});
    entry.awaiting_supplement=body.action==='returned';
   }
   return route.fulfill({json:{status:entry.status}});
  }
  if(name==='/v1/workbench/rewards/enrollment/demo/adjustment'){
   const body=req.postDataJSON();changes.push(body);
   history.push({...body,previous_cents:entry.cents,author:campus?'示例管理员':'示例审核员',created_at:1795510000});
   if(body.action==='approved')entry.cents=body.proposed_cents;
   return route.fulfill({json:{action:body.action,cents:entry.cents,revision:history.length}});
  }
  if(name==='/v1/workbench/enrollment')return route.fulfill({json:{
   month:'2026-11',week:'2026-11-23',reviewer:!campus,campus,campuses:[{id:'demo',name:'示例校区'}],renewals:[],
   enrollments:[{...entry,id:'other',student_name:'示例学员乙',operator:'示例审核员',needs_other_reviewer:true,missing_reviewer:true,by_reviewer:true,status:'pending',exchanges:[],awaiting_supplement:false,needs_handoff:false,missing_delegate:false},
    {...entry,can_supplement:campus&&entry.awaiting_supplement,adjustment:entry.status==='confirmed'?adjustment():null}]}});
  if(name==='/v1/workbench')return route.fulfill({json:{tasks:[],records:[],progress:[],enrollment:true,bonus_corrections:campus&&entry.awaiting_supplement?[{week:'2026-11-23',total:1}]:[]}});
  const fixtures={'/v1/auth/login':{access_token:'fiction'},'/v1/me':{display_name:campus?'示例管理员':'示例审核员',roles:[campus?'campus_admin':'performance_reviewer'],campus_id:campus?'demo':null,campus_name:campus?'示例校区':null,web_hour_unit_scale:1,web_face_enabled:false}};
  if(name.startsWith('/v1/'))return route.fulfill({json:fixtures[name]||{items:[]}});
  const file=path.join(root,name==='/runtime'?'runtime.html':path.basename(name));
  return fs.existsSync(file)&&fs.statSync(file).isFile()?route.fulfill({path:file}):route.abort();
 });

 const click=text=>page.getByRole('button',{name:text,exact:true}).click();
 const queue=page.locator('.bonus-queue'),dialog=page.locator('#device-dialog');
 const login=async role=>{
  campus=role==='campus_admin';
  await page.goto('http://localhost/runtime');
  await page.getByLabel('账号',{exact:true}).fill('fiction');await page.getByLabel('密码',{exact:true}).fill('fixture');
  await click('登录');
  await page.locator('#workbench-header').getByText(/示例/).first().waitFor({state:'attached'});
  if(campus)await page.evaluate(()=>goWorkbenchSection('reports-entry',{action:()=>workbenchDashboard('2026-12-02')}));
  else await page.evaluate(()=>goWorkbenchSection('registration-month',{action:()=>workbenchEnrollment('2026-11-01',true)}));
 };
 const review=()=>queue.getByRole('button',{name:'核对奖励'}).click();
 const take=async name=>{
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.ok(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1));
  const prefix=name.startsWith('handoff')?'batch14-':name.startsWith('adjust')?'batch12-':'batch11-';
  if(screenshots&&width!==320&&process.env.SCREENSHOT_DIR&&(!process.env.SCREENSHOT_BATCH||prefix===process.env.SCREENSHOT_BATCH))
   await page.screenshot({path:path.resolve(process.env.SCREENSHOT_DIR,prefix+name+'-'+(width<500?'mobile':'desktop')+'.png')});
 };
 try{
  await login('performance_reviewer');
  await queue.locator('select').selectOption({label:'缺少独立复核人（1）'});
  await queue.getByText(/请老板指定/).waitFor();assert.equal(await queue.locator('button').count(),0);
  await queue.locator('select').selectOption({label:'待我复核（1）'});
  await review();await click('退回补资料');assert.equal(writes.length,0);
  await dialog.locator('textarea').fill('请核对收款日期与凭证编号。');await click('退回补资料');
  await queue.getByText(/退回原因/).waitFor();assert.equal(await queue.getByText('核对奖励').count(),0);
  await login('campus_admin');await click('2026-11-23 当周 · 1 笔');await click('补充资料');
  await dialog.locator('textarea').fill('已核对 11 月 24 日收款凭证 EX-1124。');await take('supplement');await click('提交复核');
  await page.getByText(/本周已没有/).waitFor();
  await login('performance_reviewer');await review();await dialog.getByText('已补充资料').waitFor();await take('review');
  await click('确认计奖');await click('刷新核对');await review();await click('确认计奖');
  await page.getByText('已计奖',{exact:true}).first().waitFor();
  assert.deepEqual(writes.map(w=>[w.action,w.expected_revision,w.expected_cents]),[['returned',0,null],['supplemented',1,null],['confirmed',2,10000],['confirmed',2,10000]]);
  await login('campus_admin');await click('查看本周登记');await click('申请调整');
  const amount=dialog.getByLabel('调整后奖励总额（元）');
  await amount.fill('80.001');await dialog.locator('textarea').fill('本单需按核对后的总额计奖。');
  await click('提交申请');assert.equal(changes.length,0);
  await amount.fill('80.01');await dialog.getByText(/40.01/).waitFor();await take('adjust-request');await click('提交申请');
  await page.getByRole('heading',{name:/奖励调整待复核/}).waitFor();
  assert.equal(await page.getByText('复核调整',{exact:true}).count(),0);
  await login('performance_reviewer');
  await page.getByRole('button',{name:'复核调整'}).first().click();
  assert.equal(await amount.count(),0);
  await dialog.locator('textarea').fill('已核对凭证及两位老师的分配金额。');
  await take('adjust-review');await click('通过调整');
  await page.getByText('¥80.01',{exact:true}).first().waitFor();
  assert.deepEqual(changes.map(c=>[c.action,c.expected_revision,c.expected_cents,c.proposed_cents]),
   [['requested',0,10000,8001],['approved',1,10000,8001]]);
  await click('调整记录');await dialog.getByText(/通过调整 ·/).waitFor();
  Object.assign(entry,{status:'pending',operator:'示例原经办人',reviewed_by:null,cents:null,review_revision:1,
   needs_handoff:true,missing_delegate:true,awaiting_supplement:true,
   exchanges:[{action:'returned',note:'请补充核对后的凭证编号。',by:'示例审核员',at:1795500100,revision:1}]});
  await login('performance_reviewer');
  await queue.locator('select').selectOption({label:'缺少接手人（1）'});
  await queue.getByText(/原登记人已无办理权限/).waitFor();
  assert.equal(await queue.getByText('接手补充',{exact:true}).count(),0);
  entry.missing_delegate=false;
  await login('performance_reviewer');
  await queue.locator('select').selectOption({label:'待校区接手（1）'});
  await queue.getByText(/已转至本校区管理员/).waitFor();
  await login('campus_admin');await click('2026-11-23 当周 · 1 笔');await click('接手补充');
  await dialog.getByText(/提交后你不能复核/).waitFor();
  await dialog.locator('textarea').fill('已核对原始凭证 EX-1124。');
  await dialog.locator('textarea').blur();await take('handoff');await click('提交复核');
  await page.getByText(/本周已没有/).waitFor();
  assert.equal(writes.at(-1).expected_revision,1);
  entry.needs_handoff=false;
  await login('performance_reviewer');await review();
  await dialog.getByText('校区管理员接手补充').waitFor();
  await dialog.getByText(/登记人 示例原经办人/).waitFor();await take('handoff-review');
  assert.deepEqual(errors,[]);console.log('PASS',browser.browserType().name(),width);
 }finally{await page.close();}
}
(async()=>{for(const engine of [chromium,webkit]){
 const browser=await engine.launch({headless:true,...(engine===chromium?{executablePath:process.env.CHROME_PATH}:{})});
 try{for(const width of [390,1440,320])await scenario(browser,width,engine===chromium);}
 finally{await browser.close();}
}})().catch(e=>{console.error(e);process.exitCode=1});
