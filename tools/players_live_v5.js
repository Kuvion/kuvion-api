/* ---------- KVUION-LIVE: живые плееры и трейлер из бэкенда (v7) ----------
   В live-режиме плеер перестаёт быть демо-макетом:
   • список источников — GET /api/v1/titles/{id}/players (без входа);
   • ссылка на поток — POST /api/v1/players/resolve;
   • правило владельца: ВСЕ плееры — внешний iframe (kind=iframe),
     и Kinobox (kind=kinobox — грузит kinobox.js и ищет по ID
     Кинопоиска), и ТОЛЬКО Anilibria (kind=hls) играет в собственном
     плеере сайта: <video> без браузерных контролов + hls.js,
     управляют наши полоса/кнопки/громкость (мост LIVE_VID);
   • трейлер — если у тайтла есть tp.trailer (YouTube) — настоящий,
     если нет — кнопка «Трейлер» скрывается.
   v4 (фикс «Поток недоступен»): canPlayType врёт («maybe», а MPEG-TS
     в Chrome не играет) — на десктопе ВСЕГДА hls.js (MSE), нативно
     только iOS Safari; hls.js со СВОЕГО домена /assets/hls.min.js
     (CDN — фолбэки), после onload проверяем глобал Hls.
   v5 (полноценный плеер, макеты удалены):
   • ДЕМО-МАКЕТ ПЛЕЕРА ВЫКЛЮЧЕН: до ответа API — нейтральная загрузка
     «Загружаем плееры…»; наш плеер появляется только у источника
     kind=hls (сейчас это Anilibria); тосты «Плеер — в разработке» в
     превью-панели заменены переходом на страницу тайтла; фейковые
     «просмотренные» серии больше не красятся;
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
   v6 (фикс «иногда нет плееров, хотя ID Кинопоиска есть»):
   • БРАУЗЕРНЫЙ ФОЛБЭК АГРЕГАТОРА: сервер собирает список Kinobox со
     своей сети, а зеркала (за Cloudflare) рвут часть соединений —
     половина тайтлов приезжала без плееров, хотя у агрегатора они
     есть (старая версия сайта через kinobox.js в браузере видела их
     всегда). Теперь, если агрегаторные источники не приехали или
     список пуст, а у тайтла есть ID Кинопоиска/IMDb (extIds в ответе
     /players · tp.kp в карточке · внешний запрос /titles/{id} для
     старого бэкенда), браузер сам опрашивает зеркала агрегатора
     (CORS открыт) и достраивает список; URL выбранных источников и
     озвучек берутся прямо из ответа — POST /players/resolve для них
     не нужен.
   v7 (фикс «Загружаем плееры…» навсегда у фолбэк-тайтлов):
   • ОВЕРЛЕЙ ЗАГРУЗКИ: liveEmbedIframe/liveKinobox не снимали
     is-loading — iframe плеера встраивался, но плашка «Загружаем
     плееры…» оставалась поверх него навсегда. Теперь is-loading
     снимает liveClearStage() (его вызывают все ветки показа: iframe,
     kinobox, видео, заглушка);
   • ФОЛБЭК БЕЗ ЗАВИСАНИЙ: зеркала опрашиваются ПАРАЛЛЕЛЬНО (раньше —
     цепочкой, и повисшее ПЕРВОЕ зеркало подвешивало весь список; с
     части сетей недоступен именно первый — fbphdplay.top), у каждого
     таймаут 7с (AbortController); побеждает первый НЕПУСТОЙ ответ —
     пустой ответ одного зеркала не должен перекрывать плееры,
     которые отдало другое; потолок ожидания — 7с, затем заглушка;
   • ТАЙМАУТ НА ПЕРВИЧНЫЙ /players — 25с (гонка): пока сервер на
     холодном кэше опрашивает молчащие зеркала, браузер не ждёт его
     вечно — уходит в браузерный фолбэк по ID тайтла. */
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

  /* v6: браузерный фолбэк Kinobox — как в старой версии сайта.
     Сервер собирает список плееров агрегатора со своей сети, но
     зеркала (за Cloudflare) периодически рвут часть соединений — тогда
     список приходит пустым, хотя ID Кинопоиска у тайтла есть и у
     агрегатора плееры есть. Тогда браузер сам спрашивает зеркала
     (CORS у API открыт), а URL выбранных источников/озвучек уже
     в его руках — POST /players/resolve для них не нужен.
     v7: зеркала опрашиваются ПАРАЛЛЕЛЬНО, у каждого таймаут 7с —
     повисшее зеркало (в т.ч. первое по списку) больше не подвешивает
     список; побеждает первый непустой ответ. */
  var KB_MIRRORS=['https://fbphdplay.top','https://api.kinobox.tv','https://kinobox.tube'];
  var KB_FETCH_TIMEOUT=7000;   /* мс на одно зеркало браузерного фолбэка */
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
    liveSeekPct=null;
    liveSeekTarget=null;liveSeekBusy=false;liveScrub=false;liveResumeAfter=null;
    clearTimeout(liveSeekTimer);
    var f=stage.querySelector('.pl-live-iframe');
    if(f)f.remove();
    var v=stage.querySelector('.pl-live-video');
    if(v){
      try{v.pause();v.removeAttribute('src');v.load();}catch(_){ }
      v.remove();
    }
    if(liveHlsInst){try{liveHlsInst.destroy();}catch(_){ }liveHlsInst=null;}
    stage.classList.remove('is-live-embed','is-live-hls','is-live-empty');
    /* v7: оверлей «Загружаем плееры…» уходит вместе с очисткой сцены.
       liveEmbedIframe/liveKinobox (ветки браузерного фолбэка и kind=
       kinobox) не снимали is-loading сами — iframe плеера оставался
       накрыт плашкой загрузки навсегда. */
    stage.classList.remove('is-loading');
  }

  function liveEmbedIframe(url){
    liveClearStage();
    var f=document.createElement('iframe');
    f.className='pl-live-iframe';
    f.src=url;
    f.allow='autoplay; fullscreen; encrypted-media; picture-in-picture';
    f.setAttribute('allowfullscreen','');
    stage.appendChild(f);
    stage.classList.add('is-embed','is-live-embed');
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
    /* v5: громкость — сохранённая пользователем (kuvion_vol_v1) */
    try{v.volume=VOL.level;v.muted=VOL.muted;}catch(_){}
    volUI();
    PL.dur=0;PL.t=0;plPaint();plSetPlaying(false);
    v.addEventListener('loadedmetadata',function(){
      if(isFinite(v.duration)&&v.duration>0){
        PL.dur=v.duration;plPaint();
        /* позиция после смены качества/источника */
        if(liveSeekPct!=null){
          try{v.currentTime=liveSeekPct*v.duration;}catch(_){ }
          liveSeekPct=null;
        }
      }
    });
    v.addEventListener('timeupdate',function(){PL.t=v.currentTime||0;plPaint();});
    v.addEventListener('play',function(){plSetPlaying(true);});
    v.addEventListener('pause',function(){plSetPlaying(false);});
    v.addEventListener('ended',function(){
      plSetPlaying(false);
      PL.t=PL.dur;plPaint();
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

  /* Kinobox: скрипт kinobox.js ищет балансировшки по ID Кинопоиска */
  function liveKinobox(kpId){
    liveClearStage();
    var d=document.createElement('div');
    d.className='pl-live-iframe';
    d.id='kinobox-root';
    stage.appendChild(d);
    stage.classList.add('is-embed','is-live-embed');
    var boot=function(){
      if(!window.kinobox){toast('Kinobox не загрузился');return;}
      try{
        window.kinobox('#kinobox-root',{
          baseUrl:'https://fbphdplay.top/',
          search:{kinopoisk:kpId}
        });
      }catch(_){toast('Ошибка Kinobox');}
    };
    if(window.kinobox){boot();return;}
    var s=document.getElementById('kinobox-script');
    if(s){
      var t0=Date.now();
      (function wait(){
        if(window.kinobox){boot();return;}
        if(Date.now()-t0>15000){toast('Таймаут загрузки Kinobox');return;}
        setTimeout(wait,200);
      })();
      return;
    }
    s=document.createElement('script');
    s.id='kinobox-script';
    s.src='https://fbphdplay.top/kinobox.js';
    s.onload=function(){liveLoadedScripts['kinobox']=1;boot();};
    s.onerror=function(){toast('Не удалось загрузить Kinobox');};
    document.head.appendChild(s);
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
      $('#plEpsWrap').classList.add('hidden');
      notice.classList.remove('hidden');
      $('#plNoticeText').innerHTML='Мы не управляем <b>'+((src||{}).name)+'</b> и не знаем его серий: '
        +'сезоны, серии и озвучку переключайте в панели самого плеера.';
      return;
    }
    if(!cap.voice){
      notice.classList.remove('hidden');
      $('#plNoticeText').innerHTML='Список озвучек <b>'+((src||{}).name)+'</b> не отдаёт — '
        +'дорожку выбирайте в панели самого плеера.';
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
      $('#plNoticeText').innerHTML='Плееры для этого тайтла <b>пока не найдены</b>. '+
        'Если у источника они появятся — обнови страницу позже.';
      return;
    }
    stage.classList.remove('is-live-empty');
    stage.classList.remove('is-embed');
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
      $('#plEpsWrap').classList.add('hidden');
      $('#plNotice').classList.remove('hidden');
      $('#plNoticeText').innerHTML='Сезоны, серии и озвучку переключайте <b>в панели самого плеера</b> «'+src.name+'».';
    }
    if(KB_DIRECT[src.id]){
      /* v6: источник получен браузером напрямую из агрегатора — URL уже
         здесь (с учётом выбранной озвучки), POST /players/resolve не
         нужен: сервер про этот список не знает */
      var kbUrl=KB_DIRECT_URL(src);
      if(!kbUrl){toast('У источника «'+src.name+'» нет ссылки');return;}
      PLQ.items=['Авто','2160p','1080p','720p','480p'];
      PLQ.cur='Авто';
      $('#plQ').textContent=PLQ.cur;
      liveEmbedIframe(kbUrl);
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
        /* внешний iframe / kinobox — качество и озвучки у них свои */
        PLQ.items=['Авто','2160p','1080p','720p','480p'];
        PLQ.cur='Авто';
        $('#plQ').textContent=PLQ.cur;
        if(r.kind==='kinobox'&&r.kinopoisk_id)liveKinobox(r.kinopoisk_id);
        else liveEmbedIframe(r.url);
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
      else liveEmbedIframe(liveTrailer);
      return;
    }
    if(!liveReady){
      stage.classList.add('is-loading');
      $('#plLoadText').textContent='Загружаем плееры…';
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
  /* «Лаборатория» больше не рулит набором плееров — он приходит с бэкенда */
  setSrcPool=function(m){toast('Набор плееров этого тайтла приходит с бэкенда');};
  setSrcMethod=function(m){toast('Метод встраивания выбирается автоматически');};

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
    var shots=wides.length>=2?wides:wides.concat(t.poster).filter(Boolean);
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
    srcPool=liveItems.map(function(it){return it.id;});
    if(srcPool.indexOf(VW.src)<0)VW.src=srcPool[0];
    var nums=SRC_SEASONS[VW.src]||[];
    if(nums.length){
      if(nums.indexOf(VW.season)<0)VW.season=nums[0];
      var s=null;
      for(var k=0;k<SEASONS.length;k++)if(SEASONS[k].n===VW.season){s=SEASONS[k];break;}
      VW.ep=Math.min(Math.max(1,VW.ep||1),s?s.count:1);
    }else{
      VW.season=null;VW.ep=null;
    }
    VW.voice=(SRC_VOICES[VW.src]||[])[0]||'';
    liveApply();
  }

  /* ID Кинопоиска/IMDb: из ответа /players (extIds — новый бэкенд),
     из карточки тайтла (tp.kp — новый бэкенд) или запросом карточки
     (старый бэкенд, /titles/{id} всегда отдавал externalIds) */
  function kbResolveIds(res){
    var ext=(res&&res.extIds)||{};
    var kp=ext.kinopoisk||(TP&&TP.kp)||'',imdb=ext.imdb||(TP&&TP.imdb)||'';
    if(kp||imdb)return Promise.resolve({kp:kp,imdb:imdb});
    return KuvionData.request('/api/v1/titles/'+encodeURIComponent(TP.id))
      .then(function(full){
        var e2=(full&&full.externalIds)||{};
        return {kp:e2.kp||'',imdb:e2.imdb||''};
      }).catch(function(){return {kp:'',imdb:''};});
  }

  /* Плееры агрегатора из браузера (v7): зеркала — ПАРАЛЛЕЛЬНО, у каждого
     таймаут KB_FETCH_TIMEOUT (повисшее зеркало, каким бы оно ни было
     по списку, не подвешивает список); без плеера (пустой iframeUrl) —
     отбрасываем, как это делает бэкенд. Побеждает первый НЕПУСТОЙ ответ
     в порядке зеркал: пустой ответ одного зеркала (возможно, мягкий
     рейт-лимит) не должен перекрывать плееры, отданные другим. */
  function kbFetchDirect(kp,imdb){
    var q=kp?('kinopoisk='+encodeURIComponent(kp)):('imdb='+encodeURIComponent(imdb));
    function kbParse(data){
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
    }
    function kbOne(base){
      return new Promise(function(resolve,reject){
        var ac=(typeof AbortController!=='undefined')?new AbortController():null;
        var t=setTimeout(function(){
          try{ac&&ac.abort();}catch(_){}
          reject(new Error('таймаут '+base));
        },KB_FETCH_TIMEOUT);
        fetch(base+'/api/players?'+q,ac?{signal:ac.signal}:undefined)
          .then(function(r){
            if(!r.ok)throw new Error('HTTP '+r.status);
            return r.json();
          })
          .then(function(data){clearTimeout(t);resolve(kbParse(data));},
                function(e){clearTimeout(t);reject(e);});
      });
    }
    return Promise.all(KB_MIRRORS.map(function(m){
      /* отказ зеркала — null: не должен рвать Promise.all, непустые
         ищем после того, как все завершились (≤ таймаута) */
      return kbOne(m).then(function(rows){return rows;},function(){return null;});
    })).then(function(results){
      var empty=null;
      for(var i=0;i<results.length;i++){
        if(results[i]&&results[i].length)return results[i];
        if(results[i])empty=results[i];
      }
      if(empty!==null)return empty;   /* живые зеркала плееров не имеют
                                         — честное «нет тайтла» */
      throw new Error('зеркала агрегатора недоступны из браузера');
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

  /* Запустить фолбэк, если он уместен. Возвращает true, если список
     будет достроен асинхронно (liveFinish придёт позже) */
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

  /* v7: гонка с таймаутом — сервер на холодном кэше опрашивает зеркала
     агрегатора (медленно, если они молчат); дольше 25с не ждём —
     уходим в браузерный фолбэк по ID тайтла, список сервера, если и
     приедет позже, уже не нужен */
  Promise.race([
    KuvionData.api.players(TP.id),
    new Promise(function(_,rej){setTimeout(function(){rej(new Error('таймаут ответа /players'));},25000);})
  ]).then(function(res){
    liveItems=((res&&res.items)||[]).filter(x=>x&&x.id);
    if(kbTryFallback(res))return;
    liveFinish();
  }).catch(function(e){
    /* API недоступен/ошибка/таймаут — пробуем браузерный фолбэк по ID
       Кинопоиска; если и он не выйдет — честная заглушка, а не макет */
    console.warn('[kuvion-live] плееры: '+(e&&e.message||'ошибка'));
    liveItems=[];
    if(kbTryFallback(null))return;
    liveReady=true;
    liveApply();
  });
})();
