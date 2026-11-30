'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/morning-feed.js'),'utf8');
const dates=fs.readFileSync(path.join(__dirname,'../static/date-display.js'),'utf8');
const stamp=value=>Date.parse(value+'+09:00')/1000;
const clone=value=>JSON.parse(JSON.stringify(value));
async function flush(){for(let i=0;i<30;i++)await Promise.resolve();}

function app(saved={},initial=null,now=stamp('2026-10-11T18:00:00')){
  const storage=new Map(Object.entries(saved)),requests=[],listeners={},nodes={};
  let clock=now*1000;
  class FakeDate extends Date{static now(){return clock;}}
  function node(){return {innerHTML:'',textContent:'',attrs:{},setAttribute(k,v){this.attrs[k]=v;},
    getAttribute(k){return this.attrs[k];},querySelectorAll(){return [];},querySelector(){return null;},contains(){return false;}};}
  for(const id of ['morning-news-content','morning-analysis','morning-points','morning-countdown','morning-update-time'])nodes[id]=node();
  if(initial)nodes.knInitialNews={textContent:JSON.stringify(initial)};
  const context={console,Promise,Date:FakeDate,Number,URL,AbortController,
    document:{readyState:'loading',hidden:false,documentElement:{lang:'ja'},getElementById:id=>nodes[id]||null,
      addEventListener(name,fn){(listeners[name]||=[]).push(fn);}},
    localStorage:{getItem:key=>storage.get(key)||null,setItem:(key,value)=>storage.set(key,String(value)),removeItem:key=>storage.delete(key)},
    fetch(url){let resolve,reject;const pending=new Promise((a,b)=>{resolve=a;reject=b;});requests.push({url,resolve,reject});return pending;},
    setTimeout(){return 1;},clearTimeout(){},setInterval(){return 1;},clearInterval(){},
    _mktCache:null,_mktLastFetch:0,_mktFetchSec:10,_mktCountdown:10,_mktInterval:null,
    renderMorningGrid(){},translateNewsSource:s=>s,t:s=>s};
  context.window=context;
  vm.runInNewContext(dates,context);vm.runInNewContext(source,context);
  return {storage,requests,nodes,context,start(){for(const fn of listeners.DOMContentLoaded||[])fn();},
    advance(seconds){clock+=seconds*1000;},
    async reply(index,payload){requests[index].resolve({ok:true,json:async()=>payload});await flush();},
    html(){return nodes['morning-news-content'].innerHTML;}};
}

function publication({kind='intraday',precise=true,cutoff=stamp('2026-10-11T13:20:11'),headline='日中の新しい公式発表'}={}){
  const window=kind==='intraday'?{version:2,kind:'intraday',edition_date:'2026-10-11',window_start:stamp('2026-10-11T07:30:00'),cutoff_at:cutoff}:
    {version:1,edition_date:'2026-10-11',window_start:stamp('2026-10-10T08:00:00'),carryover_start:stamp('2026-10-10T07:30:00'),cutoff_at:stamp('2026-10-11T07:30:00')};
  const ref={source:'財務省',title:'公式資料の原題',url:'https://www.mof.go.jp/policy/tax_policy/tax_reform/example.html',
    published_at:precise?stamp('2026-10-11T12:00:00'):null,published_date:kind==='intraday'?'2026-10-11':'2026-10-10',
    publication_precision:precise?'second':'day',body_sha256:'a'.repeat(64),body_verified_at:window.cutoff_at,
    selection_route:kind==='intraday'?'intraday':'date_only'};
  const release=kind==='intraday'?cutoff:stamp('2026-10-11T08:00:00');
  const digest={publication_mode:'curated',lang:'ja',edition_date:'2026-10-11',source_window:window,
    reviewed_at:window.cutoff_at,publish_at:release,headline,summary:'確認した本文をやさしく要約した内容です。',
    copy_length_policy:'flexible-v1',reading_structure:'lead-plus-other-news-v1',article_refs:[clone(ref)],
    article_summaries:[{...clone(ref),headline,summary:'詳細にも元の発表にある事実だけを記載します。'}]};
  return {lang:'ja',policy_version:4,edition_date:'2026-10-11',selection_status:'ready',delivery:'published',
    fetched_at:null,news:[ref],supplements:[],digest,refreshing:false,translation_pending:false};
}
function changeRef(data,key,value){for(const item of [data.news[0],data.digest.article_refs[0],data.digest.article_summaries[0]])item[key]=value;}

function recoveryMorning(){
  const data=publication({kind:'morning',precise:false,headline:'遅れて審査した朝の記事'});
  data.digest.source_window={...data.digest.source_window,version:3,kind:'morning',snapshot_at:stamp('2026-10-11T09:00:17')};
  changeRef(data,'body_verified_at',stamp('2026-10-11T09:00:16'));
  data.digest.reviewed_at=stamp('2026-10-11T09:02:31');
  data.digest.publish_at=data.digest.reviewed_at;
  return data;
}

test('late morning keeps fixed publication cutoff and actual snapshot/review/release times',async()=>{
  const data=recoveryMorning(),a=app();a.start();await a.reply(0,data);
  assert.match(a.html(),/遅れて審査した朝の記事/);
  const saved=JSON.parse(a.storage.get('kn_published_news_v1_ja'));
  assert.equal(saved.digest.source_window.kind,'morning');
  assert.equal(saved.digest.source_window.cutoff_at,stamp('2026-10-11T07:30:00'));
  assert.equal(saved.digest.source_window.snapshot_at,stamp('2026-10-11T09:00:17'));
  assert.equal(saved.news[0].body_verified_at,stamp('2026-10-11T09:00:16'));
  assert.equal(saved.news[0].published_date,'2026-10-10');
  assert.equal(saved.news[0].published_at,null);
  assert.equal(saved.digest.publish_at,stamp('2026-10-11T09:02:31'));
  const restored=app({'kn_published_news_v1_ja':JSON.stringify(saved)});restored.start();
  assert.match(restored.html(),/遅れて審査した朝の記事/);
});

test('malformed recovery snapshot and review chronology fail closed',()=>{
  for(const mutate of [d=>d.digest.source_window.snapshot_at=stamp('2026-10-11T07:29:59'),
    d=>d.digest.source_window.snapshot_at=stamp('2026-10-12T09:00:00'),
    d=>d.digest.source_window.kind='intraday',d=>d.digest.source_window.extra=true,
    d=>d.digest.source_window.snapshot_at=Infinity,d=>d.digest.source_window.snapshot_at=true,
    d=>d.digest.source_window.cutoff_at=stamp('2026-10-11T09:00:00'),
    d=>d.digest.source_window.snapshot_at=stamp('2026-10-11T09:00:15'),
    d=>d.digest.reviewed_at=stamp('2026-10-11T09:00:16'),
    d=>d.digest.publish_at=stamp('2026-10-11T08:00:00')]){
    const data=recoveryMorning();mutate(data);const a=app({},data);a.start();
    assert.doesNotMatch(a.html(),/遅れて審査した朝の記事/);
    assert.equal(a.storage.has('kn_published_news_v1_ja'),false);
  }
});

test('legacy morning continues to reject late verification and recovery preserves precise source cutoff',()=>{
  const legacy=recoveryMorning();delete legacy.digest.source_window.snapshot_at;delete legacy.digest.source_window.kind;legacy.digest.source_window.version=1;
  const rejected=app({},legacy);rejected.start();assert.doesNotMatch(rejected.html(),/遅れて審査した朝の記事/);
  const data=recoveryMorning();changeRef(data,'published_date','2026-10-11');changeRef(data,'publication_precision','second');
  changeRef(data,'published_at',stamp('2026-10-11T07:30:00'));changeRef(data,'selection_route','main');
  const accepted=app({},data);accepted.start();assert.match(accepted.html(),/遅れて審査した朝の記事/);
  changeRef(data,'published_at',stamp('2026-10-11T07:30:01'));
  const afterCutoff=app({},data);afterCutoff.start();assert.doesNotMatch(afterCutoff.html(),/遅れて審査した朝の記事/);
});

test('published intraday JSON is rendered immediately and persisted from API',async()=>{
  const a=app();a.start();const data=publication();await a.reply(0,data);
  assert.match(a.html(),/日中の新しい公式発表/);
  const saved=JSON.parse(a.storage.get('kn_published_news_v1_ja'));
  assert.deepEqual(saved.digest.source_window,data.digest.source_window);
  assert.equal(saved.digest.publish_at,data.digest.source_window.cutoff_at,'No artificial 30 minute morning delay');
  assert.equal(a.storage.has('kn_news_v4_ja'),false,'Published copy is not an RSS fetch record');
});

test('BOJ intraday decision renders after review and stays bound to its official host and path',async()=>{
  const data=publication({precise:false});
  changeRef(data,'source','日本銀行');
  changeRef(data,'url','https://www.boj.or.jp/mopo/mpmdeci/mpr_2026/k261011a.pdf');
  const a=app();a.start();await a.reply(0,data);
  assert.match(a.html(),/日中の新しい公式発表/);assert.match(a.html(),/日本銀行/);
  assert.equal(JSON.parse(a.storage.get('kn_published_news_v1_ja')).news[0].published_at,null);
  for(const url of ['https://www.mof.go.jp/policy/tax_policy/tax_reform/example.html',
    'https://www.boj.or.jp/about/press/koen_2026/ko261011a.htm',
    'https://www.boj.or.jp.evil.test/mopo/mpmdeci/mpr_2026/k261011a.pdf']){
    const changed=clone(data);changeRef(changed,'url',url);
    const rejected=app({},changed);rejected.start();
    assert.doesNotMatch(rejected.html(),/日中の新しい公式発表/);
    assert.equal(rejected.storage.has('kn_published_news_v1_ja'),false);
  }
});

test('date-only intraday publication preserves unknown time in embedded and cached copy',()=>{
  const data=publication({precise:false}),a=app({},data);a.start();
  assert.match(a.html(),/日中の新しい公式発表/);
  assert.match(a.html(),/datetime="2026-10-11"/);
  assert.doesNotMatch(a.html(),/2026\/10\/11 00:00/);
  const saved=JSON.parse(a.storage.get('kn_published_news_v1_ja'));
  assert.equal(saved.news[0].published_at,null);
  const restored=app({'kn_published_news_v1_ja':JSON.stringify(saved)});restored.start();
  assert.match(restored.html(),/日中の新しい公式発表/);
  assert.match(restored.html(),/datetime="2026-10-11"/);
});

test('date-only body verified before the intraday window is rejected at bootstrap and API',async()=>{
  const data=publication({precise:false});changeRef(data,'body_verified_at',data.digest.source_window.window_start-1);
  const early=app({},data);early.start();
  assert.doesNotMatch(early.html(),/日中の新しい公式発表/);
  assert.equal(early.storage.has('kn_published_news_v1_ja'),false);
  await early.reply(0,data);
  assert.doesNotMatch(early.html(),/日中の新しい公式発表/);
  assert.equal(early.storage.has('kn_published_news_v1_ja'),false);
  changeRef(data,'body_verified_at',data.digest.source_window.window_start);
  const valid=app({},data);valid.start();assert.match(valid.html(),/日中の新しい公式発表/);
});

test('same-day newer intraday release replaces morning copy and resists stale response',async()=>{
  const morning=publication({kind:'morning',precise:false,headline:'朝の審査済み記事'});
  const a=app({'kn_published_news_v1_ja':JSON.stringify(morning)});a.start();
  assert.match(a.html(),/朝の審査済み記事/);
  const current=publication();await a.reply(0,current);
  assert.match(a.html(),/日中の新しい公式発表/);assert.doesNotMatch(a.html(),/朝の審査済み記事/);
  a.advance(121);a.context.loadMorningNews(true);await a.reply(2,morning);
  assert.match(a.html(),/日中の新しい公式発表/);
  assert.equal(JSON.parse(a.storage.get('kn_published_news_v1_ja')).digest.headline,current.digest.headline);
});

test('a later intraday revision wins over an earlier same-day intraday edition',async()=>{
  const early=publication(),later=publication({cutoff:stamp('2026-10-11T14:00:37'),headline:'後から審査した記事'});
  const a=app({'kn_published_news_v1_ja':JSON.stringify(early)});a.start();await a.reply(0,later);
  assert.match(a.html(),/後から審査した記事/);
  a.advance(121);a.context.loadMorningNews(true);await a.reply(2,early);
  assert.match(a.html(),/後から審査した記事/);
});

test('malformed v2 windows cannot be rendered or cached',()=>{
  const variants=[w=>w.kind='morning',w=>w.version=true,w=>w.version=3,w=>w.window_start++,
    w=>w.cutoff_at=stamp('2026-10-11T08:59:59'),w=>w.cutoff_at=stamp('2026-10-11T23:00:00'),
    w=>w.cutoff_at=stamp('2026-10-10T13:20:11'),w=>w.cutoff_at=stamp('2026-10-12T13:20:11'),
    w=>w.edition_date='2026-10-10',w=>w.edition_date='2026-02-30',w=>w.cutoff_at=null,
    w=>w.carryover_start=w.window_start,w=>delete w.kind,w=>w.extra='untrusted'];
  for(const mutate of variants){const data=publication();mutate(data.digest.source_window);const a=app({},data);a.start();
    assert.doesNotMatch(a.html(),/日中の新しい公式発表/);assert.equal(a.storage.has('kn_published_news_v1_ja'),false);}
});

test('invalid dates, invented time, correction routes and deferrals cannot bypass intraday provenance',()=>{
  const variants=[d=>changeRef(d,'published_date','2026-10-10'),d=>changeRef(d,'published_date','2026-10-12'),
    d=>changeRef(d,'published_at',d.digest.source_window.window_start-1),
    d=>changeRef(d,'published_at',d.digest.source_window.cutoff_at+1),
    d=>changeRef(d,'body_verified_at',d.digest.source_window.cutoff_at+1),
    d=>changeRef(d,'selection_route','main'),d=>changeRef(d,'selection_route','date_only'),
    d=>changeRef(d,'selection_route','correction'),d=>changeRef(d,'selection_route','deferred'),
    d=>changeRef(d,'deferred_from','2026-10-10'),d=>changeRef(d,'deferred_reason','omitted'),
    d=>{changeRef(d,'publication_precision','day');changeRef(d,'published_at',stamp('2026-10-11T00:00:00'));},
    d=>changeRef(d,'body_sha256','a'.repeat(63)),d=>changeRef(d,'url','https://example.test/item'),
    d=>changeRef(d,'title','原'.repeat(1001))];
  for(const mutate of variants){const data=publication();mutate(data);const a=app({},data);a.start();
    assert.doesNotMatch(a.html(),/日中の新しい公式発表/);assert.equal(a.storage.has('kn_published_news_v1_ja'),false);}
});

test('early review, early publication, changed detail metadata and oversized article count are rejected',()=>{
  const variants=[d=>d.digest.reviewed_at=d.digest.source_window.cutoff_at-1,
    d=>d.digest.publish_at=d.digest.source_window.cutoff_at-1,d=>delete d.digest.publish_at,
    d=>d.digest.publish_at=stamp('2026-10-12T00:00:00'),
    d=>d.digest.article_summaries[0].body_sha256='b'.repeat(64),
    d=>{for(let i=1;i<4;i++){const ref={...d.news[0],url:d.news[0].url+'#'+i};d.news.push(ref);d.digest.article_refs.push(ref);d.digest.article_summaries.push({...ref,headline:'記事'+i,summary:'内容'});}}];
  for(const mutate of variants){const data=publication();mutate(data);const a=app({},data);a.start();
    assert.doesNotMatch(a.html(),/日中の新しい公式発表/);assert.equal(a.storage.has('kn_published_news_v1_ja'),false);}
});

test('intraday nine and last daytime second are accepted with precise publication boundaries',()=>{
  for(const cutoff of [stamp('2026-10-11T09:00:00'),stamp('2026-10-11T22:59:59')]){
    const data=publication({cutoff});changeRef(data,'published_at',data.digest.source_window.window_start);
    const a=app({},data,stamp('2026-10-11T23:00:00'));a.start();assert.match(a.html(),/日中の新しい公式発表/);
    changeRef(data,'published_at',cutoff);const b=app({},data,stamp('2026-10-11T23:00:00'));b.start();
    assert.match(b.html(),/日中の新しい公式発表/);
  }
});

test('morning v1 retains source precision and eight oclock minimum release',()=>{
  const data=publication({kind:'morning',precise:false,headline:'朝版の公式記事'}),a=app({},data);a.start();
  assert.match(a.html(),/朝版の公式記事/);
  data.digest.publish_at=stamp('2026-10-11T07:59:59');const b=app({},data);b.start();
  assert.doesNotMatch(b.html(),/朝版の公式記事/);assert.equal(b.storage.has('kn_published_news_v1_ja'),false);
});

function fsaPublication(options={}){
  const data=publication({precise:false,headline:'金融庁の確認済み新記事',...options});
  const day=data.news[0].published_date.replace(/-/g,'');
  changeRef(data,'source','金融庁');
  changeRef(data,'title','金融制度の運用について');
  changeRef(data,'url','https://www.fsa.go.jp/news/r8/hoken/'+day+'/'+day+'.html');
  return data;
}

function caoPublication(options={},override={}){
  const data=publication({precise:false,headline:'内閣府の確認済み月例経済報告',...options});
  const day=data.news[0].published_date.replace(/-/g,'');
  const month=Number(day.slice(4,6));
  changeRef(data,'source','内閣府');
  changeRef(data,'title',override.title||'月例経済報告（'+month+'月）');
  changeRef(data,'url',override.url||'https://www5.cao.go.jp/keizai3/getsurei/'+day.slice(0,4)+'/'+day.slice(4)+'getsurei/main.pdf');
  return data;
}

function mhlwPublication(options={},override={}){
  const data=publication({precise:false,headline:'厚生労働省の確認済み毎月勤労統計',...options});
  const day=data.news[0].published_date.replace(/-/g,'');
  const year=Number(day.slice(0,4)),month=Number(day.slice(4,6));
  const yymm=day.slice(2,4)+day.slice(4,6);
  const wide=String(month).replace(/\d/g,d=>String.fromCharCode(0xff10+Number(d)));
  changeRef(data,'source','厚生労働省');
  changeRef(data,'title',override.title||'毎月勤労統計調査ー'+year+'（令和'+(year-2018)+'）年'+wide+'月分結果確報');
  changeRef(data,'url',override.url||'https://www.mhlw.go.jp/toukei/itiran/roudou/monthly/r'+String(year-2018).padStart(2,'0')+'/'+yymm+'r/'+yymm+'r.html');
  return data;
}

test('Labour ministry monthly survey renders only with its dated page path, same-month title and date-only metadata',async()=>{
  for(const kind of ['morning','intraday']){
    const data=mhlwPublication({kind}),a=app();a.start();await a.reply(0,data);
    assert.match(a.html(),/厚生労働省の確認済み毎月勤労統計/);
    assert.match(a.html(),/>厚生労働省 ↗<\/a>/);
    assert.doesNotMatch(a.html(),/ 00:00|1970/);
  }
  const day=publication({precise:false}).news[0].published_date.replace(/-/g,'');
  const yymm=day.slice(2,4)+day.slice(4,6),era=String(Number(day.slice(0,4))-2018).padStart(2,'0');
  for(const override of [
    {url:'https://www.mhlw.go.jp/stf/newpage_77700.html'},
    {url:'https://www.mhlw.go.jp/toukei/itiran/roudou/monthly/r'+era+'/'+yymm+'r/dl/pdf'+yymm+'r.pdf'},
    {url:'https://www.mhlw.go.jp/toukei/itiran/roudou/monthly/r'+era+'/'+yymm+'r/'+yymm.slice(0,2)+'13r.html'},
    {url:'https://www.mhlw.go.jp/toukei/itiran/roudou/monthly/r01/'+yymm+'r/'+yymm+'r.html'},
    {url:'https://www.cao.go.jp/toukei/itiran/roudou/monthly/r'+era+'/'+yymm+'r/'+yymm+'r.html'},
    {title:'毎月勤労統計調査（全国調査）における公表値の訂正等について'}]){
    const data=mhlwPublication({kind:'intraday'},override),a=app();a.start();await a.reply(0,data);
    assert.doesNotMatch(a.html(),/厚生労働省の確認済み毎月勤労統計/);
  }
});

test('Cabinet Office monthly report renders only with its dated PDF path, month title and date-only metadata',async()=>{
  for(const kind of ['morning','intraday']){
    const data=caoPublication({kind}),a=app();a.start();await a.reply(0,data);
    assert.match(a.html(),/内閣府の確認済み月例経済報告/);
    assert.match(a.html(),/>内閣府 ↗<\/a>/);
    assert.doesNotMatch(a.html(),/ 00:00|1970/);
  }
  const day=publication({precise:false}).news[0].published_date.replace(/-/g,'');
  for(const override of [
    {url:'https://www5.cao.go.jp/keizai3/getsurei/getsurei-index.html'},
    {url:'https://www5.cao.go.jp/keizai3/getsurei/'+day.slice(0,4)+'/'+day.slice(4)+'getsurei/other.pdf'},
    {url:'https://www5.cao.go.jp/keizai3/getsurei/2020/0101getsurei/main.pdf'},
    {url:'https://www.cao.go.jp/keizai3/getsurei/'+day.slice(0,4)+'/'+day.slice(4)+'getsurei/main.pdf'},
    {title:'景気動向指数'}]){
    const data=caoPublication({kind:'intraday'},override),a=app();a.start();await a.reply(0,data);
    assert.doesNotMatch(a.html(),/内閣府の確認済み月例経済報告/);
  }
});

test('reviewed FSA morning and intraday editions render from API and saved copy with real date-only metadata',async()=>{
  for(const kind of ['morning','intraday']){
    const data=fsaPublication({kind}),a=app();a.start();await a.reply(0,data);
    assert.match(a.html(),/金融庁の確認済み新記事/);
    assert.match(a.html(),/金融庁/);
    assert.match(a.html(),new RegExp('datetime="'+data.news[0].published_date+'"'));
    assert.doesNotMatch(a.html(),/2026\/10\/(?:10|11) 00:00/);
    const saved=JSON.parse(a.storage.get('kn_published_news_v1_ja'));
    assert.equal(saved.news[0].published_at,null);
    assert.deepEqual(saved.digest,data.digest);
    const embedded=app({},data);embedded.start();assert.match(embedded.html(),/金融庁の確認済み新記事/);
    const restored=app({'kn_published_news_v1_ja':JSON.stringify(saved)});restored.start();
    assert.match(restored.html(),/金融庁の確認済み新記事/);
    for(const html of [a.html(),embedded.html(),restored.html()]){
      const front=html.split('<details class="read-more"')[0];
      assert.doesNotMatch(html,/class="news-info"|class="article-sources"/,'Publication facts need no separate information disclosure');
      assert.match(front,/class="news-publication-source"/,'The original date and source remain visible with the news before any expansion');
      assert.ok(front.includes('datetime="'+data.news[0].published_date+'"'));
      assert.ok(front.includes('>'+data.news[0].published_date.replace(/-/g,'/')+' 発表</time>'));
      assert.ok(front.includes('href="'+data.news[0].url+'"'));
      assert.match(front,/>金融庁 ↗<\/a>/);
      assert.match(front,/発表日時と出典/);
      assert.doesNotMatch(front,/1970| 00:00|JST/,'A confirmed date does not invent a publication time');
    }
  }
});

test('FSA source identity, narrow paths, dated URL and title scope are not broadened for display',()=>{
  const variants=[
    d=>changeRef(d,'url','https://www.fsa.go.jp.evil.test/news/r8/hoken/20261011/20261011.html'),
    d=>changeRef(d,'url','https://www.mof.go.jp/news/r8/hoken/20261011/20261011.html'),
    d=>changeRef(d,'url','https://www.fsa.go.jp/ordinary/index.html'),
    d=>changeRef(d,'url','https://www.fsa.go.jp/news/r8/hoken/20261011/01.pdf'),
    d=>changeRef(d,'url','https://www.fsa.go.jp/news/r8/unknown/20261011/20261011.html'),
    d=>changeRef(d,'url','https://www.fsa.go.jp/news/r8/hoken/20261010/20261010.html'),
    d=>changeRef(d,'url',d.news[0].url+'?source=unverified'),
    d=>changeRef(d,'title','金融制度の訂正について'),
    d=>changeRef(d,'title','金融制度の説明会の開催予定'),
    d=>changeRef(d,'title','金融制度を更新しました'),
    d=>changeRef(d,'title','参考資料について'),
    d=>changeRef(d,'title','金融'+'原'.repeat(1000))
  ];
  for(const mutate of variants){
    const data=fsaPublication();mutate(data);const a=app({},data);a.start();
    assert.doesNotMatch(a.html(),/金融庁の確認済み新記事/);
    assert.equal(a.storage.has('kn_published_news_v1_ja'),false);
  }
});

test('FSA display keeps publication precision, future and source-window review guards intact',async()=>{
  const variants=[
    d=>{changeRef(d,'publication_precision','second');changeRef(d,'published_at',stamp('2026-10-11T12:00:00'));},
    d=>changeRef(d,'published_at',stamp('2026-10-11T00:00:00')),
    d=>{changeRef(d,'published_date','2026-10-12');changeRef(d,'url','https://www.fsa.go.jp/news/r8/hoken/20261012/20261012.html');},
    d=>changeRef(d,'body_verified_at',d.digest.source_window.cutoff_at+1),
    d=>changeRef(d,'body_verified_at',d.digest.source_window.window_start-1),
    d=>d.digest.reviewed_at=d.digest.source_window.cutoff_at-1,
    d=>d.digest.publish_at=stamp('2026-10-11T18:00:01'),
    d=>d.digest.article_summaries[0].body_sha256='b'.repeat(64),
    d=>d.digest.source_window.extra='unreviewed'
  ];
  for(const mutate of variants){
    const data=fsaPublication();mutate(data);const a=app({},data);a.start();await a.reply(0,data);
    assert.doesNotMatch(a.html(),/金融庁の確認済み新記事/);
    assert.equal(a.storage.has('kn_published_news_v1_ja'),false);
  }
});

test('a newer FSA publication supersedes stored morning copy and an older API response cannot undo it',async()=>{
  const morning=publication({kind:'morning',precise:false,headline:'朝の既存記事'});
  const current=fsaPublication(),a=app({'kn_published_news_v1_ja':JSON.stringify(morning)});a.start();
  assert.match(a.html(),/朝の既存記事/);await a.reply(0,current);
  assert.match(a.html(),/金融庁の確認済み新記事/);assert.doesNotMatch(a.html(),/朝の既存記事/);
  a.advance(121);a.context.loadMorningNews();await a.reply(2,morning);
  assert.match(a.html(),/金融庁の確認済み新記事/);
  assert.equal(JSON.parse(a.storage.get('kn_published_news_v1_ja')).digest.headline,current.digest.headline);
});
