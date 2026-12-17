'use strict';
const FaceEngine=(()=>{
 const MODEL='sface-int8bq-v1';
 // Change this cache name when either of the two public binaries changes.
 const BINARY_CACHE='future-school-face-binaries-ec8580a-487a139';
 let librariesPromise=null,modelsPromise=null,sessionPromise=null,stream=null,cameraAttempt=0,cameraOwner=null;
 const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 function script(src){return new Promise((resolve,reject)=>{const element=document.createElement('script');element.src=src;element.async=true;element.onload=resolve;element.onerror=()=>{element.remove();reject(new Error('人脸组件加载失败，请检查网络后重试'));};document.head.appendChild(element);});}
 function libraries(){if(!librariesPromise)librariesPromise=Promise.all([typeof faceapi==='undefined'?script('/face-runtime/face-api.min.js'):Promise.resolve(),typeof ort==='undefined'?script('/face-runtime/ort.wasm.min.js'):Promise.resolve()]).catch(error=>{librariesPromise=null;throw error;});return librariesPromise;}
 function average(points,indexes){const result=indexes.reduce((sum,index)=>({x:sum.x+points[index].x,y:sum.y+points[index].y}),{x:0,y:0});return{x:result.x/indexes.length,y:result.y/indexes.length};}
 function landmarks(result){const points=result?.landmarks?.positions;if(!Array.isArray(points)||points.length<55)return null;const eyes=[average(points,[36,37,38,39,40,41]),average(points,[42,43,44,45,46,47])].sort((a,b)=>a.x-b.x),mouths=[points[48],points[54]].map(point=>({x:point.x,y:point.y})).sort((a,b)=>a.x-b.x);return[eyes[0],eyes[1],{x:points[30].x,y:points[30].y},mouths[0],mouths[1]];}
 function transform(source){const target=[{x:38.2946,y:51.6963},{x:73.5318,y:51.5014},{x:56.0252,y:71.7366},{x:41.5493,y:92.3655},{x:70.7299,y:92.2041}],sourceMean=source.reduce((sum,p)=>({x:sum.x+p.x/5,y:sum.y+p.y/5}),{x:0,y:0}),targetMean=target.reduce((sum,p)=>({x:sum.x+p.x/5,y:sum.y+p.y/5}),{x:0,y:0});let denominator=0,numeratorA=0,numeratorB=0;source.forEach((point,index)=>{const sx=point.x-sourceMean.x,sy=point.y-sourceMean.y,dx=target[index].x-targetMean.x,dy=target[index].y-targetMean.y;denominator+=sx*sx+sy*sy;numeratorA+=sx*dx+sy*dy;numeratorB+=sx*dy-sy*dx;});if(!denominator)return null;const a=numeratorA/denominator,b=numeratorB/denominator;return{a,b,tx:targetMean.x-a*sourceMean.x+b*sourceMean.y,ty:targetMean.y-b*sourceMean.x-a*sourceMean.y};}
 function aligned(input,result){const points=landmarks(result),matrix=points&&transform(points);if(!matrix)throw new Error('无法定位完整五官，请正对镜头');const canvas=document.createElement('canvas');canvas.width=112;canvas.height=112;const context=canvas.getContext('2d',{willReadFrequently:true});context.imageSmoothingEnabled=true;context.imageSmoothingQuality='high';context.setTransform(matrix.a,matrix.b,-matrix.b,matrix.a,matrix.tx,matrix.ty);context.drawImage(input,0,0);context.setTransform(1,0,0,1,0,0);return canvas;}
 function tensor(canvas){const rgba=canvas.getContext('2d',{willReadFrequently:true}).getImageData(0,0,112,112).data,plane=112*112,data=new Float32Array(plane*3);for(let pixel=0;pixel<plane;pixel++){data[pixel]=rgba[pixel*4];data[plane+pixel]=rgba[pixel*4+1];data[plane*2+pixel]=rgba[pixel*4+2];}return new ort.Tensor('float32',data,[1,3,112,112]);}
 function normalize(values){const vector=Array.from(values,Number),norm=Math.sqrt(vector.reduce((sum,value)=>sum+value*value,0));if(!norm||!Number.isFinite(norm))throw new Error('人脸特征生成失败');return vector.map(value=>value/norm);}
 async function binary(path){
  const request=new Request(path,{credentials:'omit'});
  let cache;
  try{
   cache=await globalThis.caches?.open(BINARY_CACHE);
   const saved=await cache?.match(request);
   if(saved)return new Uint8Array(await saved.arrayBuffer());
  }catch(_){}
  const response=await fetch(request);
  if(!response.ok)throw new Error('人脸模型下载失败，请检查网络后重试');
  if(cache)cache.put(request,response.clone()).catch(()=>{});
  return new Uint8Array(await response.arrayBuffer());
 }
 function model(){
  if(!sessionPromise)sessionPromise=Promise.all([
   libraries(),binary('/face-runtime/ort-wasm-simd-threaded.wasm'),binary('/face-models/sface_int8bq.onnx')
  ]).then(([,wasm,embedding])=>{
   ort.env.wasm.numThreads=1;
   ort.env.wasm.simd=true;
   ort.env.wasm.wasmPaths={mjs:'/face-runtime/ort-wasm-simd-threaded.mjs',wasm:'/face-runtime/ort-wasm-simd-threaded.wasm'};
   ort.env.wasm.wasmBinary=wasm;
   return ort.InferenceSession.create(embedding,{executionProviders:['wasm'],graphOptimizationLevel:'all',executionMode:'sequential'});
  }).catch(error=>{sessionPromise=null;throw error;});
  return sessionPromise;
 }
 async function prepare(){
  if(!modelsPromise)modelsPromise=Promise.all([
   libraries().then(()=>Promise.all([
    faceapi.nets.tinyFaceDetector.loadFromUri('/face-models'),
    faceapi.nets.faceLandmark68TinyNet.loadFromUri('/face-models')
   ])),
   model()
  ]).catch(error=>{modelsPromise=null;throw error;});
  await modelsPromise;
 }
 async function descriptor(input,onAligned){await prepare();const results=await faceapi.detectAllFaces(input,new faceapi.TinyFaceDetectorOptions({inputSize:224,scoreThreshold:.65})).withFaceLandmarks(true);if(results.length!==1)return null;const result=results[0],box=result.detection.box,width=Number(input.videoWidth||input.naturalWidth||input.width||0);if(result.detection.score<.72||!width||box.width<width*.2||box.width>width*.9)throw new Error('请靠近镜头，保持光线充足并确保只有一人入镜');const session=await model(),face=aligned(input,result),outputs=await session.run({data:tensor(face)}),feature=outputs.fc1||outputs[session.outputNames[0]];onAligned?.(face);return normalize(feature.data);}
 function portraitPng(face){
  const canvas=document.createElement('canvas');canvas.width=canvas.height=64;
  const context=canvas.getContext('2d',{alpha:false});
  context.drawImage(face,0,0,64,64);
  const encoded=canvas.toDataURL('image/png').slice('data:image/png;base64,'.length);
  return encoded.length<=24000?encoded:undefined;
 }
 async function open(video,facingMode='user'){
  stop();
  cameraOwner=video;
  video.srcObject=null;
  const attempt=cameraAttempt;
  if(!window.isSecureContext)throw new Error('摄像头需要 HTTPS 安全连接或本机验收环境');
  if(!navigator.mediaDevices?.getUserMedia)throw new Error('当前浏览器不支持摄像头，请使用新版 Chrome 或 Edge');
  const rear=facingMode==='environment';
  let requested;
  try{
   requested=await navigator.mediaDevices.getUserMedia({
    video:{facingMode:rear?{exact:'environment'}:{ideal:'user'},width:{ideal:640},height:{ideal:480}},audio:false
   });
  }catch(error){
   if(['NotAllowedError','SecurityError'].includes(error.name)){
    const agent=navigator.userAgent;
    const help=/MicroMessenger/i.test(agent)?'请在系统设置中允许微信使用相机，再从微信重新打开页面。':
     /iPhone|iPad/i.test(agent)&&/Safari/i.test(agent)&&!/CriOS|EdgiOS/i.test(agent)?
      '请在 Safari 的网站设置中允许使用相机，再重新打开页面。':
      '请在地址栏的网站权限中允许使用摄像头，并检查系统相机权限。';
    throw Object.assign(new Error('摄像头权限未开启。'+help),{permissionDenied:true});
   }
   if(error.name==='NotReadableError')throw new Error('无法使用摄像头，请关闭其他正在使用相机的应用后重试。');
   if(rear&&['OverconstrainedError','NotFoundError'].includes(error.name))throw new Error('未找到可用的后置摄像头，请使用前置摄像头');
   if(error.name==='NotFoundError')throw new Error('未检测到可用镜头，请检查相机或尝试另一台设备。');
   throw error;
  }
  if(attempt!==cameraAttempt||!video.isConnected||document.hidden){
   requested.getTracks().forEach(track=>track.stop());
   throw new Error('摄像头操作已取消');
  }
  stream=requested;
  video.dataset.facingMode=requested.getVideoTracks()[0]?.getSettings?.()?.facingMode||facingMode;
  video.srcObject=requested;
  try{await video.play();}catch(error){stop(video);throw error;}
  if(attempt!==cameraAttempt)throw new Error('摄像头操作已取消');
  return requested;
 }
 function stop(video){
  if(!video||cameraOwner===video){
   cameraAttempt++;
   if(stream)stream.getTracks().forEach(track=>track.stop());
   if(cameraOwner)cameraOwner.srcObject=null;
   cameraOwner=null;
   stream=null;
  }
  if(video)video.srcObject=null;
 }
 async function capture(video,progress,onPortrait){
  const attempt=cameraAttempt;
  function checkCamera(){
   if(attempt!==cameraAttempt||cameraOwner!==video||!video.isConnected||document.hidden||
      !stream||stream.getVideoTracks()[0]?.readyState==='ended')throw new Error('相机已关闭，请重新打开');
  }
  checkCamera();
  if(!video.videoWidth||video.readyState<2)throw new Error('摄像头尚未准备好，请稍候');
  const frames=[];
  for(let index=0;index<3;index++){
   progress?.('正在采集稳定人脸 '+(index+1)+'/3');
   if(index)await wait(350);
   checkCamera();
   const frame=await descriptor(video,onPortrait&&index===1?face=>{
    try{onPortrait(portraitPng(face));}catch(_){/* Attendance can continue without a thumbnail. */}
   }:undefined);
   checkCamera();
   if(!frame)throw new Error('画面中必须只有一张清晰人脸');
   frames.push(frame);
  }
  return frames;
 }
 return{MODEL,prepare,open,stop,capture,descriptor};
})();
