function classSpaceContext(date=localDate(),requestedClass=''){
  const validDate=isValidLocalDate(date)?date:localDate(),weekday=new Date(`${validDate}T12:00:00`).getDay()||7;
  const profiles=reportableStudentsAt(validDate),byId=new Map(),byName=new Map();
  profiles.forEach(profile=>{
    const key=String(profile.classId||''),name=normalizedGroupLabel(profile.className);
    if(key){if(!byId.has(key))byId.set(key,[]);byId.get(key).push(profile)}
    else{if(!byName.has(name))byName.set(name,[]);byName.get(name).push(profile)}
  });
  const courses=state.classes.slice().sort((a,b)=>String(a.scheduleStart||'99:99').localeCompare(String(b.scheduleStart||'99:99'))||compareLabels(a.name,b.name));
  const scheduled=courses.filter(course=>classHasLessonOnDate(course,validDate));
  const dayRecords=state.attendance.filter(record=>record.date===validDate);
  const makeGroup=course=>{
    const roster=(byId.get(String(course.id))||[]).concat(byName.get(normalizedGroupLabel(course.name))||[]),partial=classHasPersonalLessonOnDate(course,validDate)&&!wholeClassHasLessonOnDate(course,validDate),members=roster.filter(profile=>!studentCancelledLessonAt(profile,validDate)&&(!partial||Boolean(studentMovedLessonAt(profile,validDate)))&&(lessonCycleWeeks(profile)!==2||(studentLessonPlan(profile,validDate).physical||studentLessonPlan(profile,validDate).plannedPhysical)||dayRecords.some(record=>record.studentId===profile.id&&(record.classId?String(record.classId)===String(course.id):normalizedGroupLabel(record.className)===normalizedGroupLabel(course.name))))),ids=new Set(members.map(s=>Number(s.id))),checked=new Map();
    dayRecords.forEach(record=>{
      if(!ids.has(Number(record.studentId)))return;
      const belongs=record.classId?String(record.classId)===String(course.id):record.className?normalizedGroupLabel(record.className)===normalizedGroupLabel(course.name):true;
      if(belongs&&!checked.has(Number(record.studentId)))checked.set(Number(record.studentId),record);
    });
    return{course,members,checked,restDay:lessonCycleWeeks(classScheduleProfile(course,validDate))===2&&!classHasLessonOnDate(course,validDate),arrived:members.filter(s=>checked.has(Number(s.id))),leaves:members.filter(s=>!checked.has(Number(s.id))&&studentLeaveAt(s,validDate)),absent:members.filter(s=>!checked.has(Number(s.id))&&!studentLeaveAt(s,validDate))};
  };
  let selected=courses.find(course=>String(course.id)===String(requestedClass));
  if(!selected){
    const candidates=scheduled.length?scheduled:courses,now=new Date(),time=`${String(now.getHours()).padStart(2,'0')}:${String(now.getMinutes()).padStart(2,'0')}`;
    selected=validDate===localDate()&&scheduled.length?(candidates.find(course=>course.scheduleStart&&course.scheduleStart>=time)||candidates[candidates.length-1]):candidates[0];
  }
  const visible=scheduled.length?scheduled:courses;
  return{date:validDate,weekday,courses,scheduled,visible,selected:selected?makeGroup(selected):null,dayRecords,makeGroup};
}
function classSpaceKioskAttendanceCount(date=localDate()){
  if(typeof canonicalModeActive!=='function'||!canonicalModeActive())return todayAttendance().length;

  const {lessons,facts}=state.managementSync;
  if(!lessons||!facts||(!state.managementSync.snapshotAt&&!Object.keys(lessons).length))return '—';

  let arrived=0;
  for(const [lessonId,lesson] of Object.entries(lessons)){
    if(lesson.date!==date||lesson.state==='cancelled')continue;
    const roster=facts[lessonId];
    if(!roster)continue;
    for(const studentId of lesson.studentIds||[]){
      if(roster[studentId]?.status==='arrived')arrived++;
    }
  }
  return arrived;
}
function kioskSyncDetails(sync){
  const date=localDate(),data=state.managementSync;
  const unconfirmed=new Set();
  for(const item of data.queue||[]){
    if(!['pending','blocked'].includes(item.status))continue;
    const p=item.payload,lesson=data.lessons?.[p?.lesson_id];
    if(lesson?.date===date&&lesson.state!=='cancelled'&&lesson.studentIds?.includes(p.student_id)&&
        data.facts?.[p.lesson_id]?.[p.student_id]?.status==='arrived'){
      unconfirmed.add(JSON.stringify([p.lesson_id,p.student_id]));
    }
  }
  const count=classSpaceKioskAttendanceCount(date),parts=[];
  if(typeof navigator!=='undefined'&&navigator.onLine===false)parts.push('当前离线');
  if(typeof count==='number')parts.push('今日服务器已确认 '+Math.max(0,count-unconfirmed.size)+' 人次');
  if(sync.pending)parts.push('待上传 '+sync.pending+' 条');
  if(sync.blocked)parts.push('待核对 '+sync.blocked+' 条');
  if(sync.blocked||sync.pending)parts.push('本机原记录已保留');
  const time=new Date((sync.snapshotAt+28800)*1000);
  parts.push(sync.snapshotAt>0&&Number.isFinite(time.getTime())?'上次同步 '+time.toISOString().slice(5,16).replace('T',' '):'名单尚未同步');
  return parts.join(' · ');
}
function refreshClassSpaceKioskAttendance(){
  const count=document.getElementById('classSpaceKioskAttendanceCount');
  if(count)count.textContent=String(classSpaceKioskAttendanceCount());
  const info=document.getElementById('kioskSyncDetails');
  if(!info||typeof canonicalQueueStatus!=='function')return;
  const sync=canonicalQueueStatus();
  if(!sync)return;
  info.textContent=kioskSyncDetails(sync);
  info.parentElement.classList.toggle('blocked',sync.blocked>0);
  info.parentElement.classList.toggle('pending',sync.pending>0||!sync.snapshotAt||navigator.onLine===false);
}
function renderClassSpaceKiosk(){
  const sync=typeof canonicalQueueStatus==='function'?canonicalQueueStatus():null;
  const syncMarkup=sync?`<button type="button" class="space-sync-status ${sync.blocked?'blocked':sync.pending||!sync.snapshotAt?'pending':''}" data-go="settings" aria-label="查看设备与同步状态"><i></i><span id="kioskSyncDetails" aria-live="polite">${kioskSyncDetails(sync)}</span></button><button type="button" class="space-sync-status" data-refresh-kiosk>刷新签到</button>`:'';
  return `<section class="space-kiosk-home"><div class="space-kiosk-intro"><span class="space-kiosk-date">${new Date().toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'})}</span><h1>学生签到</h1><p>选择一种方式签到，完成后查看教室和剩余课时。</p><div class="space-kiosk-count">${sync?'今日本机显示':'今日已签到'} <strong id="classSpaceKioskAttendanceCount">${classSpaceKioskAttendanceCount()}</strong> 人次</div></div><div class="space-kiosk-stage"><button type="button" class="space-face-action" data-check="人脸" aria-label="开始人脸识别签到">${uiIcon('face')}<b>人脸签到</b></button><p>点击人脸签到后，请正对镜头</p><div class="space-alternative-methods"><button type="button" data-check="姓名">${uiIcon('name')}姓名签到</button><span></span><button type="button" data-check="学号">${uiIcon('number')}学号签到</button></div></div></section>${syncMarkup}<p class="space-kiosk-privacy">${sync?'离线可签到 · 待传记录保存在本机 · 联网后自动同步':'离线识别 · 资料仅保存在本机 · 签到后显示教室与课时余额'}</p>`;
}
function bindClassSpaceShell(){
  if(typeof document.addEventListener==='function'){
    document.addEventListener(window.PointerEvent?'pointerdown':'touchstart',()=>{skipOpeningBackdropClick=false},true);
    document.addEventListener('click',event=>{
      if(!skipOpeningBackdropClick)return;
      skipOpeningBackdropClick=false;
      if(event.detail===0)return;
      event.preventDefault();event.stopPropagation();
    },true);
  }
  const settings=$('#shellSettingsBtn');
  if(settings)settings.onclick=()=>go('settings');
}
