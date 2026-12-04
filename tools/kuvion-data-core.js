/* Kuvion — слой данных v2: демо-база + боевой API KuvionData.
   ЕДИНЫЙ ИСТОЧНИК ДЕМО-ДАННЫХ: scripts/kuvion-data/db.js (сборка —
   assemble_db.py -> emit.js -> patch.py -> build_prod.py).
   Боевой бэкенд: репозиторий kuvion-api, контракт пространств —
   docs/API.md (эндпоинты /api/v1/spaces/*). Править демо-данные здесь
   нельзя — только через scripts/kuvion-data/.

   РЕЖИМЫ (v2, «живой» запуск):
   • LIVE — бэкенд доступен. Адрес API ищется по цепочке:
       1) localStorage «kuvion_api_url» (ручное переопределение,
          например KuvionData.setApiUrl('https://xxx.trycloudflare.com'));
       2) файл /api-url.json того же источника (его публикует лаунчер
          kuvion-api: scripts/publish_url.py — адрес туннеля Cloudflare);
       3) по умолчанию http://127.0.0.1:8000 (локальный запуск).
     Страницы подключаются через part()/start() (см. блок BOOT ниже) —
     код после точки входа данных переносится внутрь KuvionData.part().
   • DEMO — бэкенд недоступен или вернул ошибку (в т.ч. 401 для
     личных страниц без входа): пространство берётся из демо-базы db.js,
     сайт продолжает работать как раньше. Переключение бесшовное:
     KuvionData.mode === 'live' | 'demo'.

   АВТОРИЗАЦИЯ: если в localStorage «kuvion_auth» лежит {access:...},
   токен автоматически прикладывается ко всем запросам (заголовок
   Authorization: Bearer). */
window.KuvionData=(function(){
"use strict";

/* ---------- адрес API ---------- */
var DEFAULT_API='http://127.0.0.1:8000';
var basePromise=null;

function storedBase(){
  try{var v=localStorage.getItem('kuvion_api_url');return (v||'').trim()||null}
  catch(e){return null}
}
function findBase(){
  if(basePromise)return basePromise;
  var stored=storedBase();
  basePromise=(stored?Promise.resolve(stored):fetch('/api-url.json',{cache:'no-store'})
    .then(function(r){return r.ok?r.json():null})
    .catch(function(){return null})
    .then(function(j){
      return (j&&typeof j.apiUrl==='string'&&j.apiUrl.trim())||DEFAULT_API;
    }))
    .then(function(b){return String(b).replace(/\/+$/,'')});
  return basePromise;
}
function setApiUrl(url){
  try{
    if(url)localStorage.setItem('kuvion_api_url',String(url).replace(/\/+$/,''));
    else localStorage.removeItem('kuvion_api_url');
  }catch(e){}
  basePromise=null;
  return url?('api-url: '+url+' (перезагрузите страницу)'):'api-url сброшен (перезагрузите страницу)';
}

/* ---------- токен авторизации (если вход уже выполнен) ---------- */
function authToken(){
  try{
    var raw=localStorage.getItem('kuvion_auth');
    if(!raw)return null;
    var j=JSON.parse(raw);
    return (j&&j.access)?j.access:null;
  }catch(e){return null}
}

/* ---------- вызов пространства бэкенда ---------- */
var live=false;   /* стал ли хоть один запрос живым */

function call(space,params){
  return findBase().then(function(base){
    var qs=params?new URLSearchParams(params).toString():'';
    var headers={};
    var tok=authToken();
    if(tok)headers.Authorization='Bearer '+tok;
    return fetch(base+'/api/v1/spaces/'+space+(qs?'?'+qs:''),{headers:headers})
      .then(function(r){
        if(!r.ok)throw new Error('HTTP '+r.status);
        return r.json();
      });
  });
}
function urlParam(name){
  try{return new URLSearchParams(location.search).get(name)||''}catch(e){return ''}
}
/* ---------- запросы вне пространств (плееры и др.) ----------
   Тот же адрес и токен, но путь передаётся целиком. Ошибки
   бэкенда приходят в формате {"error":{"code","message"}} —
   вытаскиваем message, чтобы тосты были внятными */
function callApi(path,opts){
  opts=opts||{};
  return findBase().then(function(base){
    var headers={};
    if(opts.method&&opts.body)headers['Content-Type']='application/json';
    var tok=authToken();
    if(tok)headers.Authorization='Bearer '+tok;
    return fetch(base+path,{method:opts.method||'GET',headers:headers,
      body:opts.body?JSON.stringify(opts.body):undefined})
      .then(function(r){
        return r.json().catch(function(){return null}).then(function(j){
          if(!r.ok){
            var msg=(j&&j.error&&j.error.message)||(j&&j.detail)||('HTTP '+r.status);
            throw new Error(msg);
          }
          return j;
        });
      });
  });
}
function loadSpace(space,params){
  return call(space,params).then(function(data){
    live=true;
    return data;
  },function(e){
    console.warn('[kuvion-data] «'+space+'»: бэкенд недоступен ('+e.message+') — рисуем из демо-базы');
    return page(space);
  });
}

/* ---------- api: методы страниц (контракт = пространство демо-базы) ---------- */
var api={
  home:function(){return loadSpace('home')},
  catalog:function(limit){return loadSpace('catalog',limit?{limit:limit}:{})},
  title:function(id){return loadSpace('title',{id:id||urlParam('id')||''})},
  manga:function(){return loadSpace('manga')},
  mylist:function(){return loadSpace('mylist')},
  collections:function(){return loadSpace('collections')},
  collnew:function(){return loadSpace('collnew')},
  schedule:function(){return loadSpace('schedule')},
  search:function(q){return loadSpace('search',{q:q||urlParam('q')||''})},
  notifs:function(){return loadSpace('notifs')},
  person:function(id,mode){
    return loadSpace('person',{
      id:id||urlParam('id')||'',
      mode:mode||urlParam('mode')||'people'
    });
  },
  profile:function(){return loadSpace('profile')},
  settings:function(){return loadSpace('settings')},
  plus:function(){return loadSpace('plus')},
  colls:function(){return loadSpace('colls')},
  /* плееры тайтла и ссылка на поток — вне пространств (callApi):
     доступны без входа, прогресс просмотра — отдельно */
  players:function(id){return callApi('/api/v1/titles/'+encodeURIComponent(id)+'/players')},
  resolve:function(data){return callApi('/api/v1/players/resolve',{method:'POST',body:data||{}})}
};

/* ---------- демо-база (снимок пространств) ---------- */
function resolve(key){
  return new Promise(function(ok,fail){try{ok(page(key))}catch(e){fail(e)}});
}
/* Снимок пространства: страницы получают копию и не могут испортить базу,
   а общие объекты (tp === titles.aot, тайтлы в нескольких рядах)
   сохраняют идентичность ссылок — как в исходных данных. */
function deepClone(x,memo){
  if(Array.isArray(x)){
    if(memo.has(x))return memo.get(x);
    var a=[];memo.set(x,a);
    for(var i=0;i<x.length;i++)a[i]=deepClone(x[i],memo);
    return a;
  }
  if(x&&typeof x==='object'){
    if(memo.has(x))return memo.get(x);
    var o={};memo.set(x,o);
    for(var k in x)if(Object.prototype.hasOwnProperty.call(x,k))o[k]=deepClone(x[k],memo);
    return o;
  }
  return x;
}
function page(key){
  var db=(window.KuvionData&&window.KuvionData._db)||{};
  if(!(key in db))throw new Error('KuvionData: в базе нет пространства «'+key+'»');
  return deepClone(db[key],new Map());
}

/* ---------- BOOT: подключение страниц к данным ---------- */
/* Страница (после патча live-режима) устроена так:

    KuvionData.part(['home'],function(KUV){ …код после точки входа данных… });
    KuvionData.part([],function(){ …остальная инициализация страницы… });
    KuvionData.start(['home']);

   start() параллельно грузит пространства (api.*); как только всё
   готово — запускает части по порядку, передавая в каждую её данные.
   Пока грузится — страница стоит на «скелетоне» разметки; при недоступном
   бэкенде данные мгновенно берутся из демо-базы. */
var parts=[];

function part(spaces,fn){
  fn.spaces=spaces||[];
  parts.push(fn);
  return fn;
}
function start(spaces){
  spaces=spaces||[];
  Promise.all(spaces.map(function(s){return api[s]()}))
    .then(function(datas){
      var bySpace={};
      spaces.forEach(function(s,i){bySpace[s]=datas[i]});
      parts.forEach(function(fn){
        var args=fn.spaces.map(function(s){return bySpace[s]});
        try{fn.apply(null,args)}
        catch(e){console.error('[kuvion-data] часть страницы упала:',e)}
      });
    })
    .catch(function(e){console.error('[kuvion-data] start:',e)});
}

/* Последовательная загрузка внешних скриптов после инициализации
   страницы (kuvion-search.js и kuvion-auth.js ждут хелперы страницы). */
function loadAssets(srcs,done){
  var i=0;
  (function next(){
    if(i>=srcs.length){done&&done();return}
    var s=document.createElement('script');
    s.src=srcs[i++];
    s.onload=next;
    s.onerror=function(){console.warn('[kuvion-data] не загрузился '+s.src);next()};
    document.head.appendChild(s);
  })();
}

return {
  api:api,
  page:page,
  part:part,
  start:start,
  loadAssets:loadAssets,
  setApiUrl:setApiUrl,
  get mode(){return live?'live':'demo'},
  version:'2.1 · live + демо-фолбэк (плееры из бэкенда)',
  _db:{}
};
})();
