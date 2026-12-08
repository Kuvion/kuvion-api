"""v2.1: живые плееры на странице тайтла + защита каталога.

Применять через patch_frontend_live.py (repatch_v21 вызывается для каждой
страницы, идемпотентно).

v3 (правило владельца: «заглушек плееров не должно быть»):
  • канонический блок — эволюционировавшая версия с живой страницы
    (собственный плеер Anilibria через мост LIVE_VID: наши полоса/кнопки/
    громкость/качество; kinobox.js-виджет по ID Кинопоиска; автопереход
    к следующей серии) + улучшения v3: пустое состояние скрывает
    демо-макет (is-live-empty), ошибка API плееров — честная плашка;
  • блок в уже-пропатченной странице заменяется ЦЕЛИКОМ по границам
    «маркер начала → следующий автоэкспорт-комментарий» (не по первому
    `})();` — внутри блока есть вложенные IIFE, обрезали хвост);
  • источники добавляются динамически: в списке выбора — только реально
    существующие у тайтла (как в старой версии сайта).

v5 (полноценный плеер, макеты удалены):
  • демо-макет плеера в live-режиме выключен полностью — до ответа API
    нейтральная загрузка; WebAudio-«гул» синтезатора больше не звучит
    (включался демо-plLoadSwap до создания <video>);
  • переключение серий: карта (seasons+episodes) — с бэкенда из релиза
    Anilibria, полоса серий + кнопки «‹/›» + клавиши N/P + автопереход;
  • перемотка таймлайном не ломает звук (пауза на драге, seek по
    событию seeked), фатальные ошибки hls.js — recovery-пересборкой;
  • громкость запоминается (kuvion_vol_v1); F — фуллскрин без фокуса.

v7 (фикс «Загружаем плееры…» навсегда у фолбэк-тайтлов):
  • liveClearStage() снимает is-loading: ветки liveEmbedIframe/
    liveKinobox (браузерный фолбэк агрегатора) не снимали оверлей
    сами — iframe плеера встраивался, но плашка загрузки оставалась
    поверх него навсегда;
  • зеркала браузерного фолбэка — параллельно, таймаут 7с на зеркало,
    побеждает первый непустой ответ (повисшее первое зеркало больше
    не подвешивает список);
  • первичный /players — гонка с таймаутом 25с: не ждём сервер,
    опрашивающий молчащие зеркала на холодном кэше.

v8 (только собственный плеер — решение владельца):
  • внешние встройки удалены: liveKinobox, ветки kind=iframe и
    браузерный фолбэк агрегатора (v6/v7) вырезаны; список источников
    фильтруется по kind=hls — остаётся Anilibria в собственном
    плеере; у тайтла без HLS-источника — честная заглушка;
  • трейлер (YouTube/mp4) — как был: liveEmbedIframe остаётся только
    для него; качество переключает только живой поток (LIVE_VID).

v9 (Kinobox возвращается — фикс «без VPN плееров нет», 2026-12-09):
  • бэкенд переведён на зеркало fbcdnplayer.com (fbphdplay.top
    заблокирован у части провайдеров РФ — без VPN плееры пропадали);
  • возвращены iframe-встройки (kind=iframe — встроенные плееры
    агрегатора) и браузерный фолбэк: если серверный список без
    агрегаторных плееров (зеркала молчат с сети сервера) или пуст,
    страница сама спрашивает зеркала Kinobox (параллельно, таймаут
    7с, AbortController) по ID Кинопоиска/IMDb и достраивает список;
  • KB_MIRRORS в каноне обновлены: fbcdnplayer.com первым.
"""
import re
from pathlib import Path

AUTOEXPORT_HEADER = (
    "/* KVUION-LIVE: объявления этого блока нужны следующим частям,\n"
    "   kuvion-search.js и kuvion-auth.js — экспортируем в window */"
)
PLAYERS_LIVE_MARKER = "KVUION-LIVE: живые плееры и трейлер из бэкенда"
PLAYERS_LIVE_V3_MARKER = "KVUION-LIVE: живые плееры и трейлер из бэкенда (v3)"
PLAYERS_LIVE_V4_MARKER = "KVUION-LIVE: живые плееры и трейлер из бэкенда (v4)"
PLAYERS_LIVE_V5_MARKER = "KVUION-LIVE: живые плееры и трейлер из бэкенда (v5)"
PLAYERS_LIVE_V6_MARKER = "KVUION-LIVE: живые плееры и трейлер из бэкенда (v6)"
PLAYERS_LIVE_V7_MARKER = "KVUION-LIVE: живые плееры и трейлер из бэкенда (v7)"
PLAYERS_LIVE_V8_MARKER = "KVUION-LIVE: живые плееры и трейлер из бэкенда (v8)"
PLAYERS_LIVE_V9_MARKER = "KVUION-LIVE: живые плееры и трейлер из бэкенда (v9)"

# v5: канонический JS-блок живёт в tools/players_live_v5.js —
# правится как обычный JS-файл, здесь только загружается
TITLE_PLAYERS_LIVE = (Path(__file__).resolve().parent / "players_live_v5.js")\
    .read_text(encoding="utf-8")
assert PLAYERS_LIVE_V9_MARKER in TITLE_PLAYERS_LIVE, \
    "players_live_v5.js: не найден маркер v9"




# блок плееров в живой странице: от маркера начала до следующего
# автоэкспорт-комментария (внутри блока есть вложенные IIFE — резать
# по первому `})();` нельзя, оставался дублирующийся хвост).
# Замена через lambda — в блоке есть обратные слэши JS-регулярок.
PLAYERS_BLOCK_RE = re.compile(
    r"/\* -+ KVUION-LIVE: живые плееры и трейлер из бэкенда( \(v\d+\))? -+\n"
    r"[\s\S]*?"
    r"(?=/\* KVUION-LIVE: объявления этого блока)"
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
        # блок плееров любой версии заменяется ЦЕЛИКОМ по границам —
        # одинаковое содержимое даёт идентичный текст (замена не пишет)
        if PLAYERS_BLOCK_RE.search(text):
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
