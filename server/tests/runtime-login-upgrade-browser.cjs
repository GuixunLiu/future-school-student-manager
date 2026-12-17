'use strict';
// All records are fictional. No network requests leave the test browser.
const {chromium,webkit}=require('playwright-core');
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../management/web');
async function scenario(browser,width,screenshots){
 const page=await browser.newPage({viewport:{width,height:width===320?675:940},isMobile:width<500,hasTouch:width<500});
 const errors=[],writes=[];let reset=false;
 const user={id:'teacher-demo',login:'teacher.demo',display_name:'示例教师',active:true,campus_name:'示例校区',class_ids:[],editable:true};
 page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(6000);
 await page.route('**/*',async route=>{
  const req=route.request(),url=new URL(req.url()),name=url.pathname;
  if(url.hostname!=='localhost')return route.abort();
  if(name==='/v1/admin/accounts/teacher-demo/password'){
   const data=req.postDataJSON();writes.push(data);
   if(writes.length===1)return route.fulfill({status:422,json:{error:{code:'personal_password_current',message:'当前密码不正确'}}});
   reset=true;
   return route.fulfill({json:{...user,version:1,sessions_revoked:1,activation_code:'demo-test-code'}});
  }
  const fixtures={'/v1/auth/login':{access_token:'fiction'},'/v1/auth/activate':{access_token:'fiction'},
   '/v1/me':{display_name:'示例管理员',roles:['campus_admin'],campus_id:'demo',campus_name:'示例校区',owner_manages_operations:true,web_hour_unit_scale:1,web_face_enabled:false},
   '/v1/admin/accounts':{items:[{...user,legacy_password:!reset,version:reset?1:0,activation_expires_at:reset?Date.now()/1000+86400:null},
     {...user,id:'two',display_name:'另一教师',login:'another.demo',active:false,version:2}]}};
  if(name.startsWith('/v1/'))return route.fulfill({json:fixtures[name]||{items:[]}});
  const file=path.join(root,name==='/runtime'?'runtime.html':path.basename(name));
  return fs.existsSync(file)&&fs.statSync(file).isFile()?route.fulfill({path:file}):route.abort();
 });


 const click=text=>page.getByRole('button',{name:text,exact:true}).click();
 const dialog=page.locator('#device-dialog');
 const take=async name=>{
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.ok(await dialog.evaluate(d=>!d.open||d.scrollWidth<=d.clientWidth+1));
  if(screenshots&&width!==320&&process.env.SCREENSHOT_DIR)await page.screenshot({path:path.resolve(process.env.SCREENSHOT_DIR,'batch13-'+name+'-'+(width<500?'mobile':'desktop')+'.png')});
 };
 try{
  await page.goto('http://localhost/runtime');
  await click('首次登录或重置后激活');
  await page.getByLabel('账号',{exact:true}).fill('sample');
  await page.getByLabel('一次性激活码',{exact:true}).fill('fixture');
  await page.getByLabel('设置个人密码').fill('example-A');
  await page.getByLabel('确认个人密码').fill('example-B');
  await click('设置密码并登录');await page.getByText('两次输入的密码不一致').waitFor();
  await page.getByLabel('确认个人密码').fill('example-A');await click('设置密码并登录');
  await page.locator('#workbench-header').getByText(/示例/).first().waitFor({state:'attached'});
  await page.evaluate(()=>adminAccountDashboard());
  await page.getByLabel('登录状态').selectOption('沿用旧密码');
  assert.equal(await page.getByText('另一教师',{exact:true}).count(),0);
  await take('accounts');await click('重置密码');
  await dialog.getByLabel('重置原因').fill('已当面核验教师身份');
  await dialog.getByRole('checkbox').check();
  await take('verify');
  const operator=dialog.getByLabel('你的登录密码');
  await click('确认重置密码');assert.equal(writes.length,0);
  await operator.fill('wrong-fixture');await click('确认重置密码');
  await dialog.getByText('当前密码不正确').waitFor();assert.equal(await operator.inputValue(),'');
  await operator.fill('test-only-operator');await click('确认重置密码');
  const code=dialog.getByLabel('一次性激活码');await code.waitFor();
  assert.equal(writes.length,2);assert.equal(writes[0].command_ref,writes[1].command_ref);
  assert.equal(writes[1].password,undefined);assert.equal(writes[1].operator_password,'test-only-operator');
  await click('我已保存，关闭');await code.waitFor({state:'detached'});
  await page.getByText(/待激活/).filter({visible:true}).first().waitFor();
  assert.ok(!(await page.locator('body').innerText()).includes('test-only-operator'));
  assert.deepEqual(errors,[]);console.log('PASS',browser.browserType().name(),width);
 }finally{await page.close();}
}
(async()=>{for(const engine of [chromium,webkit]){
 const browser=await engine.launch({headless:true,...(engine===chromium?{executablePath:process.env.CHROME_PATH}:{})});
 try{for(const width of [390,1440,320])await scenario(browser,width,engine===chromium);}
 finally{await browser.close();}
}})().catch(e=>{console.error(e);process.exitCode=1});
