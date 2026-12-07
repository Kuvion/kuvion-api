"""v2.1: живые плееры на странице тайтла + защита каталога.

Сгенерировано scripts/build_patch_v21.py из файлов, проверенных в
браузере: старые строки — remote main kuvion.github.io, новые —
проверенная сборка. Применять через patch_frontend_live.py
(repatch_v21 вызывается для каждой страницы, идемпотентно).

v2 (правило владельца: «заглушек плееров не должно быть»):
  • блок плееров v1, уже вставленный в страницу, заменяется на v2
    (точная замена строки; если байты не совпали — по границам блока);
  • нет источников → демо-макет плеера скрывается (is-live-empty),
    остаётся честная плашка «плееры не найдены»;
  • ошибка/недоступность API плееров → тоже честная плашка,
    а не молчаливый возврат к фейковому демо-плееру.
"""
import re
from pathlib import Path

AUTOEXPORT_HEADER = (
    "/* KVUION-LIVE: объявления этого блока нужны следующим частям,\n"
    "   kuvion-search.js и kuvion-auth.js — экспортируем в window */"
)
PLAYERS_LIVE_MARKER = "KVUION-LIVE: живые плееры и трейлер из бэкенда"
PLAYERS_LIVE_V2_MARKER = "KVUION-LIVE: живые плееры и трейлер из бэкенда (v2)"

TITLE_PLAYERS_LIVE = r'''/* ---------- KVUION-LIVE: живые плееры и трейлер из бэкенда (v2) ----------
   В live-режиме плеер перестаёт быть демо-макетом:
   • список источников — GET /api/v1/titles/{id}/players (без входа);
   • ссылка на поток — POST /api/v1/players/resolve;
   • kind=iframe (Kodik и внешние) — настоящий <iframe> на сцене;
   • kind=hls (Anilibria) — свой <video> + hls.js (нативные контролы);
   • трейлер — если у тайтла есть tp.trailer (YouTube) — настоящий,
     если нет — кнопка «Трейлер» и фейковая миниатюра скрываются;
   • превью карточек берёт wideList с бэкенда (не wide2..4).
   v2: заглушек не бывает — если источников нет ИЛИ API недоступен,
   демо-макет плеера скрывается и остаётся честная плашка. Источники
   добавляются динамически: в списке выбора — только реально
   существующие (как в старой версии сайта). */
(function(){
  if(KuvionData.mode!=='live')return;
  if(!TP||!TP.id)return;

  var liveCss=document.createElement('style');
  liveCss.textContent=
    '.pl-live-iframe{position:absolute;inset:0;width:100%;height:100%;border:0;z-index:7;background:#000}'+
    '.pl-live-video{position:absolute;inset:0;width:100%;height:100%;border:0;z-index:7;background:#000}'+
    '.player-stage.is-live-embed .pl-frame,.player-stage.is-live-hls .pl-frame{display:none}'+
    '.player-stage.is-live-embed .pl-embed,.player-stage.is-live-hls .pl-embed{display:none}'+
    /* нет источников — прячем демо-макет плеера, остаётся плашка */
    '.player-stage.is-live-empty .pl-frame,.player-stage.is-live-empty .pl-embed{display:none}';
  document.head.appendChild(liveCss);

  var liveItems=[];
  var liveReady=false;      /* true, когда список источников получен (даже пустой) */
  var liveAutoplay=false;   /* автозапуск <video> — только после клика */
  var liveHasEps=false;
  var liveHlsInst=null;
  var liveLoadedScripts={};

  /* демо-версии — пока источники не получены, плеер работает как макет */
  var vwApplyDemo=vwApply,plStartDemo=plStart,nextEpisodeDemo=nextEpisode,
      setSrcPoolDemo=setSrcPool,setSrcMethodDemo=setSrcMethod,
      plLoadSwapDemo=plLoadSwap,pvFillDemo=pvFill;

  function liveClearStage(){
    var f=stage.querySelector('.pl-live-iframe');
    if(f)f.remove();
    var v=stage.querySelector('.pl-live-video');
    if(v){
      try{v.pause();v.removeAttribute('src');v.load();}catch(_){ }
      v.remove();
    }
    if(liveHlsInst){try{liveHlsInst.destroy();}catch(_){ }liveHlsInst=null;}
    stage.classList.remove('is-live-embed','is-live-hls','is-live-empty');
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

  function liveLoadScript(srcs,ok){
    if(!srcs.length){toast('Не удалось загрузить HLS-плеер');return;}
    var url=srcs[0];
    if(liveLoadedScripts[url]){ok&&ok();return;}
    var s=document.createElement('script');
    s.src=url;
    s.onload=function(){liveLoadedScripts[url]=1;ok&&ok();};
    s.onerror=function(){liveLoadScript(srcs.slice(1),ok);};
    document.head.appendChild(s);
  }

  function livePlayVideo(url){
    liveClearStage();
    var v=document.createElement('video');
    v.className='pl-live-video';
    v.controls=true;
    v.playsInline=true;
    v.setAttribute('playsinline','');
    stage.appendChild(v);
    stage.classList.add('is-embed','is-live-hls');
    var tryPlay=function(){
      if(!liveAutoplay)return;
      var p=v.play();
      if(p&&p.catch)p.catch(function(){v.muted=true;var q=v.play();if(q&&q.catch)q.catch(function(){});});
    };
    if(/\.m3u8(\?|#|$)/i.test(url)&&!v.canPlayType('application/vnd.apple.mpegurl')){
      liveLoadScript([
        'https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js',
        'https://cdnjs.cloudflare.com/ajax/libs/hls.js/1.5.20/hls.min.js'
      ],function(){
        if(!window.Hls||!window.Hls.isSupported()){v.src=url;tryPlay();return;}
        liveHlsInst=new window.Hls({enableWorker:true});
        liveHlsInst.loadSource(url);
        liveHlsInst.attachMedia(v);
        liveHlsInst.on(window.Hls.Events.MANIFEST_PARSED,tryPlay);
        liveHlsInst.on(window.Hls.Events.ERROR,function(_,d){
          if(d&&d.fatal)toast('Поток оборвался — попробуйте другой источник');
        });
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

  function liveApply(){
    if(!liveItems.length){
      liveClearStage();
      stage.classList.remove('is-loading','is-embed');
      /* демо-макет не показываем: честное пустое состояние */
      stage.classList.add('is-live-empty');
      $('#plPanel').classList.add('hidden');
      $('#plEpsWrap').classList.add('hidden');
      $('#plNext').classList.add('hidden');
      $('#plNotice').classList.remove('hidden');
      $('#plNoticeText').innerHTML='Плееры для этого тайтла <b>пока не найдены</b>. '+
        'Если у источника они появятся — обнови страницу позже.';
      return;
    }
    stage.classList.remove('is-live-empty');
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
    $('#plNext').classList.toggle('hidden',!liveHasEps);
    if(liveHasEps){
      $('#plNotice').classList.add('hidden');
    }else{
      $('#plEpsWrap').classList.add('hidden');
      $('#plNotice').classList.remove('hidden');
      $('#plNoticeText').innerHTML='Сезоны, серии и озвучку переключайте <b>в панели самого плеера</b> «'+src.name+'».';
    }
    stage.classList.add('is-loading');
    $('#plLoadText').textContent='Загружаем поток «'+src.name+'»…';
    KuvionData.api.resolve({
      title_id:Number(TP.id),
      source:src.id,
      season:liveHasEps?VW.season:null,
      episode:liveHasEps?VW.ep:null,
      voice:(src.caps&&src.caps.voice&&VW.voice)?VW.voice:null
    }).then(function(r){
      stage.classList.remove('is-loading');
      if(!r||!r.url){toast('У источника «'+src.name+'» пока нет потока');return;}
      if(r.kind==='hls')livePlayVideo(r.url);
      else liveEmbedIframe(r.url);
    }).catch(function(e){
      stage.classList.remove('is-loading');
      liveClearStage();
      stage.classList.add('is-live-empty');
      toast('«'+src.name+'»: '+(e&&e.message?e.message:'поток недоступен'));
    });
  }

  /* подменяем демо-пайплайн: все переключатели сходятся в vwApply */
  vwApply=function(resume){
    if(!liveReady){vwApplyDemo(resume);return;}
    liveApply();
  };
  plStart=function(trailer){
    if(!liveReady){plStartDemo(trailer);return;}
    liveAutoplay=true;
    clearTimeout(plLoadT);
    stage.classList.remove('is-loading');
    $('#playerBlock').scrollIntoView({behavior:'smooth',block:'center'});
    if(trailer&&liveTrailer){
      PL.trailer=true;
      $('#plChip').style.display='';
      $('#plChip').textContent='Трейлер';
      $('#plChip').classList.add('is-trailer');
      $('#plSrcChip').classList.add('hidden');
      $('#plNext').classList.add('hidden');
      PL.dur=0;PL.t=0;plPaint();
      if(/\.(mp4|webm)(\?|#|$)/i.test(liveTrailer))livePlayVideo(liveTrailer);
      else liveEmbedIframe(liveTrailer);
      return;
    }
    liveApply();
  };
  nextEpisode=function(){
    if(!liveReady){nextEpisodeDemo();return;}
    if(PL.trailer)return;
    if(!liveHasEps){toast('Серии переключайте в панели самого плеера');return;}
    var nums=SRC_SEASONS[VW.src]||[];
    var cur=SEASONS.find(x=>x.n===VW.season);
    if(cur&&VW.ep<cur.count){VW.ep=VW.ep+1;vwSave();liveAutoplay=true;liveApply();return;}
    var i=nums.indexOf(VW.season);
    if(i>-1&&i<nums.length-1){VW.season=nums[i+1];VW.ep=1;vwSave();liveAutoplay=true;liveApply();toast('Сезон '+VW.season+' · серия 1');return;}
    toast('Это последняя доступная серия');
  };
  /* «Лаборатория» больше не рулит набором плееров — он приходит с бэкенда */
  setSrcPool=function(m){
    if(!liveReady){setSrcPoolDemo(m);return;}
    toast('Набор плееров этого тайтла приходит с бэкенда');
  };
  setSrcMethod=function(m){
    if(!liveReady){setSrcMethodDemo(m);return;}
    toast('Метод встраивания выбирается автоматически');
  };
  /* любое переключение через plLoadSwap — это действие пользователя:
     после него наш <video> можно запускать автоматически */
  plLoadSwap=function(label,fn,force){
    liveAutoplay=true;
    plLoadSwapDemo(label,fn,force);
  };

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

  KuvionData.api.players(TP.id).then(function(res){
    liveItems=((res&&res.items)||[]).filter(x=>x&&x.id);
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
      /* сезон показываем, только если он есть и в данных тайтла
         (иначе не знаем числа серий), и только если источник
         отдаёт сезонные ссылки */
      SRC_SEASONS[it.id]=(it.seasons||[]).filter(function(n){
        return SEASONS.some(function(s){return s.n===n;});
      });
    });
    srcPool=liveItems.map(function(it){return it.id;});
    if(srcPool.indexOf(VW.src)<0)VW.src=srcPool[0];
    var nums=SRC_SEASONS[VW.src]||[];
    if(nums.length){
      if(nums.indexOf(VW.season)<0)VW.season=nums[0];
      var s=SEASONS.find(x=>x.n===VW.season);
      VW.ep=Math.min(Math.max(1,VW.ep||1),s?s.count:1);
    }else{
      VW.season=null;VW.ep=null;
    }
    VW.voice=(SRC_VOICES[VW.src]||[])[0]||'';
    liveApply();
  }).catch(function(e){
    /* API недоступен/ошибка — честная заглушка, а не молчаливый
       возврат к фейковому демо-плееру (заглушек быть не должно) */
    console.warn('[kuvion-live] плееры: '+e.message);
    liveReady=true;
    liveItems=[];
    liveApply();
  });
})();

'''

# v1 — блок, вставлявшийся до v2 (нужен для точной замены в уже
# пропатченных страницах: страница содержит его байт-в-байт)
TITLE_PLAYERS_LIVE_V1 = r'''/* ---------- KVUION-LIVE: живые плееры и трейлер из бэкенда ----------
   В live-режиме плеер перестаёт быть демо-макетом:
   • список источников — GET /api/v1/titles/{id}/players (без входа);
   • ссылка на поток — POST /api/v1/players/resolve;
   • kind=iframe (Kodik и внешние) — настоящий <iframe> на сцене;
   • kind=hls (Anilibria) — свой <video> + hls.js (нативные контролы);
   • трейлер — если у тайтла есть tp.trailer (YouTube) — настоящий,
     если нет — кнопка «Трейлер» и фейковая миниатюра скрываются;
   • превью карточек берёт wideList с бэкенда (не wide2..4).
   Если источников у тайтла нет — честная плашка вместо фейковых
   дропдаунов. В демо-режиме всё работает как раньше. */
(function(){
  if(KuvionData.mode!=='live')return;
  if(!TP||!TP.id)return;

  var liveCss=document.createElement('style');
  liveCss.textContent=
    '.pl-live-iframe{position:absolute;inset:0;width:100%;height:100%;border:0;z-index:7;background:#000}'+
    '.pl-live-video{position:absolute;inset:0;width:100%;height:100%;border:0;z-index:7;background:#000}'+
    '.player-stage.is-live-embed .pl-frame,.player-stage.is-live-hls .pl-frame{display:none}'+
    '.player-stage.is-live-embed .pl-embed,.player-stage.is-live-hls .pl-embed{display:none}';
  document.head.appendChild(liveCss);

  var liveItems=[];
  var liveReady=false;      /* true, когда список источников получен */
  var liveAutoplay=false;   /* автозапуск <video> — только после клика */
  var liveHasEps=false;
  var liveHlsInst=null;
  var liveLoadedScripts={};

  /* демо-версии — пока источники не получены, плеер работает как макет */
  var vwApplyDemo=vwApply,plStartDemo=plStart,nextEpisodeDemo=nextEpisode,
      setSrcPoolDemo=setSrcPool,setSrcMethodDemo=setSrcMethod,
      plLoadSwapDemo=plLoadSwap,pvFillDemo=pvFill;

  function liveClearStage(){
    var f=stage.querySelector('.pl-live-iframe');
    if(f)f.remove();
    var v=stage.querySelector('.pl-live-video');
    if(v){
      try{v.pause();v.removeAttribute('src');v.load();}catch(_){ }
      v.remove();
    }
    if(liveHlsInst){try{liveHlsInst.destroy();}catch(_){ }liveHlsInst=null;}
    stage.classList.remove('is-live-embed','is-live-hls');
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

  function liveLoadScript(srcs,ok){
    if(!srcs.length){toast('Не удалось загрузить HLS-плеер');return;}
    var url=srcs[0];
    if(liveLoadedScripts[url]){ok&&ok();return;}
    var s=document.createElement('script');
    s.src=url;
    s.onload=function(){liveLoadedScripts[url]=1;ok&&ok();};
    s.onerror=function(){liveLoadScript(srcs.slice(1),ok);};
    document.head.appendChild(s);
  }

  function livePlayVideo(url){
    liveClearStage();
    var v=document.createElement('video');
    v.className='pl-live-video';
    v.controls=true;
    v.playsInline=true;
    v.setAttribute('playsinline','');
    stage.appendChild(v);
    stage.classList.add('is-embed','is-live-hls');
    var tryPlay=function(){
      if(!liveAutoplay)return;
      var p=v.play();
      if(p&&p.catch)p.catch(function(){v.muted=true;var q=v.play();if(q&&q.catch)q.catch(function(){});});
    };
    if(/\.m3u8(\?|#|$)/i.test(url)&&!v.canPlayType('application/vnd.apple.mpegurl')){
      liveLoadScript([
        'https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js',
        'https://cdnjs.cloudflare.com/ajax/libs/hls.js/1.5.20/hls.min.js'
      ],function(){
        if(!window.Hls||!window.Hls.isSupported()){v.src=url;tryPlay();return;}
        liveHlsInst=new window.Hls({enableWorker:true});
        liveHlsInst.loadSource(url);
        liveHlsInst.attachMedia(v);
        liveHlsInst.on(window.Hls.Events.MANIFEST_PARSED,tryPlay);
        liveHlsInst.on(window.Hls.Events.ERROR,function(_,d){
          if(d&&d.fatal)toast('Поток оборвался — попробуйте другой источник');
        });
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

  function liveApply(){
    if(!liveItems.length){
      liveClearStage();
      stage.classList.remove('is-loading','is-embed');
      $('#plPanel').classList.add('hidden');
      $('#plEpsWrap').classList.add('hidden');
      $('#plNext').classList.add('hidden');
      $('#plNotice').classList.remove('hidden');
      $('#plNoticeText').innerHTML='У этого тайтла пока <b>нет добавленных плееров</b>. Источники появятся, когда их зальют в базу.';
      return;
    }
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
    $('#plNext').classList.toggle('hidden',!liveHasEps);
    if(liveHasEps){
      $('#plNotice').classList.add('hidden');
    }else{
      $('#plEpsWrap').classList.add('hidden');
      $('#plNotice').classList.remove('hidden');
      $('#plNoticeText').innerHTML='Сезоны, серии и озвучку переключайте <b>в панели самого плеера</b> «'+src.name+'».';
    }
    stage.classList.add('is-loading');
    $('#plLoadText').textContent='Загружаем поток «'+src.name+'»…';
    KuvionData.api.resolve({
      title_id:Number(TP.id),
      source:src.id,
      season:liveHasEps?VW.season:null,
      episode:liveHasEps?VW.ep:null,
      voice:(src.caps&&src.caps.voice&&VW.voice)?VW.voice:null
    }).then(function(r){
      stage.classList.remove('is-loading');
      if(!r||!r.url){toast('У источника «'+src.name+'» пока нет потока');return;}
      if(r.kind==='hls')livePlayVideo(r.url);
      else liveEmbedIframe(r.url);
    }).catch(function(e){
      stage.classList.remove('is-loading');
      liveClearStage();
      toast('«'+src.name+'»: '+(e&&e.message?e.message:'поток недоступен'));
    });
  }

  /* подменяем демо-пайплайн: все переключатели сходятся в vwApply */
  vwApply=function(resume){
    if(!liveReady){vwApplyDemo(resume);return;}
    liveApply();
  };
  plStart=function(trailer){
    if(!liveReady){plStartDemo(trailer);return;}
    liveAutoplay=true;
    clearTimeout(plLoadT);
    stage.classList.remove('is-loading');
    $('#playerBlock').scrollIntoView({behavior:'smooth',block:'center'});
    if(trailer&&liveTrailer){
      PL.trailer=true;
      $('#plChip').style.display='';
      $('#plChip').textContent='Трейлер';
      $('#plChip').classList.add('is-trailer');
      $('#plSrcChip').classList.add('hidden');
      $('#plNext').classList.add('hidden');
      PL.dur=0;PL.t=0;plPaint();
      if(/\.(mp4|webm)(\?|#|$)/i.test(liveTrailer))livePlayVideo(liveTrailer);
      else liveEmbedIframe(liveTrailer);
      return;
    }
    liveApply();
  };
  nextEpisode=function(){
    if(!liveReady){nextEpisodeDemo();return;}
    if(PL.trailer)return;
    if(!liveHasEps){toast('Серии переключайте в панели самого плеера');return;}
    var nums=SRC_SEASONS[VW.src]||[];
    var cur=SEASONS.find(x=>x.n===VW.season);
    if(cur&&VW.ep<cur.count){VW.ep=VW.ep+1;vwSave();liveAutoplay=true;liveApply();return;}
    var i=nums.indexOf(VW.season);
    if(i>-1&&i<nums.length-1){VW.season=nums[i+1];VW.ep=1;vwSave();liveAutoplay=true;liveApply();toast('Сезон '+VW.season+' · серия 1');return;}
    toast('Это последняя доступная серия');
  };
  /* «Лаборатория» больше не рулит набором плееров — он приходит с бэкенда */
  setSrcPool=function(m){
    if(!liveReady){setSrcPoolDemo(m);return;}
    toast('Набор плееров этого тайтла приходит с бэкенда');
  };
  setSrcMethod=function(m){
    if(!liveReady){setSrcMethodDemo(m);return;}
    toast('Метод встраивания выбирается автоматически');
  };
  /* любое переключение через plLoadSwap — это действие пользователя:
     после него наш <video> можно запускать автоматически */
  plLoadSwap=function(label,fn,force){
    liveAutoplay=true;
    plLoadSwapDemo(label,fn,force);
  };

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

  KuvionData.api.players(TP.id).then(function(res){
    liveItems=((res&&res.items)||[]).filter(x=>x&&x.id);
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
      /* сезон показываем, только если он есть и в данных тайтла
         (иначе не знаем числа серий), и только если источник
         отдаёт сезонные ссылки */
      SRC_SEASONS[it.id]=(it.seasons||[]).filter(function(n){
        return SEASONS.some(function(s){return s.n===n;});
      });
    });
    srcPool=liveItems.map(function(it){return it.id;});
    if(srcPool.indexOf(VW.src)<0)VW.src=srcPool[0];
    var nums=SRC_SEASONS[VW.src]||[];
    if(nums.length){
      if(nums.indexOf(VW.season)<0)VW.season=nums[0];
      var s=SEASONS.find(x=>x.n===VW.season);
      VW.ep=Math.min(Math.max(1,VW.ep||1),s?s.count:1);
    }else{
      VW.season=null;VW.ep=null;
    }
    VW.voice=(SRC_VOICES[VW.src]||[])[0]||'';
    liveApply();
  }).catch(function(e){
    console.warn('[kuvion-live] плееры: '+e.message);
  });
})();

'''

# блок плееров в живой странице: от маркера начала до первого
# `})();` (единственный в блоке — закрытие IIFE)
PLAYERS_BLOCK_RE = re.compile(
    r"/\* -+ KVUION-LIVE: живые плееры и трейлер из бэкенда( \(v2\))? -+\n"
    r"[\s\S]*?\}\)\(\);\n"
)

TITLE_POSTERCARD_OLD = '''function posterCard(t){
  const st=t.status?STATUS[t.status]:null;
  return `
  <article class="poster-card" tabindex="0" role="button" data-id="${t.id}" data-title="${t.title}" aria-label="${t.title}, ${t.year}">
    <div class="poster-wrap">
      <img class="poster-img" src="${t.poster}" alt="" loading="lazy">
      <div class="poster-scrim"></div>
      <div class="poster-spotlight"></div>
      <span class="rating-pill rating-pill--${ratingCls(t.rating)}">${I.star} ${t.rating.toFixed(1)}</span>
      ${t.isNew?'<span class="badge-new"><span class="bn-text">NEW</span></span>':''}
      ${st?`<span class="status-chip status-chip--${t.status}"><span class="sc-dot"></span><span class="sc-t">${st}</span></span>`:''}
      <button class="card-dots" data-dots title="Состояние тайтла" aria-label="Состояние тайтла" aria-haspopup="menu">${I.dots}</button>
      <span class="card-play">${I.playBig}</span>
    </div>
    <div class="card-caption">
      <p class="cc-title">${t.title}</p>
      <p class="cc-meta">
        <span>${t.year}</span><span class="cm-sep">·</span>
        <span class="cm-type">${t.type}</span><span class="cm-sep">·</span>
        <span class="cm-genres">${t.genres.join(', ')}</span>
      </p>
    </div>
  </article>`;
}
'''
TITLE_POSTERCARD_NEW = '''function posterCard(t){
  const st=t.status?STATUS[t.status]:null;
  const yearTxt=t.year==null?'':String(t.year);
  return `
  <article class="poster-card" tabindex="0" role="button" data-id="${t.id}" data-title="${t.title}" aria-label="${t.title}${yearTxt?', '+yearTxt:''}">
    <div class="poster-wrap">
      <img class="poster-img" src="${t.poster}" alt="" loading="lazy">
      <div class="poster-scrim"></div>
      <div class="poster-spotlight"></div>
      <span class="rating-pill rating-pill--${ratingCls(t.rating)}">${I.star} ${t.rating.toFixed(1)}</span>
      ${t.isNew?'<span class="badge-new"><span class="bn-text">NEW</span></span>':''}
      ${st?`<span class="status-chip status-chip--${t.status}"><span class="sc-dot"></span><span class="sc-t">${st}</span></span>`:''}
      <button class="card-dots" data-dots title="Состояние тайтла" aria-label="Состояние тайтла" aria-haspopup="menu">${I.dots}</button>
      <span class="card-play">${I.playBig}</span>
    </div>
    <div class="card-caption">
      <p class="cc-title">${t.title}</p>
      <p class="cc-meta">
        <span>${yearTxt}</span><span class="cm-sep">·</span>
        <span class="cm-type">${t.type}</span><span class="cm-sep">·</span>
        <span class="cm-genres">${(t.genres||[]).join(', ')}</span>
      </p>
    </div>
  </article>`;
}
'''
TITLE_CHRONCARD_OLD = '''function chronCard(item){
  const t=item.t,st=t.status?STATUS[t.status]:null;
  return `
  <article class="poster-card${item.current?' is-current':''}" tabindex="0" role="button" data-id="${t.id}" data-title="${t.title}" aria-label="${t.title}, ${t.year}">
    <div class="poster-wrap">
      <img class="poster-img" src="${t.poster}" alt="" loading="lazy">
      <div class="poster-scrim"></div>
      <div class="poster-spotlight"></div>
      <span class="rating-pill rating-pill--${ratingCls(t.rating)}">${I.star} ${t.rating.toFixed(1)}</span>
      ${st?`<span class="status-chip status-chip--${t.status}"><span class="sc-dot"></span><span class="sc-t">${st}</span></span>`:''}
      <span class="chron-kind">${item.kind}</span>
      <button class="card-dots" data-dots title="Состояние тайтла" aria-label="Состояние тайтла" aria-haspopup="menu">${I.dots}</button>
      <span class="card-play">${I.playBig}</span>
    </div>
    <div class="card-caption">
      <p class="cc-title">${t.title}</p>
      <p class="cc-meta">
        <span>${t.year}</span><span class="cm-sep">·</span>
        <span class="cm-type">${t.type}</span><span class="cm-sep">·</span>
        <span class="cm-genres">${t.genres.join(', ')}</span>
      </p>
      ${item.current?'<p class="chron-now"><span class="cn-dot"></span>Сейчас здесь</p>':''}
    </div>
  </article>`;
}
'''
TITLE_CHRONCARD_NEW = '''function chronCard(item){
  const t=item.t,st=t.status?STATUS[t.status]:null;
  const yearTxt=t.year==null?'':String(t.year);
  return `
  <article class="poster-card${item.current?' is-current':''}" tabindex="0" role="button" data-id="${t.id}" data-title="${t.title}" aria-label="${t.title}${yearTxt?', '+yearTxt:''}">
    <div class="poster-wrap">
      <img class="poster-img" src="${t.poster}" alt="" loading="lazy">
      <div class="poster-scrim"></div>
      <div class="poster-spotlight"></div>
      <span class="rating-pill rating-pill--${ratingCls(t.rating)}">${I.star} ${t.rating.toFixed(1)}</span>
      ${st?`<span class="status-chip status-chip--${t.status}"><span class="sc-dot"></span><span class="sc-t">${st}</span></span>`:''}
      <span class="chron-kind">${item.kind}</span>
      <button class="card-dots" data-dots title="Состояние тайтла" aria-label="Состояние тайтла" aria-haspopup="menu">${I.dots}</button>
      <span class="card-play">${I.playBig}</span>
    </div>
    <div class="card-caption">
      <p class="cc-title">${t.title}</p>
      <p class="cc-meta">
        <span>${yearTxt}</span><span class="cm-sep">·</span>
        <span class="cm-type">${t.type}</span><span class="cm-sep">·</span>
        <span class="cm-genres">${(t.genres||[]).join(', ')}</span>
      </p>
      ${item.current?'<p class="chron-now"><span class="cn-dot"></span>Сейчас здесь</p>':''}
    </div>
  </article>`;
}
'''
CATALOG_POSTERCARD_OLD = '''function posterCard(t){
  const st=t.status?STATUS[t.status]:null;
  return `
  <article class="poster-card" tabindex="0" role="button" data-id="${t.id}" data-title="${t.title}" aria-label="${t.title}, ${t.year}">
    <div class="poster-wrap">
      <img class="poster-img" src="${t.poster}" alt="" loading="lazy">
      <div class="poster-scrim"></div>
      <div class="poster-spotlight"></div>
      <span class="rating-pill rating-pill--${ratingCls(t.rating)}">${I.star} ${t.rating.toFixed(1)}</span>
      ${t.isNew?'<span class="badge-new"><span class="bn-text">NEW</span></span>':''}
      ${st?`<span class="status-chip status-chip--${t.status}"><span class="sc-dot"></span><span class="sc-t">${st}</span></span>`:''}
      <button class="card-dots" data-dots title="Состояние тайтла" aria-label="Состояние тайтла" aria-haspopup="menu">${I.dots}</button>
      <span class="card-play">${I.playBig}</span>
    </div>
    <div class="card-caption">
      <p class="cc-title">${t.title}</p>
      <p class="cc-meta">
        <span>${t.year}</span><span class="cm-sep">·</span>
        <span class="cm-type">${t.type}</span><span class="cm-sep">·</span>
        <span class="cm-genres" title="${t.genres.join(', ')}">${t.genres.join(', ')}</span>
      </p>
    </div>
  </article>`;
}
'''
CATALOG_POSTERCARD_NEW = '''function posterCard(t){
  const st=t.status?STATUS[t.status]:null;
  const yearTxt=t.year==null?'':String(t.year);
  return `
  <article class="poster-card" tabindex="0" role="button" data-id="${t.id}" data-title="${t.title}" aria-label="${t.title}${yearTxt?', '+yearTxt:''}">
    <div class="poster-wrap">
      <img class="poster-img" src="${t.poster}" alt="" loading="lazy">
      <div class="poster-scrim"></div>
      <div class="poster-spotlight"></div>
      <span class="rating-pill rating-pill--${ratingCls(t.rating)}">${I.star} ${t.rating.toFixed(1)}</span>
      ${t.isNew?'<span class="badge-new"><span class="bn-text">NEW</span></span>':''}
      ${st?`<span class="status-chip status-chip--${t.status}"><span class="sc-dot"></span><span class="sc-t">${st}</span></span>`:''}
      <button class="card-dots" data-dots title="Состояние тайтла" aria-label="Состояние тайтла" aria-haspopup="menu">${I.dots}</button>
      <span class="card-play">${I.playBig}</span>
    </div>
    <div class="card-caption">
      <p class="cc-title">${t.title}</p>
      <p class="cc-meta">
        <span>${yearTxt}</span><span class="cm-sep">·</span>
        <span class="cm-type">${t.type}</span><span class="cm-sep">·</span>
        <span class="cm-genres" title="${(t.genres||[]).join(', ')}">${(t.genres||[]).join(', ')}</span>
      </p>
    </div>
  </article>`;
}
'''

CATALOG_FIXES = [
    (
        '''/* жанры для панели: по частоте среди тайтлов */
const GENRES=(()=>{
  const f={};
  Object.values(TITLES).forEach(t=>t.genres.forEach(g=>f[g]=(f[g]||0)+1));
  return Object.keys(f).sort((a,b)=>f[b]-f[a]||a.localeCompare(b,'ru'));
})();
/* страны производства для панели: по частоте среди тайтлов */
const COUNTRIES=(()=>{
  const f={};
  Object.values(TITLES).forEach(t=>t.country.forEach(c=>f[c]=(f[c]||0)+1));
  return Object.keys(f).sort((a,b)=>f[b]-f[a]||a.localeCompare(b,'ru'));
})();''',
        '''/* KVUION-LIVE-DEF: бэкендные карточки могут прийти без страны
   (тайтл без стран в базе) — без || [] цикл падал на TypeError
   и уводил с собой всю страницу каталога */
const GENRES=(()=>{
  const f={};
  Object.values(TITLES).forEach(t=>(t.genres||[]).forEach(g=>f[g]=(f[g]||0)+1));
  return Object.keys(f).sort((a,b)=>f[b]-f[a]||a.localeCompare(b,'ru'));
})();
/* страны производства для панели: по частоте среди тайтлов */
const COUNTRIES=(()=>{
  const f={};
  Object.values(TITLES).forEach(t=>(t.country||[]).forEach(c=>f[c]=(f[c]||0)+1));
  return Object.keys(f).sort((a,b)=>f[b]-f[a]||a.localeCompare(b,'ru'));
})();''',
    ),
    (
        '''  if(CAT.genres.size)list=list.filter(t=>[...CAT.genres].every(g=>t.genres.includes(g)));
  if(CAT.exGenres.size)list=list.filter(t=>![...CAT.exGenres].some(g=>t.genres.includes(g)));   /* исключённые жанры вычитаем */
  if(CAT.countries.size)list=list.filter(t=>t.country.some(c=>CAT.countries.has(c)));          /* страна: любая из выбранных */
  if(CAT.exCountries.size)list=list.filter(t=>![...CAT.exCountries].some(c=>t.country.includes(c)));''',
        '''  if(CAT.genres.size)list=list.filter(t=>[...CAT.genres].every(g=>(t.genres||[]).includes(g)));
  if(CAT.exGenres.size)list=list.filter(t=>![...CAT.exGenres].some(g=>(t.genres||[]).includes(g)));   /* исключённые жанры вычитаем */
  if(CAT.countries.size)list=list.filter(t=>(t.country||[]).some(c=>CAT.countries.has(c)));          /* страна: любая из выбранных */
  if(CAT.exCountries.size)list=list.filter(t=>![...CAT.exCountries].some(c=>(t.country||[]).includes(c)));''',
    ),
    (
        '''      t.genres.join(' ').toLowerCase().includes(n)||
      t.country.join(' ').toLowerCase().includes(n));''',
        '''      (t.genres||[]).join(' ').toLowerCase().includes(n)||
      (t.country||[]).join(' ').toLowerCase().includes(n));''',
    ),
    (
        '''    :S==='new'?b.added.localeCompare(a.added)''',
        '''    :S==='new'?(b.added||'').localeCompare(a.added||'')''',
    ),
    (
        '''    const cnt=v=>Object.values(TITLES).filter(t=>(!CAT.type||t.type===CAT.type)&&(isG?t.genres.includes(v):t.country.includes(v))).length;''',
        '''    const cnt=v=>Object.values(TITLES).filter(t=>(!CAT.type||t.type===CAT.type)&&(isG?(t.genres||[]).includes(v):(t.country||[]).includes(v))).length;''',
    ),
]



def _rep(text: str, old: str, new: str, what: str, required: bool) -> tuple:
    """Идемпотентная замена: уже заменённое — не трогаем."""
    if new in text and old not in text:
        return text, True
    if old not in text:
        if required:
            print(f"!! {what}: не найдено — отмена")
            return text, False
        print(f"-- {what}: не найдено (страница собрана иначе?) — пропускаю")
        return text, True
    return text.replace(old, new, 1), True


def repatch_v21(root: Path, rel: str) -> bool:
    """Точечные правки v2.1 для страницы (после основного патча)."""
    path = root / rel
    if not path.exists():
        return True
    text = path.read_text(encoding="utf-8")
    orig = text

    if rel == "title/index.html":
        ok = True
        if PLAYERS_LIVE_V2_MARKER in text:
            pass  # блок плееров уже v2 — идемпотентно, ничего не делаем
        elif TITLE_PLAYERS_LIVE_V1 in text:
            # v1 вставлен предыдущей сборкой — заменяем байт-в-байт на v2
            text = text.replace(TITLE_PLAYERS_LIVE_V1, TITLE_PLAYERS_LIVE, 1)
        elif PLAYERS_BLOCK_RE.search(text):
            # блок есть, но байты v1 не совпали (страница собрана иначе) —
            # вырезаем блок по границам (маркер → первый `})();`) и вставляем v2
            text = PLAYERS_BLOCK_RE.sub(lambda _: TITLE_PLAYERS_LIVE, text, count=1)
        elif PLAYERS_LIVE_MARKER not in text:
            pos = text.rfind(AUTOEXPORT_HEADER)
            if pos < 0:
                print(f"!! {rel}: не найден автоэкспорт части тайтла — отмена")
                return False
            text = text[:pos] + TITLE_PLAYERS_LIVE + text[pos:]
        else:
            # маркер есть, но блок не распознан — не роняем патчер:
            # сообщаем и применяем остальные правки
            print(f"!! {rel}: блок плееров не распознан — проверь вручную")
        text, step = _rep(text, TITLE_POSTERCARD_OLD, TITLE_POSTERCARD_NEW,
                          f"{rel}: posterCard (год null)", required=False)
        ok = ok and step
        text, step = _rep(text, TITLE_CHRONCARD_OLD, TITLE_CHRONCARD_NEW,
                          f"{rel}: chronCard (год null)", required=False)
        ok = ok and step
        if not ok:
            return False
    elif rel == "catalog/index.html":
        ok = True
        # каталог пересобран (серверные фильтры через /api/v1/titles):
        # старые якоря защиты фильтров в нём больше не встречаются —
        # пропускаем тихо, это не ошибка (идемпотентность)
        for old, new in CATALOG_FIXES:
            text, step = _rep(text, old, new, f"{rel}: защита фильтров", required=False)
            ok = ok and step
        text, step = _rep(text, CATALOG_POSTERCARD_OLD, CATALOG_POSTERCARD_NEW,
                          f"{rel}: posterCard (год null)", required=False)
        ok = ok and step
        if not ok:
            return False
    else:
        return True  # остальным страницам пока нечего менять

    if text != orig:
        path.write_text(text, encoding="utf-8")
        print(f"OK {rel}: применены правки v2.1 (плееры/защита каталога)")
    else:
        print(f"OK {rel}: правки v2.1 уже на месте")
    return True
