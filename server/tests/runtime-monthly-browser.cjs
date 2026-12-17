'use strict';
// All records are fictional. No network requests leave the test browser.
const {chromium,webkit}=require('playwright');
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../management/web');
async function scenario(browser,width,screenshots){
 const page=await browser.newPage({viewport:{width,height:width===320?675:940},isMobile:width<500,hasTouch:width<500});
 const errors=[],writes=[];let paid=false,checks=0,failQuery=true,failRefresh=true;
 page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(5500);
 const sample=n=>({id:'item'+n,student_name:'示例学员'+n,source_ref:'REF-'+n,class_name:'数学周六班',
  occurred_at:Date.parse('2026-11-04T08:30:00+08:00')/1000+n,amount_cents:n===1001&&!paid?null:0,actor_name:'示例管理员'});
 await page.route('**/*',async route=>{
  const req=route.request(),url=new URL(req.url()),name=url.pathname;
  if(url.hostname!=='localhost')return route.abort();
  if(name==='/v1/admin/reports/monthly'){
   assert.equal(url.searchParams.get('compact'),'true');
   if(paid&&failRefresh){failRefresh=false;return route.abort();}
   return route.fulfill({json:{month:'2026-11',month_start:'2026-11-01',month_end:'2026-11-30',generated_at:1796200000,
    final_period:true,details_truncated:true,overall:{new_students:1001,renewal_students:0,renewal_events:0,renewal_units:0,renewal_amount_cents:0},
    receipts:{enrollment_amount_cents:paid?300000:0,unrecorded_enrollment_amounts:paid?0:1},enrollments:Array.from({length:20},(_,i)=>sample(i+1)),renewals:[]}});
  }
  if(name==='/v1/admin/reports/monthly/details'){
   const {page,query,missing}=req.postDataJSON();
   if(query&&failQuery){failQuery=false;return route.abort();}
   const selected=missing||query;
   return route.fulfill({json:{page,total:selected?1:1001,items:selected?[sample(1001)]:Array.from({length:20},(_,i)=>sample((page-1)*20+i+1))}});
  }
  if(name==='/v1/workbench/enrollment/item1001/payment'){
   assert.equal(req.method(),'PUT');writes.push(req.postDataJSON());
   if(width!==320||writes.length>1)paid=true;
   return route.abort();
  }
  if(name.endsWith('/payment/check')){
   assert.equal(req.method(),'POST');checks++;
   assert.deepEqual(req.postDataJSON(),writes[0]);
   return route.fulfill({json:{found:paid,receipt:paid?{...writes[0],accepted:true,source_ref:'REF-1001'}:null}});
  }
  const fixtures={'/v1/auth/login':{access_token:'fiction'},'/v1/me':{display_name:'示例管理员',roles:['campus_admin'],campus_id:'demo',campus_name:'示例校区',web_hour_unit_scale:1,web_face_enabled:false}};
  if(name.startsWith('/v1/'))return route.fulfill({json:fixtures[name]||{items:[]}});
  const file=path.join(root,name==='/runtime'?'runtime.html':path.basename(name));
  return fs.existsSync(file)&&fs.statSync(file).isFile()?route.fulfill({path:file}):route.abort();
 });
 try{
  await page.goto('http://localhost/runtime');
  await page.getByLabel('账号',{exact:true}).fill('fiction');await page.getByLabel('密码',{exact:true}).fill('fixture');
  const click=text=>page.getByRole('button',{name:text,exact:true}).click();
  await click('登录');
  await page.locator('#workbench-header').getByText(/示例管理员/).first().waitFor({state:'attached'});
  await page.evaluate(()=>goWorkbenchSection('monthly',{action:()=>adminMonthlyReport('2026-11')}));
  await click('下一页');await page.getByText('第 2 / 51 页',{exact:true}).waitFor();
  const search=page.getByLabel('搜索招新明细');
  await search.fill('REF-1001');await click('重试查询');await page.getByText('示例学员1001',{exact:false}).first().waitFor();
  await click('查看 1 笔未登记实收');assert.equal(await search.inputValue(),'');
  const take=async name=>{
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
   if(screenshots&&width!==320)await page.screenshot({path:path.resolve(process.env.PREVIEW_DIR,'batch10-'+name+'-'+(width<500?'mobile':'desktop')+'.png')});
  };
  await page.getByRole('button',{name:'补录实收',exact:true}).waitFor();
  await page.getByLabel('只看未登记实收').scrollIntoViewIfNeeded();
  await take('missing');
  await click('补录实收');
  const modal=page.locator('#device-dialog');
  await modal.getByLabel('实收金额（元）',{exact:true}).fill('3000');
  await modal.getByLabel('收款日期',{exact:true}).fill('2026-11-03');
  await modal.getByLabel('核对凭证与补录原因').fill('已核对收款凭证 REF-1001');
  await modal.getByLabel('核对凭证与补录原因').blur();
  assert.ok(await modal.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  if(width===1440)assert.ok(await modal.locator('button[type=submit]').evaluate(button=>{
   const rect=button.getBoundingClientRect();return Math.abs(rect.x+rect.width/2-innerWidth/2)<12;
  }));
  await take('payment');
  page.once('dialog',d=>d.dismiss());await click('关闭');
  assert.equal(await modal.isVisible(),true);
  await click('确认补录金额');
  if(width===320){
   await modal.getByText(/暂未查到本笔登记/).waitFor();
   assert.equal(await modal.getByLabel('实收金额（元）',{exact:true}).inputValue(),'3000');
   await click('确认补录金额');

  }
  await modal.getByText(/补录已成功，明细刷新失败/).waitFor();
  await click('重新刷新明细');await modal.getByText('明细已刷新。').waitFor();
  if(width===320)assert.deepEqual(writes[0],writes[1]);
  assert.equal(writes.length,width===320?2:1);assert.equal(checks,width===320?3:1);
  assert.equal(writes[0].amount_cents,300000);assert.equal(writes[0].paid_on,'2026-11-03');
  await click('关闭');assert.equal(await page.getByLabel('只看未登记实收').count(),0);
  assert.deepEqual(errors,[]);console.log('PASS',browser.browserType().name(),width);
 }finally{await page.close();}
}
(async()=>{for(const engine of (process.env.TEST_WEBKIT?[chromium,webkit]:[chromium])){
 const browser=await engine.launch({headless:true,...(engine===chromium&&process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{})});
 try{for(const width of [390,1440,320])await scenario(browser,width,!!process.env.PREVIEW_DIR&&engine===chromium);}
 finally{await browser.close();}
}})().catch(e=>{console.error(e);process.exitCode=1});
