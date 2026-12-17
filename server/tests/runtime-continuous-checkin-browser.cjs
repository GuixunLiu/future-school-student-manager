'use strict';
// Uses the real dialog and camera lifecycle. No camera, server or student data is needed.
const {chromium,webkit}=require('playwright-core');
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../management/web');
async function scenario(browser,width){
 const page=await browser.newPage({viewport:{width,height:width<500?844:950},isMobile:width<500,hasTouch:width<500});
 page.setDefaultTimeout(4500);
 const errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 page.on('console',msg=>{if(msg.type()==='error')console.log(msg.text());});
 await page.route('**/*',route=>{
  const url=new URL(route.request().url());
  const file=path.join(root,url.pathname==='/runtime'?'runtime.html':path.basename(url.pathname));
  return url.hostname==='localhost'&&fs.existsSync(file)&&fs.statSync(file).isFile()?route.fulfill({path:file}):route.abort();
 });
 const dialog=page.locator('#device-dialog');
 const click=name=>dialog.getByRole('button',{name,exact:true}).click();
 const sign=name=>page.getByRole('button',{name:'为'+name+'人脸签到',exact:true}).click();
 const toggle=dialog.getByRole('checkbox',{name:/连续签到/});
 const stats=()=>page.evaluate(()=>[fake.opens,fake.stops,fake.captures,fake.requests.length]);
 async function check(name){
  assert.ok(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1&&d.getBoundingClientRect().right<=innerWidth+1));
  if(width!==320&&browser.browserType()===chromium&&process.env.SCREENSHOT_DIR)
   await page.screenshot({path:path.resolve(process.env.SCREENSHOT_DIR,'batch16-'+name+'-'+(width<500?'mobile':'desktop')+'.png')});
 }
 try{
  await page.goto('http://localhost/runtime');
  await page.evaluate(async()=>{
   identity=accountIdentity={display_name:'示例老师',roles:['teacher'],web_face_enabled:true,web_hour_unit_scale:1};
   workbenchRole='teacher';
   const now=Math.floor(Date.now()/1000);
   window.fake={opens:0,stops:0,captures:0,requests:[],mode:'wrong',lesson:{
    id:'demo',class_name:'示例班',state:'scheduled',starts_at:now-50,ends_at:now+3000,
    server_now:now,checkin_opens_at:now-1850,checkin_closes_at:now+5000
   },students:['示例甲','示例乙','示例丙','请假学生','调出学生','停用学生','已到学生'].map((name,i)=>({
    student_id:'s'+i,name,status:i===3?'leave':i===6?'arrived':'missing',expected:i!==4,student_active:i!==5,
    balance_units:16,avatar_allowed:i===0,face_avatar:false,face_registered:i!==2
   }))};
   const originalTimeout=window.setTimeout;
   window.setTimeout=(fn,ms,...args)=>{
    if(ms===60000)fake.idle=fn;
    return originalTimeout(fn,ms,...args);
   };
   FaceEngine.prepare=async()=>{};
   Object.defineProperty(HTMLVideoElement.prototype,'srcObject',{value:null,writable:true,configurable:true});
   HTMLVideoElement.prototype.play=async()=>{};
   Object.defineProperty(navigator,'mediaDevices',{value:{getUserMedia:async options=>{
    fake.opens++;
    if(fake.delay)await new Promise(resolve=>{fake.resume=resolve;});
    const mode=options.video.facingMode.exact||'user';
    const track={readyState:'live',stop(){if(this.readyState==='live')fake.stops++;this.readyState='ended';},getSettings:()=>({facingMode:mode})};
    return {getTracks:()=>[track],getVideoTracks:()=>[track]};
   }}});
   FaceEngine.capture=async(video,progress,avatar)=>{
    if(video.srcObject?.getVideoTracks()[0].readyState!=='live')throw Error('相机未开启');
    const n=++fake.captures;avatar?.('fiction-'+n);
    if(fake.delayCapture)await new Promise(resolve=>{fake.finish=resolve;});
    return [[n],[n],[n]];
   };
   api=async(url,body)=>{
    if(url==='/v1/teacher/lessons/demo'){
     if(fake.failRefresh)throw Error('离线');
     return JSON.parse(JSON.stringify({lesson:fake.lesson,students:fake.students}));
    }
    if(!url.endsWith('/face-checkin')&&!url.endsWith('/face-profile'))throw Error('unexpected '+url);
    fake.requests.push(body);
    const student=fake.students.find(row=>row.student_id===body.student_id);
    if(url.endsWith('/face-profile')){student.face_registered=true;return{accepted:true};}
    if(fake.mode==='wrong'){
     fake.mode='offline';
     throw Object.assign(Error('请核对所选学生'),{status:409,code:'face_not_recognized'});
    }
    if(fake.mode==='offline'){fake.mode='ok';throw Error('请求超时');}
    student.status='arrived';
    return {student_name:student.name,student_id:student.student_id,balance_units:15,status:'arrived'};
   };
   await teacherLesson('demo');
  });
  await sign('示例甲');assert.equal(await toggle.isChecked(),false);
  await toggle.check();await click('打开后置摄像头');
  await dialog.getByText(/摄像头已就绪/).waitFor();await check('camera');
  await click('核验并签到');await dialog.getByText('请核对所选学生').waitFor();
  assert.deepEqual(await stats(),[1,0,1,1]);
  await click('核验并签到');await click('重试本次提交');
  const next=dialog.getByRole('group',{name:'选择下一位学生'});
  await next.waitFor();assert.deepEqual(await stats(),[1,0,2,3]);
  const writes=await page.evaluate(()=>fake.requests);
  assert.notEqual(writes[0].event_ref,writes[1].event_ref);
  assert.deepEqual(writes[1],writes[2]);
  assert.deepEqual(await next.locator('button').allTextContents(),['示例乙','示例丙 · 待录入']);
  assert.equal(await next.evaluate(el=>el.firstElementChild===document.activeElement),true);
  await check('next');
  await click('示例乙');await dialog.getByText(/摄像头已就绪/).waitFor();
  assert.equal(await dialog.locator('video').getAttribute('data-facing-mode'),'environment');
  assert.deepEqual(await stats(),[1,0,2,3]);
  await click('核验并签到');await next.waitFor();
  const second=await page.evaluate(()=>fake.requests.at(-1));
  assert.equal(second.student_id,'s1');assert.equal(second.avatar_png,undefined);
  assert.equal(second.descriptors[0][0],3);
  await click('示例丙 · 待录入');
  await dialog.getByText(/摄像头已就绪/).waitFor();
  await click('采集并保存');assert.deepEqual(await stats(),[1,0,3,4]);
  await dialog.getByLabel('监护人授权凭证').fill('fictional-consent');
  await dialog.getByRole('checkbox',{name:/已核验学生本人/}).check();
  await click('采集并保存');await dialog.getByText(/档案已保存/).waitFor();
  assert.deepEqual(await stats(),[1,0,4,5]);
  await click('核验并签到');await dialog.waitFor({state:'hidden'});
  assert.deepEqual(await stats(),[1,1,5,6]);
  const final=await page.evaluate(()=>fake.requests.slice(-2));
  assert.equal(final[0].identity_confirmed,true);assert.equal(final[1].student_id,'s2');
  assert.notDeepEqual(final[0].descriptors,final[1].descriptors);
  const reopen=async()=>{
   await page.evaluate(async()=>{fake.students[0].status='missing';await teacherLesson('demo');});
   await sign('示例甲');await toggle.check();await click('打开前置摄像头');
   await dialog.getByText(/摄像头已就绪/).waitFor();
  };
  await reopen();await page.evaluate(()=>fake.idle());await dialog.waitFor({state:'hidden'});
  assert.deepEqual(await stats(),[2,2,5,6]);
  await reopen();await page.evaluate(()=>{fake.delayCapture=true;});await click('核验并签到');
  await page.evaluate(()=>{
   Object.defineProperty(document,'hidden',{value:true,configurable:true});
   document.dispatchEvent(new Event('visibilitychange'));fake.finish();delete document.hidden;fake.delayCapture=false;
  });
  assert.deepEqual(await stats(),[3,3,6,6]);
  await reopen();await page.evaluate(()=>document.getElementById('main').replaceChildren());
  await dialog.waitFor({state:'hidden'});assert.deepEqual(await stats(),[4,4,6,6]);
  await reopen();await page.evaluate(()=>{fake.failRefresh=true;});await click('核验并签到');
  await dialog.waitFor({state:'hidden'});assert.deepEqual(await stats(),[5,5,7,7]);
  await page.evaluate(async()=>{fake.failRefresh=false;fake.delay=true;fake.students[0].status='missing';await teacherLesson('demo');});
  await sign('示例甲');await click('打开前置摄像头');await click('关闭');
  await page.evaluate(()=>{fake.resume();fake.delay=false;});
  assert.deepEqual(await stats(),[6,6,7,7]);
  await sign('示例甲');await click('打开前置摄像头');await click('核验并签到');
  await dialog.waitFor({state:'hidden'});assert.deepEqual(await stats(),[7,7,8,8]);
  // Exercise actual browser playback and track ownership using a synthetic canvas, without device permissions.
  if(await page.evaluate(()=>typeof HTMLCanvasElement.prototype.captureStream==='function')){
   await page.evaluate(async()=>{
    delete HTMLVideoElement.prototype.srcObject;
    delete HTMLVideoElement.prototype.play;
    const canvas=document.createElement('canvas'),context=canvas.getContext('2d');
    canvas.width=320;canvas.height=240;
    fake.paint=setInterval(()=>context.fillRect(0,0,320,240),50);
    fake.stream=canvas.captureStream(15);
    navigator.mediaDevices.getUserMedia=async()=>{fake.opens++;return fake.stream;};
    fake.students[0].status=fake.students[1].status='missing';
    await teacherLesson('demo');
   });
   await sign('示例甲');await toggle.check();await click('打开前置摄像头');
   await click('核验并签到');await next.waitFor();await click('示例乙');
   await dialog.getByText(/摄像头已就绪/).waitFor();
   await page.waitForFunction(()=>{const video=document.querySelector('dialog video');
    return video.srcObject===fake.stream&&video.videoWidth===320&&!video.paused;});
   assert.equal(await page.evaluate(()=>fake.opens),8);
   await click('关闭');
   await page.waitForFunction(()=>fake.stream.getVideoTracks()[0].readyState==='ended');
   await page.evaluate(()=>clearInterval(fake.paint));
   console.log('PASS canvas playback',browser.browserType().name(),width);
  }
  assert.deepEqual(errors,[]);console.log('PASS',browser.browserType().name(),width);
 }finally{await page.close();}
}
(async()=>{for(const engine of [chromium,webkit]){
 const browser=await engine.launch({headless:true,...(engine===chromium?{executablePath:process.env.CHROME_PATH}:{})});
 try{for(const width of [390,1440,320])await scenario(browser,width);}
 finally{await browser.close();}
}})().catch(e=>{console.error(e);process.exitCode=1;});
