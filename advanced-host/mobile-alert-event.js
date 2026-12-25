/* One transient event overlay; owns only its entities, never persists or mutates alerts. */
function mobileAlertEvent(widget, container, send, readRows, readEventBar) {
  const chart = widget.activeChart();
  let generation = 0, entities = [], stopped = false, active, ownChange = false;
  let tail = Promise.resolve(), restoreView, periodTimer;
  let markersVisible=true, markerEvent;
  function setMarkersVisible(visible) {
    markersVisible=visible;
    for(const id of entities)chart.getShapeById(id).setProperties({visible},false);
  }
  const documents = new Set();
  const view = () => ({...identity(), range:chart.getVisibleRange()});
  const identity = () => ({ symbol: chart.symbolExt?.()?.ticker || chart.symbol(), resolution: chart.resolution() });
  function removeMarkers() {
    for (const id of entities) { try { chart.removeEntity(id); } catch {} }
    entities = [];
  }
  function clear(restore = true) {
    clearTimeout(periodTimer);
    if (restore && active?.locating) restoreView = view();
    generation++; active = undefined;
    removeMarkers();
  }
  const changed = () => {
    if (ownChange || !active) return;
    const selected=identity(), target=active;
    if (!MWSeries.same(selected.symbol,target.symbol)) {
      clear();send({type:'mobile-event-location',...target,status:'changed',reason:'已切换品种，可重新定位触发记录'});
    } else if(selected.resolution!==target.resolution) {
      // A period switch changes the projection, never the event evidence.
      clearTimeout(periodTimer);
      // The native interval event precedes replacement of its series model.
      // Defer until its handler completes before reading ranges/dataReady.
      periodTimer=setTimeout(()=>{
        if(active===target && identity().resolution===selected.resolution)
          void locate({...target.target,viewResolution:selected.resolution});
      },0);
    }
  };
  chart.onSymbolChanged().subscribe(null,changed); chart.onIntervalChanged().subscribe(null,changed);
  const gesture=()=>{if(active?.locating){const target=active;clear();send({type:'mobile-event-location',...target,status:'changed',reason:'定位已取消，可重新定位'});}};
  const gestureEnd=()=>{if(restoreView)restoreView=view();};
  function bind(root) {
    if (!root || documents.has(root)) return;
    documents.add(root); root.addEventListener('pointerdown',gesture,true);root.addEventListener('pointerup',gestureEnd,true);
    for(const frame of root.querySelectorAll('iframe')) {try{bind(frame.contentDocument);}catch{}}
  }
  bind(container);
  const frames=setInterval(()=>{for(const frame of container.querySelectorAll('iframe'))try{bind(frame.contentDocument);}catch{}},500);
  function enqueue(operation) {
    tail=tail.catch(()=>{}).then(operation);
    return tail;
  }
  async function restoreCancelled() {
    if(stopped || active || !restoreView)return;
    const target=restoreView;restoreView=undefined;ownChange=true;
    try {
      if(!MWSeries.same(identity().symbol,target.symbol))await chart.setSymbol(target.symbol);
      if(chart.resolution()!==target.resolution)await chart.setResolution(target.resolution);
      if(target.range)await chart.setVisibleRange(target.range,{rejectByTimeout:20000});
    }finally{ownChange=false;}
  }
  async function locate(target) {
    if(markerEvent!==target.eventId){markersVisible=true;markerEvent=target.eventId;}
    clear(false); restoreView=undefined; const version = generation;
    const initialView=view();
    const resolution=target.viewResolution || target.resolution;
    const projected=resolution!==target.resolution;
    const lookup=projected ? {...target,bar:undefined,anchorMs:target.bar ? target.bar.end-1 : target.anchorMs} : target;
    active = {token:target.token,eventId:target.eventId,symbol:target.symbol,resolution,locating:true,target};
    send({type:'mobile-event-location',token:target.token,eventId:target.eventId,resolution,status:'locating'});
    const current = () => !stopped && generation === version;
    const check = () => { if (!current()) throw Error('cancelled'); };
    let timer;
    const timeout = new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('定位超时，请重试')),25000);});
    const waitReady=()=>new Promise((resolve,reject)=>{
      const until=Date.now()+15000;
      const poll=setInterval(()=>{if(!current()||Date.now()>=until){clearInterval(poll);reject(Error(current()?'历史数据未就绪，请重试':'cancelled'));}},100);
      try{chart.dataReady(()=>{clearInterval(poll);resolve();});}catch(error){clearInterval(poll);reject(error);}
    });
    const task = async () => {
      check(); ownChange=true;
      try {
        if (!MWSeries.same(identity().symbol,target.symbol)) {
          const ok=await chart.setSymbol(target.symbol); check();
          if(ok===false)throw Error('行情身份无法加载');
        }
        if(chart.resolution()!==resolution) { await chart.setResolution(resolution); check(); }
      } finally {ownChange=false;}
      if(!MWSeries.same(identity().symbol,target.symbol)||chart.resolution()!==resolution)throw Error('图表已切换');
      await waitReady(); check();
      const widths={'1':60,'5':300,'15':900,'30':1800,'60':3600,'240':14400,'1D':86400,'1W':604800,'1M':2678400};
      let anchor=(readEventBar?.(chart,lookup)?.time ?? lookup.anchorMs/1000);
      const width=!projected && target.bar ? (target.bar.end-target.bar.start)/1000 : widths[resolution];
      const includesAnchor=()=>{const value=chart.getVisibleRange();return value && value.from<=anchor && value.to>=anchor;};
      const finish = target.trade ? target.trade.endMs / 1000 : anchor;
      if(target.trade && (finish < anchor || finish-anchor > width*1000))throw Error('开平时间范围过长或无效，无法在当前周期定位');
      const tradeRange=()=>{
        const padding=Math.max(12*width,(finish-anchor)*0.12);
        return {from:anchor-padding,to:finish+padding};
      };
      if(!includesAnchor() || target.trade && (chart.getVisibleRange()?.to ?? 0) < finish) {
        // Keep a loaded bar on the right while requesting an older point. A
        // range wholly before loaded data is clipped by the native widget and
        // can resolve before it has requested the target history.
        const last=(readRows(chart) || []).at(-1)?.[0];
        const desired=target.trade ? tradeRange() : {from:anchor-60*width,to:anchor+width*20};
        // Bridge to already loaded data first; a wholly older range can be
        // clipped before the native datafeed has requested either trade end.
        if((target.trade || projected) && last != null && last>desired.to)desired.to=last+width*3;
        try {await chart.setVisibleRange(desired,{rejectByTimeout:18000});}
        catch(error){if(!includesAnchor())throw error;}
        check();
      }
      await waitReady(); check();
      // dataReady can belong to the prior visible range while the native
      // widget is still appending older bars requested by setVisibleRange.
      // Do not narrow that request until the exact accepted bar is present.
      let matched, exitMatched;
      const until=Date.now()+15000;
      while(current() && Date.now()<until) {
        matched=readEventBar?.(chart,lookup);
        exitMatched=target.trade ? readEventBar?.(chart,{...lookup,bar:undefined,anchorMs:target.trade.endMs}) : undefined;
        const rows=readRows(chart) || [];
        if(matched && rows.some(row=>row[0]===matched.time) && (!target.trade || exitMatched && rows.some(row=>row[0]===exitMatched.time)))break;
        await new Promise(resolve=>setTimeout(resolve,100));
      }
      check();
      if(!matched || !(readRows(chart) || []).some(row=>row[0]===matched.time))throw Error('该时段没有可核实的历史 K 线');
      if(target.trade && (!exitMatched || !(readRows(chart) || []).some(row=>row[0]===exitMatched.time)))throw Error('出场时段没有可核实的历史 K 线');
      anchor=matched.time;
      const range=chart.getVisibleRange();
      if(target.trade || !range || anchor<range.from || anchor>range.to || projected && range.to-range.from>width*100) {
        await chart.setVisibleRange(target.trade ? tradeRange() : {from:anchor-width*40,to:anchor+width*20},{rejectByTimeout:20000});check();
        await waitReady();check();
      }
      const actual=chart.getVisibleRange(), rows=readRows(chart) || [];
      if(!MWSeries.same(identity().symbol,target.symbol)||chart.resolution()!==resolution)throw Error('图表已切换');
      if(!actual || anchor<actual.from || anchor>actual.to)throw Error('目标时间不在可见范围');
      if(target.trade && (exitMatched.time<actual.from || exitMatched.time>actual.to))throw Error('出场时间不在可见范围');
      const row=matched && rows.find(r=>r[0]===matched.time);
      if(!row)throw Error('该时段没有可核实的历史 K 线');
      const options={lock:true,disableSelection:true,disableSave:true,disableUndo:true,showInObjectsTree:false};
      const created=[];
      const add = async (point, value) => { const id=await chart.createShape(point,{...options,...value}); if(!current()){if(id)try{chart.removeEntity(id);}catch{};throw Error('cancelled');} if(id){entities.push(id);created.push({id,point});chart.getShapeById(id).setProperties({visible:markersVisible},false);} };
      if(target.trade) {
        const rows=readRows(chart)||[];
        const opened=rows.find(row=>row[0]===matched.time),closed=rows.find(row=>row[0]===exitMatched.time);
        if(!opened||!closed)throw Error('历史行情中找不到对应成交时段');
        // Prices already appear in the compact summary. Keep their guides
        // quiet: same-price exits otherwise stack several labels on a phone.
        await add({time:opened[0],price:Number(target.price)},{shape:'vertical_line',text:'',overrides:{linecolor:'#18794e',linestyle:2,linewidth:1,showLabel:false,showTime:false}});
        await add({time:opened[0],price:Number(target.price)},{shape:'horizontal_line',text:'',overrides:{linecolor:'#18794e',linestyle:2,linewidth:1,showLabel:false}});
        await add({time:closed[0],price:Number(target.trade.exit)},{shape:'vertical_line',text:'',overrides:{linecolor:'#b42318',linestyle:2,linewidth:1,showLabel:false,showTime:false}});
        await add({time:closed[0],price:Number(target.trade.exit)},{shape:'horizontal_line',text:'',overrides:{linecolor:'#b42318',linestyle:2,linewidth:1,showLabel:false}});
        const stop=Number(target.trade.sl);
        if(stop>0)await add({time:opened[0],price:stop},{shape:'horizontal_line',text:'止损',overrides:{linecolor:'#b54708',textcolor:'#b54708',linestyle:1,linewidth:1,showLabel:true}});
      } else {
        await add({time:row[0]},{shape:'vertical_line',text:projected?'触发位置':target.anchorKind==='evidence-bar'?'判定柱':target.anchorKind==='intrabar-time'?'触发时点':'判定柱待核实',overrides:{linecolor:'#7189ad',linestyle:2,linewidth:1,showLabel:true}});
        const price=Number(target.threshold);
        if(target.leftKind==='price' && Number.isFinite(price))await add({time:row[0],price},{shape:'horizontal_line',text:'当时阈值',overrides:{linecolor:'#7189ad',linestyle:2,linewidth:1,showLabel:true}});
      }
        // The native first drawing can retain the pre-load logical index as
        // older bars are inserted. Re-anchor against the accepted candle
        // times after the drawing batch has finished, rather than reporting
        // success with an entry line outside the requested range.
        await new Promise(resolve=>setTimeout(resolve,0));check();
        for(const {id,point} of created){
          const shape=chart.getShapeById(id);
          if(shape.getPoints()[0]?.time!==point.time)shape.setPoints([{...shape.getPoints()[0],...point}]);
        }
      check();active.locating=false;
      send({type:'mobile-event-location',token:target.token,eventId:target.eventId,...identity(),status:'located',reason:matched?.versionChanged?'行情版本已更新，显示当前历史；条件取自触发记录':target.anchorKind==='approximate-time'?'判定柱待核实':undefined});
    };
    const work=enqueue(async()=>{
      try {
        try { await task(); }
        catch(error) {
          // The private chart applies queued native range and drawing updates
          // after dataReady. Retry once if that model was temporarily absent.
          if(!target.trade || error?.message!=='Value is null')throw error;
          check();removeMarkers();
          await new Promise(resolve=>setTimeout(resolve,100));check();
          await task();
        }
      } finally {await restoreCancelled();}
    });
    try {await Promise.race([work,timeout]);}
    catch(error) {if(current()){clear();restoreView=initialView;void enqueue(restoreCancelled).catch(()=>{});send({type:'mobile-event-location',token:target.token,eventId:target.eventId,...identity(),status:'error',reason:String(error.message||error)});}}
    finally {clearTimeout(timer);}
  }
  return {locate,clear,setMarkersVisible,latest(){clear(false);restoreView=undefined;return enqueue(()=>{if(!stopped)chart.getTimeScale().setRightOffset(5);});},dispose(){stopped=true;clear(false);clearInterval(frames);chart.onSymbolChanged().unsubscribe(null,changed);chart.onIntervalChanged().unsubscribe(null,changed);for(const root of documents){root.removeEventListener('pointerdown',gesture,true);root.removeEventListener('pointerup',gestureEnd,true);}documents.clear();}};
}
