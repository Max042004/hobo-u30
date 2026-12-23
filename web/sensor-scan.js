'use strict';
// Wait for the requested USB pass. A scheduled read can finish before the scan starts.
(()=>{
 const button=$('refresh'),dialog=$('scan-dialog'),key=$('scan-key');
 let scan=null,confirmSerial=null;
 const result=message=>notice('scan-result',message);

 window.renderScan=(state,s,busy)=>{
  const refresh=state.refresh;
  $('scan-channels').textContent=s?local(`${s.sensors.length} 個感測通道`,`${s.sensors.length} sensor channels`):local('感測通道','Sensor channels');
  if(scan&&state.unreachable){
   scan=null;
   result(local('連線中斷，請恢復連線後再確認。','Connection lost. Check the sensors after reconnecting.'));
  }
  if(scan?.id&&!refresh?.pending&&refresh?.id!==scan.previous){
   const matched=refresh?.id===scan.id;
   const {keys,stopping}=scan;
   scan=null;
   if(!matched||!refresh?.success||!s){
    result(local('未完成偵測，請檢查連線後重試。','Scan incomplete. Check the connection and retry.'));
   }else if(!stopping&&[1,3,5].includes(s.status_code)){
    confirmSerial=s.serial;
    $('scan-explanation').textContent=local(`U30 ${s.serial} 需先停止機身記錄才能辨識新感測器。Pi 會繼續採集。日後恢復機身記錄需重新部署。`,`U30 ${s.serial} must stop onboard logging to detect new sensors. Pi collection continues. Restarting onboard logging requires redeployment.`);
    notice('scan-error',null);
    result(null);
    dialog.showModal();
   }else if(s.status_code!==0){
    result(local('無法確認新感測器，請再試一次。','Could not verify new sensors. Retry the scan.'));
   }else{
    const added=s.sensors.filter(c=>!keys.has(c.key)).map(c=>c.label||c.measurement);
    const total=local(`已偵測 ${s.sensors.length} 個通道`,`Detected ${s.sensors.length} channels`);
    result(added.length?total+local('，新增 ',' · Added ')+added.join(', '):total);
    studio.refresh();
   }
  }
  button.disabled=!!(busy||state.unreachable||refresh?.pending||scan);
 };

 async function start(stopping){
  const state=window.u30LastState;
  if(scan||!state)return;
  if(stopping&&(state.snapshot?.serial!==confirmSerial||!state.device_state_fresh)){
   notice('scan-error',local('裝置已變更或資訊已過期，請取消並重新偵測。','Device changed or status expired. Cancel and rescan.'));
   return;
  }
  scan={previous:state.refresh?.id,keys:new Set(state.snapshot?.sensors.map(c=>c.key)),stopping};
  button.disabled=true;
  $('scan-stop').disabled=true;
  result(local('偵測中…','Scanning…'));
  try{
   const request=await api('/api/refresh','POST',stopping?{serial:confirmSerial,confirmed:true,setup_key:key.value}:undefined);
   if(stopping)dialog.close();
   if(scan)scan.id=request.id;
   await tick();
  }catch(e){
   scan=null;
   button.disabled=false;
   result(null);
   notice(stopping?'scan-error':'scan-result',window.U30I18n.translate(e.message));
  }finally{
   key.value='';
   $('scan-stop').disabled=false;
  }
 }
 button.addEventListener('click',()=>start(false));
 $('scan-confirm').addEventListener('submit',event=>{event.preventDefault();start(true);});
 $('scan-cancel').addEventListener('click',()=>{key.value='';dialog.close();});
 dialog.addEventListener('close',()=>{key.value='';confirmSerial=null;});
})();
