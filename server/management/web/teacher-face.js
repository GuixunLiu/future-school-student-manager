'use strict';

let activeFaceCapture=null;

function openStudentFaceCapture({title, message, enrollment=false, saveAvatar=false, submitLabel, save, complete, handleError,series=null}){
 const dialog=$('device-dialog'),content=$('dialog-content');
 const prior=activeFaceCapture;
 const reuse=series?.enabled&&prior?.series===series&&prior.current()&&prior.video.srcObject?.getVideoTracks()[0]?.readyState==='live';
 prior?.dispose(reuse);
 if(!reuse)FaceEngine.stop();
 content.replaceChildren();
 const capture=node('section',undefined,'student-face-capture');
 const heading=node('h2',title);heading.id='dialog-title';
 const stage=node('div',undefined,'face-camera-stage'),video=reuse?prior.video:node('video');
 stage.hidden=true;
 video.autoplay=true;video.muted=true;video.playsInline=true;
 video.setAttribute('aria-label',enrollment?'学生人脸采集画面':'学生人脸签到画面');
 stage.append(video,node('div','学生本人正对镜头，保持光线充足','face-camera-guide'));
 const status=node('p','尚未打开摄像头','face-status');
 status.setAttribute('role','status');
 const form=node('form'),submit=node('button',submitLabel);
 submit.type='submit';submit.disabled=true;
 const consent=enrollment?field(form,'监护人授权凭证'):null;
 let confirmed=null;
 if(consent){
  consent.maxLength=100;consent.placeholder='填写监护人授权登记编号';
  const label=node('label',undefined,'check');
  confirmed=node('input');confirmed.type='checkbox';confirmed.required=true;
  label.append(confirmed,node('span','已核验学生本人及监护人授权'));
  form.append(label);
 }
 let continuous=null;
 if(series){
  const label=node('label',undefined,'check face-continuous');
  continuous=node('input');continuous.type='checkbox';continuous.checked=series.enabled;
  continuous.addEventListener('change',()=>{series.enabled=continuous.checked;});
  const copy=node('span','连续签到');
  copy.append(node('small','本节课内保持相机开启，逐人核验。闲置 60 秒自动关闭。'));
  label.append(continuous,copy);form.append(label);
 }
 form.append(submit);
 let ready=false,modelsReady=false,modelFailed=false,loadingCamera=false,saving=false,finished=false;
 let modelRequest=null,payload=null,idleTimer;
 const session=identity;
 const inScope=()=>session===identity&&(!series||(currentLesson?.lesson.id===series.lessonId&&
  webFaceEnabled()&&!!$('main').querySelector('.teacher-lesson-roster')));
 const current=()=>activeFaceCapture===owner&&dialog.open&&content.contains(capture)&&!document.hidden&&inScope();
 function dispose(keepVideo=false){
  if(activeFaceCapture!==owner)return;
  activeFaceCapture=null;payload=null;
  clearTimeout(idleTimer);watch.disconnect();
  window.removeEventListener('pagehide',closeCapture);
  document.removeEventListener('visibilitychange',checkScope);
  if(!keepVideo)FaceEngine.stop(video);
  capture.remove();
 }
 function closeCapture(){
  if(activeFaceCapture!==owner)return;
  if(content.contains(capture)&&dialog.open)dialog.close();
  dispose();
 }
 function checkScope(){
  if(!current())closeCapture();
 }
 function resetIdle(){
  clearTimeout(idleTimer);
  if(series&&current())idleTimer=setTimeout(()=>{
   if(activeFaceCapture!==owner)return;
   closeCapture();notify('签到窗口已闲置 60 秒，相机已关闭。');
  },60000);
 }
 const owner={series,video,current,dispose};
 activeFaceCapture=owner;
 const watch=new MutationObserver(checkScope);
 watch.observe(dialog,{attributes:true,attributeFilter:['open']});
 watch.observe(content,{childList:true});
 watch.observe($('main'),{childList:true});
 window.addEventListener('pagehide',closeCapture);
 document.addEventListener('visibilitychange',checkScope);
 capture.addEventListener('click',resetIdle);
 capture.addEventListener('input',resetIdle);
 capture.addEventListener('keydown',resetIdle);
 const showStatus=text=>{if(current())status.textContent=text;};
 const cameraStatus=()=>showStatus(modelsReady?'摄像头已就绪，请学生本人入镜':
  modelFailed?'识别组件加载失败，请重试打开摄像头':'摄像头已就绪，正在加载识别组件…');
 const front=button('打开前置摄像头',()=>openCamera('user'),'secondary');
 const rear=button('打开后置摄像头',()=>openCamera('environment'),'secondary');
 const cameras=node('div',undefined,'toolbar');
 cameras.append(front,rear);
 function updateControls(){
  front.disabled=rear.disabled=saving||loadingCamera||!!payload;
  if(continuous)continuous.disabled=saving||!!payload;
  submit.textContent=payload&&!saving?'重试本次提交':submitLabel;
  submit.disabled=finished||saving||loadingCamera||(!payload&&(!ready||!modelsReady));
 }
 function loadModels(){
  if(modelRequest)return;
  modelFailed=false;
  modelRequest=FaceEngine.prepare().then(()=>{
   modelsReady=true;
   if(current()&&ready&&!saving)cameraStatus();
  }).catch(()=>{
   modelRequest=null;modelFailed=true;
   if(current()&&!loadingCamera)showStatus('识别组件加载失败，请检查网络后重试');
  }).finally(()=>{if(current())updateControls();});
 }
 async function openCamera(facingMode){
  if(!current()||saving||finished||loadingCamera||payload)return;
  const previous=ready?video.dataset.facingMode:null;
  ready=false;payload=null;loadingCamera=true;stage.hidden=true;updateControls();
  showStatus(facingMode==='environment'?'正在打开后置摄像头…':'正在打开前置摄像头…');
  loadModels();
  try{
   await FaceEngine.open(video,facingMode);
   if(!current()){FaceEngine.stop(video);return;}
   ready=true;stage.hidden=false;cameraStatus();
  }catch(error){
   if(!current())return;
   if(previous&&previous!==facingMode&&!error.permissionDenied){
    try{
     await FaceEngine.open(video,previous);
     if(!current()){FaceEngine.stop(video);return;}
     ready=true;stage.hidden=false;
     showStatus('镜头切换失败，已恢复'+(previous==='environment'?'后置':'前置')+'摄像头。');
    }catch(retry){showStatus(retry.message);}
   }else showStatus(error.message);
  }finally{if(current()){loadingCamera=false;updateControls();}}
 }
 if(consent)consent.addEventListener('input',()=>{
  consent.setCustomValidity('');
  if(payload){payload=null;updateControls();}
 });
 form.addEventListener('submit',async event=>{
  event.preventDefault();
  if(!current()||submit.disabled||finished)return;
  if(consent&&!consent.value.trim()){
   consent.setCustomValidity('请填写监护人授权凭证');consent.reportValidity();return;
  }
  saving=true;updateControls();
  if(consent){consent.readOnly=true;confirmed.disabled=true;}
  try{
   if(!payload){
    let avatar;
    const frames=await FaceEngine.capture(video,showStatus,saveAvatar?value=>{avatar=value;}:undefined);
    if(!current())return;
    if(!series?.enabled){FaceEngine.stop(video);ready=false;stage.hidden=true;}
    payload={ref:runtimeRequestRef(),model_version:FaceEngine.MODEL,descriptors:frames};
    if(avatar)payload.avatar_png=avatar;
    if(consent)Object.assign(payload,{consent_ref:consent.value.trim(),identity_confirmed:confirmed.checked});
   }
   showStatus(enrollment?'正在加密保存人脸档案…':'正在核验所选学生…');
   const result=await save(payload);
   if(!current())return;
   payload=null;finished=true;
   await complete(result,{current,closeCapture,showNext});
  }catch(error){
   if(!current())return;
   if(await handleError?.(error))return;
   if(error.status>=400&&error.status<500)payload=null;
   showStatus(payload?'未收到确认，请重试本次提交，无需重新采集。':error.message||'操作未完成，请重试');
  }finally{
   if(current()){
    saving=false;updateControls();
    if(consent){consent.readOnly=false;confirmed.disabled=false;}
   }
  }
 });
 function showNext(receipt,choices){
  if(!current())return;
  resetIdle();
  heading.textContent=receipt;
  const list=node('div',undefined,'face-next-list');
  list.setAttribute('role','group');list.setAttribute('aria-label','选择下一位学生');
  for(const {label,choose} of choices){
   const option=button(label,()=>{if(current())choose();},'secondary');
   list.append(option);
  }
  status.textContent='选择下一位学生 · 还可签到 '+choices.length+' 人';
  capture.replaceChildren(heading,stage,status,list,node('small','相机保持开启，闲置 60 秒自动关闭。','revision'));
  dialog.scrollTop=0;list.firstElementChild.focus({preventScroll:true});
 }
 capture.append(heading,node('p',message,'hint'),stage,status,cameras,form);
 content.append(capture);
 if(!dialog.open)dialog.showModal();
 dialog.scrollTop=0;heading.tabIndex=-1;heading.focus();
 if(reuse){
  loadingCamera=true;stage.hidden=false;updateControls();resetIdle();
  video.play().then(()=>{
   if(!current())return;
   ready=true;cameraStatus();
  }).catch(()=>{
   if(!current())return;
   FaceEngine.stop(video);stage.hidden=true;showStatus('相机已暂停，请重新打开。');
  }).finally(()=>{if(current()){loadingCamera=false;updateControls();}});
 }
 // Begin downloading after the dialog has had a chance to paint.
 requestAnimationFrame(()=>{if(current())loadModels();});
}

function openTeacherFaceCheckin(student,lesson=currentLesson?.lesson,series=null){
 if(!webFaceEnabled())return notify('等待开放');
 if(!lesson)throw Error('课堂资料已失效，请刷新后重试');
 series??={enabled:false,lessonId:lesson.id};
 const panel=$('main').querySelector('.teacher-lesson-roster');
 if(!panel||series.lessonId!==lesson.id||currentLesson?.lesson.id!==lesson.id)return notify('请刷新当前课堂名单');
 const endpoint='/v1/teacher/lessons/'+encodeURIComponent(lesson.id);
 const refreshOnConflict=async error=>{
  if(!['attendance_conflict','attendance_changed','lesson_unavailable','checkin_window_closed','lesson_day','future_checkin'].includes(error.code))return false;
  $('device-dialog').close();
  notify(error.message);
  await teacherLesson(lesson.id,panel).catch(showError);
  return true;
 };
 const defaultPrompt=lesson.annual_fee_class?'请学生本人入镜，核验通过后记录出勤。':'请这位学生本人入镜，核验通过后完成签到并扣除本节课课时。';
 const checkin=(prompt=defaultPrompt)=>openStudentFaceCapture({
  series,
  title:'人脸签到 · '+student.name,
  message:student.avatar_allowed===true&&student.face_avatar===false?prompt+'已登记头像授权，签到成功后将保存一张名单头像。':prompt,
  saveAvatar:student.avatar_allowed===true&&student.face_avatar===false,submitLabel:'核验并签到',
  save:({ref,...payload})=>api(endpoint+'/face-checkin',{
   ...payload,event_ref:ref,student_id:student.student_id
  }),
  complete:async(result,{current,closeCapture,showNext})=>{
   const receipt=result.student_name+' 已签到'+(lesson.annual_fee_class?'':' · 剩余 '+teacherLessonHours(result.balance_units));
   const scroll=panel.querySelector('.table-scroll');
   const position=[scroll.scrollLeft,scroll.scrollTop];
   if(!series.enabled){closeCapture();notify(receipt);}
   else announceWorkbench(receipt);
   try{
    if(!await teacherLesson(lesson.id,panel))return;
   }catch{
    if(current())closeCapture();
    notify('签到已完成，名单更新失败，请刷新名单后继续。');return;
   }
   const roster=$('main').querySelector('.teacher-lesson-roster');
   const table=roster.querySelector('.table-scroll');
   table.scrollLeft=position[0];table.scrollTop=position[1];
   const buttons=new Map(Array.from(roster.querySelectorAll('[data-action="face-checkin"]'),el=>[el.dataset.studentId,el]));
   const {students,lesson:fresh}=currentLesson;
   const index=students.findIndex(row=>row.student_id===student.student_id);
   const remaining=students.slice(index+1).concat(students.slice(0,index<0?0:index)).filter(row=>
    row.student_id!==student.student_id&&buttons.get(row.student_id)?.disabled===false);
   if(!series.enabled){
    const next=remaining.map(row=>buttons.get(row.student_id)).find(el=>!el.closest('tr').hidden);
    if(!$('device-dialog').open)(next||roster.querySelector('input[type=search]')).focus({preventScroll:true});
    return;
   }
   if(!current())return;
   if(!remaining.length){closeCapture();notify(receipt+'，当前没有其他可签到学生。');return;}
   const nameCounts=new Map();
   const positions=new Map();
   students.forEach((row,i)=>{
    nameCounts.set(row.name,(nameCounts.get(row.name)||0)+1);
    positions.set(row.student_id,i+1);
   });
   showNext(receipt,remaining.map(row=>({
    label:row.name+(nameCounts.get(row.name)>1?' · 名单第 '+positions.get(row.student_id)+' 位':'')+
     (row.face_registered===false?' · 待录入':''),
    choose:()=>{
     if(currentLesson.lesson!==fresh||!buttons.get(row.student_id).isConnected||buttons.get(row.student_id).disabled){
      closeCapture();notify('名单或签到时段已变化，请刷新后继续。');return;
     }
     openTeacherFaceCheckin(row,fresh,series);
    },
   })));
  },
  handleError:async error=>{
   if(error.code==='face_profile_missing'){enroll();return true;}
   return refreshOnConflict(error);
  },
 });
 const enroll=()=>openStudentFaceCapture({
  series,
  title:'录入人脸 · '+student.name,
  message:'这位学生尚未录入人脸。请先核验学生本人和监护人授权，录入后再为这位学生签到。',
  enrollment:true,submitLabel:'采集并保存',
  save:({ref,...payload})=>api(endpoint+'/face-profile',{
   ...payload,student_id:student.student_id,command_ref:ref
  },'PUT'),
  complete:()=>{
   student.face_registered=true;
   checkin('人脸档案已保存。请再次采集这位学生的人脸以完成签到。');
  },
  handleError:async error=>{
   if(error.code==='face_profile_exists'){
    student.face_registered=true;
    checkin('这位学生已经有人脸档案，请重新采集以完成签到。');
    return true;
   }
   return refreshOnConflict(error);
  },
 });
 if(student.face_registered===false)enroll();
 else checkin();
}

function openTeacherRosterFace(student,onRegistered){
 if(!webFaceEnabled())return notify('人脸录入暂未开放');
 function finish(message){
  $('device-dialog').close();
  notify(message);
  onRegistered();
 }
 openStudentFaceCapture({
  title:'录入人脸 · '+student.name,
  message:student.class_name+' · 学号 '+student.external_ref+'。核验学生本人及监护人授权后，可为今后的签到保存人脸档案。',
  enrollment:true,submitLabel:'采集并保存',
  save:({ref,...payload})=>api('/v1/teacher/students/'+encodeURIComponent(student.student_id)+'/face-profile',{
   ...payload,class_id:student.class_id,command_ref:ref
  },'PUT'),
  complete:()=>finish(student.name+' 的人脸档案已保存'),
  handleError:error=>{
   if(error.code!=='face_profile_exists')return false;
   finish(student.name+' 已有人脸档案');
   return true;
  },
 });
}
