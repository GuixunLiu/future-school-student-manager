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
   await page.screenshot({path:path.resolve(process.env.SCREENSHOT_DIR,'batch15-'+name+'-'+(width<500?'mobile':'desktop')+'.png')});
 }
 try{
  await page.goto('http://localhost/runtime');
  await page.evaluate(async()=>{
   identity={roles:['campus_admin'],campus_id:'demo'};
   window.writes=[];
   window.courses=[{name:'图形化编程',id:'course',active:true}];
   window.current={name:'周六上午一班',course_id:'course',id:'class',version:2,transfer_capacity:12};
   document.querySelector('main').replaceChildren(node('section',undefined,'teacher-roster'));
   notify=()=>{};adminDirectoryDashboard=teacherLesson=async()=>{};
   api=async(path,body)=>{
    writes.push({path,body});
    if(path.endsWith('/preview'))return {items:[{date:body.schedule.first_date,teachers:['示例老师'],conflicts:[]}]};
    return {};
   };
   await openDirectoryClass(current,courses);
  });
  const limit=label('临时调入后每节课人数上限');
  assert.equal(await limit.inputValue(),'12');
  await label('操作原因').fill('按教室座位核定人数');
  for(const invalid of ['0','-1','1.5']){
   await limit.fill(invalid);assert.ok(await limit.evaluate(el=>!el.checkValidity()));
  }
  await limit.fill('15');await limit.blur();await check('settings');
  await click('保存班级资料');
  assert.equal(await page.evaluate(()=>writes.at(-1).body.transfer_capacity),15);
  await page.evaluate(()=>openDirectoryClass(current,courses));
  await label('操作原因').fill('取消限制');await limit.fill('');await click('保存班级资料');
  assert.equal(await page.evaluate(()=>writes.at(-1).body.transfer_capacity),null);
  await page.evaluate(()=>openDirectoryClass(null,courses,[{id:'teacher',login:'demo',display_name:'示例老师'}]));
  await label('班级名称').fill('示例班');await limit.fill('10');
  await label('任课教师').selectOption('teacher');
  await label('首节课日期').fill('2090-12-16');
  await label('开始时间').fill('08:30');await label('结束时间').fill('10:00');await label('操作原因').fill('新学期');
  await click('预览四周课表');await dialog.getByText('临时调入后每节最多 10 人').waitFor();
  await click('确认创建班级');
  assert.equal(await page.evaluate(()=>writes.at(-1).body.transfer_capacity),10);
  await page.evaluate(()=>{
   identity={roles:['teacher']};
   const start=Date.parse(chinaToday()+'T08:30:00+08:00')/1000;
   const lesson={id:'source',class_name:'周六上午一班',starts_at:start,ends_at:start+5400};
   const student={student_id:'demo',name:'示例同学'};
   window.attempts=0;
   api=async(path,body)=>{
    if(body){
     if(!attempts++){const error=Error('目标课次已满，原安排已保留。请重新加载课次或更换日期。');error.status=409;throw error;}
     return {target_class_name:'示例班'};
    }
    return {source_starts_at:start,source_ends_at:lesson.ends_at,items:[
     {id:'one',class_name:'周六下午一班',expected_count:11,transfer_capacity:12,remaining_seats:1,selection_key:'one'},
     {id:'full',class_name:'满员班',expected_count:10,transfer_capacity:10,remaining_seats:0,selection_key:null},
     {id:'conflict',class_name:'冲突班',time_conflict:true,selection_key:'overlap'},
     {id:'free',class_name:'开放班',selection_key:'free'}
    ].map((v,i)=>({...v,starts_at:start+19800+i*3600,ends_at:start+25200+i*3600,teacher_names:'示例老师',course_name:'图形化编程',same_course:true}))};
   };
   openTemporaryTransfer(student,lesson);
  });
  const target=label('目标课次'),search=dialog.getByRole('searchbox');
  await dialog.getByText(/已满 1 节/).waitFor();
  assert.equal(await target.locator('option:disabled').count(),2);
  assert.match(await target.locator('[value=one]').innerText(),/余 1 位/);
  await search.fill('满员班');assert.ok(await target.isDisabled());
  await dialog.locator('.transfer-full summary').click();await dialog.getByText(/满员班 · 示例老师/).waitFor();
  await search.fill('');await target.selectOption('one');await target.blur();
  await dialog.getByText(/最后一个名额/).waitFor();await check('transfer');
  await click('确认临时调班');await dialog.getByText(/目标课次已满/).waitFor();
  assert.ok(await dialog.getByRole('button',{name:'确认临时调班'}).isDisabled());
  await click('重新加载课次');await target.selectOption('free');await click('确认临时调班');
  assert.equal(await page.evaluate(()=>attempts),2);assert.deepEqual(errors,[]);
  console.log('PASS',browser.browserType().name(),width);
 }finally{await page.close();}
}
(async()=>{for(const engine of [chromium,webkit]){
 const browser=await engine.launch({headless:true,...(engine===chromium?{executablePath:process.env.CHROME_PATH}:{})});
 try{for(const width of [390,1440,320])await scenario(browser,width);}
 finally{await browser.close();}
}})().catch(e=>{console.error(e);process.exitCode=1;});
