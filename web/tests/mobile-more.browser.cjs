const { auditHeaderIcons } = require('./mobile-header-icons.helper.cjs');
// Built mobile settings with explicit API doubles; no Android-device claim.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const {chromium,expect}=require('@playwright/test');
const dist=path.resolve('dist'),out=process.env.MOBILE_MORE_OUTPUT||'/tmp/mw-mobile-more';
fs.mkdirSync(out,{recursive:true});
let timezone='Asia/Shanghai',failDisplay=false;
let logged=true,healthReads=0,failHealth=false,holdHealth=false,releaseHealth;
const fixtureBuild={source_sha:'b'.repeat(40),source_tag:null,dirty:false,built_at:'2026-12-06T00:00:00Z'};
let manifestBuild=JSON.parse(fs.readFileSync(path.join(dist,'build-info.json'),'utf8'));
let healthResult={build:fixtureBuild,market_runtime:[{role:'pricing',state:'stale',checked_at:Date.now()-600000,build:{...fixtureBuild,source_sha:'a'.repeat(40)}},{role:'realtime',state:'missing'}],version:'fixture-1',ntfy_configured:true,delivery_enabled:true,chart_alerts:{loop:{state:'idle'}}};
let sessionReads=0,failSessions=false,holdSessions=false,releaseSessions,cancelledSessions=0;
let sessionStatus='expiring';
const sessionFixture=()=>({checked_at:Date.now(),expiring_within_ms:86400000,unused_profiles:[],items:[{dataset_id:'fixture',identity:{source:'oanda',channel:'v20',environment:'practice',provider_symbol:'USD_CAD'},profile_revision:'fixture-week',reviewed_start:'2026-12-06T00:00:00Z',reviewed_end:'2026-12-13T00:00:00Z',status:sessionStatus,market_session:'closed'}]});
const streams=new Set(),errors=[],requests=[];
const record={id:'fixture-record',title:'行情数据连接恢复 · 长标题布局检查',message:'供应商已恢复连接，历史告警记录仍可查阅。',instrument:'EURUSD',severity:'info',occurred_at:Date.now(),handled_at:null};
const tradingAccount={id:'demo-usd',display_login:'123456',identity:{broker:'Fixture Broker',server:'Demo',login:'123456',environment:'demo',currency:'USD'}};
const tradingEvent={id:'event-1',kind:'command_unknown',observed_at:Date.now(),occurred_at:Date.now()-1000,plan_id:'plan-1',command_id:'command-1',payload:{reason:'平仓回执等待核对'}};
const server=http.createServer(async(req,res)=>{
 const url=new URL(req.url,'http://localhost');let raw='';for await(const c of req)raw+=c;
 const json=(v,status=200)=>{res.writeHead(status,{'Content-Type':'application/json'});res.end(JSON.stringify(v));};
 if(url.pathname==='/m/shell-manifest.json')return json({version:'fixture-shell',files:[],build:manifestBuild});
 if(url.pathname.startsWith('/api/'))requests.push({path:url.pathname,method:req.method});
 if(url.pathname==='/api/settings/mobile-display'){
  if(req.method==='POST'){
   if(failDisplay)return json({detail:'设置保存失败',retryable:false},400);
   timezone=JSON.parse(raw).timezone;
  }
  return json({timezone});
 }
 if(url.pathname==='/api/session')return logged?json({csrf:'test',subject:'admin'}):json({},401);
 if(url.pathname==='/api/logout'){logged=false;return json({ok:true});}
 if(url.pathname==='/api/market-data/live/session-config'){
  sessionReads++;res.on('close',()=>{if(!res.writableEnded)cancelledSessions++});
  if(holdSessions)await new Promise(resolve=>releaseSessions=resolve);
  if(res.destroyed)return;
  return failSessions?json({detail:'时段配置暂时不可用',retryable:false},500):json(sessionFixture());
 }
 if(url.pathname==='/api/health'){
  healthReads++;if(holdHealth)await new Promise(resolve=>releaseHealth=resolve);
  return failHealth?json({detail:'健康状态暂时不可用'},503):json(healthResult);
 }
 if(url.pathname==='/api/settings/notifications')return json({system_quiet_enabled:true,quiet_start:'23:00',quiet_end:'07:00',timezone:'Asia/Shanghai'});
 if(url.pathname==='/api/settings/notification-transport')return json({url:'https://ntfy.example',topic:'fixture-topic',enabled:true,token_configured:false,revision:0,last_test_id:'fixture-test'});
 if(url.pathname==='/api/notification-tests/fixture-test')return json({status:'server_accepted',outbox_status:'accepted',attempts:1,ack_at:null});
 if(url.pathname==='/api/advanced-charts/preferences')return json([]);
 if(url.pathname==='/api/notification-center/events')return json({events:url.searchParams.has('audience')?[record]:[],before:null});
 if(url.pathname.endsWith('/timeline'))return json({observations:[]});
 if(url.pathname==='/api/notification-center/snapshot')return json({events:[],cursor:'test'});
 if(url.pathname==='/api/trading/accounts')return json({items:[tradingAccount]});
 if(url.pathname==='/api/trading/events')return json({items:[tradingEvent],next_cursor:null});
 if(url.pathname==='/api/market-data/series/page')return json({items:[],next_offset:null});
 if(url.pathname==='/api/charts/stream/events'){
  streams.add(res);res.writeHead(200,{'Content-Type':'text/event-stream'});res.write('event: heartbeat\ndata: {}\n\n');req.on('close',()=>streams.delete(res));return;
 }
 if(url.pathname.startsWith('/api/charts/stream/'))return json({ok:true});
 if(url.pathname.startsWith('/api/'))return json({detail:'Unexpected fixture API '+url.pathname},404);
 let file=path.join(dist,decodeURIComponent(url.pathname));
 if(fs.existsSync(file)&&fs.statSync(file).isDirectory())file=path.join(file,'index.html');
 if(!fs.existsSync(file)&&url.pathname.startsWith('/m'))file=path.join(dist,'m/index.html');
 if(!file.startsWith(dist+path.sep)||!fs.existsSync(file)){res.writeHead(404);return res.end();}
 res.writeHead(200,{'Content-Type':{'.js':'application/javascript','.css':'text/css','.html':'text/html','.json':'application/json','.svg':'image/svg+xml'}[path.extname(file)]||'application/octet-stream'});res.end(fs.readFileSync(file));
});
(async()=>{
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined}),context=await browser.newContext({viewport:{width:375,height:812},isMobile:true,hasTouch:true,serviceWorkers:'block'}),page=await context.newPage();
 const proof={screenshots:[],layouts:[],errors,checks:[]};
 page.on('pageerror',e=>errors.push(e.message));
 await context.addInitScript(()=>{
  window.nativeActions=[];
  window.MWMobileHost={postMessage(raw){const data=JSON.parse(raw);window.nativeActions.push(data.action);if(data.action==='hello')queueMicrotask(()=>window.MWMobileHost.onmessage?.({data:JSON.stringify({version:1,appVersion:'0.1.2',webViewVersion:'fixture-webview',capabilities:['app-update-v1']})}));}};
 });
 const dialog=()=>page.getByRole('dialog').last();
 const settle=async()=>{await page.waitForTimeout(350);await page.evaluate(async()=>{await Promise.all(document.getAnimations().filter(a=>a.effect?.getTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{})))});};
 const shot=async name=>{await settle();assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name+' document width');const d=dialog();if(await d.count())assert(await d.evaluate(el=>el.scrollWidth<=el.clientWidth+1),name+' sheet width');assert(await page.locator('.more-time > span').evaluateAll(nodes=>nodes.every(node=>{const range=document.createRange();range.selectNodeContents(node);return range.getClientRects().length<=1})),name+' time components remain whole');await auditHeaderIcons(page);await page.screenshot({path:path.join(out,name+'.png')});proof.screenshots.push(name);};
 const close=async()=>{const handle=await dialog().elementHandle();await dialog().getByRole('button',{name:/^(返回|关闭)$/}).click();await expect.poll(()=>handle.evaluate(el=>el.isConnected)).toBe(false);};
 const audit=async()=>{const old=await page.evaluate(()=>[...document.querySelectorAll('.mobile-more button,.mobile-more input,.mobile-more select,.mobile-records button,.mobile-records input,.mobile-records select,.mobile-logs button,.mobile-logs input')].filter(el=>el.getClientRects().length&&!el.closest('[aria-hidden="true"]')&&!el.dataset.slot).map(el=>el.outerHTML.slice(0,120)));assert.deepEqual(old,[],'More controls use actual shadcn components');};
 try{
  await page.goto('http://127.0.0.1:'+server.address().port+'/m/more');
  await expect(page.getByRole('heading',{name:'更多',exact:true})).toBeVisible();
  await expect(page.locator('#mobile-main > .mobile-title')).toHaveCount(0);
  await expect(page.locator('.mobile-more')).not.toContainText('最近通信');
  await expect(page.getByRole('button',{name:/后台通知/})).toContainText('已启用');
  if(process.env.MOBILE_CANDLE_SETTINGS){
   const open=()=>page.getByRole('button',{name:/K 线配色/}).click();
   await open();await settle();
   await expect(dialog().getByRole('radio')).toHaveCount(5);
   const capture=async name=>{await settle();await page.screenshot({path:path.join(out,name+'.png')});
    assert(await dialog().locator('.mobile-drawer-scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1));};
   await capture('default');
   assert(await dialog().locator('.palette-papers button span').evaluateAll(els=>els.length===6 && els.every(el=>el.offsetHeight<1.6*parseFloat(getComputedStyle(el).fontSize))));
   for(const name of ['Binance 经典','专业蓝白','经典黑白','TradingView 经典','MT4 经典']){
    const option=dialog().getByRole('radio',{name});await option.click();await expect(option).toBeChecked();
   }
   const hero=dialog().locator('.palette-hero');
   await expect(hero).toHaveCSS('background-color','rgb(0, 0, 0)');
   await capture('mt4');
   for(const name of ['纯黑','炭灰','深蓝','雾灰','纯白','自动','深蓝']){
    const option=dialog().getByRole('button',{name,exact:true});await option.click();await expect(option).toHaveAttribute('aria-pressed','true');
   }
   await dialog().getByRole('switch').click();
   await dialog().getByRole('button',{name:'对比'}).click();
   await expect(dialog().locator('.palette-grid svg.palette-plot')).toHaveCount(5);
   await capture('compare');
   await dialog().locator('.palette-grid label').first().locator('svg.palette-plot').click();
   await expect(dialog().getByRole('radio',{name:'TradingView 经典'})).toBeChecked();
   await dialog().locator('.palette-grid label').last().locator('svg.palette-plot').click();
   await expect(dialog().getByRole('radio',{name:'MT4 经典'})).toBeChecked();
   await dialog().getByRole('button',{name:'切换浅色模式'}).click();
   await dialog().getByRole('button',{name:'单图'}).click();
   await expect(hero).toHaveCSS('background-color','rgb(19, 23, 34)');
   await close();await page.reload();await open();
   await expect(dialog().getByRole('radio',{name:'MT4 经典'})).toBeChecked();
   await expect(dialog().getByRole('switch')).toBeChecked();
   await expect(hero).toHaveCSS('background-color','rgb(19, 23, 34)');
   await dialog().getByRole('button',{name:'自动',exact:true}).click();
   await dialog().getByRole('radio',{name:'TradingView 经典'}).click();
   await expect(hero).toHaveCSS('background-color','rgb(239, 242, 246)');
   await capture('light');
   for(const width of [320,375,412])for(const font of [14,21]){
    await page.setViewportSize({width,height:width===320?640:812});
    await page.evaluate(v=>document.documentElement.style.fontSize=v+'px',font);
    await capture('single-'+width+'-'+font);
    await dialog().getByRole('button',{name:'对比'}).click();
    await capture('grid-'+width+'-'+font);
    await dialog().getByRole('button',{name:'单图'}).click();
   }
   await close();assert.deepEqual(errors,[]);console.log('PASS candle settings, five variants, backgrounds, reverse, theme, persistence and layouts');return;
  }
  if(process.env.MOBILE_MORE_PERF==='1'){
   // The first frame timings are diagnostic only. Bound work, not machine speed.
   await settle();
   await page.evaluate(()=>new Promise((resolve,reject)=>{
    const request=indexedDB.open('mw-mobile');
    request.onerror=reject;
    request.onsuccess=()=>{
     const db=request.result, tx=db.transaction('records','readwrite'), now=Date.now();
     const entries=Array.from({length:1000},(_,i)=>({
      id:'bench-'+i,action:'操作'+i,at:now-i*1000,firstAt:now-i*1000,count:1,
      module:'日志',message:'性能测试',result:'info',level:'info',
     }));
     tx.objectStore('records').put({value:entries,readAt:now},[location.origin,'admin',1,'application-logs-v1']);
     tx.oncomplete=()=>{db.close();resolve()};tx.onerror=reject;
    };
   }));
   await page.reload();await page.locator('.more-title').waitFor();await settle();
   const timings={};
   for(const [selector,name] of [['.more-timezone','zone'],['#more-services + div > :first-child','connection'],['#more-services + div > :last-child','notifications'],['#more-app + div > label','theme'],['.more-logs-link','logs']]){
    timings[name]=await page.locator(selector).evaluate(node=>new Promise(resolve=>{
     const start=performance.now();node.click();requestAnimationFrame(()=>resolve(Math.round(performance.now()-start)));
    }));
    await settle();
    if(name==='zone'){
     const list=dialog().locator('.display-timezone-options');
     const count=await list.getByRole('radio').count();
     assert(count>0&&count<=24);
     await list.evaluate(el=>el.scrollTop=el.scrollHeight);
     await expect.poll(()=>list.getByRole('radio').count()).toBeGreaterThan(count);
    }
    if(name!=='logs'){
     await expect(page.locator('.mobile-log-row')).toHaveCount(0);
     if(name!=='theme')await close();
    }
   }
   const rows=dialog().locator('.mobile-log-row'),initial=await rows.count();
   assert(initial>0&&initial<=32);
   await dialog().locator('.mobile-drawer-scroll').evaluate(el=>el.scrollTop=el.scrollHeight);
   await expect.poll(()=>rows.count()).toBeGreaterThan(initial);
   await dialog().getByRole('searchbox',{name:'搜索日志'}).fill('操作999');
   await expect(rows).toHaveCount(1);await expect(rows).toContainText('操作999');
   const download=page.waitForEvent('download');
   await dialog().getByRole('button',{name:'导出脱敏日志'}).click();
   const payload=JSON.parse(fs.readFileSync(await (await download).path(),'utf8'));
   assert.equal(payload.entries.length,1000);
   await close();assert.deepEqual(errors,[]);
   console.log(JSON.stringify({timings,initial,exported:payload.entries.length}));return;
  }
  await expect(page.locator('.more-data-link')).toHaveCount(1);
  await expect(page.locator('.more-data-link')).toContainText('数据管理');
  await expect(page.locator('.more-data-link')).toContainText('自建行情与来源');
  await expect(page.locator('.mobile-more')).not.toContainText('告警记录');
  const groups=page.locator('.mobile-setting-group');
  await expect(groups.nth(0).getByRole('heading',{name:'连接与通知'})).toBeVisible();
  await expect(groups.nth(0).locator('.mobile-setting-row').nth(0)).toContainText('行情连接');
  await expect(groups.nth(0).locator('.mobile-setting-row').nth(1)).toContainText('后台通知');
  await expect(page.locator('.more-shortcuts')).toContainText('运行日志');
  await expect(groups).toHaveCount(2);
  await expect(groups.nth(1)).toContainText('深色模式');
  await expect(page.getByRole('button',{name:/行情连接/})).toContainText('暂无订阅');
  await page.locator('.more-data-link').click();
  await expect(page).toHaveURL(/\/m\/data$/);
  await expect(page.getByRole('link',{name:'更多',exact:true})).toHaveAttribute('aria-current','location');
  await page.getByRole('button',{name:'返回更多'}).click();
  await expect(page).toHaveURL(/\/m\/more$/);
  await expect(groups.nth(1).getByRole('heading',{name:'应用设置'})).toBeVisible();
  await expect(page.locator('.more-title').getByRole('button',{name:/显示时区/})).toContainText('UTC+8');
  for(const [query,name,offset] of [['纽约',/America\/New York/,/UTC-[45]/],['上海',/北京时间/,/UTC\+8/]]){
   await page.locator('.more-timezone').click();
   await expect(dialog()).toHaveAccessibleName('显示时区');
   if(query==='纽约'){
    await shot('timezone');
    assert.equal(await dialog().locator('.display-timezone-options').evaluate(node=>node.scrollTop),0);
    await dialog().getByLabel('显示时区',{exact:true}).fill('悉尼');
    await expect(dialog().getByRole('radio',{name:/Australia\/Sydney/})).toHaveCount(1);
    await dialog().getByRole('button',{name:'清空时区搜索'}).click();
    await expect(dialog().getByRole('radio').first()).toHaveAttribute('aria-checked','true');
   }
   await dialog().getByLabel('显示时区',{exact:true}).fill(query);
   await dialog().getByRole('radio',{name}).check();
   const apply=dialog().getByRole('button',{name:'应用时区'});
   if(query==='纽约'){
    failDisplay=true;await apply.click();await expect(dialog().getByRole('alert')).toBeVisible();
    failDisplay=false;
   }
   await apply.click();await expect(dialog()).toHaveCount(0);
   await expect(page.locator('.more-timezone')).toHaveText(offset);
  }
  await expect(page.locator('.mobile-more')).not.toContainText('市场简报');
  await expect(page.locator('.mobile-more')).not.toContainText('头寸计算');
  await expect(page.getByRole('alert')).toHaveCount(0);
  await expect(page.getByRole('heading',{name:'更多',exact:true})).toBeVisible();
  for(const theme of ['light','dark'])for(const width of [320,375,412])for(const font of [14,21]){
   await page.setViewportSize({width,height:812});if(await page.locator('.mobile-app').getAttribute('data-theme')!==theme)await page.getByRole('switch',{name:/深色模式/}).click();await expect(page.locator('.mobile-app')).toHaveAttribute('data-theme',theme);await expect(page.getByRole('switch',{name:/深色模式/})).toHaveAttribute('aria-checked',theme==='dark'?'true':'false');await page.evaluate(font=>{document.documentElement.style.fontSize=font+'px'},font);
   await shot(`more-${theme}-${width}-${font}`);await audit();
   const rows=await page.locator('.mobile-setting-row').evaluateAll(els=>els.map(el=>({height:el.getBoundingClientRect().height,width:el.getBoundingClientRect().width,separator:getComputedStyle(el).borderBottomWidth,overflow:el.scrollWidth>el.clientWidth+1})));
   assert(rows.every(r=>r.height>=48&&!r.overflow));const groups=await page.locator('.mobile-setting-group').evaluateAll(els=>els.map(el=>[...el.querySelectorAll('.mobile-setting-row')].map(row=>getComputedStyle(row,'::before').height)).filter(rows=>rows.length));assert(groups.every(rows=>rows[0]==='auto'&&rows.slice(1).every(border=>border==='1px')),'each settings group has separators only between its rows');proof.layouts.push({theme,width,font,rows});
   if(width===320 && font===21){
    assert(rows[0].height>await page.locator('#more-app + div > label').evaluate(el=>el.getBoundingClientRect().height),'窄屏大字状态说明应换到第二行');
    assert(await page.locator('.more-tile small').evaluateAll(nodes=>nodes.every(el=>el.clientHeight<=parseFloat(getComputedStyle(el).lineHeight)+1)),'快捷卡片说明不应出现孤字换行');
   }
   const dataLink=page.locator('.more-data-link');
   assert(await dataLink.evaluate(el=>el.getBoundingClientRect().height>=64&&el.scrollWidth<=el.clientWidth+1&&el.getClientRects().length>0),'data management link stays legible without horizontal overflow');
   if(width===375){for(const [label,name] of [['行情连接','connection'],['后台通知','notifications'],['检查更新','update'],['关于守望','about']]){
    await page.getByRole('button',{name:new RegExp(label)}).click();await shot(`${name}-${theme}-${font}`);await audit();
    if(name==='about'){
     await expect(dialog().getByText('fixture-webview',{exact:true})).toHaveCount(0);
     await expect(dialog().getByText('开发版 · bbbbbbbb',{exact:true})).toBeVisible();
     await dialog().getByRole('button',{name:'后台版本',exact:true}).click();
     await expect(dialog()).toContainText('aaaaaaaaaaaa');
     await expect(dialog()).toContainText('心跳陈旧');
     await expect(dialog()).toContainText('未知');
     await dialog().getByRole('button',{name:'运行环境',exact:true}).click();
     await expect(dialog().getByText('fixture-webview',{exact:true})).toBeVisible();await shot(`environment-${theme}-${font}`);
    }
    assert.notEqual(await dialog().evaluate(el=>getComputedStyle(el).transitionDuration),'0s');
    await close();
   }}
  }
  await page.evaluate(()=>{document.documentElement.style.fontSize='14px'});await page.setViewportSize({width:375,height:812});
  const themeBefore=await page.locator('.mobile-app').getAttribute('data-theme');
  await page.getByRole('switch',{name:/深色模式/}).click();await expect(page.locator('.mobile-app')).not.toHaveAttribute('data-theme',themeBefore);
  await page.getByRole('switch',{name:/深色模式/}).click();await expect(page.locator('.mobile-app')).toHaveAttribute('data-theme',themeBefore);
  await page.getByRole('button',{name:/行情连接/}).click();
  holdHealth=true;await dialog().getByRole('button',{name:'刷新服务状态',exact:true}).click();await expect.poll(()=>Boolean(releaseHealth)).toBe(true);
  await expect(dialog().getByRole('button',{name:'正在刷新…',exact:true})).toBeDisabled();await page.evaluate(()=>dispatchEvent(new Event('online')));holdHealth=false;releaseHealth();
  await expect(dialog().getByRole('button',{name:'刷新服务状态',exact:true})).toBeEnabled();
  failHealth=true;await dialog().getByRole('button',{name:'刷新服务状态',exact:true}).click();
  await expect(dialog().getByRole('alert')).toContainText('健康状态暂时不可用');await expect(page.locator('.mobile-toast')).toHaveCount(0);failHealth=false;
  await dialog().getByRole('button',{name:'切换服务器',exact:true}).click();await expect(page.getByRole('alertdialog',{name:'切换服务器？',exact:true})).toBeVisible();await shot('switch-server-confirm');
  await page.evaluate(()=>dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));
  await expect(page.getByRole('alertdialog')).toHaveCount(0);await expect(dialog()).toHaveAccessibleName('行情连接');
  assert.equal(requests.filter(r=>r.path==='/api/logout').length,0,'cancel server switch never logs out');
  await dialog().getByRole('button',{name:'运行日志',exact:true}).click();
  await expect(dialog()).toHaveAccessibleName('运行日志');
  await expect(dialog().locator('[data-slot=drawer-swipe-handle]')).toHaveCount(0);
  await page.evaluate(()=>dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));
  await expect(dialog()).toHaveAccessibleName('行情连接');
  await close();
  const executing=JSON.parse(fs.readFileSync(path.join(dist,'build-info.json'),'utf8'));
  manifestBuild={...executing,built_at:'2030-01-01T00:00:00Z'};
  if(!manifestBuild.source_sha)manifestBuild.source_sha='c'.repeat(40);
  await page.getByRole('button',{name:/检查更新/}).click();
  await expect(dialog()).toContainText('可用网页更新');
  await expect(dialog().getByRole('alert')).toHaveCount(0);await close();
  await page.getByRole('button',{name:/关于守望/}).click();
  await dialog().getByRole('button',{name:'运行环境',exact:true}).click();
  await expect(dialog()).not.toContainText('2030-01-01');
  if(executing.source_sha)await expect(dialog()).toContainText(executing.source_sha);
  await close();
  await page.getByRole('button',{name:/行情连接/}).click();
  await dialog().getByRole('button',{name:'刷新服务状态',exact:true}).click();
  await expect(dialog().getByRole('alert')).toHaveCount(0);
  await page.evaluate(()=>dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));await expect(page.getByRole('dialog')).toHaveCount(0);
  await page.getByRole('button',{name:/后台通知/}).click();await page.getByRole('button',{name:'通知与事件记录',exact:true}).click();
  await expect(dialog()).toHaveAccessibleName('事件记录');await expect(page.getByRole('dialog',{name:'后台通知',exact:true})).toHaveCount(0);
  proof.recordLayouts=[];
  const metrics=async()=>dialog().evaluate(el=>({width:el.getBoundingClientRect().width,height:el.getBoundingClientRect().height,title:getComputedStyle(el.querySelector('h2')).fontSize,radius:getComputedStyle(el).borderTopLeftRadius,padding:getComputedStyle(el.querySelector('.mobile-drawer-scroll')).paddingLeft}));
  for(const theme of ['light','dark'])for(const width of [375,412])for(const font of [14,21]){
   // The page is inert while a drawer is open; use the real theme switch between openings.
   await close();await expect(dialog()).toHaveAccessibleName('后台通知');await close();if(await page.locator('.mobile-app').getAttribute('data-theme')!==theme)await page.getByRole('switch',{name:/深色模式/}).click();
   await page.setViewportSize({width,height:812});await page.evaluate(f=>document.documentElement.style.fontSize=f+'px',font);
   await page.getByRole('button',{name:/后台通知/}).click();await settle();
   const fullPage=await metrics();
   assert.equal(fullPage.height,812);assert.equal(fullPage.radius,'0px');
   await expect(dialog().getByRole('button',{name:'返回',exact:true})).toBeVisible();
   await close();
   await page.getByRole('button',{name:/关于守望/}).click();await settle();const baseline=await metrics();await close();
   await page.getByRole('button',{name:/后台通知/}).click();await page.getByRole('button',{name:'通知与事件记录',exact:true}).click();await expect(dialog()).toHaveAccessibleName('事件记录');await shot(`records-${theme}-${width}-${font}`);await audit();const actual=await metrics();
   assert.equal(actual.width,baseline.width);assert.equal(actual.title,baseline.title);assert.equal(actual.radius,baseline.radius);assert.equal(actual.padding,baseline.padding);
   assert(await dialog().evaluate(el=>el.classList.contains('mobile-control-drawer')));assert.equal(await dialog().locator('[data-slot=drawer-swipe-handle]').count(),1);
   proof.recordLayouts.push({theme,width,font,baseline,actual});
   for(const name of ['异常 / 恢复','系统']){
    await page.getByRole('tab',{name,exact:true}).click();await expect(dialog().getByRole('button',{name:/行情数据连接恢复/})).toBeVisible();await audit();const selectedTab=page.getByRole('tab',{name,exact:true});await expect(selectedTab).toHaveAttribute('aria-selected','true');assert.equal(await selectedTab.getAttribute('aria-controls'),await dialog().getByRole('tabpanel').getAttribute('id'));
   }
   if(width===375){await shot(`record-history-${theme}-${font}`);await dialog().getByRole('button',{name:/行情数据连接恢复/}).click();await shot(`record-detail-${theme}-${font}`);await audit();
    const detail=await dialog().elementHandle();await page.evaluate(()=>dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));await expect.poll(()=>detail.evaluate(el=>el.isConnected)).toBe(false);await expect(dialog()).toHaveAccessibleName('事件记录');
   }
  }
  await close();await expect(dialog()).toHaveAccessibleName('后台通知');await close();await page.evaluate(()=>document.documentElement.style.fontSize='14px');await page.setViewportSize({width:375,height:812});
  await page.setViewportSize({width:320,height:530});
  await page.getByRole('button',{name:/后台通知/}).click();
  await dialog().getByRole('button',{name:'接收帮助'}).click();await settle();
  const recordsLink=dialog().getByRole('button',{name:'通知与事件记录',exact:true});
  await recordsLink.scrollIntoViewIfNeeded();await settle();
  const scrollPosition=()=>dialog().locator('.mobile-drawer-scroll').evaluate(node=>node.scrollTop);
  const previousScroll=await scrollPosition();assert(previousScroll>0);
  await recordsLink.click();await expect(dialog()).toHaveAccessibleName('事件记录');await settle();await close();
  await expect(dialog()).toHaveAccessibleName('后台通知');await settle();
  await expect(dialog().getByRole('button',{name:'接收帮助'})).toHaveAttribute('aria-expanded','true');
  assert(Math.abs(await scrollPosition()-previousScroll)<=1,'事件记录返回后保留滚动位置');
  await close();await page.setViewportSize({width:375,height:812});
  await page.getByRole('button',{name:/检查更新/}).click();await dialog().getByRole('button',{name:'检查更新',exact:true}).click();
  await expect(dialog().getByRole('button',{name:'正在检查…',exact:true})).toBeDisabled();
  await expect.poll(()=>page.evaluate(()=>window.nativeActions.filter(x=>x==='check-app-update').length)).toBe(1);
  await page.evaluate(()=>window.MWMobileHost.onmessage({data:JSON.stringify({version:1,appUpdate:{status:'downloading',label:'正在下载更新，25%'}})}));
  await expect(dialog().getByRole('button',{name:'正在下载…',exact:true})).toBeDisabled();await shot('update-downloading');
  await page.evaluate(()=>window.MWMobileHost.onmessage({data:JSON.stringify({version:1,appUpdate:{status:'current',label:'当前已是最新版本'}})}));
  await expect(dialog().getByRole('button',{name:'检查更新',exact:true})).toBeEnabled();await close();
  // Actual UI error collection, persistence, filters, disclosure and safe export.
  await page.reload();await expect(page.getByRole('button',{name:/运行日志/})).toBeVisible();await expect(page.locator('.mobile-app')).toHaveAttribute('data-theme','dark');
  for(const theme of ['light','dark'])for(const width of [375,412])for(const font of [14,21]){
   if(await page.locator('.mobile-app').getAttribute('data-theme')!==theme)await page.getByRole('switch',{name:/深色模式/}).click();
   await page.setViewportSize({width,height:812});await page.evaluate(f=>document.documentElement.style.fontSize=f+'px',font);
   await page.getByRole('button',{name:/运行日志/}).click();await expect(dialog()).toHaveAccessibleName('运行日志');
   await expect(dialog().locator('.mobile-log-summary').filter({hasText:'健康状态暂时不可用'})).toHaveCount(1);
   const colors=await dialog().locator('[aria-label="日志类型"] button').evaluateAll(nodes=>nodes.map(node=>getComputedStyle(node).backgroundColor));
   assert.equal(new Set(colors).size,2,'日志类型选中态必须可辨识');
   await shot(`logs-${theme}-${width}-${font}`);await audit();
   await dialog().getByRole('button',{name:'异常',exact:true}).click();
   await dialog().getByRole('searchbox',{name:'搜索日志'}).fill('健康状态');
   const row=dialog().locator('.mobile-log-row').filter({hasText:'健康状态暂时不可用'});await row.locator('.mobile-log-summary').click();
   await expect(row.getByText(/^(发生时间|最近发生)$/)).toBeVisible();await shot(`log-detail-${theme}-${width}-${font}`);
   await dialog().getByRole('searchbox',{name:'搜索日志'}).fill('不匹配关键词');await expect(dialog().getByText('没有符合条件的日志',{exact:true})).toBeVisible();
   await dialog().getByRole('searchbox',{name:'搜索日志'}).fill('');await dialog().getByRole('button',{name:'全部',exact:true}).click();
   if(theme==='light'&&width===375&&font===14){
    await page.evaluate(()=>{window.copiedLog='';Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{window.copiedLog=text}}});});
    await row.locator('.mobile-log-summary').click();await row.getByRole('button',{name:'复制条目',exact:true}).click();await expect(row.getByRole('button',{name:'已复制',exact:true})).toBeVisible();assert((await page.evaluate(()=>window.copiedLog)).includes('健康状态'));
    const downloadPromise=page.waitForEvent('download');await dialog().getByRole('button',{name:'导出脱敏日志',exact:true}).click();const download=await downloadPromise;
    const data=JSON.parse(fs.readFileSync(await download.path(),'utf8'));assert.equal(data.versions.server.build.source_sha,'b'.repeat(40));assert(data.versions.server.roles.some(r=>r.build.source_sha==='a'.repeat(40)));assert(data.timezone);assert(data.entries.some(r=>r.message.includes('健康状态')));assert(!JSON.stringify(data).includes('test-csrf'));
    await dialog().getByRole('button',{name:'交易事件',exact:true}).click();
    await expect(dialog().getByRole('combobox',{name:'交易账户'})).toContainText('Fixture Broker');
    await expect(dialog().getByText('交易结果未知',{exact:true})).toBeVisible();
    const event=dialog().locator('.mobile-log-row').filter({hasText:'command-1'});
    const searchEvents=dialog().getByRole('searchbox',{name:'搜索交易事件'});
    await searchEvents.fill('不存在的指令');await expect(event).toHaveCount(0);
    await searchEvents.fill('command-1');await expect(event).toBeVisible();
    await event.locator('.mobile-log-summary').click();
    await expect(event.getByText('平仓回执等待核对',{exact:true})).toBeVisible();
    assert.equal(requests.filter(r=>r.path==='/api/trading/events').length,1,'交易日志读取服务端账户事件');
    await dialog().getByRole('button',{name:'本机',exact:true}).click();
   }
   await close();
  }
  await page.evaluate(()=>document.documentElement.style.fontSize='14px');await page.setViewportSize({width:375,height:812});
  await page.getByRole('button',{name:/运行日志/}).click();await dialog().getByRole('searchbox',{name:'搜索日志'}).fill('健康状态');
  await dialog().getByRole('button',{name:'查看告警记录',exact:true}).click();
  await expect(dialog()).toHaveAccessibleName('事件记录');await settle();
  await page.evaluate(()=>dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));
  await expect(dialog()).toHaveAccessibleName('运行日志');
  await expect(dialog().getByRole('searchbox',{name:'搜索日志'})).toHaveValue('健康状态');await close();
  assert.equal(requests.filter(r=>r.method==='POST'&&/handled/.test(r.path)).length,0,'reading logs never handles server events');
  // Plain status labels and mapped notification results; no internal status codes leak.
  for(const [configured,enabled,expected] of [[false,false,'未配置'],[true,false,'已关闭'],[true,true,'已启用']]){
   healthResult={...healthResult,ntfy_configured:configured,delivery_enabled:enabled,last_notification_test:{status:'notification_test_accepted',at:Date.now()}};
   await page.getByRole('button',{name:/行情连接/}).click();await dialog().getByRole('button',{name:'刷新服务状态',exact:true}).click();await expect(dialog().getByRole('button',{name:'刷新服务状态',exact:true})).toBeEnabled();await close();
   await expect(page.getByRole('button',{name:/后台通知/})).toContainText(expected);
  }
  await page.getByRole('button',{name:/后台通知/}).click();await expect(dialog().getByText('ntfy 已接受 · 等待手机确认',{exact:true})).toBeVisible();await expect(dialog()).not.toContainText('notification_test_');await shot('notification-test-result');await close();
  for(const theme of ['light','dark']){
   if(await page.locator('.mobile-app').getAttribute('data-theme')!==theme)await page.getByRole('switch',{name:/深色模式/}).click();
   await page.setViewportSize({width:375,height:480});await page.evaluate(()=>document.documentElement.style.fontSize='21px');
   await page.getByRole('button',{name:/后台通知/}).click();await dialog().getByRole('button',{name:'通知与事件记录',exact:true}).scrollIntoViewIfNeeded();await expect(dialog().getByRole('button',{name:'通知与事件记录',exact:true})).toBeInViewport();await shot(`notifications-short-${theme}`);await close();
   await page.getByRole('button',{name:/关于守望/}).click();await dialog().getByRole('button',{name:'运行环境',exact:true}).click();await dialog().getByText('fixture-webview',{exact:true}).scrollIntoViewIfNeeded();await shot(`environment-short-${theme}`);await close();
  }
  await page.setViewportSize({width:375,height:812});await page.evaluate(()=>document.documentElement.style.fontSize='14px');
  // Bad native bridge responses stay inline and are logged, with no blocking alert.
  let nativeDialogs=0;page.on('dialog',async d=>{nativeDialogs++;await d.dismiss()});
  await page.evaluate(()=>window.MWMobileHost.onmessage({data:JSON.stringify({version:99})}));
  await page.getByRole('button',{name:/检查更新/}).click();await expect(dialog().getByRole('alert')).toContainText('页面协议不兼容');await close();assert.equal(nativeDialogs,0);
  await expect(page.locator('.mobile-toast')).toHaveCount(0);
  await page.emulateMedia({reducedMotion:'reduce'});await page.getByRole('button',{name:/关于守望/}).click();await settle();assert.equal(await dialog().evaluate(el=>getComputedStyle(el).transitionDuration),'0s');await close();
  await context.setOffline(true);
  await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
  await expect(page.getByRole('button',{name:/行情连接/})).toContainText('离线');
  await page.getByRole('button',{name:/行情连接/}).click();
  await expect(dialog().getByRole('button',{name:'刷新服务状态',exact:true})).toBeDisabled();
  if(await page.getByRole('button',{name:'关闭通知',exact:true}).count())await expect(page.locator('.mobile-toast')).toHaveCount(0);
  await shot('connection-offline');await close();
  await page.getByRole('button',{name:/检查更新/}).click();
  await expect(dialog().getByRole('button',{name:'检查更新',exact:true})).toBeDisabled();await close();
  await page.getByRole('button',{name:/后台通知/}).click();
  await expect(dialog()).toContainText('仅显示上次保存的设置');
  await expect(dialog()).toContainText('已启用');await expect(dialog()).toContainText('23:00');
  await expect(dialog()).not.toContainText('fixture-topic');await expect(dialog().getByRole('switch')).toHaveCount(0);
  await shot('notifications-offline');await close();
  const keys=await page.evaluate(()=>new Promise((resolve,reject)=>{
    const db=indexedDB.open('mw-mobile');
    db.onsuccess=()=>{
      const summary={},cursor=db.result.transaction('records').objectStore('records').openCursor();
      cursor.onsuccess=()=>{
        const row=cursor.result;
        if(!row){db.result.close();resolve(summary);return;}
        for(const name of ['notification-summary','quiet-summary'])if(String(row.key).includes(name))summary[name]=Object.keys(row.value.value).sort();
        row.continue();
      };cursor.onerror=reject;
    };db.onerror=reject;
  }));
  assert.deepEqual(keys,{'notification-summary':['configured','enabled'],'quiet-summary':['enabled','end','start','zone']});
  await context.setOffline(false);await page.evaluate(()=>dispatchEvent(new Event('online')));
  await expect(page.getByRole('button',{name:/行情连接/})).not.toContainText('离线');
  await page.clock.install();
  await page.getByRole('button',{name:/行情连接/}).click();
  await page.getByRole('button',{name:/^时段配置/}).click();
  await expect(dialog()).toContainText('即将到期');await expect(dialog()).toContainText('休市');
  sessionStatus='expired';const beforeExpiry=sessionReads;
  await page.clock.fastForward(31_000);
  await expect.poll(()=>sessionReads).toBeGreaterThan(beforeExpiry);
  await expect(dialog()).toContainText('已到期');
  sessionStatus='valid';await dialog().getByRole('button',{name:'刷新时段配置',exact:true}).click();
  await expect(dialog().getByRole('button',{name:/^时段配置/})).toContainText('有效');
  failSessions=true;
  await dialog().getByRole('button',{name:'刷新时段配置',exact:true}).click();
  await expect(dialog()).toContainText('时段配置暂时不可用');await expect(dialog()).toContainText('上次核对');
  await expect(dialog().getByRole('button',{name:/^时段配置/})).toContainText('上次核对');failSessions=false;
  await dialog().getByRole('button',{name:'刷新时段配置',exact:true}).click();
  await expect(dialog().getByText('时段配置暂时不可用',{exact:true})).toHaveCount(0);
  holdSessions=true;
  await dialog().getByRole('button',{name:'刷新时段配置',exact:true}).click();
  await expect.poll(()=>Boolean(releaseSessions)).toBe(true);
  await page.evaluate(()=>dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));
  await page.clock.runFor(500);await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect.poll(()=>cancelledSessions).toBeGreaterThan(0);
  holdSessions=false;releaseSessions();
  const afterClose=sessionReads;await page.clock.fastForward(61_000);assert.equal(sessionReads,afterClose,'closed details stop reads');
  proof.sessionChecks=['finite session expiry auto-refresh','separate closed-market state','read failure retains timestamped evidence','recovery and close cancellation'];
  await page.getByRole('button',{name:'退出登录',exact:true}).click();
  const confirm=page.getByRole('alertdialog',{name:'退出登录？'});
  await confirm.getByRole('button',{name:'取消'}).click();await expect(confirm).toHaveCount(0);
  assert.equal(requests.filter(r=>r.path==='/api/logout').length,0);
  await page.getByRole('button',{name:'退出登录',exact:true}).click();
  await confirm.getByRole('button',{name:'退出登录'}).click();
  await expect(page.getByLabel('密码',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'登录',exact:true})).toBeEnabled();assert.equal(requests.filter(r=>r.path==='/api/logout').length,1);
  assert.deepEqual(errors,[]);
  proof.checks=['purpose header, quick-access cards, status badges, settings groups, no duplicate page header','all More controls use shadcn','technical environment disclosed on demand','connection failures do not leak into update panel','320/375/412, two themes, 150% text','all four drawers and exit lifecycle','theme toggle','service refresh busy/inline error','server switch cancel and top-layer back','event records return retains search, expanded state and scroll','record drawers match settings geometry; all record controls migrated; nested back','native update checking/downloading/result','reduced motion','offline status, disabled updates, non-sensitive cached notification summary','notification state labels and translated last test','short viewport and large text actions accessible','unfragmented 24h timestamps','logout','logs persist, filter/search/empty, expand/copy/export, eight layouts, records handoff, native bridge inline/no dialog'];
  fs.writeFileSync(path.join(out,'proof.json'),JSON.stringify(proof,null,2));console.log(JSON.stringify({checks:proof.checks,errors,out}));
 }finally{for(const s of streams)s.end();await context.close();await browser.close();server.closeAllConnections();await new Promise(resolve=>server.close(resolve));}
})().catch(e=>{console.error(e);process.exitCode=1});
