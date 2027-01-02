/* Kuvion — слой данных v3.7: ТОЛЬКО боевой API KuvionData.
   Демо-данных на сайте больше нет (решение владельца): все данные
   приходят с бэкенда kuvion-api — пространства /api/v1/spaces/*,
   каталог /api/v1/titles, поиск /api/v1/search, комментарии
   /api/v1/comments/*, уведомления /api/v1/users/me/notifications.

   v3.7 (самооживание — вкладка «через долгое время» оживает сама):
   • стойкий кэш главных пространств (localStorage): если бэкенд
     недоступен, страница НЕ пустая, а со свежесохранёнными данными
     (как лента YouTube при обрыве сети) — статус-бар снизу честно
     говорит «показаны сохранённые данные»;
   • лесница boot-ретраев удлинена до ~10 минут (GitHub Pages
     пересобирает api-url.json до нескольких минут — раньше за ~53 с
     boot сдавался и страница оставалась пустой до ручного F5);
   • когда сервер ожил: страница с onData-хуком (главная) дорисовывается
     НА ЖИВО — без перезагрузки; остальные — сами аккуратно
     перезагружаются (не сносим ввод, не чаще раза в 45 с);
   • возврат на вкладку / появление сети — проба сразу, не ждём таймер.

   v3.6 (самолечение без F5 — рестарт бэкенда/смена туннеля):
   • boot-запросы пространств (start()) при сети/5xx повторяются с
     нарастающей паузой (~53 с), каждый раз перечитывая api-url.json
     мимо кэшей: пока GitHub Pages пересобирает новый адрес туннеля,
     страница стоит на скелетоне, а не пустая;
   • «воскреситель»: если и после этого данных нет, раз в 30 с (и
     сразу при возврате на вкладку) проверяется /api/v1/health —
     сервер ожил, страница сама перезагружается (SWR-кэш прогрет),
     пользователю не нужно нажимать F5.

   v3.5 (страница «История» + фильмография актёров):
   • api.history()/historyDelete()/historyClear() — история просмотров
     аккаунта (GET/DELETE /api/v1/history): страница /history/ рисует
     карточки с датой просмотра и крестиком удаления;
   • api.person() теперь может вернуть filmPending=true — фильмография
     актёра дособирается с Кинопоиска фоном, страница персоны
     перезапрашивает пространство и дорисовывает ленту сам.

   v3.4 (живая досборка холодного тайтла):
   • api.title(id, fresh=true) тянет пространство МИМО SWR-кэша —
     страница тайтла так дорисовывает секции (кадры/хронология/
     похожее/актёры) пока бэкенд собирает их с Кинопоиска (флаг
     extrasPending в ответе); успех всё равно ложится в кэш.

   v3.3 (скорость страницы тайтла):
   • адрес API: последний рабочий туннель помнится 5 минут в
     localStorage — страница сразу ходит в API, api-url.json
     сверяется фоном (круг через CDN GitHub Pages больше не
     добавляется к каждой загрузке);
   • SWR-кэш ответов /spaces/title и /spaces/colls на вкладку
     (sessionStorage): перезагрузка и повторное открытие тайтла
     рисуются мгновенно, свежие данные догоняют фоном;
   • предзагрузка: наведение на карточку тянет /spaces/title?id=…
     заранее — клик открывает страницу тайтла без «скелетонов»;
   • mylistSave точечно патчит закэшированный ответ (статус не
     откатывается перезагрузкой в пределах TTL).

   v3.2: api-url.json всегда читается свежим (уникальный query — мимо
   кэша браузера и CDN GitHub Pages, который держал файл до ~10 минут:
   после рестарта туннеля сайт ходил на мёртвый старый адрес и был
   «пустым», пока кэш не протухнет) + самолечение: при недоступном
   бэкенде GET-запрос один раз перечитывает api-url.json и повторяется.

   РЕЖИМЫ (v3):
   • LIVE — бэкенд доступен. Адрес API ищется по цепочке:
       1) localStorage «kuvion_api_url» (ручное переопределение,
          например KuvionData.setApiUrl('https://xxx.trycloudflare.com'));
       2) файл /api-url.json того же источника (его публикует лаунчер
          kuvion-api: scripts/publish_url.py — адрес туннеля Cloudflare);
       3) по умолчанию http://127.0.0.1:8000 (локальный запуск).
     Страницы подключаются через part()/start() (см. блок BOOT ниже) —
     код после точки входа данных переносится внутрь KuvionData.part().
   • EMPTY — бэкенд недоступен или вернул ошибку (в т.ч. 401 для
     личных страниц без входа): страница получает ПУСТОЙ скелет
     пространства той же формы и рисует пустое состояние. Фейкового
     контента больше нет: KuvionData.mode === 'live' | 'demo'.

   АВТОРИЗАЦИЯ: если в localStorage «kuvion_auth» лежит {access:...},
   токен автоматически прикладывается ко всем запросам (заголовок
   Authorization: Bearer). */
window.KuvionData=(function(){
"use strict";

/* ---------- адрес API ---------- */
var DEFAULT_API='http://127.0.0.1:8000';
var basePromise=null;
var baseSource='';   /* manual | file | default — откуда взят текущий адрес */

/* последний рабочий адрес туннеля: api-url.json лежит за CDN GitHub
   Pages (Fastly, до ~10 минут) — его чтение добавляло круг к КАЖДОЙ
   загрузке страницы. Теперь адрес помним 5 минут (BASE_TTL): идём
   в API сразу, а api-url.json сверяем фоном — туннель сменился,
   следующий заход уже на свежий адрес; умерший адрес лечит
   самолечение withBaseRetry (GET повторяется после перечитывания) */
var BASE_CACHE_KEY='kuvion_api_url_cached';
var BASE_TTL=5*60*1000;

function storedBase(){
  try{var v=localStorage.getItem('kuvion_api_url');return (v||'').trim()||null}
  catch(e){return null}
}
function readBaseCache(){
  try{
    var j=JSON.parse(localStorage.getItem(BASE_CACHE_KEY)||'null');
    return (j&&typeof j.url==='string'&&j.url)?j:null;
  }catch(e){return null}
}
function writeBaseCache(b){
  b=normalizeBase(b);
  /* дефолт 127.0.0.1 — не «настоящий» туннель, в кэш не кладём */
  if(b!==DEFAULT_API){try{localStorage.setItem(BASE_CACHE_KEY,JSON.stringify({url:b,ts:Date.now()}))}catch(e){}}
  return b;
}
function refreshBaseQuiet(){
  /* фоновая сверка api-url.json: обновляет ТОЛЬКО кэш для следующей
     загрузки — текущий basePromise не трогаем (запросы этой страницы
     продолжают идти на прежний адрес; если он умер — их подхватит
     самолечение withBaseRetry через refreshBase) */
  return fetchApiUrl().then(function(b){writeBaseCache(b);return b;})
    .catch(function(){return null});
}
function fetchApiUrl(){
  /* Уникальный query — мимо кэша браузера И CDN GitHub Pages (Fastly
     держит api-url.json до ~10 минут): Quick Tunnel выдаёт новый адрес
     при каждом рестарте бэкенда, а закэшированный старый адрес держал
     сайт пустым, пока кэш не протухнет. */
  return fetch('/api-url.json?ts='+Date.now(),{cache:'no-store'})
    .then(function(r){return r.ok?r.json():null})
    .catch(function(){return null})
    .then(function(j){
      return (j&&typeof j.apiUrl==='string'&&j.apiUrl.trim())||DEFAULT_API;
    });
}
function normalizeBase(b){return String(b).replace(/\/+$/,'')}
function findBase(){
  if(basePromise)return basePromise;
  var stored=storedBase();
  if(stored){
    baseSource='manual';
    basePromise=Promise.resolve(stored);
  }else{
    baseSource='file';
    var cached=readBaseCache();
    if(cached&&Date.now()-cached.ts<BASE_TTL){
      /* свежий сохранённый адрес: сразу идём в API, файл сверяем фоном */
      basePromise=Promise.resolve(normalizeBase(cached.url));
      refreshBaseQuiet();
    }else{
      basePromise=fetchApiUrl().then(writeBaseCache);
    }
  }
  return basePromise.then(function(b){
    b=normalizeBase(b);
    if(baseSource==='file'&&b===DEFAULT_API)baseSource='default';
    return b;
  });
}
function refreshBase(){
  /* Перечитать api-url.json: туннель сменил адрес, старый умер. */
  baseSource='file';
  basePromise=fetchApiUrl().then(writeBaseCache);
  return basePromise.then(function(b){
    if(baseSource==='file'&&b===DEFAULT_API)baseSource='default';
    return b;
  });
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
/* свежая пара токенов от бэкенда (смена пароля, «выйти везде») —
   кладём её в хранилище сеанса тем же форматом, что kuvion-auth */
function authStoreTokens(t){
  try{
    if(!t||!t.accessToken)return t;
    var payload={access:t.accessToken,refresh:t.refreshToken,user:t.user||null};
    localStorage.setItem('kuvion_auth',JSON.stringify(payload));
  }catch(e){}
  return t;
}

/* ---------- вызов пространства бэкенда ---------- */
var live=false;   /* стал ли хоть один запрос живым */

function httpError(status,msg){
  var e=new Error(msg||('HTTP '+status));
  e.status=status;
  return e;
}
/* Вызов к API с самолечением адреса: если бэкенд недоступен (туннель
   сменил адрес после рестарта, а страница ещё держит старый),
   перечитываем api-url.json и пробуем второй раз. Только для GET
   (повторный POST мог бы задвоить действие) и только когда адрес
   пришёл из api-url.json — вручную заданный адрес не трогаем. */
function withBaseRetry(doFetch,method){
  var m=(method||'GET').toUpperCase();
  var oldBase=null;
  return findBase().then(function(base){
    oldBase=base;
    return doFetch(base).catch(function(err){
      if(m!=='GET')throw err;
      if(baseSource!=='file')throw err;
      if(err&&err.status&&err.status<500)throw err;   /* 4xx — не лечим */
      return refreshBase().then(function(nb){
        if(nb===oldBase)throw err;   /* api-url.json ещё прежний (Pages пересобирается) */
        return doFetch(nb);
      });
    });
  });
}

function call(space,params){
  var qs=params?new URLSearchParams(params).toString():'';
  return withBaseRetry(function(base){
    var headers={};
    var tok=authToken();
    if(tok)headers.Authorization='Bearer '+tok;
    return fetch(base+'/api/v1/spaces/'+space+(qs?'?'+qs:''),{headers:headers})
      .then(function(r){
        if(!r.ok)throw httpError(r.status);
        return r.json();
      });
  });
}
function urlParam(name){
  try{
    var v=new URLSearchParams(location.search).get(name);
    if(v)return v;
    /* красивые адреса /title/<id> и /person/<id>: id живёт в пути.
       Страница тайтла при живом входе заменяет адрес на такой путь
       (history.replaceState) — параметры при этом не теряются. */
    if(name==='id'){
      var m=location.pathname.match(/\/(?:title|person)\/(\d+)/);
      if(m)return m[1];
    }
    return '';
  }catch(e){return ''}
}
/* ---------- запросы вне пространств (плееры и др.) ----------
   Тот же адрес и токен, но путь передаётся целиком. Ошибки
   бэкенда приходят в формате {"error":{"code","message"}} —
   вытаскиваем message, чтобы тосты были внятными */
function callApi(path,opts){
  opts=opts||{};
  return withBaseRetry(function(base){
    var headers={};
    if(opts.method&&opts.body)headers['Content-Type']='application/json';
    var tok=authToken();
    if(tok)headers.Authorization='Bearer '+tok;
    return fetch(base+path,{method:opts.method||'GET',headers:headers,
      body:opts.body?JSON.stringify(opts.body):undefined,
      keepalive:!!opts.keepalive})
      .then(function(r){
        return r.json().catch(function(){return null}).then(function(j){
          if(!r.ok){
            var msg=(j&&j.error&&j.error.message)||(j&&j.detail)||('HTTP '+r.status);
            throw httpError(r.status,msg);
          }
          live=true;   /* любой живой ответ означает LIVE-режим */
          return j;
        });
      });
  },opts.method);
}
/* ---------- SWR-кэш пространств (sessionStorage) ----------
   Страница тайтла открывается по /spaces/title?id=… — это два круга
   через туннель (api-url.json + сам запрос), и на каждый заход они
   повторялись: «скелетоны» висели заметно, перезагрузка — та же
   пауза. Теперь ответы title/colls кэшируются на ВКЛАДКУ (живут
   дольше страницы): повторное открытие и перезагрузка рисуются
   мгновенно из кэша, а свежие данные догоняют фоном и обновляют кэш
   (следующая загрузка — уже с ними). Мой список обновляет кэш на
   лету (mylistSave патчит сохранённый ответ). TTL короткий, чтобы
   статусы «моего списка» не задерживались больше пары минут. */
var SPACE_TTL={title:120000,colls:300000};   /* ms: 2 мин — тайтл, 5 мин — подборки */
var SPACE_CACHE_PREFIX='kuvion_spc_';
var SPACE_CACHE_MAX=6;   /* записей в кэше вкладки — не даём распухать */

function spaceCacheKey(space,params){
  if(!SPACE_TTL[space])return null;
  var id=params&&params.id!=null?String(params.id):'';
  /* гость и вошедший получают разные ответы (статусы/прогресс),
     сессия тоже меняет выдачу — различаем ключи грубо: guest|user */
  return SPACE_CACHE_PREFIX+space+'_'+(authToken()?'u':'g')+'_'+id;
}
function spaceCacheRead(key,ttl){
  try{
    var j=JSON.parse(sessionStorage.getItem(key)||'null');
    if(!j||!j.ts||Date.now()-j.ts>ttl)return null;
    /* отдаём копию: страница мутирует данные (COLL_SEED.unshift и т.п.),
       кэш остаётся нетронутым — как у демо-снимка deepClone */
    return (typeof structuredClone==='function')?structuredClone(j.d):JSON.parse(JSON.stringify(j.d));
  }catch(e){return null}
}
function spaceCacheWrite(key,data){
  try{
    sessionStorage.setItem(key,JSON.stringify({ts:Date.now(),d:data}));
    /* LRU: старые записи вкладки подрезаем */
    var seen=[];
    for(var i=0;i<sessionStorage.length;i++){
      var k=sessionStorage.key(i);
      if(k&&k.indexOf(SPACE_CACHE_PREFIX)===0){
        var ts=0;
        try{ts=JSON.parse(sessionStorage.getItem(k)||'{}').ts||0}catch(e){}
        seen.push({k:k,ts:ts});
      }
    }
    seen.sort(function(a,b){return b.ts-a.ts});
    for(var n=SPACE_CACHE_MAX;n<seen.length;n++)
      try{sessionStorage.removeItem(seen[n].k)}catch(e){}
  }catch(e){}
}
function spaceCachePatch(space,id,mut){
  /* точечно изменить закэшированный ответ (без смены ts — свежесть
     не продлеваем, патч лишь отражает уже случившееся действие) */
  if(!SPACE_TTL[space])return;
  var key=SPACE_CACHE_PREFIX+space+'_'+(authToken()?'u':'g')+'_'+String(id==null?'':id);
  try{
    var j=JSON.parse(sessionStorage.getItem(key)||'null');
    if(!j||!j.d)return;
    mut(j.d);
    sessionStorage.setItem(key,JSON.stringify(j));
  }catch(e){}
}
function loadSpace(space,params,fresh){
  var ttl=SPACE_TTL[space];
  var key=spaceCacheKey(space,params);
  if(ttl&&key&&!fresh){
    var hit=spaceCacheRead(key,ttl);
    if(hit){
      live=true;
      /* SWR: рисуем из кэша, свежие данные догоняют фоном и
         обновляют кэш для следующей загрузки */
      call(space,params).then(function(data){
        if(data)spaceCacheWrite(key,data);
      },function(){});
      return Promise.resolve(hit);
    }
  }
  /* boot-запросы (start()) проходят через самолечение bootCall:
     сеть/5xx — повторяем с паузой, пока туннель не опубликует адрес */
  var p=BOOT_ACTIVE
    ?bootCall(space,params,0)
    :call(space,params);
  return p.then(function(data){
    live=true;
    /* «из запаса» (сохранённые данные или пустой скелет) в кэши не
       пишем: сессионный SWR иначе раздавал бы пустоту 2 минуты, а
       стойкий кэш затёр бы хорошие сохранённые данные пустышкой */
    var fb=FALLBACK_SET&&data&&typeof data==='object'&&FALLBACK_SET.has(data);
    if(ttl&&key&&!fb)spaceCacheWrite(key,data);
    if(!fb)persistWrite(space,params,data);
    return data;
  },function(e){
    console.warn('[kuvion-data] «'+space+'»: бэкенд недоступен ('+((e&&e.message)||'сеть')+') — данных нет');
    /* воскреситель — только для сети/5xx: 401 гостя — не поломка,
    а перезагрузка при живом сервере превратилась бы в цикл */
    if(isNetError(e))try{startResurrect()}catch(e2){}
    return page(space);
  });
}

/* ---------- v3.6: самолечение boot без перезагрузки страницы ----------
   Сценарий: рестарт бэкенда → Quick Tunnel выдал НОВЫЙ адрес → лаунчер
   публикует его в api-url.json → GitHub Pages пересобирается (~минуты).
   Пока файл на Pages ещё старый, страница ходит на мёртвый туннель и
   раньше откатывалась на пустой скелет — жил только F5. Теперь:
   • boot-запросы пространств повторяются с нарастающей паузой (~53 с
     суммарно), каждый раз перечитывая api-url.json мимо кэшей;
   • не ожило за это время — как раньше пустое состояние, но в фоне
     работает «воскреситель»: раз в 30 с (и сразу при возврате на
     вкладку) проверяет /api/v1/health и, когда сервер ожил, сам
     перезагружает страницу — кэш вкладки прогрет, рисуется мгновенно.
     F5 пользователю нажимать не нужно; если он печатает в поле
     ввода — перезагрузка откладывается до следующей проверки. */
var BOOT_RETRY_DELAYS=[1500,4000,8000,15000,25000,40000,60000,60000,90000,90000,120000,120000,120000];   /* ~10 минут: Pages пересобирает api-url.json минуты */
var BOOT_ACTIVE=false;      /* true внутри start(), пока boot идёт */
var BOOT_STATE={};          /* v3.7: ключ bootKey → состояние контроллера */

function isNetError(e){
  /* сеть/таймаут/5xx — лечим повтором; 4xx (401 без входа и т.п.) — нет */
  return !e||!e.status||e.status>=500;
}
function bootDelay(ms){return new Promise(function(r){setTimeout(r,ms)})}

/* ---------- v3.7: стойкий кэш пространств (localStorage) ----------
   sessionStorage-кэш (v3.3) живёт одну вкладку. Этот — держит ПОСЛЕДНИЕ
   УДАЧНЫЕ данные между сессиями: если бэкенд недоступен (туннель
   перезапускается, Pages пересобирает адрес), страница рисует
   сохранённые данные вместо пустоты, а фоном продолжает добиваться
   свежих. Личные пространства (мой список/профиль/уведомления/настройки)
   не храним: протухшие аккаунт-данные только путают. */
var PERSIST_SPACES={home:1,title:1,catalog:1,colls:1,collections:1,collnew:1,schedule:1,manga:1,person:1};
var PERSIST_PREFIX='kuvion_pst_';
var PERSIST_MAX=6;          /* записей LRU */
var PERSIST_BYTES=500000;   /* одна запись больше 500 КБ не храним */
/* данные, отрисованные «из запаса» (сохранённый ответ или пустой
   скелет после исчерпания ретраев): в кэши НЕ пишем — иначе пустота
   затёрла бы хорошие сохранённые данные */
var FALLBACK_SET=(typeof WeakSet==='function')?new WeakSet():null;
function markFallback(d){
  if(FALLBACK_SET&&d&&typeof d==='object')try{FALLBACK_SET.add(d)}catch(e){}
}

function persistSalt(){
  /* разные аккаунты — разные кэши: домашняя страница и тайтлы
     персональны (статусы, «продолжить просмотр») */
  try{
    var j=JSON.parse(localStorage.getItem('kuvion_auth')||'null');
    if(j&&j.access){
      var u=j.user;
      return 'u'+(u&&u.handle!=null?String(u.handle):(u&&u.id!=null?String(u.id):''));
    }
  }catch(e){}
  return 'g';
}
function persistKey(space,params){
  if(!PERSIST_SPACES[space])return null;
  var id=params&&params.id!=null?String(params.id):'';
  return PERSIST_PREFIX+space+'_'+persistSalt()+'_'+id;
}
function persistRead(space,params){
  var key=persistKey(space,params);
  if(!key)return null;
  try{
    var j=JSON.parse(localStorage.getItem(key)||'null');
    return (j&&j.ts&&j.d)?j:null;
  }catch(e){return null}
}
function copyData(x){
  return (typeof structuredClone==='function')?structuredClone(x):JSON.parse(JSON.stringify(x));
}
function persistWrite(space,params,data){
  var key=persistKey(space,params);
  if(!key)return;
  try{
    var raw=JSON.stringify({ts:Date.now(),d:data});
    if(raw.length>PERSIST_BYTES)return;
    localStorage.setItem(key,raw);
  }catch(e){
    /* квота — подрезаем старые записи и пробуем записать снова */
    persistTrim(key,true);
    try{localStorage.setItem(key,raw)}catch(e2){}
  }
  persistTrim(key,false);
}
function persistTrim(keep,aggressive){
  try{
    var seen=[];
    for(var i=0;i<localStorage.length;i++){
      var k=localStorage.key(i);
      if(k&&k.indexOf(PERSIST_PREFIX)===0){
        var ts=0;
        try{ts=JSON.parse(localStorage.getItem(k)||'{}').ts||0}catch(e){}
        seen.push({k:k,ts:ts});
      }
    }
    seen.sort(function(a,b){return b.ts-a.ts});
    var max=aggressive?Math.max(2,PERSIST_MAX-2):PERSIST_MAX;
    for(var n=max;n<seen.length;n++)
      try{localStorage.removeItem(seen[n].k)}catch(e){}
  }catch(e){}
}

/* ---------- v3.7: onData — живое обновление страницы без F5 ----------
   Страница, сумевшая перерисоваться по новым данным (главная),
   регистрирует обработчик — тогда пробуждение после долгого простоя
   происходит на живую: не перезагрузка, а повторный рендер. */
var DATA_HOOKS={};
function onData(space,fn){
  if(typeof fn!=='function')return;
  (DATA_HOOKS[space]=DATA_HOOKS[space]||[]).push(fn);
}
function fireHooks(space,data){
  var hs=DATA_HOOKS[space];
  if(!hs||!hs.length)return false;
  for(var i=0;i<hs.length;i++){
    try{hs[i](data)}catch(e){console.error('[kuvion-data] onData('+space+'):',e)}
  }
  return true;
}

/* ---------- v3.7: статус-бар соединения ----------
   Пока идёт поиск сервера / показаны сохранённые данные — внизу по
   центру висит честная неблокирующая плашка (как «нет сети» у YouTube).
   Всё в try/catch: плашка — интерфейс, а не несущая конструкция. */
var BAR=null,BAR_TEXT=null;
function barEnsure(){
  if(BAR&&BAR.parentNode)return BAR;
  try{
    BAR=document.createElement('div');
    BAR.id='kuvConnBar';
    BAR.setAttribute('role','status');
    BAR.style.cssText='position:fixed;left:50%;bottom:18px;transform:translateX(-50%);'+
      'z-index:96;display:flex;align-items:center;gap:10px;max-width:min(560px,92vw);'+
      'margin:0;padding:10px 16px;border-radius:13px;color:#fff;font-size:13px;font-weight:500;'+
      'line-height:1.35;font-family:var(--font-body,system-ui),sans-serif;white-space:nowrap;'+
      'overflow:hidden;text-overflow:ellipsis;pointer-events:none;opacity:0;transition:opacity .3s;'+
      'background:rgba(18,18,22,.92);backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);'+
      'border:1px solid rgba(255,255,255,.14);box-shadow:0 16px 48px rgba(0,0,0,.7);'+
      'text-overflow:ellipsis';
    BAR.innerHTML='<i style="flex:none;width:14px;height:14px;border-radius:50%;'+
      'border:2px solid rgba(255,255,255,.25);border-top-color:#fff;'+
      'animation:kcb-rot .8s linear infinite"></i><span style="min-width:0"></span>';
    BAR_TEXT=BAR.querySelector('span');
    var st=document.createElement('style');
    st.textContent='@keyframes kcb-rot{to{transform:rotate(360deg)}}';
    document.head.appendChild(st);
    document.body.appendChild(BAR);
  }catch(e){BAR=null;return null}
  return BAR;
}
function barText(msg){
  var b=barEnsure();
  if(!b)return;
  try{
    if(BAR_TEXT)BAR_TEXT.textContent=msg;
    b.style.opacity='1';
  }catch(e){}
}
function barHide(){
  if(!BAR)return;
  try{BAR.style.opacity='0'}catch(e){}
}
function fmtWhen(ts){
  if(!ts)return'';
  try{
    var d=new Date(ts);
    var hh=('0'+d.getHours()).slice(-2),mm=('0'+d.getMinutes()).slice(-2);
    if(Date.now()-ts>=86400000)
      return 'от '+d.getDate()+'.'+('0'+(d.getMonth()+1)).slice(-2)+', '+hh+':'+mm;
    return 'в '+hh+':'+mm;
  }catch(e){return''}
}

/* ---------- v3.7: деградация и пробуждение ----------
   DEGRADED — пространства, отрисованные из сохранённых/пустых данных;
   LADDERS — активные лесницы boot-ретраев (для мгновенной пробы при
   возврате на вкладку); USER_TOUCHED — пользователь что-то нажимал
   (тогда перезагружать страницу под ним нельзя). */
var DEGRADED={};
var LADDERS={};
var USER_TOUCHED=false;
document.addEventListener('pointerdown',function(){USER_TOUCHED=true},{once:true,passive:true});
document.addEventListener('keydown',function(){USER_TOUCHED=true},{once:true,passive:true});
function degradedAdd(bkey,entry){DEGRADED[bkey]=entry;barRefresh()}
function degradedDel(bkey){delete DEGRADED[bkey];barRefresh()}
function barRefresh(){
  try{
    var keys=Object.keys(DEGRADED);
    if(!keys.length){barHide();return}
    var anyEmpty=false,allDone=true,cachedTs=0;
    keys.forEach(function(k){
      var g=DEGRADED[k];
      if(!g.cached)anyEmpty=true;
      if(!g.done)allDone=false;
      if(g.cached&&g.ts>cachedTs)cachedTs=g.ts;
    });
    if(anyEmpty&&!allDone)barText('Связываемся с сервером Kuvion…');
    else if(anyEmpty&&allDone)barText('Сервер Kuvion недоступен — страница оживёт сама');
    else barText('Сервер не отвечает — показаны сохранённые данные ('+fmtWhen(cachedTs)+')');
  }catch(e){}
}
function pokeLadders(){
  /* возврат на вкладку / появление сети — пробуем СРАЗУ, не дожидаясь
     очередного тика лесницы (в фоне браузер душит таймеры до раза
     в минуту) */
  var now=Date.now();
  for(var k in LADDERS){
    var L=LADDERS[k];
    if(!L||!L.fire)continue;
    if(now-(L.lastPoke||0)<3000)continue;
    L.lastPoke=now;
    try{L.fire()}catch(e){}
  }
}
document.addEventListener('visibilitychange',function(){
  if(document.visibilityState==='visible'){pokeLadders();barRefresh()}
},{passive:true});
if(typeof window!=='undefined'&&typeof window.addEventListener==='function')
  window.addEventListener('online',function(){pokeLadders();barRefresh()},{passive:true});

function tryReload(){
  /* аккуратная автоперезагрузка: не чаще раза в 45 с и не сносим ввод */
  var el=null;
  try{el=document.activeElement}catch(e){}
  if(el&&(el.tagName==='INPUT'||el.tagName==='TEXTAREA')&&el.value)return;
  try{
    var last=Number(sessionStorage.getItem('kuvion_auto_reload')||0);
    if(Date.now()-last<45000)return;
    sessionStorage.setItem('kuvion_auto_reload',String(Date.now()));
  }catch(e2){}
  try{location.reload()}catch(e3){}
}

/* ---------- v3.7: boot-контроллер ----------
   Лесница попыток с нарастающей паузой (каждый раз перечитывая
   api-url.json мимо кэшей). Первая неудача: если есть сохранённые
   данные — отдаём их странице СРАЗУ и продолжаем добиваться свежих
   фоном. Успех после деградации: onData-хук (живая перерисовка) либо
   аккуратная автоперезагрузка. Исчерпание лесницы: пустой скелет +
   воскреситель (health-пробы раз в 30 с). */
function bootAfterFresh(space,params,st,data){
  if(!st||!(st.cached||st.done))return;
  if(fireHooks(space,data)){
    mylistToast(st.done?'Соединение восстановлено':'Данные обновлены');
    return;
  }
  /* хука нет: пустая страница — перезагружаем; с сохранёнными данными —
     только если пользователь ещё ничего не трогал (иначе свежесть
     доедет при следующей навигации) */
  if(st.done||!USER_TOUCHED)tryReload();
}
function bootKeyOf(space,params){
  return space+'|'+(params?new URLSearchParams(params).toString():'');
}
function bootCall(space,params,attempt0){
  var bkey=bootKeyOf(space,params);
  var st=BOOT_STATE[bkey]||(BOOT_STATE[bkey]={cached:false,done:false,fresh:false});
  return new Promise(function(resolve){
    var attempts=attempt0||0,resolved=false,inflight=false,timer=null;
    function ladderStop(){
      if(timer)clearTimeout(timer);
      delete LADDERS[bkey];
    }
    function giveUp(){
      ladderStop();
      st.done=true;
      resolveEmpty();
      if(DEGRADED[bkey])DEGRADED[bkey].done=true;
      barRefresh();
      try{startResurrect()}catch(e){}
    }
    /* пустой скелет: отдаём отдельно, чтобы (а) пометить его как
       «из запаса» — в кэши не пишем, (б) не подвесить промис, если
       пространства вдруг нет в базе (код-ошибка) */
    function resolveEmpty(){
      if(resolved)return;
      resolved=true;
      var sk=null;
      try{sk=page(space)}catch(e){}
      markFallback(sk);
      resolve(sk);
    }
    function attempt(){
      if(inflight||st.fresh||st.done)return;
      inflight=true;
      call(space,params).then(function(data){
        inflight=false;
        if(st.fresh||st.done)return;
        st.fresh=true;
        ladderStop();
        var wasDegraded=st.cached||st.done;
        if(!resolved){resolved=true;resolve(data)}
        /* успех (даже после неудач, но без деградации) — статус-бар гасим,
           и только если страница стояла на сохранённых/пустых данных —
           оживляем её (хук или аккуратная перезагрузка) */
        degradedDel(bkey);
        if(wasDegraded)bootAfterFresh(space,params,st,data);
      },function(e){
        inflight=false;
        if(st.fresh||st.done)return;
        if(!isNetError(e)){   /* 4xx — не лечим: пустой скелет, тихо */
          ladderStop();
          st.done=true;
          resolveEmpty();
          return;
        }
        if(!st.cached){
          var cp=persistRead(space,params);
          if(cp){
            st.cached=true;
            degradedAdd(bkey,{space:space,cached:true,ts:cp.ts,done:false});
            if(!resolved){
              resolved=true;
              var d=copyData(cp.d);
              markFallback(d);
              resolve(d);
            }
          }else{
            degradedAdd(bkey,{space:space,cached:false,ts:0,done:false});
          }
        }
        if(attempts>=BOOT_RETRY_DELAYS.length){giveUp();return}
        var delay=BOOT_RETRY_DELAYS[attempts++];
        timer=setTimeout(function(){
          /* туннель мог смениться: api-url.json перечитываем мимо кэша,
             база в localStorage обновится и для следующих загрузок */
          refreshBase().then(attempt,function(){attempt()});
        },delay);
      });
    }
    LADDERS[bkey]={fire:attempt,lastPoke:0};
    attempt();
  });
}

/* ---------- «воскреситель»: сервер ожил — страница оживёт сама ----------
   Работает для страниц, оставшихся ПУСТЫМИ (без сохранённых данных).
   Страницы с сохранёнными данными в воскресителе не нуждаются:
   их будит своя лесница (onData-хук или автоперезагрузка). */
var RESURRECT_INTERVAL=30000;
var RESURRECT_ACTIVE=false;
function startResurrect(){
  if(RESURRECT_ACTIVE)return;
  RESURRECT_ACTIVE=true;
  var probe=function(){
    /* если всё уже ожило само (лесницы доделали работу) — спим */
    if(!Object.keys(DEGRADED).length)return;
    callApi('/api/v1/health').then(function(){
      if(!Object.keys(DEGRADED).length)return;
      /* страница только на сохранённых данных и пользователь активен —
         перезагрузку не сносим: свежесть доедет при навигации;
         пустая страница — перезагружаем всегда */
      var anyEmpty=false;
      for(var k in DEGRADED){if(!DEGRADED[k].cached){anyEmpty=true;break}}
      if(!anyEmpty&&USER_TOUCHED)return;
      /* сервер жив, а страница стоит на пустых данных: перезагружаем
         сами (SWR-кэш уже прогрет — рисуется мгновенно). Не чаще раза
         в 45 с и не сносим ввод пользователя */
      tryReload();
    },function(){/* ещё мёртв — ждём следующий тик */});
  };
  setInterval(probe,RESURRECT_INTERVAL);
  /* вернулись на вкладку — проверяем сразу, не ждём таймер */
  document.addEventListener('visibilitychange',function(){
    if(document.visibilityState==='visible')setTimeout(probe,700);
  },{passive:true});
}

/* ---------- предзагрузка страницы тайтла ----------
   Наведение на карточку заранее тянет /spaces/title?id=… — ответ
   ложится в кэш вкладки, и клик открывает страницу мгновенно,
   без «скелетонов». Один тайтл — один предзагруз на страницу;
   ошибку можно попробовать снова */
var prefetched={};
function prefetchTitle(id){
  if(id==null||String(id)==='')return;
  id=String(id);
  if(prefetched[id])return;
  prefetched[id]=1;
  api.title(id).catch(function(){delete prefetched[id]});
}
document.addEventListener('mouseover',function(e){
  var el=e.target&&e.target.closest?e.target.closest('.poster-card,.cw-card,.hero-slide'):null;
  if(el&&el.dataset&&el.dataset.id)prefetchTitle(el.dataset.id);
},{passive:true});

/* ---------- api: методы страниц (контракт = пространство демо-базы) ---------- */
var api={
  home:function(){return loadSpace('home')},
  catalog:function(limit){return loadSpace('catalog',limit?{limit:limit}:{})},
  title:function(id,fresh){return loadSpace('title',{id:id||urlParam('id')||''},!!fresh)},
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
  /* каталог: серверные фильтры + пагинация (список тайтлов, жанры, страны) */
  titles:function(params){
    var qs=params?new URLSearchParams(params).toString():'';
    return callApi('/api/v1/titles'+(qs?'?'+qs:''));
  },
  genres:function(){return callApi('/api/v1/genres')},
  countries:function(){return callApi('/api/v1/countries')},
  randomTitle:function(kind){return callApi('/api/v1/titles/random'+(kind?'?kind='+encodeURIComponent(kind):''))},
  /* комментарии тайтла (живые, с авторизацией для записи) */
  comments:function(kind,id,params){
    var qs=params?new URLSearchParams(params).toString():'';
    return callApi('/api/v1/comments/'+encodeURIComponent(kind)+'/'+encodeURIComponent(id)+(qs?'?'+qs:''));
  },
  commentPost:function(kind,id,data){return callApi('/api/v1/comments/'+encodeURIComponent(kind)+'/'+encodeURIComponent(id),{method:'POST',body:data||{}})},
  commentLike:function(cid){return callApi('/api/v1/comments/'+encodeURIComponent(cid)+'/like',{method:'POST',body:{}})},
  commentDelete:function(cid){return callApi('/api/v1/comments/'+encodeURIComponent(cid),{method:'DELETE'})},
  /* уведомления авторизованного пользователя */
  notifsList:function(page){return callApi('/api/v1/users/me/notifications'+(page?'?page='+page:''))},
  /* notifsRead(ids): пометить прочитанными; без аргументов — все сразу.
     Возвращает ответ бэкенда, страницы после него перезаливают ленту */
  notifsRead:function(ids){
    return callApi('/api/v1/users/me/notifications/read',{
      method:'POST',body:Array.isArray(ids)?ids:[]
    });
  },
  /* ---------- аккаунт: профиль, настройки, пароль, сессии ----------
     Всё, чем живёт страница «Настройки». me()/settingsSave() работают и
     как «есть ли сеанс»: 401 → гость, страницы показывают заглушку. */
  me:function(){return callApi('/api/v1/users/me')},
  meSave:function(patch){
    return callApi('/api/v1/users/me',{method:'PATCH',body:patch||{}})
      .then(function(u){
        /* ник/аватар сменились — подтянем их в хранилище сеанса,
           чтобы шапка и другие страницы видели актуальные */
        try{
          var j=JSON.parse(localStorage.getItem('kuvion_auth')||'null');
          if(j&&j.access){j.user=u;localStorage.setItem('kuvion_auth',JSON.stringify(j));}
        }catch(e){}
        return u;
      });
  },
  settingsSave:function(patch){
    return callApi('/api/v1/users/me/settings',{method:'PUT',body:patch||{}})
      .catch(function(e){
        console.warn('[kuvion-data] настройки не сохранены:',e&&e.message);
        throw e;
      });
  },
  /* passwordChange/logoutAll выписывают НОВУЮ пару токенов (все
     другие устройства выходят): сохраняем их на место старых */
  passwordChange:function(cur,nw){
    return callApi('/api/v1/users/me/password',{
      method:'PUT',body:{current:cur,new:nw}
    }).then(function(r){authStoreTokens(r);return r;});
  },
  logoutAll:function(){
    return callApi('/api/v1/users/me/logout-all',{method:'PUT',body:{}})
      .then(function(r){authStoreTokens(r);return r;});
  },
  accountDelete:function(password){
    return callApi('/api/v1/users/me',{
      method:'DELETE',body:{password:password||null}
    });
  },
  /* подборки: список/создание/добавление-удаление тайтла */
  collsList:function(mine){return callApi('/api/v1/collections'+(mine?'?mine=1':''))},
  collCreate:function(data){return callApi('/api/v1/collections',{method:'POST',body:data||{}})},
  collAddItem:function(collId,titleId){return callApi('/api/v1/collections/'+encodeURIComponent(collId)+'/items/'+encodeURIComponent(titleId),{method:'POST',body:{}})},
  collRemoveItem:function(collId,titleId){return callApi('/api/v1/collections/'+encodeURIComponent(collId)+'/items/'+encodeURIComponent(titleId),{method:'DELETE'})},
  /* плееры тайтла и ссылка на поток — вне пространств (callApi):
     доступны без входа, прогресс просмотра — отдельно */
  players:function(id){return callApi('/api/v1/titles/'+encodeURIComponent(id)+'/players')},
  resolve:function(data){return callApi('/api/v1/players/resolve',{method:'POST',body:data||{}})},
  /* ---------- прогресс просмотра («Продолжить просмотр» на главной) ----------
     Страница тайтла шлёт позицию во время воспроизведения (не чаще
     раза в 15 с + на паузе и при уходе со страницы), DELETE — крестик
     на карточке «Продолжить». Гостям запросы не шлём вовсе: история
     хранится только в аккаунте. pct=null — позиция неизвестна (внешний
     iframe-плеер): бэкенд обновит источник/сезон/серию, не затирая
     уже сохранённую позицию. keepalive — для отправки при закрытии
     вкладки (pagehide). */
  progressSave:function(titleId,data,keepalive){
    if(!authToken())return Promise.resolve(null);
    return callApi('/api/v1/players/progress/'+encodeURIComponent(String(titleId)),{
      method:'PUT',body:data||{},keepalive:!!keepalive
    }).catch(function(e){
      console.warn('[kuvion-data] прогресс не сохранён:',e&&e.message);
    });
  },
  progressDelete:function(titleId){
    if(!authToken())return Promise.resolve(null);
    return callApi('/api/v1/players/progress/'+encodeURIComponent(String(titleId)),{
      method:'DELETE'
    }).catch(function(e){
      console.warn('[kuvion-data] прогресс не удалён:',e&&e.message);
    });
  },
  /* ---------- «Мой список»: сохранение отметок с любой страницы ----------
     mylistSave(id, patch): PUT /api/v1/mylist/{id} с точечными полями —
     {status:'watching'|''}, {fav:true|false}, {score:1..10|null}.
     Обновляем UI оптимистично (страницы меняют состояние до вызова),
     а здесь только шлём на бэкенд; ошибка — тихо + подсказка про вход.
     Заодно патчим SWR-кэш страницы тайтла: перезагрузка в течение
     TTL не откатывает только что выбранный статус/оценку */
  mylistSave:function(titleId,patch){
    if(titleId==null)return Promise.resolve(null);
    return callApi('/api/v1/mylist/'+encodeURIComponent(String(titleId)),{
      method:'PUT',body:patch||{}
    }).then(function(r){
      spaceCachePatch('title',String(titleId),function(d){
        if(!d||!d.tp||String(d.tp.id)!==String(titleId))return;
        if(patch&&('status' in patch)){
          if(patch.status)d.tp.status=patch.status;else delete d.tp.status;
          if(d.titles&&d.titles[titleId]){
            if(patch.status)d.titles[titleId].status=patch.status;
            else delete d.titles[titleId].status;
          }
        }
        if(patch&&('fav' in patch))d.tp.fav=!!patch.fav;
        if(patch&&('score' in patch))d.tp.score=patch.score||null;
      });
      return r;
    },function(e){
      console.warn('[kuvion-data] mylist не сохранён:',e&&e.message);
      if(e&&e.status===401)mylistToast('Войдите, чтобы сохранять «Мой список»');
    });
  },
  /* mylistDelete(id): убрать тайтл из списка целиком */
  mylistDelete:function(titleId){
    if(titleId==null)return Promise.resolve(null);
    return callApi('/api/v1/mylist/'+encodeURIComponent(String(titleId)),{method:'DELETE'})
      .catch(function(e){
        console.warn('[kuvion-data] mylist не удалён:',e&&e.message);
        if(e&&e.status===401)mylistToast('Войдите, чтобы сохранять «Мой список»');
      });
  },
  /* ---------- «История» — просмотренные тайтлы аккаунта ----------
     Запись ведёт бэкенд (PUT /players/progress — когда пользователь
     начал смотреть), здесь страница «История» только читает и удаляет:
     historyDelete — крестик на карточке (прогресс «Продолжить
     просмотр» не трогает), historyClear — «Очистить историю». */
  history:function(){return callApi('/api/v1/history')},
  historyDelete:function(titleId){
    if(titleId==null)return Promise.resolve(null);
    return callApi('/api/v1/history/'+encodeURIComponent(String(titleId)),{method:'DELETE'});
  },
  historyClear:function(){return callApi('/api/v1/history',{method:'DELETE'})}
};

/* мини-тост для общего слоя: страницы показывают свои тосты, но
   kuvion-data загружается раньше их кода — держим свой, такой же */
function mylistToast(msg){
  try{
    var box=document.getElementById('toasts');
    if(!box){box=document.createElement('div');box.id='toasts';document.body.appendChild(box);}
    var el=document.createElement('div');
    el.className='toast';
    var svg='<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><path d="m22 4-10 10.01-3-3"/></svg>';
    el.innerHTML=svg+'<span></span>';
    el.querySelector('span').textContent=msg;
    box.appendChild(el);
    setTimeout(function(){el.classList.add('is-out');setTimeout(function(){el.remove()},320)},2600);
  }catch(e){}
}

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
   бэкенде страница получает пустой скелет и рисует пустое состояние. */
var parts=[];

function part(spaces,fn){
  fn.spaces=spaces||[];
  parts.push(fn);
  return fn;
}
function start(spaces){
  spaces=spaces||[];
  BOOT_ACTIVE=true;   /* loadSpace внутри api[s]() видит boot-режим */
  Promise.all(spaces.map(function(s){return api[s]()}))
    .then(function(datas){
      BOOT_ACTIVE=false;
      var bySpace={};
      spaces.forEach(function(s,i){bySpace[s]=datas[i]});
      parts.forEach(function(fn){
        var args=fn.spaces.map(function(s){return bySpace[s]});
        try{fn.apply(null,args)}
        catch(e){console.error('[kuvion-data] часть страницы упала:',e)}
      });
    })
    .catch(function(e){
      /* сюда попадаем, только если в базе нет самого пространства —
      это код-ошибка, а не сеть: перезагрузками не лечим (иначе цикл).
      Сетевые отказы ловятся выше — в loadSpace */
      BOOT_ACTIVE=false;
      console.error('[kuvion-data] start:',e);
    });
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

/* ---------- средний клик (колёсико): открыть в новой вкладке ----------
   Карточки тайтлов — это <article>/строки с JS-навигацией (location.href),
   поэтому браузер сам по себе средней кнопкой их не открывает. Глушим
   автоскролл на mousedown и открываем адрес карточки по auxclick.
   Реальные ссылки (актёры — .char-card--link) браузер обрабатывает сам —
   до этого обработчика они не доходят.
   Поддержаны: карточки тайтлов (.poster-card/.cw-card) на всех страницах
   (главная, каталог, поиск, тайтл, персона, манга, подборки, плюс,
   уведомления), hero-слайд, карточки подборок (.col-card → /collections/?c=),
   строки «моего списка» (.mlr: тайтл/манга/подборка), строки расписания (.rw),
   подсказки поиска (.sr-item с data-href). Ctrl/Cmd+клик — тоже новая вкладка. */
(function(){
  var CARD_SEL='.poster-card,.cw-card,.hero-slide,.col-card,.mlr,.rw,.sr-item';
  function cardFrom(e){
    /* клик по кнопке/ссылке внутри карточки (точки состояния, избранное,
       меню) оставляем самому элементу — как настоящие ссылки */
    if(e.target.closest&&e.target.closest('button,a,input,select,textarea'))return null;
    return e.target.closest&&e.target.closest(CARD_SEL);
  }
  function cardHref(el){
    if(el.classList.contains('sr-item'))
      return el.dataset&&el.dataset.href||null;
    if(el.classList.contains('mlr')){
      var kind=el.dataset.kind,id=el.dataset.id;
      if(kind==='coll')return '/collections/?c='+encodeURIComponent(id);
      if(kind==='manga')return '/manga/?m='+encodeURIComponent(id);
      return id?'/title/?id='+encodeURIComponent(id):null;
    }
    if(el.classList.contains('col-card'))
      return el.dataset&&el.dataset.coll?'/collections/?c='+encodeURIComponent(el.dataset.coll):null;
    var href=el.dataset&&el.dataset.href;   /* фильмография персон: живая ссылка */
    if(href)return href;
    var id=el.dataset&&el.dataset.id;
    return id?'/title/?id='+encodeURIComponent(id):null;
  }
  document.addEventListener('mousedown',function(e){
    if(e.button!==1)return;
    var el=cardFrom(e);
    if(el&&cardHref(el))e.preventDefault();   /* без автоскролла */
  },true);
  document.addEventListener('auxclick',function(e){
    if(e.button!==1)return;
    var el=cardFrom(e);
    if(!el)return;
    var href=cardHref(el);
    if(href){e.preventDefault();window.open(href,'_blank','noopener');}
  });
  /* Ctrl/Cmd + клик по карточке — новая вкладка, как по настоящей ссылке */
  document.addEventListener('click',function(e){
    if(e.button!==0||!(e.ctrlKey||e.metaKey))return;
    var el=cardFrom(e);
    if(!el)return;
    var href=cardHref(el);
    if(href){e.preventDefault();e.stopPropagation();window.open(href,'_blank','noopener');}
  },true);
})();

/* ---------- битые картинки и заглушка Кинопоиска ----------
   Инлайновый onerror="imgDead(this)" выполняется в ГЛОБАЛЬНОЙ области —
   локальные imgDead в замыканиях страниц (part-колбэках) ему не видны:
   ReferenceError, и запасной постер из data-fb не подставлялся. Здесь —
   один общий вариант для всех страниц: сначала запасной адрес (data-fb),
   затем НАША заглушка с логотипом (вместо пустой тёмной плашки).

   Отдельный случай — Кинопоиск: когда постера у них больше нет, их CDN
   отвечает не ошибкой, а 301 на собственную заглушку
   st.kp.yandex.net/images/no-poster.gif (PNG 208×304). Это УСПЕШНАЯ
   загрузка, onerror не срабатывает — ловим load (capture) и подменяем
   такую картинку нашей. */
var POSTER_FALLBACK='/assets/img/poster-fallback.png';
function imgUseFallback(el){
  if(!el||el.dataset.kuvFb)return;      /* уже подменяли — не зацикливаемся */
  el.dataset.kuvFb='1';
  el.classList.remove('img-dead');
  el.style.visibility='';
  el.src=POSTER_FALLBACK;
}
function isKpPlaceholder(el){
  try{
    if(!el||!el.complete||!el.naturalWidth)return false;
    /* точный размер их no-poster.gif; страховка — no-poster в адресе */
    if(el.naturalWidth===208&&el.naturalHeight===304)return true;
    return /no-poster/i.test(String(el.currentSrc||el.src||''));
  }catch(e){return false}
}
function imgDead(el){
  if(!el)return;
  var fb=el.dataset&&el.dataset.fb;
  if(fb){delete el.dataset.fb;el.src=fb;return;}
  /* постерные контексты — наша заглушка; прочие картинки (кадры,
     аватары) — как раньше прячем, чтобы не вставлять постер куда попало */
  if(el.closest&&el.closest('.poster-wrap,.cw-wrap,.hero-slide,.tp-poster,.pv-media,.poster-card,.cw-card'))
    imgUseFallback(el);
  else{
    el.classList.add('img-dead');
    el.style.visibility='hidden';
  }
}
window.imgDead=imgDead;
/* успешная загрузка может оказаться заглушкой Кинопоиска */
document.addEventListener('load',function(e){
  var t=e.target;
  if(t&&t.tagName==='IMG'&&isKpPlaceholder(t))imgUseFallback(t);
},true);
/* картинки, которые успели загрузиться до установки слушателя */
function imgScanLoaded(){
  try{
    var imgs=document.images;
    for(var i=0;i<imgs.length;i++){
      if(imgs[i].complete&&isKpPlaceholder(imgs[i]))imgUseFallback(imgs[i]);
    }
  }catch(e){}
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',imgScanLoaded);
else imgScanLoaded();
window.addEventListener('load',imgScanLoaded);

return {
  api:api,
  page:page,
  part:part,
  start:start,
  loadAssets:loadAssets,
  setApiUrl:setApiUrl,
  prefetchTitle:prefetchTitle,
  /* baseUrl() — Promise с адресом API (цепочка та же: localStorage →
     api-url.json (+кэш последнего адреса) → 127.0.0.1:8000). Им
     пользуются kuvion-search.js и другие общие скрипты, которым
     нужен прямой доступ к API. */
  baseUrl:findBase,
  /* request(path, opts) — общий HTTP-вызов к API с тем же адресом и
     токеном авторизации: GET /api/v1/search, POST и т.д. Ошибки
     бэкенда прилетают как Error с понятным message. */
  request:callApi,
  /* onData(space, fn) — v3.7: страница регистрирует обработчик живого
     обновления; когда после долгого простоя сервер ожил и пришёл свежий
     ответ (а страница уже нарисована из сохранённых данных), fn(data)
     перерисовывает её на месте — без перезагрузки. Главная использует
     это для hero/рядов/«продолжить просмотр». */
  onData:onData,
  get mode(){return live?'live':'demo'},
  version:'3.7 · самооживание: сохранённые данные + живое обновление без F5',
  _db:{}
};
})();


/* ======================================================================
   ОДНОРАЗОВАЯ ЧИСТКА: демо-подборки макета
   Раньше слой данных сеял в localStorage «kuvion_colls_v1» стартовые
   демо-подборки (четыре от danil + подборки демо-пользователей) —
   бэкенд их больше не отдаёт, но у посетителей со старых версий сайта
   они остались в хранилище и показываются как реальные. Однократно
   вычищаем известные демо-id (подборки, созданные самим пользователем,
   не трогаем) и убираем закладки на демо-подборки из «Моего списка»
   (kuvion_collsaved_v1). Флаг kuvion_colls_purge_demo_v1 не даёт
   чистке срабатывать на каждой загрузке.
   ====================================================================== */
(function(){
  var DEMO_COLL_IDS={
    'c-thrillers':1,'c-ten':1,'c-ghibli':1,'c-time':1,      /* seed: danil */
    'c-horror':1,'c-space':1,'c-punch':1,'c-noir':1,        /* demo: kira, vega, tsuki, mirror */
    'c-cozy':1,'c-detective':1                              /* demo: yuki, coldcase */
  };
  var FLAG='kuvion_colls_purge_demo_v1';
  try{
    if(localStorage.getItem(FLAG))return;
    var raw=localStorage.getItem('kuvion_colls_v1');
    if(raw){
      var list=JSON.parse(raw);
      if(Array.isArray(list)){
        var clean=list.filter(function(c){return c&&!DEMO_COLL_IDS[c.id];});
        if(clean.length!==list.length)localStorage.setItem('kuvion_colls_v1',JSON.stringify(clean));
      }
    }
    var rawS=localStorage.getItem('kuvion_collsaved_v1');
    if(rawS){
      var saved=JSON.parse(rawS);
      if(Array.isArray(saved)){
        var cleanS=saved.filter(function(s){return s&&!DEMO_COLL_IDS[s.id];});
        if(cleanS.length!==saved.length)localStorage.setItem('kuvion_collsaved_v1',JSON.stringify(cleanS));
      }
    }
    localStorage.setItem(FLAG,'1');
  }catch(e){}
})();


/* ======================================================================
   ПУСТАЯ БАЗА (демо-данных больше нет)
   Все данные сайт берёт из бэкенда (пространства /api/v1/spaces/*).
   Ниже — ПУСТЫЕ скелеты пространств той же формы, что и живые ответы:
   если бэкенд недоступен, страницы рисуют пустые состояния, а не
   фейковый контент. Форма (ключи) должна совпадать с бэкендом —
   см. app/modules/spaces.py репозитория kuvion-api.
   ====================================================================== */
KuvionData._db=(function(){
"use strict";
var STATUS={watching:"Смотрю",planned:"Буду смотреть",watched:"Просмотрено",onhold:"Отложено",dropped:"Брошено"};
var MANGA_STATUS={watching:"Читаю",planned:"Буду читать",watched:"Прочитано",onhold:"Отложено",dropped:"Брошено"};
var MANGA_STATUS_FULL={watching:"Читаю",planned:"Буду читать",watched:"Прочитано",onhold:"Отложено",dropped:"Бросил читать"};
var DAY={1:"Пн",2:"Вт",3:"Ср",4:"Чт",5:"Пт",6:"Сб",7:"Вс"};
return {
  /* главная: пустые ряды */
  home:{
    status:STATUS,
    titles:{},
    hero:[],
    cont:[],
    rows:{trend:[],anime:[],new:[]}
  },
  /* каталог: тайтлов нет — страница рисует пустое состояние */
  catalog:{status:STATUS,titles:{}},
  /* страница тайтла: карточка-заглушка без данных */
  title:{
    status:STATUS,
    titles:{},
    tp:{id:null,title:''},
    stills:[],
    chars:[],
    castPeople:[],
    chronology:[],
    seasons:[],
    similar:[],
    popular:[]
  },
  /* манга */
  manga:{
    now:new Date().toISOString(),
    status:MANGA_STATUS,
    statusFull:MANGA_STATUS_FULL,
    titles:{}
  },
  /* персона */
  person:{status:STATUS,titles:{},persons:{}},
  /* подборки: пустые списки */
  colls:{key:"kuvion_colls_v1",posters:{},demo:[],seed:[]},
  /* «Мой список» и подборки-страницы */
  mylist:{status:STATUS,titles:{}},
  collections:{status:STATUS,items:[],posters:{},titles:{}},
  collnew:{status:STATUS,items:[],posters:{},titles:{}},
  /* расписание: пустая сетка недели */
  schedule:{
    status:STATUS,
    titles:{},
    grid:[1,2,3,4,5,6,7].map(function(wd){return{wd:wd,day:DAY[wd],items:[]}})
  },
  /* поиск (страница выдачи читает те же поля, что и главная:
     hero/cont/rows — совместимость разметки, результаты — из API) */
  search:{
    status:STATUS,
    titles:{},
    persons:{},
    hero:[],
    cont:[],
    rows:{trend:[],anime:[],new:[]}
  },
  /* уведомления (требуется вход — 401, список пуст) */
  notifs:{
    status:STATUS,
    items:[],
    titles:{},
    hero:[],
    cont:[],
    rows:{trend:[],anime:[],new:[]}
  },
  /* профиль */
  profile:{status:STATUS,titles:{},user:null,stats:{titles:0}},
  /* настройки */
  settings:{
    status:STATUS,
    titles:{},
    settings:{appearance:{},cardSize:"m",anim:{},notify:{}}
  },
  /* Kuvion+ */
  plus:{
    status:STATUS,
    titles:{},
    plans:[],
    plus:false,
    hero:[],
    cont:[],
    rows:{trend:[],anime:[],new:[]}
  }
};
})();
