'use strict';
let adminMonth='';
function shiftMonth(month,offset){const [year,part]=month.split('-').map(Number),value=new Date(Date.UTC(year,part-1+offset,1));return value.toISOString().slice(0,7);}
function monthlyTime(seconds){return new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(seconds*1000));}
function monthlyMetric(label,value,unit){const item=node('div',undefined,'monthly-metric');item.append(node('span',label),node('strong',String(value)),node('small',unit));return item;}
function monthlyRegistrationTime(item,month){
 if(item.month_only)return month+'（仅记录月份）';
 return item.occurred_on||monthlyTime(item.occurred_at);
}
function monthlyRegistrationStudent(item,kind,live=false){
 const cell=node('td',item.student_name);
 if(item.historical)cell.append(node('small','历史补录','revision'));
 else if(live&&item.id&&item.amount_cents>0&&hasStaffRole('campus_admin')){
  cell.append(button('申请退款',()=>requestReceiptRefund(kind,item.id),'secondary'));
 }
 return cell;
}
function monthlyReceipt(cents){return cents==null?'—':(cents/100).toFixed(2)+' 元';}
function monthlyTable(title,headers,items,empty,renderItem,scope,missingLink=null,remote=null){
 const panel=node('section',undefined,'panel monthly-table'),results=node('div');
 panel.append(node('h2',title));
 if(!items.length&&!remote){panel.append(node('p',empty,'empty'));return panel;}
 const state=workbenchListState('monthly-'+scope+'-'+title);
 const filter=node('div',undefined,'list-filter'),label=node('label','搜索'+title);
 const search=node('input');search.type='search';search.placeholder='学生、课程、老师或来源编号';
 search.maxLength=120;search.value=state.query||'';label.append(search);
 const order=listOrder('排序',[['','默认顺序'],['date','业务日期从新到旧'],['amount','实收从高到低'],['name','学生姓名升序']],state,draw);
 const missing=missingLink?node('input'):null;
 if(missing){
  missing.type='checkbox';missing.checked=!!state.missing;
  const toggle=node('label',undefined,'check missing-receipt-filter');
  toggle.append(missing,node('span','只看未登记实收'));
  panel.append(toggle);
  missing.onchange=()=>{state.missing=missing.checked;state.page=0;draw();};
  missingLink.onclick=()=>{
   state.page=0;search.value=state.query='';state.missing=missing.checked=true;draw();
   missing.focus({preventScroll:true});panel.scrollIntoView({block:'start'});
  };
 }
 const clear=button('清除筛选',()=>{
  if(missing)state.missing=missing.checked=false;
  search.value=state.query=state.order=order.querySelector('select').value='';
  state.page=0;draw();search.focus();
 },'secondary');
 const summary=node('div',undefined,'list-summary'),count=node('span'),pager=node('nav',undefined,'list-pager');
 count.setAttribute('role','status');summary.append(count,pager);
 filter.append(label,order,clear);panel.append(filter,summary,results);
 const dateKey=item=>item.month_only?'':item.occurred_on||chinaDateKey(new Date(item.occurred_at*1000));
 let sequence=0,timer,controller;
 const route=workbenchRoute;
 async function draw(){
  clearTimeout(timer);
  const query=search.value.trim().toLowerCase();
  clear.disabled=!state.order&&!query&&!missing?.checked;
  if(remote){
   const request=++sequence;
   controller?.abort();
   controller=new AbortController();
   const params={month:scope,kind:remote.kind,page:(state.page||0)+1,order:state.order||'',query,missing:!!missing?.checked};
   const current=()=>request===sequence&&route===workbenchRoute&&panel.isConnected;
   pager.replaceChildren();results.replaceChildren();count.textContent='正在查询整月明细…';
   try{
    const cached=remote.initial&&!query&&!params.missing&&!params.order&&params.page===1;
    remote.initial=false;
    const data=cached?{page:1,items,total:remote.total}:
     await api('/v1/admin/reports/monthly/details',params,'POST',workbenchRole,workbenchCampus,controller.signal);
    if(!cached&&!current())return;
    state.page=data.page-1;
    count.textContent=(params.missing?'未登记实收 · ':'')+'共 '+data.total+' 笔'+(query||params.missing?' · 上方汇总仍为全月数据':'');
    listPager(data.total,state,pager,draw,title);
    renderRows(data.items);
   }catch(error){
    if(!current())return;
    count.textContent='查询失败，筛选条件已保留。';
    results.replaceChildren(node('p',error.message,'error'),button('重试查询',draw,'secondary'));
   }
   return;
  }
  const matches=items.filter(item=>(!missing?.checked||item.amount_cents==null)&&(!query||[item.student_name,item.class_name,item.course_name,item.recommended_teacher_name,
   item.trial_teacher_name,item.followup_teacher_name,item.actor_name,item.source_ref].some(s=>s?.toLowerCase().includes(query))));
  if(state.order==='amount')matches.sort((a,b)=>(b.amount_cents??-1)-(a.amount_cents??-1));
  if(state.order==='name')matches.sort((a,b)=>a.student_name.localeCompare(b.student_name,'zh-CN'));
  if(state.order==='date')matches.sort((a,b)=>dateKey(b).localeCompare(dateKey(a))||(b.occurred_at||0)-(a.occurred_at||0));
  count.textContent='显示 '+matches.length+' / '+items.length+' 笔'+(query||missing?.checked?' · 上方汇总仍为全月数据':'');
  renderRows(listPage(matches,state,pager,draw,title));
 }
 function renderRows(rows){
  if(!rows.length){results.replaceChildren(node('p','没有符合条件的记录，请清除筛选。','empty'));return;}
  const {table,body,scroll}=directoryTable(headers);
  table.setAttribute('aria-label',title);
  for(const item of rows){
   const row=node('tr');
   renderItem(item).forEach((value,i)=>{
    const cell=value instanceof Node?value:node('td',String(value));
    if(/实收|单价|课时/.test(headers[i]))cell.classList.add('list-number');
    row.append(cell);
   });
   body.append(row);
  }
  tableEssentials(table,headers.map((_,i)=>i).filter(i=>i>4),1);
  results.replaceChildren(scroll);
 }
 search.oninput=()=>{
  state.page=0;state.query=search.value;
  if(!remote){draw();return;}
  sequence++;controller?.abort();clearTimeout(timer);clear.disabled=false;
  count.textContent='正在筛选…';pager.replaceChildren();results.replaceChildren();
  timer=setTimeout(()=>{if(panel.isConnected&&route===workbenchRoute)draw();},250);
 };
 draw();return panel;
}
async function adminMonthlyReport(month,runId=null){
 const context=workbenchRoute,calendar=workbenchListState('monthly-current');
 month=month||calendar.month||chinaToday().slice(0,7);
 const request=calendar.pending=Symbol();
 const scope=runId||month;
 const detail=runId?await api('/v1/admin/report-runs/'+encodeURIComponent(runId)):null;
 const data=runId?detail.payload:await api('/v1/admin/reports/monthly?month='+encodeURIComponent(month)+'&compact=true');
 const history=hasStaffRole('campus_admin')?{items:[]}:await api('/v1/admin/report-runs?kind=monthly&period_start='+encodeURIComponent(month));
 if(context!==workbenchRoute||request!==calendar.pending)return;
 const selected=detail?.run||null;adminMonth=calendar.month=selected?.period_start||data?.month||month;adminIdentity();
 const heading=node('div',undefined,'runtime-summary'),copy=node('div');copy.append(node('h1','招新续费月报'+(selected?' · 版本 '+selected.version:'')),node('p',(data?data.month_start+' 至 '+data.month_end:adminMonth)+' · 按业务发生时间统计，不从课时余额反推。'));
 const actions=node('div',undefined,'toolbar');actions.append(workbenchHomeButton(),button('刷新',()=>adminMonthlyReport(adminMonth,selected?.id||null),'secondary'));heading.append(copy,actions);
 const filter=node('section',undefined,'panel teacher-filter'),form=node('form',undefined,'classroom-date'),label=node('label','查看月份'),date=node('input');date.type='month';date.required=true;date.value=adminMonth;date.setAttribute('aria-label','查看月份');label.append(date);const submit=node('button','查看月报');submit.type='submit';form.append(label,submit);
 const navigation=node('nav',undefined,'weekly-navigation');navigation.setAttribute('aria-label','月份切换');const previous=button('上一月',()=>adminMonthlyReport(shiftMonth(adminMonth,-1)),'secondary'),current=button('回到本月',()=>adminMonthlyReport(chinaToday().slice(0,7)),'secondary'),next=button('下一月',()=>adminMonthlyReport(shiftMonth(adminMonth,1)),'secondary');previous.dataset.action='previous-month';current.dataset.action='current-month';next.dataset.action='next-month';navigation.append(previous,current,next);filter.append(form,navigation,node('p','招新人数按独立招新记录统计；续费人数按学生去重，续费笔数和课时按记录汇总。','weekly-note'));
 form.addEventListener('submit',async event=>{event.preventDefault();submit.disabled=true;try{await adminMonthlyReport(date.value);}catch(error){showError(error);}finally{submit.disabled=false;}});
 const versions=hasStaffRole('campus_admin')?node('div'):reportHistoryPanel('monthly',adminMonth,history.items,selected?.id||null,id=>adminMonthlyReport(adminMonth,id));
 if(selected&&!data){const failed=node('section',undefined,'panel report-failed');failed.append(node('h2','版本 '+selected.version+' 生成失败'),node('p','此版本没有可展示的报表内容。请在上方历史快照中重试，系统会生成一个新版本。','error'));$('main').replaceChildren(heading,filter,versions,failed);return;}
 const overall=data.overall,receipts=data.receipts,metrics=node('section',undefined,'panel monthly-metrics');
 const renewalHours=overall.renewal_events&&receipts?.unrecorded_renewal_units===overall.renewal_events?'—':lessonHours(overall.renewal_units);
 metrics.append(monthlyMetric('招新人数',overall.new_students,'人'),monthlyMetric('续费人数',overall.renewal_students,'人（去重）'),
  monthlyMetric('续费笔数',overall.renewal_events,'笔'),monthlyMetric('续费课时',renewalHours,'课时'));
 const missingCount=receipts?.unrecorded_enrollment_amounts||0;
 const visibleMissing=selected?data.enrollments.filter(row=>row.amount_cents==null).length:missingCount;
 const missingLink=visibleMissing?node('button','查看 '+visibleMissing+' 笔未登记实收','secondary missing-receipt-link'):null;
 if(receipts){
  const enrollmentAmount=overall.new_students&&receipts.unrecorded_enrollment_amounts===overall.new_students?
   '—':(receipts.enrollment_amount_cents/100).toFixed(2);
  const enrollmentMetric=monthlyMetric('招新实收',enrollmentAmount,'元');
  if(missingLink){missingLink.type='button';enrollmentMetric.append(missingLink);}
  metrics.append(enrollmentMetric);
 }
 metrics.append(monthlyMetric('续费实收',(overall.renewal_amount_cents/100).toFixed(2),'元'));
 if(receipts)metrics.append(monthlyMetric(missingCount?'已知实收合计':'实收合计',
  ((receipts.enrollment_amount_cents+overall.renewal_amount_cents)/100).toFixed(2),'元'));
 const source=selected?'历史快照 · 版本 '+selected.version+' · 生成于 '+reportTime(selected.created_at)+'，此后业务变化不会改写此页。':'当前实时统计 · 查询于 '+reportTime(data.generated_at)+'。';
 const missing=receipts?[
  receipts.unrecorded_enrollment_amounts?receipts.unrecorded_enrollment_amounts+' 笔招新未登记金额':'',
  receipts.unrecorded_renewal_units?receipts.unrecorded_renewal_units+' 笔续费未记录课时':'',
 ].filter(Boolean).join('，'):'';
 const note=node('p',source+(data.final_period?' 自然月已结束。':' 本月仍在统计中。')+
  (receipts?' 汇总包含线上登记与历史补录。':'')+(missing?' '+missing+'；金额和课时按已登记数值汇总。':'')+
  (data.details_truncated?(selected?' 历史快照仅保留前 1000 条明细，筛选限已保存的记录。':' 明细每页 20 笔，搜索和筛选覆盖整月。'):''),'weekly-note');
 const remote=(kind,total,items)=>!selected&&total>items.length?{kind,total,initial:true}:null;
 function missingPayment(item){
  const cell=node('td');cell.append(button('补录实收',()=>fillEnrollmentPayment(item,()=>adminMonthlyReport(adminMonth)),'secondary'));return cell;
 }
 const enrollments=monthlyTable('招新明细',['业务时间','学生','入班班级 / 课程','期初课时','招新实收','收款日期','推荐教师','体验课教师','来源编号','经办人'],
  data.enrollments,'本月没有招新记录',item=>[monthlyRegistrationTime(item,adminMonth),monthlyRegistrationStudent(item,'enrollment',!runId),
   item.class_name||'—',registrationHours(item.opening_units,item.gifted_units),item.amount_cents==null&&!item.historical&&!runId&&hasStaffRole('campus_admin')?missingPayment(item):monthlyReceipt(item.amount_cents),item.paid_on||'未记录',item.recommended_teacher_name||'—',item.trial_teacher_name||'—',
   item.source_ref||'—',item.actor_name||'—'],scope,missingLink,remote('enrollment',overall.new_students,data.enrollments));
 const renewals=monthlyTable('续费明细',['业务时间','学生','课程','续费课时','实收金额','收款日期','成交单价','跟进老师','原因','来源编号','经办人'],
  data.renewals,'本月没有续费记录',item=>{
   const units=node('td',undefined,'monthly-units');
   units.append(node('span',registrationHours(item.units_added,item.gifted_units)));
   return [monthlyRegistrationTime(item,adminMonth),monthlyRegistrationStudent(item,'renewal',!runId),item.course_name||'—',units,
    monthlyReceipt(item.amount_cents),item.paid_on||'未记录',item.unit_price_cents==null?'—':monthlyReceipt(item.unit_price_cents)+' / 课时',
    item.followup_teacher_name||'—',item.reason||'—',item.source_ref||'—',item.actor_name||'—'];
  },scope,null,remote('renewal',overall.renewal_events,data.renewals));
 const refunds=data.refunds||[],posted=sumPostedRefunds(refunds);
 if(posted)metrics.append(monthlyMetric('本月已冲退款',(posted/100).toFixed(2),'元'),
  monthlyMetric('已知净实收',((overall.renewal_amount_cents+(receipts?.enrollment_amount_cents||0)-posted)/100).toFixed(2),'元'));
 $('main').replaceChildren(heading,filter,versions,metrics,note,
  ...refundSections(refunds,runId?null:()=>adminMonthlyReport(adminMonth)),enrollments,renewals);
}

function sumPostedRefunds(rows){
 return rows.reduce((sum,row)=>sum+(row.status==='posted'?row.amount_cents:0),0);
}
async function requestReceiptRefund(kind,id){
 const url='/v1/refunds/'+kind+'/'+encodeURIComponent(id),session=identity;
 const data=await api(url);
 if(identity!==session)return;
 const content=directoryDialog('申请退款 · '+data.name),form=node('form',undefined,'directory-form');
 content.append(node('p',data.month+' · '+data.course+' · 原单 '+data.source_ref),
  node('p','原实收 '+monthlyReceipt(data.amount_cents)+'，剩余可退 '+monthlyReceipt(data.money_left)+'。'),
  node('p','该单剩余购买 '+teacherLessonHours(data.paid_left)+'，赠送 '+teacherLessonHours(data.gift_left)+'。可回收上限还受历史最低余额限制。','hint'));
 if(!data.money_left){content.append(node('p','该单已全部退完。'));$('device-dialog').showModal();return;}
 const money=field(form,'拟退款金额（元）','number');
 money.min='0.01';money.max=String(data.money_left/100);money.step='0.01';
 const paid=field(form,'收回购买课时','number'),gift=field(form,'收回赠送课时','number');
 hourInput(paid,0,data.paid_left);hourInput(gift,0,data.gift_left);
 paid.value=gift.value='0';
 const reason=scheduleReason(form,'退款原因','请注明已核对的原单及退款原因');
 const preview=node('p',undefined,'hint');preview.setAttribute('role','status');
 const submit=node('button','提交绩效复核');submit.type='submit';
 function update(){
  const total=lessonUnits(paid.value)+lessonUnits(gift.value);
  const limit=Math.min(data.recoverable,data.paid_left+data.gift_left);
  paid.setCustomValidity(total>limit?'最多收回 '+teacherLessonHours(limit):'');
  preview.textContent=Number.isSafeInteger(total)?'余额 '+teacherLessonHours(data.units)+' → '+teacherLessonHours(data.units-total)+
    ' · 原单奖励 '+(data.bonus==null?'待核对':monthlyReceipt(data.bonus))+(data.published?' · 工资已发布，请单独核对补差':''):'请核对课时';
 }
 form.append(preview,node('p','提交不转账、不扣课、不退班。绩效通过后，完成实际退款并凭退款单号冲账。','hint'),submit);
 form.addEventListener('input',update);update();attachFormIssues(form);
 content.append(form);$('device-dialog').showModal();
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(submit.disabled)return;submit.disabled=true;
  try{
   await api(url,{source_ref:data.source_ref,balance_revision:data.revision,amount_cents:Math.round(money.valueAsNumber*100),
      purchased_units:lessonUnits(paid.value),gifted_units:lessonUnits(gift.value),reason:reason.value.trim()});
   $('device-dialog').close();await adminMonthlyReport(adminMonth);notify('退款申请已提交');
  }catch(error){showError(error);}finally{submit.disabled=false;}
 });
}
function refundSections(rows,refresh){
 if(!rows?.length)return [];
 const panel=node('section',undefined,'panel workbench-panel');
 panel.append(node('h2','退款核对'),node('p','待处理申请跨月显示。已冲账金额按冲账月份从净实收扣除，原单和原实收保持不变。','hint'));
 const reviewer=hasStaffRole('performance_reviewer'),campus=hasStaffRole('campus_admin');
 for(const row of rows){
  const detail=node('details',undefined,'item');
  const state={pending:'待复核',approved:'已通过 · 待退款冲账',rejected:'已退回',posted:'已退款并冲账'}[row.status];
  detail.append(node('summary',[row.campus_name,row.student_name,monthlyReceipt(row.amount_cents),state].join(' · ')),
   node('p',row.original_month+' · '+(row.kind==='renewal'?'续费':'纳新')+' · '+row.course+' · '+row.source_ref),
   node('p','原实收 '+monthlyReceipt(row.original_cents)+' · 收回购买 '+teacherLessonHours(row.purchased_units)+
    ' · 收回赠送 '+teacherLessonHours(row.gifted_units)),
   node('p','申请时余额 '+teacherLessonHours(Number(row.balance_before))+' → '+teacherLessonHours(Number(row.balance_before)-row.purchased_units-row.gifted_units)),
   node('p','申请人 '+row.requester+' · '+row.reason),
   node('p','原单奖励 '+(row.original_bonus==null?'待核对':monthlyReceipt(row.original_bonus))+'，请核对工资调整。'+(row.published==='true'?'该月工资已发布。':''),'hint'));
  if(row.review_note)detail.append(node('p','复核说明 · '+row.review_note));
  if(row.proof)detail.append(node('p','退款凭证 '+row.proof+' · '+monthlyTime(row.posted_at)));
  const post=campus&&row.status==='approved';
  if(refresh&&(post||reviewer&&['pending','approved'].includes(row.status))){
   const form=node('form',undefined,'directory-form');
   const note=scheduleReason(form,post?'实际退款凭证号':'复核说明',post?'确认已在线下退款后填写':'请说明课时及奖励核对结果');
   const actions=node('div',undefined,'toolbar');
   function add(action,label){
    const button=node('button',label,action==='rejected'?'secondary':'');button.type='submit';button.value=action;actions.append(button);
   }
   if(post){
    form.append(node('p','冲账后立即回收课时。此操作不向家长转账，也不会删除班级或解绑家长。','hint'));
    const label=node('label',undefined,'check'),confirmed=node('input');confirmed.type='checkbox';confirmed.required=true;
    label.append(confirmed,node('span','我已核对实际退款及凭证'));form.append(label);add('posted','确认退款并冲账');
   }else{
    if(row.status==='pending')add('approved','通过复核');
    add('rejected','退回申请');
   }
   form.append(actions);
   form.addEventListener('submit',async event=>{
    event.preventDefault();if(!event.submitter||form.ariaBusy==='true')return;
    form.ariaBusy='true';const buttons=[...actions.children];buttons.forEach(b=>b.disabled=true);
    try{
     await api('/v1/refunds/'+encodeURIComponent(row.id),{action:event.submitter.value,note:note.value.trim()},'PUT');
     await refresh();
    }catch(error){showError(error);}finally{form.ariaBusy='false';buttons.forEach(b=>b.disabled=false);}
   });
   detail.append(form);
  }
  panel.append(detail);
 }
 return [panel];
}
