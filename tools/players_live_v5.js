/* ---------- KVUION-LIVE: живые плееры и трейлер из бэкенда (v9) ----------
   В live-режиме плеер перестаёт быть демо-макетом:
   • список источников — GET /api/v1/titles/{id}/players (без входа);
   • ссылка на поток — POST /api/v1/players/resolve;
   • свой плеер — у HLS-потоков (kind=hls, сейчас Anilibria): <video>
     без браузерных контролов + hls.js, управляют наши полоса/кнопки/
     громкость (мост LIVE_VID);
   • внешние плееры (kind=iframe — Alloha/VeoVeo/Turbo/Collaps…,
     встроенные плееры агрегатора Kinobox) встраиваются своим iframe;
   • трейлер — если у тайтла есть tp.trailer (YouTube) — настоящий,
     если нет — кнопка «Трейлер» скрывается.
   v4 (фикс «Поток недоступен»): canPlayType врёт («maybe», а MPEG-TS
     в Chrome не играет) — на десктопе ВСЕГДА hls.js (MSE), нативно
     только iOS Safari; hls.js со СВОЕГО домена /assets/hls.min.js
     (CDN — фолбэки), после onload проверяем глобал Hls.
   v5 (полноценный плеер, макеты удалены):
   • ДЕМО-МАКЕТ ПЛЕЕРА ВЫКЛЮЧЕН: до ответа API — нейтральная загрузка
     «Загружаем плееры…»; тосты «Плеер — в разработке» в превью-панели
     заменены переходом на страницу тайтла; фейковые «просмотренные»
     серии больше не красятся;
   • ГУЛ исчез: WebAudio-синтезатор макета в live-режиме не звучит
     никогда — раньше его включал plLoadSwap демо (PL.playing=true
     ДО создания <video>), а после запуска видео gain никто не гасил;
   • ПЕРЕКЛЮЧЕНИЕ СЕРИЙ: карта серий (seasons + episodes) приходит с
     бэкенда из релиза Anilibria; полоса серий под плеером работает,
     в панели — кнопки «‹ предыдущая серия / следующая ›», клавиши
     N/P, автопереход к следующей серии в конце; в конце сезона —
     переход к следующему сезону (и назад — к предыдущему);
   • ПЕРЕМОТКА не ломает звук: во время драга таймлайна видео на
     паузе, seek уходит только после завершения предыдущего (seeked),
     фатальные ошибки hls.js лечатся recovery-пересборкой потока на
     той же позиции (раньше помогала только перезагрузка страницы);
   • ГРОМКОСТЬ запоминается (kuvion_vol_v1) — уровень и мьют
     переживают перезагрузку страницы;
   • F — фуллскрин работает и без фокуса на плеере (e.code — та же
     клавиша на любой раскладке).
   v8 (только собственный плеер — решение владельца):
   • внешние встройки и браузерный фолбэк агрегатора удалены, список
     источников фильтруется по kind=hls; таймаут на первичный /players
     — 25с (гонка) — сервер на холодном кэше отвечает медленно.
   v9 (Kinobox возвращается — фикс «без VPN плееров нет», 2026-12-09):
   • прежний основной домен агрегатора fbphdplay.top заблокирован у
     части провайдеров РФ — бэкенд переведён на живое зеркало
     fbcdnplayer.com (домен kinokino.red, доступен из РФ без VPN),
     старые домены остались фолбэками (KINOBOX_BASE/MIRRORS в .env);
   • ВОЗВРАЩЕНЫ iframe-встройки (правило v8 снято владельцем): список
     источников снова принимает kind=iframe — встроенные плееры
     агрегатора (Alloha, VeoVeo, Turbo, Collaps, …) встраиваются
     своим iframe, озвучки агрегатора — в дропдаун «Озвучка»;
   • ВОЗВРАЩЁН браузерный фолбэк агрегатора (как v6/v7): если сервер
     не смог собрать список (зеркала молчат с его сети — гео-блок),
     страница сама спрашивает зеркала Kinobox по ID Кинопоиска/IMDb
     из ответа /players (extIds) или карточки тайтла (TP.kp/TP.imdb):
     зеркала — параллельно, таймаут 7с на зеркало (AbortController),
     побеждает первый успешный ответ; CORS у API агрегатора открыт.
   v10 (Alloha первым — как в старой версии, 2026-12-11):
   • ПЕРВЫЙ ИСТОЧНИК — Alloha, если он есть у тайтла: раньше при
     открытии первым включался Anilibria. Причин было две: (а) выбор
     источника хранился в ОБЩЕМ ключе localStorage (kuvion_player_v1)
     и выбранный на любом аниме Anilibria всплывал у всех остальных
     тайтлов — теперь выбор хранится ОТДЕЛЬНО для каждого тайтла
     (страница задаёт PLAYER_KEY='kuvion_player_v1_<id>'); (б) браузерный
     фолбэк агрегатора дописывал Alloha в конец списка — ПОСЛЕ Anilibria.
     Теперь список сортируется по приоритету Alloha → Kodik → любой
     доступный — как в старой версии сайта;
   • превью-панель карточки показывает КАДРЫ тайтла (t.shots — первые
     кадры его ленты «Кадры»), а не только широкий кадр/постер.
   v11 (продолжить просмотр с места остановки — alloha-мост, 2026-12-18):
   • ИСТОРИЯ — ТОЛЬКО ОТ ДАННЫХ ПЛЕЕРА: alloha сам сообщает позицию
     (postMessage-события timeupdate/play/pause/seek, JSON-строкой;
     проверяем ev.source — чужое игнорируем). Плеер молчит — не пишем
     ничего: таймер «iframe открыт 30 с» удалён, «открыл страницу и
     ушёл» в историю больше не попадает (просили владельцы);
   • ВОЗОБНОВЛЕНИЕ: серверный прогресс (время в сек — PUT
     /players/progress теперь хранит time/duration) восстанавливает
     источник/сезон/серию/озвучку при заходе: свой плеер встаёт на
     video.currentTime, alloha получает команду seek каждые 1.8 с до
     подтверждения (±10 с, до 40 попыток) + тост «Продолжаем с …»;
     URL alloha строится с состоянием (?episode&season, домен
     theatre→sansa — theatre игнорирует серию);
   • их saveInfo (getTimeSave) зеркалит серию/озвучку, переключенные
     ВНУТРИ плеера (окно 15 с после монтирования — устаревшие игнор);
     озвучка больше не сбрасывается на первую при каждом заходе. */

(function(){
  if(KuvionData.mode!=='live')return;
  if(!TP||!TP.id)return;

  var liveCss=document.createElement('style');
  liveCss.textContent=
    '.pl-live-iframe{position:absolute;inset:0;width:100%;height:100%;border:0;z-index:7;background:#000}'+
    /* видео — ПОД панелью (.pl-bar z-index:6) и топ-баром (5) */
    '.pl-live-video{position:absolute;inset:0;width:100%;height:100%;border:0;z-index:4;background:#000}'+
    '.player-stage.is-live-embed .pl-frame,.player-stage.is-live-hls .pl-frame{display:none}'+
    '.player-stage.is-live-embed .pl-embed,.player-stage.is-live-hls .pl-embed{display:none}'+
    /* нет источников — сцена пустая, остаётся плашка */
    '.player-stage.is-live-empty .pl-frame,.player-stage.is-live-empty .pl-embed{display:none}';
  document.head.appendChild(liveCss);

  var liveItems=[];
  var liveReady=false;      /* true, когда список источников получен */
  var liveAutoplay=false;   /* автозапуск <video> — только после клика */
  var liveHasEps=false;
  var liveHlsInst=null;
  var liveLoadedScripts={};
  var liveSeekPct=null;     /* восстановить позицию после смены качества */
  /* v5: троттлинг перемотки + recovery потока */
  var liveSeekBusy=false,liveSeekTarget=null,liveSeekTimer=0;
  var liveScrub=false,liveResumeAfter=null;   /* null — вне драга; true/false — играть ли после */
  var liveRecoverN=0,liveRecoverT=0;
  var VOL_KEY='kuvion_vol_v1';
  var pvFillDemo=pvFill;   /* базовое заполнение превью (перед wideList) */
  /* v11.1: чем смонтирован живой плеер ({src,season,ep,voice}); null — ничего.
     Нужен, чтобы «Продолжить»/«Смотреть» и клик по сцене НЕ пересоздавали
     уже стоящий плеер: пересборка iframe роняла точку возобновления
     (seek уходит в плеер только в момент монтирования) и заново
     показывала плашку «Загружаем плеер…» */
  var liveMounted=null;
  function liveMountedSame(){
    return !!(liveMounted&&liveMounted.src===VW.src&&
      Number(liveMounted.season||0)===Number(VW.season||0)&&
      Number(liveMounted.ep||0)===Number(VW.ep||0)&&
      String(liveMounted.voice||'')===String(VW.voice||''));
  }

  /* ---------- прогресс просмотра («Продолжить просмотр» на главной) ----------
     Пока пользователь смотрит, шлём позицию на бэкенд: не чаще раза
     в 15 с, принудительно — на паузе, в конце серии и при уходе со
     страницы (pagehide, keepalive). Трейлер не считаем.

     «Посмотрел чуть-чуть» ≠ «открыл страницу»: отметка уходит ТОЛЬКО
     от данных самого плеера —
       • свой плеер (HLS/Anilibria): timeupdate живого <video>, позиция
         от 10 с воспроизведения;
       • внешний iframe: только события postMessage от плеера (alloha
         присылает timeupdate во время игры). Плеер молчит — не пишем
         ничего, сколько бы страница ни была открыта: раньше тайтл
         попадал в историю от одного факта открытой вкладки.
     Вместе с процентом уходит точное время (сек) и длительность — по
     ним страница возобновляет просмотр, а карта «Продолжить» честно
     пишет «Осталось ~N мин». Гостям progressSave не шлёт ничего сам. */
  var PROG_T=0;
  var PROG_MIN_T=10;        /* с: минимальная позиция для первой отправки */
  var PROG_MIN_RESUME=60;   /* с: меньше — возобновлять нечего, смотрим с нуля */
  function liveProgressSend(pct,force,keepalive,timeSec,durSec){
    if(PL.trailer||!TP.id)return;
    var embed=stage.classList.contains('is-live-embed');
    /* время: из аргументов (событие плеера) или последнее известное */
    var t=(typeof timeSec==='number'&&isFinite(timeSec))?timeSec:(embed?KB.t:PL.t);
    var d=(typeof durSec==='number'&&isFinite(durSec)&&durSec>0)?durSec:(embed?KB.dur:PL.dur);
    /* ГЛАВНЫЙ фильтр: запись только от живых данных плеера */
    if(embed){
      if(!KB.alive||KB.srcId!=='alloha')return;   /* alloha молчит — не пишем */
    }else if(!LIVE_VID){
      return;                                     /* свой плеер не смонтирован */
    }
    if(!(t>PROG_MIN_T))return;                    /* открыл и закрыл — не история */
    if(!force&&nowMs()-PROG_T<15000)return;       /* не чаще раза в 15 с */
    var pctOut=(typeof pct==='number'&&isFinite(pct)&&pct>=0)?Math.max(0,Math.min(1,pct)):null;
    if(pctOut==null&&d>0)pctOut=Math.max(0,Math.min(1,t/d));
    PROG_T=nowMs();
    KuvionData.api.progressSave(TP.id,{
      source:VW.src||null,
      season:VW.season||null,
      episode:VW.ep||null,
      voice:VW.voice||null,
      pct:pctOut,
      time:Math.floor(t)>0?Math.floor(t):null,
      duration:d>0?Math.round(d):null
    },!!keepalive);
  }
  function nowMs(){return Date.now()}
  /* уход со страницы/скрытие вкладки: успеть отправить последнюю позицию
     (пороги те же — мгновенное «открыл и закрыл» не записывается) */
  addEventListener('pagehide',function(){
    if(PL.trailer||!TP.id)return;
    if(LIVE_VID&&PL.dur>0&&PL.t>=PROG_MIN_T)liveProgressSend(PL.t/PL.dur,true,true,PL.t,PL.dur);
    else if(stage.classList.contains('is-live-embed')&&KB.alive&&KB.t>=PROG_MIN_T)
      liveProgressSend(null,true,true,KB.t,KB.dur);
  });

  /* ---------- alloha: postMessage-мост к их плееру ----------
     Их iframe сам сообщает позицию в parent (JSON-строкой):
       {event:'timeupdate'|'play'|'pause'|'seek', time:754}
       {event:'duration', time:1440}
       {event:'getTimeSave', saveInfo:{time,translation,idTranslation,serial}}
     Команды туда же (тоже JSON-строкой): getTimeSave / seek / play /
     pause / duration. По событиям пишем историю (см. liveProgressSend),
     командами — возобновляем позицию при повторном заходе. Всё, что
     приходит не от contentWindow НАШЕГО iframe — игнор (ev.source). */
  var KB={iframe:null,srcId:'',t:0,dur:0,alive:false,playing:false,
          seek:null,       /* {target,tries} — ждём подтверждения ±10 с */
          mirror:0,        /* setInterval опроса getTimeSave (зеркало состояния) */
          mountedAt:0,      /* когда смонтирован iframe — фильтр устаревшего saveInfo */
          trans:[]};       /* [{id,name}] — озвучки alloha (id из URL перевода) */
  /* LIVE_RESUME — точка возобновления с сервера ({src,season,ep,time});
     срабатывает один раз, только если источник/сезон/серия совпали */
  var LIVE_RESUME=null;

  function kbSend(cmd){
    try{
      if(KB.iframe&&KB.iframe.contentWindow)
        KB.iframe.contentWindow.postMessage(JSON.stringify(cmd),'*');
    }catch(_){}
  }
  function kbParseTime(raw){
    /* saveInfo.time у alloha — строка «MM:SS»/«HH:MM:SS» после их
     * timeFormat; умеем и число */
    if(typeof raw==='number'&&isFinite(raw))return raw;
    var p=String(raw||'').split(':').map(Number).reverse();
    var s=0;
    for(var i=0;i<p.length;i++)if(isFinite(p[i]))s+=p[i]*(i?Math.pow(60,i):1);
    return s||0;
  }
  function kbMount(f,srcId){
    /* смена источника/серии — прежний мост не слушаем */
    kbTeardown();
    if(srcId!=='alloha')return;          /* API говорит только alloha */
    KB.iframe=f;
    KB.srcId=srcId;
    KB.mountedAt=Date.now();
    /* озвучки с id: вытащим из URL переводов агрегатора (…&translation=66) */
    KB.trans=kbCollectTranslations(srcId);
    /* зеркало состояния: их локальный сейв (серия/озвучка, которые
       пользователь мог переключить внутри плеера) — раз в 1.5 с, 20 раз */
    var n=0;
    kbSend({api:'getTimeSave'});
    KB.mirror=setInterval(function(){
      if(!KB.iframe){kbTeardown();return;}
      if(++n>20){clearInterval(KB.mirror);KB.mirror=0;return;}
      kbSend({api:'getTimeSave'});
    },1500);
    /* длительность спрашиваем до ответа (не больше 8 попыток) */
    var dn=0,dt=setInterval(function(){
      if(!KB.iframe||KB.dur>0||++dn>8){clearInterval(dt);return;}
      kbSend({api:'duration'});
    },1400);
    /* возобновление: seek в их плеер до подтверждения (см. kbSeekLoop).
       LIVE_RESUME не гасим для чужих embed/трейлера: точка живёт, пока
       совпадают источник/сезон/серия — свой плеер проверит её сам */
    if(LIVE_RESUME&&kbResumeMatch(LIVE_RESUME)&&LIVE_RESUME.time>PROG_MIN_RESUME){
      KB.seek={target:Math.floor(LIVE_RESUME.time),tries:0};
      kbSeekLoop();
      toast('Продолжаем с '+plFmt(LIVE_RESUME.time));
      LIVE_RESUME=null;
    }
  }
  function kbTeardown(){
    if(KB.mirror){clearInterval(KB.mirror);KB.mirror=0;}
    if(KB.seek&&KB.seek.timer){clearTimeout(KB.seek.timer);}
    KB.iframe=null;KB.srcId='';KB.t=0;KB.dur=0;KB.alive=false;KB.seek=null;KB.trans=[];
  }
  function kbCollectTranslations(srcId){
    /* id озвучек alloha живут в URL переводов агрегатора; имя — рядом */
    var rec=KB_DIRECT[srcId],out=[];
    function grab(url,name){
      var m=/[?&]translation=(?:t)?(\d+)/.exec(url||'');
      if(m)out.push({id:m[1],name:name});
    }
    if(rec&&rec.translations&&rec.translations.length){
      rec.translations.forEach(function(tr){grab(tr.iframeUrl,tr.name);});
    }
    return out;
  }
  function kbResumeMatch(r){
    /* возобновляем только ту же позицию: тот же источник, серия и сезон */
    if(!r||r.src!==VW.src)return false;
    if(r.ep!=null&&VW.ep!=null&&Number(r.ep)!==Number(VW.ep))return false;
    if(r.season!=null&&VW.season!=null&&Number(r.season)!==Number(VW.season))return false;
    return true;
  }
  function kbSeekLoop(){
    if(!KB.seek||!KB.iframe)return;
    kbSend({api:'seek',value:KB.seek.target});
    if(++KB.seek.tries>40){
      /* так и не подтвердил — подскажем человеку отмотать самому */
      KB.seek=null;
      toast('Остановились на '+plFmt(KB.t||0)+' — отмотайте вручную');
      return;
    }
    KB.seek.timer=setTimeout(kbSeekLoop,1800);
  }
  function kbHandle(m){
    var t=(typeof m.time==='number'&&isFinite(m.time))?m.time:null;
    if(m.event==='duration'&&t!=null){KB.dur=t;return;}
    if((m.event==='timeupdate'||m.event==='play'||m.event==='pause'||m.event==='seek')&&t!=null){
      KB.alive=true;                       /* плеер реально играет — данные живые */
      KB.t=t;
      KB.playing=(m.event!=='pause');     /* v11.1: честный play/pause для plToggle */
      /* v11.1: панель сайта отражает состояние внешнего плеера (кнопка
         play/пауза), не пересоздавая iframe */
      if(m.event==='play')plSetPlaying(true);
      else if(m.event==='pause')plSetPlaying(false);
      /* seek-подтверждение: время встало около цели — хватит досылать */
      if(KB.seek&&Math.abs(t-KB.seek.target)<=10)KB.seek=null;
      if(m.event==='pause'||m.event==='seek')
        liveProgressSend(null,true,false,t,KB.dur);   /* пауза/перемотка — сразу на сервер */
      else if(t>PROG_MIN_T)
        liveProgressSend(null,false,false,t,KB.dur);  /* во время игры — с троттлом 15 с */
      return;
    }
    if(m.event==='getTimeSave'&&m.saveInfo){
      /* их ЛОКАЛЬНЫЙ сейв: позицию для resume не берём (отстаёт и
         привязана к устройству), нужны серия/озвучка, которые могли
         переключить внутри плеера */
      kbSyncSaveInfo(m.saveInfo);
      return;
    }
  }
  function kbSyncSaveInfo(si){
    if(!si||typeof si!=='object')return;
    var fresh=Date.now()-KB.mountedAt<15000;   /* 15 с после монтирования — их сейв может быть устаревшим */
    var st=(si.serial&&typeof si.serial==='object')?si.serial:null;
    if(st&&(st.season||st.episode)){
      var same=(!st.season||Number(st.season)===Number(VW.season||0))&&
               (!st.episode||Number(st.episode)===Number(VW.ep||0));
      /* окно 15 с после монтирования — их сейв может быть устаревшим
         (прошлый визит), игнор; после окна принимаем только свежие
         переключения — время у них меньше минуты */
      if(!same&&!fresh&&kbParseTime(si.time)<60){
        /* пользователь переключил серию в самом плеере: отражаем в
           состоянии страницы, чтобы история писалась с верной серией */
        if(st.season)VW.season=Number(st.season);
        if(st.episode)VW.ep=Number(st.episode);
        vwSave();
        renderDrops();
      }
    }
    /* озвучку переключили внутри плеера: idTranslation → имя по URL-ам
       переводов; зеркалим в наш дропдаун (без перезагрузки плеера) */
    var mid=/^t?(\d+)$/.exec(String(si.idTranslation||''));
    if(mid&&KB.trans.length){
      for(var i=0;i<KB.trans.length;i++)
        if(KB.trans[i].id===mid[1]&&KB.trans[i].name&&KB.trans[i].name!==VW.voice){
          VW.voice=KB.trans[i].name;
          vwSave();
          renderDrops();
          break;
        }
    }
  }
  /* единственный слушатель: только JSON-строки и только от НАШИХ iframe */
  window.addEventListener('message',function(ev){
    if(typeof ev.data!=='string'||ev.data.charAt(0)!=='{')return;
    var msg=null;
    try{msg=JSON.parse(ev.data);}catch(_){return;}
    if(!msg||!msg.event)return;
    var f=KB.iframe;
    if(!f||ev.source!==f.contentWindow)return;   /* чужое — игнор */
    kbHandle(msg);
  });

  /* ---------- Kinobox: зеркала агрегатора и браузерный фолбэк ----------
     Сервер собирает список плееров агрегатора со своей сети; если она
     заблокирована (fbphdplay.top недоступен из РФ без VPN), зеркала
     молчат и список не приезжает — тогда браузер сам спрашивает зеркала
     (CORS у API открыт), а URL выбранных источников уже в его руках —
     POST /players/resolve для них не нужен. fbcdnplayer.com — рабочее
     зеркало (домен kinokino.red, доступен из РФ без VPN), остальные —
     фолбэки на случай ротации доменов агрегатора. */
  var KB_MIRRORS=['https://fbcdnplayer.com','https://fbphdplay.top','https://kinobox.in','https://api.kinobox.tv','https://kinobox.tube'];
  var KB_DIRECT={};   /* srcId -> {iframeUrl, translations[]} из браузера */

  function KB_DIRECT_URL(src){
    /* URL источника с учётом выбранной озвучки (перевода агрегатора) */
    var rec=KB_DIRECT[src.id];
    if(!rec)return '';
    var url=rec.iframeUrl||'';
    if(src.caps&&src.caps.voice&&VW.voice&&rec.translations){
      for(var i=0;i<rec.translations.length;i++){
        if(rec.translations[i].name===VW.voice){
          url=rec.translations[i].iframeUrl;break;
        }
      }
    }
    return url;
  }

  /* ---------- громкость: уровень и мьют переживают перезагрузку ----------
     Раньше после каждой перезагрузки страницы — 55% и мьют; теперь
     сохраняем состояние при каждом изменении (обёртка volUI). */
  try{
    var vSaved=JSON.parse(localStorage.getItem(VOL_KEY)||'null');
    if(vSaved&&typeof vSaved.level==='number')VOL.level=Math.min(1,Math.max(0,vSaved.level));
    if(vSaved&&typeof vSaved.muted==='boolean')VOL.muted=vSaved.muted;
  }catch(_){}
  var volUIDemo=volUI;
  volUI=function(){
    volUIDemo();
    try{localStorage.setItem(VOL_KEY,JSON.stringify({level:VOL.level,muted:!!VOL.muted}));}catch(_){}
  };
  volUI();

  /* ---------- гул: синтезатор макета замолкает навсегда ----------
     Причина гула: демо-plLoadSwap ставил PL.playing=true ДО создания
     <video>, audioSync поднимал gain WebAudio-синтезатора; когда
     видео запускалось, ветка LIVE_VID просто возвращалась — gain
     никто не сбрасывал, и синтезатор гудел под звуком серии. */
  audioSync=function(){
    if(LIVE_VID){try{LIVE_VID.muted=VOL.muted;LIVE_VID.volume=VOL.level;}catch(_){}}
    if(VOL.master){
      try{
        var g=VOL.master.gain,n=VOL.ctx.currentTime;
        g.cancelScheduledValues(n);g.setTargetAtTime(0,n,.04);
      }catch(_){}
    }
    try{VOL.ctx&&VOL.ctx.suspend&&VOL.ctx.suspend();}catch(_){}
  };
  audioSync();

  /* ---------- макет плеера выключен ----------
     Демо-бут (vwLoad + vwApply) отработал выше в этом же синхронном
     тике и успел покрасить сцену под «Атаку титанов» — браузер ещё
     ничего не рисовал: этот же тик приводит сцену в нейтральное
     состояние «Загружаем плееры…». Наш плеер появится, только когда
     пользователь выберет hls-источник (Anilibria). */
  stage.classList.remove('is-embed');
  stage.classList.add('is-live-empty','is-loading');
  $('#plLoadText').textContent='Загружаем плееры…';
  PL.trailer=false;PL.dur=0;PL.t=0;plPaint();
  plSetPlaying(false);
  try{$('#plFrame').removeAttribute('src');}catch(_){}
  $('#plPanel').classList.add('hidden');
  $('#plEpsWrap').classList.add('hidden');
  $('#plNext').classList.add('hidden');
  $('#plChip').classList.add('hidden');
  $('#plSrcChip').classList.add('hidden');
  $('#plNotice').classList.add('hidden');

  /* ---------- кнопка «‹ предыдущая серия» в панели плеера ----------
     В макете была только «следующая»; вешаем.prev перед .next */
  (function(){
    var nx=$('#plNext');
    if(!nx||$('#plPrev'))return;
    var b=document.createElement('button');
    b.className='pl-btn';
    b.id='plPrev';
    b.type='button';
    b.setAttribute('aria-label','Предыдущая серия');
    b.title='Предыдущая серия (P)';
    b.innerHTML='<svg width="17" height="17" viewBox="0 0 24 24" fill="currentColor"><path d="M18 5.3v13.4c0 .8-.9 1.3-1.6.9L5.9 12.9c-.6-.4-.6-1.4 0-1.8l10.5-6.7c.7-.4 1.6.1 1.6.9Z"/><rect x="3" y="5" width="2.4" height="14" rx="1.1"/></svg>';
    nx.parentNode.insertBefore(b,nx);
    b.classList.add('hidden');
    b.addEventListener('click',function(e){e.stopPropagation();previousEpisode();});
  })();

  /* ---------- перемотка: без поломки звука ----------
     Раньше каждый pointermove писал video.currentTime — hls.js не
     успевал заканчивать seek, аудиобуферы расшатывались, звук ломался
     до перезагрузки страницы. Теперь: во время драга видео на паузе,
     новый seek уходит только после события seeked предыдущего;
     «хвост» драга доигрывается цепочкой. */
  function liveSeekFinish(){
    clearTimeout(liveSeekTimer);
    if(LIVE_VID)LIVE_VID.removeEventListener('seeked',liveSeekFinish);
    liveSeekBusy=false;
    if(LIVE_VID&&liveSeekTarget!=null){liveSeekApply();return;}
    if(!liveScrub)liveScrubDone();   /* драг закрыт и хвост доехал */
  }
  /* конец драг-сессии: возобновляем, если до перемотки играло */
  function liveScrubDone(){
    if(liveResumeAfter===true&&LIVE_VID){
      try{var p=LIVE_VID.play();if(p&&p.catch)p.catch(function(){});}catch(_){}
    }
    liveResumeAfter=null;
  }
  function liveSeekApply(){
    liveSeekBusy=true;
    if(!LIVE_VID){liveSeekBusy=false;return;}
    var t=liveSeekTarget;
    liveSeekTarget=null;
    if(t==null||!isFinite(t)){liveSeekBusy=false;return;}
    if(Math.abs((LIVE_VID.currentTime||0)-t)<.3){liveSeekFinish();return;}
    clearTimeout(liveSeekTimer);
    liveSeekTimer=setTimeout(liveSeekFinish,1200);
    LIVE_VID.addEventListener('seeked',liveSeekFinish);
    try{LIVE_VID.currentTime=t;}catch(_){liveSeekFinish();}
  }
  liveSeekSync=function(){
    if(!LIVE_VID)return;
    liveSeekTarget=PL.t;
    if(liveSeekBusy)return;
    liveSeekApply();
  };
  (function(){
    var seek=$('#plSeek');
    if(!seek)return;
    seek.addEventListener('pointerdown',function(){
      if(!LIVE_VID)return;
      /* «липкий» флаг: серия быстрых драгов не должна забыть,
         что до первого из них видео играло (пауза внутри драга —
         наша же, ставить её дважды нельзя) */
      if(liveResumeAfter===null)liveResumeAfter=!LIVE_VID.paused;
      liveScrub=true;
      try{LIVE_VID.pause();}catch(_){}
    });
    var end=function(){
      if(!liveScrub)return;
      liveScrub=false;
      if(LIVE_VID&&liveSeekTarget!=null&&!liveSeekBusy)liveSeekApply();
      else if(!liveSeekBusy)liveScrubDone();
      /* если seek ещё в полёте — доматает liveSeekFinish по seeked */
    };
    seek.addEventListener('pointerup',end);
    seek.addEventListener('pointercancel',end);
  })();

  /* пересборка потока при фатальной ошибке — на той же позиции;
     не чаще 3 раз за 30 секунд, иначе честный тост */
  function liveRecoverHls(){
    var now=Date.now();
    if(now-liveRecoverT>30000)liveRecoverN=0;
    liveRecoverT=now;
    if(++liveRecoverN>3){
      liveRecoverN=0;
      toast('Поток оборвался — попробуйте другой источник');
      return;
    }
    liveSeekPct=PL.dur?(PL.t/PL.dur):0;
    liveApply();
  }

  function liveClearStage(){
    LIVE_VID=null;
    liveMounted=null;      /* v11.1: смонтированного плеера больше нет */
    liveSeekPct=null;
    liveSeekTarget=null;liveSeekBusy=false;liveScrub=false;liveResumeAfter=null;
    clearTimeout(liveSeekTimer);
    kbTeardown();   /* мост к alloha уходит вместе с их iframe */
    var f=stage.querySelector('.pl-live-iframe');
    if(f)f.remove();
    var v=stage.querySelector('.pl-live-video');
    if(v){
      try{v.pause();v.removeAttribute('src');v.load();}catch(_){ }
      v.remove();
    }
    if(liveHlsInst){try{liveHlsInst.destroy();}catch(_){ }liveHlsInst=null;}
    stage.classList.remove('is-live-embed','is-live-hls','is-live-empty');
    /* оверлей «Загружаем плееры…» уходит вместе с очисткой сцены:
       любая ветка показа (видео, трейлер, заглушка) начинает с неё */
    stage.classList.remove('is-loading');
  }

  /* alloha понимает состояние в URL: ?episode=3&season=2&translation=66
     (перевод — числом, без «t»). Домен theatre.* игнорирует episode/season
     — ведём на рабочее зеркало sansa.*. Домены агрегатора ротируются
     (было theatre.stravers.live, стало theatre.standoffyc.com), поэтому
     меняем по префиксу «theatre.», а не по точному домену.
     Свою серию/сезон прописываем ВСЕГДА: раньше параметр пропускался, если
     в ссылке агрегатора уже был episode=1 — из-за этого «Продолжить»
     открывал не ту серию (работал только seek по времени). */
  function kbBuildUrl(srcId,url){
    if(srcId!=='alloha')return url;
    var u=String(url||'');
    u=u.replace(/^(https?:\/\/)theatre\./i,'$1sansa.');
    if(VW.ep){
      u=u.replace(/([?&])episode=[^&]*&?/i,'$1');
      u=u.replace(/([?&])season=[^&]*&?/i,'$1');
      u=u.replace(/[?&]&/,'?').replace(/[?&]$/,'');
      u+=(u.indexOf('?')<0?'?':'&')+'episode='+VW.ep;
      if(VW.season&&VW.season>1)u+='&season='+VW.season;
    }
    return u;
  }

  function liveEmbedIframe(url,srcId){
    srcId=srcId||VW.src;
    liveClearStage();
    var f=document.createElement('iframe');
    f.className='pl-live-iframe';
    /* allow у alloha: autoplay обязателен; referrerpolicy не ставим —
       alloha требует Referer, с no-referrer отдаёт «контент не найден» */
    f.src=kbBuildUrl(srcId,url);
    f.allow='autoplay; fullscreen; encrypted-media; picture-in-picture; web-share';
    f.setAttribute('allowfullscreen','');
    stage.appendChild(f);
    stage.classList.add('is-embed','is-live-embed');
    /* v11.1: запоминаем, ЧТО смонтировано — «Продолжить» не должен
       пересоздавать этот же плеер и терять позицию */
    liveMounted=(srcId!=='trailer')?{src:srcId,season:VW.season,ep:VW.ep,voice:VW.voice}:null;
    /* мост к alloha: события/команды postMessage (позиция, длительность,
       seek для возобновления). Историю теперь пишут только события
       САМОГО плеера (см. kbHandle) — таймера «iframe открыт 30 с»
       больше нет: открыл страницу и ушёл — в историю не попадает */
    kbMount(f,srcId);
  }

  /* грузим hls.js по цепочке источников; onload ≠ успех — страница
     блокировки CDN может «загрузиться» без глобала Hls, проверяем */
  function liveLoadScript(srcs,ok){
    if(!srcs.length){toast('Не удалось загрузить HLS-плеер');return;}
    var url=srcs[0];
    if(liveLoadedScripts[url]){
      if(window.Hls){ok&&ok();return;}
      liveLoadScript(srcs.slice(1),ok);return;
    }
    var s=document.createElement('script');
    s.src=url;
    s.onload=function(){
      liveLoadedScripts[url]=1;
      if(window.Hls){ok&&ok();return;}
      liveLoadScript(srcs.slice(1),ok);
    };
    s.onerror=function(){liveLoadScript(srcs.slice(1),ok);};
    document.head.appendChild(s);
  }

  /* Anilibria (и прямые файлы): играем в СОБСТВЕННОМ плеере сайта —
     <video> без браузерных контролов; наша панель (кнопки, полоса,
     время, громкость, качество, фуллскрин) управляет им через LIVE_VID */
  function liveNativeVideo(url){
    liveClearStage();
    var v=document.createElement('video');
    v.className='pl-live-video';
    v.playsInline=true;
    v.setAttribute('playsinline','');
    v.preload='auto';
    stage.appendChild(v);
    /* is-embed НЕ добавляем: наша панель остаётся на сцене */
    stage.classList.add('is-live-hls');
    LIVE_VID=v;
    /* v11.1: состояние смонтированного потока (трейлер — не в счёт) */
    liveMounted=PL.trailer?null:{src:VW.src,season:VW.season,ep:VW.ep,voice:VW.voice};
    /* v5: громкость — сохранённая пользователем (kuvion_vol_v1) */
    try{v.volume=VOL.level;v.muted=VOL.muted;}catch(_){}
    volUI();
    PL.dur=0;PL.t=0;plPaint();plSetPlaying(false);
    v.addEventListener('loadedmetadata',function(){
      if(isFinite(v.duration)&&v.duration>0){
        PL.dur=v.duration;plPaint();
        /* возобновление с сервера: та же серия/сезон/источник и время
           10 с…(длительность−10 с) — продолжаем с места остановки */
        if(LIVE_RESUME&&kbResumeMatch(LIVE_RESUME)&&
           LIVE_RESUME.time>PROG_MIN_T&&LIVE_RESUME.time<v.duration-10){
          try{v.currentTime=LIVE_RESUME.time;}catch(_){}
          toast('Продолжаем с '+plFmt(LIVE_RESUME.time));
        }
        LIVE_RESUME=null;
        /* позиция после смены качества/источника */
        if(liveSeekPct!=null){
          try{v.currentTime=liveSeekPct*v.duration;}catch(_){ }
          liveSeekPct=null;
        }
      }
    });
    /* LIVE_VID===v — событие принадлежит живому видео: при разборке
       сцены (смена серии/источника) старое видео присылает pause уже
       ПОСЛЕ смены VW.ep — такую позицию новому эпизоду не приписываем */
    v.addEventListener('timeupdate',function(){PL.t=v.currentTime||0;plPaint();if(LIVE_VID===v&&PL.dur>0)liveProgressSend(PL.t/PL.dur,false,false,PL.t,PL.dur);});
    v.addEventListener('play',function(){plSetPlaying(true);});
    v.addEventListener('pause',function(){plSetPlaying(false);if(LIVE_VID===v&&PL.dur>0)liveProgressSend(PL.t/PL.dur,true,false,PL.t,PL.dur);});
    v.addEventListener('ended',function(){
      plSetPlaying(false);
      PL.t=PL.dur;plPaint();
      if(LIVE_VID===v)liveProgressSend(1,true,false,PL.t,PL.dur);   /* досмотрели — прогресс зафиксирован */
      /* автопереход к следующей серии — как в старой версии */
      if(liveAutoplay&&liveHasEps&&!PL.trailer)nextEpisode();
    });
    v.addEventListener('error',function(){
      if(!liveHlsInst){toast('Поток недоступен — попробуйте другой источник');return;}
      /* v5: декодер сломался (обычно после жёсткой перемотки) —
         пересобираем поток на той же позиции, без перезагрузки */
      liveRecoverHls();
    });
    var tryPlay=function(){
      if(!liveAutoplay)return;
      var p=v.play();
      if(p&&p.catch)p.catch(function(){
        /* браузер запретил автоплей со звуком — как YouTube, без звука */
        v.muted=true;VOL.muted=true;volUI();
        var q=v.play();if(q&&q.catch)q.catch(function(){});
      });
    };
    if(/\.m3u8(\?|#|$)/i.test(url)){
      /* canPlayType врёт («maybe») — на десктопе ВСЕГДА hls.js (MSE) */
      liveLoadScript([
        '/assets/hls.min.js',
        'https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js',
        'https://cdnjs.cloudflare.com/ajax/libs/hls.js/1.5.20/hls.min.js'
      ],function(){
        if(window.Hls&&window.Hls.isSupported()){
          liveHlsInst=new window.Hls({enableWorker:true});
          liveHlsInst.loadSource(url);
          liveHlsInst.attachMedia(v);
          liveHlsInst.on(window.Hls.Events.MANIFEST_PARSED,tryPlay);
          liveHlsInst.on(window.Hls.Events.ERROR,function(_,d){
            if(!d||!d.fatal)return;
            /* v5: сначала мягкое лечение, пересборка — крайний случай */
            if(d.type===window.Hls.ErrorTypes.NETWORK_ERROR){
              try{liveHlsInst.startLoad();return;}catch(_){}
            }else if(d.type===window.Hls.ErrorTypes.MEDIA_ERROR){
              try{liveHlsInst.recoverMediaError();return;}catch(_){}
            }
            liveRecoverHls();
          });
        }else if(v.canPlayType('application/vnd.apple.mpegurl')){
          v.src=url;tryPlay();   /* iOS Safari: MSE нет, HLS умеет сам */
        }else{
          toast('Браузер не поддерживает HLS');
        }
      });
    }else{
      v.src=url;
      tryPlay();
    }
  }

  /* трейлер: настоящий, если у тайтла есть ссылка (YouTube/видео) */
  function liveTrailerUrl(u){
    if(!u||typeof u!=='string')return null;
    var m=u.match(/(?:youtube(?:-nocookie)?\.com\/(?:watch\?[^#]*v=|embed\/|shorts\/)|youtu\.be\/)([\w-]{6,})/);
    if(m)return 'https://www.youtube-nocookie.com/embed/'+m[1]+'?autoplay=1&rel=0&modestbranding=1';
    if(/^https?:\/\//i.test(u)&&/\.(mp4|webm|m3u8)(\?|#|$)/i.test(u))return u;
    return null;
  }
  var liveTrailer=liveTrailerUrl(TP.trailer);
  if(!liveTrailer){
    var tb=$('#tpTrailer');
    if(tb)tb.style.display='none';
  }

  /* v5: полоса серий без фейковых «просмотренных» отметок демо-юзера
     (renderEps базовой страницы красит серии по демо-прогрессу) */
  renderEps=function(){
    var cap=srcCap(VW.src);
    var src=srcMeta(VW.src);
    var notice=$('#plNotice');
    if(!cap.eps){
      /* без карты серий подсказка не нужна: полосы просто нет,
         навигация остаётся в панели самого источника */
      $('#plEpsWrap').classList.add('hidden');
      notice.classList.add('hidden');
      return;
    }
    if(!cap.voice){
      notice.classList.remove('hidden');
      $('#plNoticeText').innerHTML='Список озвучек <b>'+((src||{}).name)+'</b> не отдаёт — '
        +'играет дорожка источника по умолчанию.';
    }else notice.classList.add('hidden');
    var list=srcSeasonList(VW.src);
    var s=null;
    for(var i=0;i<list.length;i++)if(list[i].n===VW.season){s=list[i];break;}
    if(!s)s=list[0];
    if(!s){$('#plEpsWrap').classList.add('hidden');return;}
    $('#plEpsWrap').classList.remove('hidden');
    $('#plEps').innerHTML=Array.from({length:s.count},function(_,i){
      var n=i+1,cur=n===VW.ep;
      return '<button class="pl-ep'+(cur?' is-cur':'')+'" type="button"'+
        ' role="option" aria-selected="'+cur+'" data-ep="'+n+'"'+
        ' title="Серия '+n+(s.titles&&s.titles[i]?' · '+s.titles[i]:'')+'">'+n+'</button>';
    }).join('');
    epsCenter();
    epsArrows();
  };

  function liveApply(){
    if(!liveItems.length){
      liveClearStage();
      stage.classList.remove('is-loading','is-embed');
      stage.classList.add('is-live-empty');
      $('#plPanel').classList.add('hidden');
      $('#plEpsWrap').classList.add('hidden');
      $('#plNext').classList.add('hidden');
      var pb0=$('#plPrev');
      if(pb0)pb0.classList.add('hidden');
      $('#plNotice').classList.remove('hidden');
      $('#plNoticeText').innerHTML='Плееры для этого тайтла <b>пока не найдены</b>. '
        +'Если у источника они появятся — обнови страницу позже.';
      return;
    }
    stage.classList.remove('is-live-empty');
    stage.classList.remove('is-embed');
    PROG_T=0;   /* новый поток — сразу можно отправить позицию */
    var src=null;
    for(var i=0;i<liveItems.length;i++)if(liveItems[i].id===VW.src){src=liveItems[i];break;}
    if(!src)src=liveItems[0];
    VW.src=src.id;
    PL.trailer=false;
    $('#plChip').classList.remove('is-trailer');
    $('#plChip').style.display='none';     /* «сезон · серия» — только с картой серий */
    $('#plSrcChip').classList.remove('hidden');
    $('#plSrcChip').textContent=src.name;
    $('#plPanel').classList.remove('hidden');
    renderDrops();
    renderEps();
    var seasonList=SRC_SEASONS[src.id]||[];
    liveHasEps=!!(src.caps&&src.caps.eps&&seasonList.length>0);
    var pb=$('#plPrev');
    if(pb)pb.classList.toggle('hidden',!liveHasEps);
    $('#plNext').classList.toggle('hidden',!liveHasEps);
    if(liveHasEps){
      $('#plNotice').classList.add('hidden');
    }else{
      /* источника без карты серий подсказка не нужна: блок скрыт,
         полоса серий тоже — всё остаётся в панели самого плеера */
      $('#plEpsWrap').classList.add('hidden');
      $('#plNotice').classList.add('hidden');
    }
    if(KB_DIRECT[src.id]){
      /* v9: источник получен браузером напрямую из агрегатора — URL уже
         здесь (с учётом выбранной озвучки), POST /players/resolve не
         нужен: сервер про этот список не знает */
      var kbUrl=KB_DIRECT_URL(src);
      if(!kbUrl){toast('У источника «'+src.name+'» нет ссылки');return;}
      PLQ.items=['Авто','2160p','1080p','720p','480p'];
      PLQ.cur='Авто';
      $('#plQ').textContent=PLQ.cur;
      liveEmbedIframe(kbUrl,src.id);
      return;
    }
    stage.classList.add('is-loading');
    $('#plLoadText').textContent='Загружаем поток «'+src.name+'»…';
    KuvionData.api.resolve({
      title_id:Number(TP.id),
      source:src.id,
      season:liveHasEps?VW.season:null,
      episode:liveHasEps?VW.ep:null,
      voice:(src.caps&&src.caps.voice&&VW.voice)?VW.voice:null,
      quality:LIVE_Q||null
    }).then(function(r){
      stage.classList.remove('is-loading');
      if(!r||!r.url){toast('У источника «'+src.name+'» пока нет потока');return;}
      if(r.kind==='hls'){
        /* свой плеер: меню качества реально переключает поток */
        PLQ.items=['Авто','1080p','720p','480p'];
        PLQ.cur=({'fhd':'1080p','hd':'720p','sd':'480p'})[LIVE_Q||'hd']||'720p';
        $('#plQ').textContent=PLQ.cur;
        liveNativeVideo(r.url);
      }else{
        /* v9: внешний iframe-плеер (встроенные плееры агрегатора
           Kinobox, Kodik из базы) — качество и озвучки у него свои */
        PLQ.items=['Авто','2160p','1080p','720p','480p'];
        PLQ.cur='Авто';
        $('#plQ').textContent=PLQ.cur;
        liveEmbedIframe(r.url,src.id);
      }
    }).catch(function(e){
      stage.classList.remove('is-loading');
      liveClearStage();
      stage.classList.add('is-live-empty');
      toast('«'+src.name+'»: '+(e&&e.message?e.message:'поток недоступен'));
    });
  }

  /* выбор качества в живом режиме: реально работает у Anilibria (HLS),
     у внешних iframe качество переключает сам плеер источника */
  LIVE_QUALITY_FN=function(v){
    if(!LIVE_VID){
      toast('Качество переключает сам плеер источника');
      return;
    }
    var q={'Авто':'hd','1080p':'fhd','720p':'hd','480p':'sd'}[v]||'hd';
    if(q===LIVE_Q)return;
    LIVE_Q=q;
    liveSeekPct=PL.dur?PL.t/PL.dur:0;   /* вернём позицию после пересбора */
    liveApply();
  };

  /* ---------- подмена демо-пайплайна: макета больше нет ---------- */
  vwApply=function(resume){
    if(!liveReady)return;      /* список плееров в пути — уже показана загрузка */
    liveApply();
  };
  plToggle=function(){
    if(LIVE_VID){
      try{LIVE_VID.paused?LIVE_VID.play().catch(function(){}):LIVE_VID.pause();}catch(_){}
      return;
    }
    /* v11.1: внешний плеер уже смонтирован — управляем им через мост
       (postMessage play/pause), а НЕ пересборкой iframe: пересборка
       сбрасывала позицию и показывала «Загружаем плеер…» */
    if(KB.iframe&&KB.srcId){
      kbSend({api:KB.playing?'pause':'play'});
      return;
    }
    if(!liveReady)return;      /* пусто/загрузка — макета нет, играть нечего */
    liveAutoplay=true;
    liveApply();
  };
  plStart=function(trailer){
    liveAutoplay=true;
    clearTimeout(plLoadT);
    $('#playerBlock').scrollIntoView({behavior:'smooth',block:'center'});
    if(trailer&&liveTrailer){
      stage.classList.remove('is-loading');
      PL.trailer=true;
      $('#plChip').style.display='';
      $('#plChip').textContent='Трейлер';
      $('#plChip').classList.add('is-trailer');
      $('#plSrcChip').classList.add('hidden');
      $('#plNext').classList.add('hidden');
      var pbt=$('#plPrev');
      if(pbt)pbt.classList.add('hidden');
      PL.dur=0;PL.t=0;plPaint();
      if(/\.(mp4|webm)(\?|#|$)/i.test(liveTrailer))liveNativeVideo(liveTrailer);
      else liveEmbedIframe(liveTrailer,'trailer');
      return;
    }
    if(!liveReady){
      stage.classList.add('is-loading');
      $('#plLoadText').textContent='Загружаем плееры…';
      return;
    }
    /* v11.1: «Продолжить»/«Смотреть» не пересобирает уже стоящий плеер.
       На загрузке страницы плеер монтируется сразу (вместе с точкой
       возобновления), и нажатие кнопки пересоздавало iframe — точка
       терялась и заново показывалась «Загружаем плеер…». Тот же
       источник/сезон/серия/озвучка — просто показываем стоящий
       плеер; своё видео — ещё и запускаем */
    if(!PL.trailer&&liveMountedSame()&&
       (stage.querySelector('.pl-live-iframe,.pl-live-video'))){
      if(LIVE_VID){try{var pStart2=LIVE_VID.play();if(pStart2&&pStart2.catch)pStart2.catch(function(){});}catch(_){}}
      return;
    }
    liveApply();
  };
  /* v5: переключение потока — мгновенно и без театра макета
     (фейковая пауза 620 мс + plSetPlaying(true) до создания видео —
     именно они и включали «гул» синтезатора) */
  plLoadSwap=function(label,fn,force){
    liveAutoplay=true;
    if(typeof fn==='function')fn();
  };
  /* следующая серия: в пределах сезона — +1, в конце — следующий
     сезон с первой серии */
  nextEpisode=function(){
    if(!liveReady)return;
    if(PL.trailer)return;
    if(!liveHasEps){toast('Серии переключайте в панели самого плеера');return;}
    var nums=SRC_SEASONS[VW.src]||[];
    var cur=SEASONS.find(x=>x.n===VW.season);
    if(cur&&VW.ep<cur.count){VW.ep=VW.ep+1;vwSave();liveAutoplay=true;liveApply();return;}
    var i=nums.indexOf(VW.season);
    if(i>-1&&i<nums.length-1){VW.season=nums[i+1];VW.ep=1;vwSave();liveAutoplay=true;liveApply();toast('Сезон '+VW.season+' · серия 1');return;}
    toast('Это последняя доступная серия');
  };
  /* v5: предыдущая серия: в пределах сезона — −1, в начале —
     последний сезон перед текущим (зеркально следующей) */
  function previousEpisode(){
    if(!liveReady)return;
    if(PL.trailer)return;
    if(!liveHasEps){toast('Серии переключайте в панели самого плеера');return;}
    var nums=SRC_SEASONS[VW.src]||[];
    if(VW.ep>1){VW.ep=VW.ep-1;vwSave();liveAutoplay=true;liveApply();return;}
    var i=nums.indexOf(VW.season);
    if(i>0){
      var prev=nums[i-1];
      var s=SEASONS.find(x=>x.n===prev);
      VW.season=prev;VW.ep=s&&s.count?s.count:1;
      vwSave();liveAutoplay=true;liveApply();
      toast('Сезон '+prev+' · серия '+VW.ep);
      return;
    }
    toast('Это первая доступная серия');
  }

  /* ---------- клавиатура: F — фуллскрин, N/P — серии ----------
     Работают и без фокуса на плеере; e.code — физическая клавиша,
     работает на любой раскладке. Когда фокус на сцене — там свой
     обработчик (f/n были и раньше), здесь только не-дублируем. */
  document.addEventListener('keydown',function(e){
    if(e.ctrlKey||e.metaKey||e.altKey)return;
    var t=e.target;
    if(t&&t.closest&&t.closest('input,textarea,select,[contenteditable]'))return;
    if(!LIVE_VID)return;               /* наш плеер активен */
    /* фокус на сцене — там свой обработчик (space/arrows/m/f/n);
     * исключением — P: в сцене этой клавиши не было */
    if(t&&stage.contains(t)&&e.code!=='KeyP')return;
    if(e.code==='KeyF'){e.preventDefault();plFullToggle();}
    else if(e.code==='KeyN'){e.preventDefault();nextEpisode();}
    else if(e.code==='KeyP'){e.preventDefault();previousEpisode();}
  });

  /* превью-панель: вместо макетных тостов «Плеер — в разработке» —
     переход на страницу тайтла (cloneNode снимает старых слушателей) */
  ['pvPlay','pvWatchBtn'].forEach(function(id){
    var b=document.getElementById(id);
    if(!b)return;
    var nb=b.cloneNode(true);
    b.parentNode.replaceChild(nb,b);
    nb.addEventListener('click',function(e){
      e.stopPropagation();
      var c=PVD.card;
      if(c&&c.dataset.id)location.href='/title/?id='+encodeURIComponent(c.dataset.id);
    });
  });

  /* превью карточек: wideList с бэкенда, без фейкового трейлера */
  pvFill=function(t){
    pvFillDemo(t);
    var wides=(t.wideList&&t.wideList.length?t.wideList:[t.wide,t.wide2,t.wide3,t.wide4]).filter(Boolean);
    /* v10: кадры тайтла с бэкенда (t.shots — первые из его ленты «Кадры»):
       превью показывает их так же, как страница тайтла; дубли широких
       кадров отсеиваем; постер — только когда ничего другого нет */
    var stills=(t.shots||[]).filter(function(s){return s&&wides.indexOf(s)<0;}).slice(0,4);
    var shots=wides.concat(stills);
    if(shots.length<2)shots=shots.concat(t.poster).filter(Boolean);
    PVD.media=shots.map(s=>({kind:'shot',src:s}));
    var strip=$('#pvThumbs');
    if(PVD.media.length){
      strip.innerHTML=PVD.media.map((m,i)=>
        `<button class="pv-thumb" data-m="${i}"><img src="${m.src}" alt="" loading="lazy"></button>`).join('');
      pvSetMedia(0);
    }else{
      strip.innerHTML='';
      $('#pvImg').removeAttribute('src');
      clearInterval(PVD.frameT);
    }
  };

  /* ---------- загрузка списка плееров ----------

     Сервер отвечает списком источников (title_players + агрегатор
     Kinobox, собранный со сети сервера). Если агрегаторные источники
     не приехали (зеркала молчали — Cloudflare рвёт часть соединений)
     или список пуст, а у тайтла есть ID Кинопоиска/IMDb, браузер сам
     спрашивает зеркала агрегатора и достраивает список — как старая
     версия сайта, где kinobox.js работал из браузера. */

  function liveFinish(){
    liveReady=true;
    if(!liveItems.length){
      console.info('[kuvion-live] у тайтла нет источников — показываем заглушку');
      liveApply();
      return;
    }
    /* перестраиваем реестр источников под живые данные */
    SRC_ALL.length=0;
    liveItems.forEach(function(it){
      SRC_ALL.push({id:it.id,name:it.name||it.id,native:!!it.native,
        fallback:!!it.fallback,hue:it.hue||null,
        cap:it.caps||{seasons:false,eps:false,voice:false}});
      SRC_VOICES[it.id]=it.voices||[];
      /* v5: карта серий hls-источников приходит с бэкенда (у релиза
         Anilibria она из самого релиза). Сезоны без данных тайтла
         синтезируем с числом серий из карты — иначе полоса серий
         не появится, хотя источник серии отдавать умеет */
      var srcSeasons=it.seasons||[];
      SRC_SEASONS[it.id]=srcSeasons.filter(function(n){
        return !SEASONS.length||SEASONS.some(function(s){return s.n===n;});
      });
      var epsMap=it.episodes||{};
      srcSeasons.forEach(function(n){
        var cnt=Number(epsMap[String(n)]||epsMap[n]||0);
        var ex=null;
        for(var k=0;k<SEASONS.length;k++)if(SEASONS[k].n===n){ex=SEASONS[k];break;}
        if(ex){if(cnt>0)ex.count=cnt;return;}
        if(cnt>0)SEASONS.push({n:n,year:null,tag:null,count:cnt,titles:[]});
      });
    });
    /* v10: приоритет источников — Alloha → Kodik → любой доступный
       (как в старой версии). Сервер уже сортирует так список, но
       браузерный фолбэк агрегатора (kbMerge) дописывает свои пункты
       в КОНЕЦ после anilibria — сортируем ещё раз тут, чтобы первый
       источник списка всегда был Alloha, когда он есть */
    var PRIO=['alloha','kodik','anilibria','veoveo','collaps','videoseed','turbo','gencit'];
    liveItems.sort(function(a,b){
      var ia=PRIO.indexOf(a.id),ib=PRIO.indexOf(b.id);
      if(ia<0)ia=PRIO.length;if(ib<0)ib=PRIO.length;
      return ia-ib;
    });
    srcPool=liveItems.map(function(it){return it.id;});
    /* v10: сохранённый выбор — только если у ЭТОГО тайтла источник жив;
       иначе — первый по приоритету (обычно Alloha), а не Anilibria
       «по привычке» из старого общего ключа, как было раньше */
    if(srcPool.indexOf(VW.src)<0)VW.src=srcPool[0]||null;
    var nums=SRC_SEASONS[VW.src]||[];
    if(nums.length){
      if(nums.indexOf(VW.season)<0)VW.season=nums[0];
      var s=null;
      for(var k=0;k<SEASONS.length;k++)if(SEASONS[k].n===VW.season){s=SEASONS[k];break;}
      VW.ep=Math.min(Math.max(1,VW.ep||1),s?s.count:1);
    }else{
      VW.season=null;VW.ep=null;
    }
    /* озвучку не теряем: прошлый выбор жив, пока он есть в списке
       (раньше любой перезапуск сбрасывал дропдаун на первую) */
    var vvo=VW.voice;
    VW.voice=(SRC_VOICES[VW.src]||[])[0]||'';
    if(vvo&&(SRC_VOICES[VW.src]||[]).indexOf(vvo)>=0)VW.voice=vvo;

    /* возобновление просмотра: серверный прогресс — самое свежее
       состояние (последняя позиция, источник, сезон, серия, озвучка).
       Открываем ровно его; точку (сек) доедут плееры: свой —
       video.currentTime, alloha — postMessage-seek до подтверждения */
    var TPpr=(TP&&TP.progress)||null;
    if(TPpr&&TPpr.src&&srcPool.indexOf(TPpr.src)>=0){
      VW.src=TPpr.src;
      var nums2=SRC_SEASONS[VW.src]||[];
      if(TPpr.season!=null&&(!nums2.length||nums2.indexOf(TPpr.season)>=0))
        VW.season=TPpr.season;
      if(TPpr.ep!=null){
        var s2=null;
        for(var k2=0;k2<SEASONS.length;k2++)if(SEASONS[k2].n===VW.season){s2=SEASONS[k2];break;}
        VW.ep=Math.min(Math.max(1,TPpr.ep),s2&&s2.count?s2.count:Math.max(1,TPpr.ep));
      }
      var vs2=SRC_VOICES[VW.src]||[];
      if(TPpr.voice&&vs2.indexOf(TPpr.voice)>=0)VW.voice=TPpr.voice;
      LIVE_RESUME={src:VW.src,season:VW.season,ep:VW.ep,
                   time:(typeof TPpr.time==='number'&&TPpr.time>0)?TPpr.time:0};
    }
    liveApply();
  }

  /* ID Кинопоиска/IMDb: из ответа /players (extIds) или из карточки
     тайтла (TP.kp / TP.imdb — бэкенд кладёт их в пространство title) */
  function kbResolveIds(res){
    var ext=(res&&res.extIds)||{};
    var kp=ext.kinopoisk||(TP&&TP.kp)||'',imdb=ext.imdb||(TP&&TP.imdb)||'';
    return Promise.resolve({kp:kp,imdb:imdb});
  }

  /* Плееры агрегатора из браузера: зеркала — ПАРАЛЛЕЛЬНО, таймаут 7с на
     зеркало (AbortController), побеждает первый успешный ответ — висящее
     зеркало больше не подвешивает список. Плееры без iframeUrl
     отбрасываем, как это делает бэкенд */
  function kbFetchDirect(kp,imdb){
    var q=kp?('kinopoisk='+encodeURIComponent(kp)):('imdb='+encodeURIComponent(imdb));
    return new Promise(function(resolve,reject){
      var done=false,errors=0;
      KB_MIRRORS.forEach(function(base){
        var ctrl=('AbortController'in window)?new AbortController():null;
        var timer=ctrl?setTimeout(function(){try{ctrl.abort();}catch(_){}},7000):null;
        fetch(base+'/api/players?'+q,{signal:ctrl?ctrl.signal:undefined})
          .then(function(r){
            if(!r.ok)throw new Error('HTTP '+r.status);
            return r.json();
          })
          .then(function(data){
            if(timer)clearTimeout(timer);
            if(done)return;
            done=true;resolve(data);
          })
          .catch(function(){
            if(timer)clearTimeout(timer);
            if(done)return;
            errors++;
            if(errors===KB_MIRRORS.length)reject(new Error('все зеркала молчат'));
          });
      });
    }).then(function(data){
      var rows=(data&&data.data)||[],out=[];
      for(var i=0;i<rows.length;i++){
        var row=rows[i]||{};
        var url=(row.iframeUrl||'').trim(),type=(row.type||'').trim();
        if(!url||!type)continue;
        var trs=[];
        (row.translations||[]).forEach(function(t){
          var tu=((t&&t.iframeUrl)||'').trim(),tn=((t&&t.name)||'').trim();
          if(tu&&tn)trs.push({name:tn,iframeUrl:tu});
        });
        out.push({type:type,iframeUrl:url,translations:trs});
      }
      return out;
    });
  }

  /* Браузерный список агрегатора: одноимённые серверные пункты
     заменяются (ссылки агрегатора свежее), озвучки — в дропдаун */
  function kbMerge(rows){
    var byId={};
    rows.forEach(function(r){byId[r.type.toLowerCase()]=r;});
    liveItems=liveItems.filter(function(it){return !byId[it.id];});
    rows.forEach(function(r){
      var sid=r.type.toLowerCase();
      KB_DIRECT[sid]=r;
      var voices=r.translations.map(function(t){return t.name;});
      liveItems.push({id:sid,name:r.type,native:false,kind:'iframe',
        fallback:false,hue:null,kb:true,
        caps:{seasons:false,eps:false,voice:voices.length>0},
        seasons:[],voices:voices,episodes:{}});
    });
  }

  /* Запустить фолбэк, если он уместен (серверный список пуст или без
     агрегаторных плееров). Возвращает true, если список будет достроен
     асинхронно (liveFinish придёт позже) */
  function kbTryFallback(res){
    var hasKb=liveItems.some(function(it){return it.kb;});
    if(liveItems.length&&hasKb)return false;   /* сервер уже собрал */
    kbResolveIds(res).then(function(ids){
      if(!ids.kp&&!ids.imdb){liveFinish();return;}
      kbFetchDirect(ids.kp||null,ids.imdb||null).then(function(rows){
        if(rows.length)kbMerge(rows);
        else console.info('[kuvion-live] у агрегатора нет плееров для этого тайтла');
        liveFinish();
      }).catch(function(){
        console.warn('[kuvion-live] зеркала агрегатора недоступны и из браузера');
        liveFinish();
      });
    });
    return true;
  }

  /* гонка с таймаутом: сервер на холодном кэше может отвечать медленно —
     дольше 25с не ждём, дальше — браузерный фолбэк по extIds/TP */
  Promise.race([
    KuvionData.api.players(TP.id),
    new Promise(function(_,rej){setTimeout(function(){rej(new Error('таймаут ответа /players'));},25000);})
  ]).then(function(res){
    /* v9: свой плеер (kind=hls — Anilibria) + внешние iframe-встройки
       (встроенные плееры агрегатора Kinobox: Alloha, VeoVeo, …) */
    liveItems=((res&&res.items)||[]).filter(x=>x&&x.id&&(x.kind==='hls'||x.kind==='iframe'));
    if(kbTryFallback(res))return;
    liveFinish();
  }).catch(function(e){
    /* API недоступен/таймаут — пробуем браузерный фолбэк по ID
       Кинопоиска/IMDb (TP из пространства title); не выйдет —
       честная заглушка, а не возврат к макету */
    console.warn('[kuvion-live] плееры: '+(e&&e.message||'ошибка'));
    liveItems=[];
    if(kbTryFallback(null))return;
    liveReady=true;
    liveApply();
  });
})();
