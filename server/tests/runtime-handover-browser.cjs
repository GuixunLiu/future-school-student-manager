'use strict';
// Local assets and fictional API replies only.
const {chromium,webkit}=require('playwright-core');
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../management/web');
async function scenario(browser,width){
 const page=await browser.newPage({viewport:{width,height:width<500?844:950},isMobile:width<500,hasTouch:width<500});
 page.setDefaultTimeout(4500);
 const errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',route=>{
  const url=new URL(route.request().url());
  const file=path.join(root,url.pathname==='/runtime'?'runtime.html':path.basename(url.pathname));
  return url.hostname==='localhost'&&fs.existsSync(file)&&fs.statSync(file).isFile()?route.fulfill({path:file}):route.abort();
 });
 const dialog=page.locator('#device-dialog');
 const click=name=>dialog.getByRole('button',{name,exact:true}).click();
 const label=name=>dialog.getByLabel(name,{exact:true});
 async function check(name){
  assert.ok(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1&&d.getBoundingClientRect().right<=innerWidth+1));
  if(width!==320&&browser.browserType()===chromium&&process.env.SCREENSHOT_DIR)
   await page.screenshot({path:path.resolve(process.env.SCREENSHOT_DIR,'batch17-'+name+'-'+(width<500?'mobile':'desktop')+'.png')});
 }
 try{
  await page.goto('http://localhost/runtime');
  await page.evaluate(async()=>{
   identity={roles:['campus_admin'],campus_id:'demo'};
   window.writes=[];
   window.current={name:'图形化周六下午班',id:'c',version:2,teacher_ids:['a'],teacher_names:['林老师']};
   window.staff=[{id:'a',display_name:'林老师',login:'lin'},{id:'b',display_name:'陈老师',login:'chen'}];
   document.querySelector('main').replaceChildren(node('section',undefined,'teacher-roster'));
   notify=()=>{};adminDirectoryDashboard=adminScheduleDashboard=async()=>{};
   window.tick=Math.floor(Date.parse('2026-12-26T16:00:00+08:00')/1000);
   chinaToday=()=>'2026-12-17';
   api=async(path,body,method)=>{
    writes.push({path,body,method});
    if(path.endsWith('/preview'))return {outgoing:'林老师',incoming:'陈老师',templates:[{}],changed:['1','3'],preview_key:'key',
     items:[null,'已有代课',null].map((reason,i)=>({starts_at:tick+i*604800,ends_at:tick+i*604800+5400,expected_count:8,retain_reason:reason}))};
    return {status:'pending'};
   };
   openClassHandover(current,staff);
  });
  await label('接手老师').selectOption('b');
  await label('生效日期').fill(await page.evaluate(()=>scheduleDateKey(tick)));
  await dialog.locator('textarea').fill('新学期调整授课分工');
  await click('预览交接');
  await dialog.getByText('已有代课',{exact:true}).waitFor();
  await dialog.getByText(/共应到 16 人次/).waitFor();
  await check('handover');
  await click('返回修改');
  await dialog.locator('textarea').fill('新学期调整任课安排');
  await click('预览交接');await click('确认预约交接');
  assert.equal(await page.evaluate(()=>writes.at(-1).body.preview_key),'key');
  await page.evaluate(()=>openClassHandover({...current,handover:{id:'j',status:'blocked',outgoing:'林老师',incoming:'陈老师',effective_at:tick,blocked_reason:'接手人撞课'}},staff));
  await dialog.locator('textarea').fill('调整后重新安排');await click('撤销交接预约');
  assert.equal(await page.evaluate(()=>writes.at(-1).body.handover_id),'j');
  await page.evaluate(()=>{
   window.lesson={id:'l',class_name:current.name,substitute_id:'b',substitute_name:'陈老师',expected_count:8,starts_at:tick,ends_at:tick+5400,version:3,state:'scheduled',processed_count:0};
   if(scheduleOperations(lesson,tick-1).textContent.includes('本节代课费'))throw Error('campus permission');
   identity={roles:['owner'],owner_manages_operations:true};
   if(scheduleOperations(lesson,tick).textContent.includes('本节代课费'))throw Error('started');
   document.querySelector('main').append(scheduleOperations(lesson,tick-1));
  });
  await page.getByRole('button',{name:'本节代课费',exact:true}).click();
  await label('每位实到学生（元）').fill('3.25');
  await dialog.locator('textarea').fill('已核对本节代课标准');
  await dialog.getByText(/预计 ¥26.00/).waitFor();
  await dialog.getByRole('checkbox').check();await check('fee');await click('确认本节代课费');
  assert.equal(await page.evaluate(()=>writes.at(-1).body.rate_cents),325);
  await page.evaluate(()=>openSubstituteFee({...lesson,substitute_rate_cents:325}));
  await label('计费方式').selectOption('default');
  await dialog.locator('textarea').fill('恢复默认');await dialog.getByRole('checkbox').check();await click('确认本节代课费');
  assert.equal(await page.evaluate(()=>writes.at(-1).body.rate_cents),null);
  assert.deepEqual(errors,[]);
  console.log('PASS',browser.browserType().name(),width);
 }catch(error){
  console.error(errors,await dialog.innerText(),await page.evaluate(()=>[writes,Array.from(document.querySelectorAll('#device-dialog :invalid'),el=>el.outerHTML.slice(0,120))]));
  throw error;
 }finally{await page.close();}
}
(async()=>{for(const engine of [chromium,webkit]){
 const browser=await engine.launch({headless:true,...(engine===chromium?{executablePath:process.env.CHROME_PATH}:{})});
 try{for(const width of [390,1440,320])await scenario(browser,width);}
 finally{await browser.close();}
}})().catch(e=>{console.error(e);process.exitCode=1;});
