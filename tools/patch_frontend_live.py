#!/usr/bin/env python3
"""Патчер live-режима для kuvion.github.io (v4).

Запуск из корня kuvion-api:
  python tools/patch_frontend_live.py [путь-к-репо-фронта]

ВНИМАНИЕ: патчер правит СГЕНЕРИРОВАННЫЕ страницы kuvion.github.io.
После пересборки фронта из черновиков (scripts/build_prod.py) запустите
его заново (локально или workflow apply-live-patch в репо фронта).

Что делает:
  1. assets/kuvion-data.js: заменяет ядро (всё до демо-базы) на
     assets/kuvion-data-core.js из этого репозитория — слой данных v2:
     живой API + обнаружение адреса + демо-фолбэк + part()/start().
  2. api-url.json в корне фронта — если ещё нет (адрес API по умолчанию;
     лаунчер перезапишет на адрес туннеля).
  3. Переводит страницы на асинхронный boot (см. архитектуру ниже).
  4. Демо-навигация dataset.id==='aot' → /title/?id=<id>;
     hero страницы тайтла заполняется из TP; расписание — из KUV.grid.
  5. assets/hls.min.js — hls.js для собственного плеера (блок v4):
     скачивает с CDN, если файла нет (см. ensure_hls_asset).

Переводит страницы с синхронного чтения демо-базы (KuvionData.page(...)) на
асинхронный boot: KuvionData.part()/start() — данные приходят с бэкенда
(kuvion-api, /api/v1/spaces/*), при недоступности — демо-фолбэк.

Архитектура v3 (главный урок v2: блоки страницы обмениваются локальными
символами — TITLES, buildHero, heroIdx и т.д., — поэтому их нельзя разводить
по разным замыканиям):

  • Одно-пространственные страницы (home, catalog, manga, mylist, collnew,
    schedule, person): ВЕСЬ код после точки входа данных (блок A-пост и все
    блоки B, C, D после инклудов поиска/авторизации) объединяется в ОДНУ
    часть — один замыкающий скоуп, все внутренние ссылки работают как раньше.

  • Двухпространственные (title, collections — данные colls идут первым
    блоком, основное пространство вторым, между ними HTML разметки):
    часть 1 = блок A-пост (хелперы подборок) + АВТОЭКСПОРТ всех его
    верхнеуровневых объявлений в window; часть 2 = блок A2-пост + B + C + D.

  • kuvion-search.js и kuvion-auth.js подключаются динамически ПОСЛЕ
    инициализации страницы (loadAssets) — им нужны хелперы страницы.

  • Навигация: демо-заглушки dataset.id==='aot' → /title/ заменяются на
    /title/?id=<id карточки>; на странице тайтла текущий тайтл = TP.id.
"""
import re
import sys
from pathlib import Path

import argparse


def parse_args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("frontend", nargs="?", default="kuvion.github.io",
                   help="каталог репозитория kuvion.github.io (по умолчанию: ./kuvion.github.io)")
    return p.parse_args()


ARGS = parse_args()
ROOT = Path(ARGS.frontend).resolve()
API_REPO = Path(__file__).resolve().parent.parent  # корень kuvion-api
CORE_FILE = API_REPO / "tools" / "kuvion-data-core.js"
DATA_MARKER = "/* ===== пространство: home ===== */"
API_URL_JSON = '{\n  "apiUrl": "http://127.0.0.1:8000",\n  "version": 1\n}\n'

# страница → (записи входа в порядке появления, пространства для start())
PAGES = {
    "index.html": ([("KUV", "home")], ["home"]),
    "catalog/index.html": ([("KUV", "catalog")], ["catalog"]),
    "title/index.html": ([("KVCL", "colls"), ("KUV", "title")], ["colls", "title"]),
    "manga/index.html": ([("KUV", "manga")], ["manga"]),
    "mylist/index.html": ([("KUV", "mylist")], ["mylist"]),
    "collections/index.html": ([("KVCL", "colls"), ("KUV", "collections")], ["colls", "collections"]),
    "collections/new/index.html": ([("KUV", "collnew")], ["collnew"]),
    "schedule/index.html": ([("KUV", "schedule")], ["schedule"]),
    "person/index.html": ([("KUV", "person")], ["person"]),
}

DATA_INCLUDE = '<script src="/assets/kuvion-data.js"></script>'
SCRIPT_RE = re.compile(r"[ \t]*<script([^>]*)>([\s\S]*?)</script>\s*?\n", re.S)
ENTRY_RE = re.compile(r"^const (KUV|KVCL)=KuvionData\.page\('([a-z]+)'\);$", re.M)
# верхнеуровневые объявления для автоэкспорта
DECL_RE = re.compile(r"^(?:function\s+(\w+)\s*\(|const\s+(\w+)\s*=|let\s+(\w+)\s*=|var\s+(\w+)\s*=)", re.M)

LOAD_ASSETS = "KuvionData.loadAssets(['/assets/kuvion-search.js','/assets/kuvion-auth.js']);"

# навигация: X.dataset.id==='aot'){location.href='/title/' → /title/?id=X
NAV_RE = re.compile(r"([\w.$]+)\.dataset\.id==='aot'\)\{location\.href='/title/'")
# страница тайтла: текущий тайтл — скролл наверх, остальные — переход с id
TITLE_SELF = (
    "if(card.dataset.id==='aot'){window.scrollTo({top:0,behavior:'smooth'});return;}"
)
TITLE_SELF_NEW = (
    "if(TP&&String(card.dataset.id)===String(TP.id)){window.scrollTo({top:0,behavior:'smooth'});return;}\n"
    "  if(card.dataset.id){location.href='/title/?id='+encodeURIComponent(card.dataset.id);return;}"
)

# страница тайтла: hero в демо-разметке статичен — заполняем из TP
TITLE_LIVE_FILL_ANCHOR = re.compile(r"(const TP=KUV\.tp,[^\n]*\n)")
TITLE_LIVE_FILL = r"""\1/* KVUION-LIVE: заполняем статичную демо-разметку hero данными TP.
   Самодостаточно: не ссылается на хелперы части (TDZ до их объявления). */
(function(){
  try{
    var q=function(s){return document.querySelector(s)};
    var STAR='<svg width="10" height="10" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2l2.9 6.6 7.1.6-5.4 4.7 1.7 7-6.3-3.9-6.3 3.9 1.7-7-5.4-4.7 7.1-.6z"/></svg>';
    if(TP.title){
      if(q('.tp-title'))q('.tp-title').textContent=TP.title;
      if(q('.tc-cur'))q('.tc-cur').textContent=TP.title;
      if(q('.pl-name'))q('.pl-name').textContent=TP.title;
      document.title=TP.title+' — Kuvion';
    }
    if(q('.tp-orig'))q('.tp-orig').textContent=TP.alt||TP.orig||'';
    if(q('.tp-desc'))q('.tp-desc').textContent=TP.desc||'';
    var pimg=q('#tpPoster img');
    if(pimg&&TP.poster){pimg.src=TP.poster;pimg.alt='Постер «'+(TP.title||'')+'»';}
    var meta=q('.tp-meta');
    if(meta){
      var eps=0;(KUV.seasons||[]).forEach(function(s){eps+=s.count||0});
      var info=[];
      var r=Number(TP.rating)||0;
      if(TP.rating!=null)info.push('<span class="rating-pill rating-pill--'+(r>=7?'hi':r>=5?'mid':'low')+'" style="position:static">'+STAR+' '+r.toFixed(1)+'</span>');
      if(TP.year)info.push('<span>'+(TP.year+(TP.endYear&&TP.endYear!==TP.year?'–'+TP.endYear:''))+'</span>');
      if(TP.type)info.push('<span>'+TP.type+'</span>');
      if(eps)info.push('<span>'+eps+' серий</span>');
      else if(TP.duration)info.push('<span>'+TP.duration+' мин</span>');
      if(TP.age)info.push('<span>'+TP.age+'</span>');
      if(TP.genres&&TP.genres.length)info.push('<span>'+TP.genres.slice(0,4).join(', ')+'</span>');
      meta.innerHTML=info.join('<span class="hm-sep">·</span>');
    }
    var chip=q('#tpStatusChip');
    if(chip&&!TP.status)chip.style.display='none';
    var res=q('#tpResume');
    if(res&&!TP.progress)res.style.display='none';
  }catch(e){console.warn('[kuvion-live] hero тайтла:',e)}
})();
"""

# расписание: демо-массив SCHED — фолбэком, живые слоты из KUV.grid
SCHED_OLD = "const SCHED=["
SCHED_NEW = (
    "const SCHED=(KUV.grid&&KUV.grid.length)"
    "?KUV.grid.flatMap(g=>(g.items||[]).map(it=>({id:it.t.id,wd:g.wd,time:it.time,ep:it.ep,fin:it.fin})))"
    ":["
)

# =====================================================================
# v2.1 — живые плееры на странице тайтла + защита каталога.
# Трансформации живут в tools/patch_v21.py (сгенерированы из
# проверенных в браузере файлов, чтобы совпадать байт-в-байт).
# Применяются и к УЖЕ пропатченным страницам (patch_page их
# пропускает), и к свежесобранным — идемпотентно.
# =====================================================================

try:
    from patch_v21 import repatch_v21 as _repatch_v21
except ImportError:  # запуск из другого cwd
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location(
        "patch_v21", Path(__file__).resolve().parent / "patch_v21.py")
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    _repatch_v21 = _mod.repatch_v21

try:
    from patch_v22 import repatch_v22 as _repatch_v22
except ImportError:  # запуск из другого cwd
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location(
        "patch_v22", Path(__file__).resolve().parent / "patch_v22.py")
    _mod2 = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod2)
    _repatch_v22 = _mod2.repatch_v22


def autoexports(code: str, var_names: list) -> str:
    """Генерирует экспорт верхнеуровневых объявлений блока в window."""
    names = []
    for m in DECL_RE.finditer(code):
        name = next(g for g in m.groups() if g)
        if name not in names:
            names.append(name)
    for v in var_names:
        if v not in names:
            names.append(v)
    lines = [
        "/* KVUION-LIVE: объявления этого блока нужны следующим частям,",
        "   kuvion-search.js и kuvion-auth.js — экспортируем в window */",
    ]
    lines += [f"if(typeof {n}!=='undefined')window.{n}={n};" for n in names]
    return "\n".join(lines) + "\n"


def patch_data_layer() -> bool:
    """Канонический слой данных v3.1 (только бэкенд).

    tools/kuvion-data-core.js — ПОЛНЫЙ canonical-файл assets/kuvion-data.js
    (ядро API + пустые скелеты, без демо-базы). Каким бы ни было текущее
    состояние репозитория фронта (старая демо-база v1, сборка v2 с
    фолбэком или уже v3) — файл приводится к канону одним сравнением.
    Демо-данных на сайте нет (решение владельца): при недоступном
    бэкенде страницы рисуют пустые состояния.
    """
    core = CORE_FILE.read_text(encoding="utf-8")
    data = ROOT / "assets" / "kuvion-data.js"
    if not data.exists():
        print("!! assets/kuvion-data.js не найден")
        return False
    kd = data.read_text(encoding="utf-8")
    if kd == core:
        print("OK assets/kuvion-data.js: уже канон v3.1")
    else:
        data.write_text(core, encoding="utf-8")
        had_demo = DATA_MARKER in kd
        print(f"OK assets/kuvion-data.js: канон v3.1 ({len(core)} байт)"
              + (" — демо-база удалена" if had_demo else ""))
    api_url = ROOT / "api-url.json"
    if not api_url.exists():
        api_url.write_text(API_URL_JSON, encoding="utf-8")
        print("OK api-url.json создан (адрес по умолчанию — локальный)")
    else:
        # не трогаем существующий: там может быть адрес туннеля от лаунчера
        print("OK api-url.json уже существует — не трогаем")
    ensure_hls_asset()
    return True


# hls.js для СОБСТВЕННОГО плеера сайта (Anilibria, блок плееров v4):
# грузится со своего домена /assets/hls.min.js — CDN (jsdelivr/cdnjs)
# остаются фолбэками. Патчер только СКАЧИВАЕТ файл, если его нет;
# коммитит его тот, кто запускает патчер (workflow — git add -A).
HLS_ASSET = "assets/hls.min.js"
HLS_SOURCES = (
    "https://cdn.jsdelivr.net/npm/hls.js@1.5.20/dist/hls.min.js",
    "https://cdnjs.cloudflare.com/ajax/libs/hls.js/1.5.20/hls.min.js",
)


def ensure_hls_asset() -> None:
    """Скачать hls.min.js в assets/, если файла нет (best-effort).

    На GitHub-раннере (workflow apply-live-patch) CDN доступен — файл
    попадёт в коммит бота. Локально без доступа к CDN (РФ без VPN)
    — не страшно: плеер грузит hls.js с CDN-фолбэков, просто не с
    своего домена. Существующий файл не трогаем.
    """
    import urllib.request

    path = ROOT / HLS_ASSET
    if path.exists() and path.stat().st_size > 100_000:
        print(f"OK {HLS_ASSET}: уже на месте ({path.stat().st_size} байт)")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    for url in HLS_SOURCES:
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                data = r.read()
            if len(data) < 100_000 or b"Hls" not in data[-5000:]:
                raise ValueError("подозрительно маленький/не тот файл")
            path.write_bytes(data)
            print(f"OK {HLS_ASSET}: скачан {len(data)} байт ({url.split('/')[2]})")
            return
        except Exception as ex:  # noqa: BLE001 — пробуем следующий источник
            print(f"-- {HLS_ASSET}: {url.split('/')[2]} недоступен ({ex})")
    print(f"!! {HLS_ASSET}: не скачан — плеер будет грузить hls.js с CDN-фолбэков")


def patch_page(rel: str, entries: list, spaces: list) -> bool:
    path = ROOT / rel
    text = path.read_text(encoding="utf-8")

    # уже пропатчено? (повторный запуск)
    if "KuvionData.part(" in text and "KuvionData.page(" not in text:
        print(f"OK {rel}: уже пропатчено — пропуск")
        return True

    pos = text.find(DATA_INCLUDE)
    if pos < 0:
        print(f"!! {rel}: не найден инклуд kuvion-data.js — пропуск")
        return False
    head = text[: pos + len(DATA_INCLUDE)]
    tail = text[pos + len(DATA_INCLUDE):]

    # --- разбор хвоста на блоки ---
    blocks = []  # (start, end, attrs, content)
    for m in SCRIPT_RE.finditer(tail):
        blocks.append([m.start(), m.end(), m.group(1).strip(), m.group(2)])

    search_idx = None
    for i, (s, e, attrs, content) in enumerate(blocks):
        if "kuvion-search.js" in attrs:
            search_idx = i
    if search_idx is None:
        print(f"!! {rel}: не найден инклуд kuvion-search.js — пропуск")
        return False

    # --- классификация ---
    entry_blocks = []   # [(idx, var, space)]
    post_blocks = []    # idx-сы инлайн-блоков после поиска (B, C, D)
    for i, (s, e, attrs, content) in enumerate(blocks):
        if "src=" in attrs:
            continue
        if i < search_idx:
            m = ENTRY_RE.search(content)
            if m:
                entry_blocks.append((i, m.group(1), m.group(2)))
        else:
            post_blocks.append(i)

    if len(entry_blocks) != len(entries):
        print(f"!! {rel}: найдено точек входа {len(entry_blocks)}, ожидалось {len(entries)} — пропуск")
        return False

    # --- собираем контент частей ---
    def content_of(i):
        return blocks[i][3]

    def split_entry(i):
        """(pre, post) содержимое блока с разрезом по строке входа."""
        m = ENTRY_RE.search(content_of(i))
        return content_of(i)[: m.start()], content_of(i)[m.end():]

    single = len(entries) == 1
    out_parts = []  # список строк-скриптов
    consumed = set()

    if single:
        i, var, space = entry_blocks[0]
        pre, post = split_entry(i)
        consumed.add(i)
        body = post
        for j in post_blocks:
            body += "\n" + content_of(j)
            consumed.add(j)
        script = (
            pre
            + f"/* KVUION-LIVE: данные страницы — живой API с демо-фолбэком */\n"
            + f"KuvionData.part(['{space}'],function({var}){{\n"
            + body
            + "\n" + autoexports(body, [var])
            + LOAD_ASSETS + "\n});\n"
        )
        out_parts.append(script)
    else:
        # часть 1: блок A-пост (colls-хелперы) + автоэкспорт
        i1, var1, space1 = entry_blocks[0]
        pre1, post1 = split_entry(i1)
        consumed.add(i1)
        out_parts.append(
            pre1
            + f"/* KVUION-LIVE: хелперы подборок — живой API с демо-фолбэком */\n"
            + f"KuvionData.part(['{space1}'],function({var1}){{\n"
            + post1
            + "\n" + autoexports(post1, [var1])
            + "});\n"
        )
        # часть 2: блок A2-пост + B + C + D
        i2, var2, space2 = entry_blocks[1]
        pre2, post2 = split_entry(i2)
        consumed.add(i2)
        body = post2
        for j in post_blocks:
            body += "\n" + content_of(j)
            consumed.add(j)
        out_parts.append(
            pre2
            + f"/* KVUION-LIVE: данные страницы — живой API с демо-фолбэком */\n"
            + f"KuvionData.part(['{space2}'],function({var2}){{\n"
            + body
            + "\n" + autoexports(body, [var2])
            + LOAD_ASSETS + "\n});\n"
        )

    # --- сборка нового хвоста ---
    out = []
    cursor = 0
    emit_blocks = {i for i, _, _ in entry_blocks}  # только блоки входов эмитят части
    for i, (s, e, attrs, content) in enumerate(blocks):
        if i in emit_blocks:
            out.append(tail[cursor:s])
            out.append("<script>\n" + out_parts.pop(0) + "</script>\n")
            cursor = e
        elif i in consumed or ("src=" in attrs and
                               ("kuvion-search.js" in attrs or "kuvion-auth.js" in attrs)):
            cursor = e  # включено в часть выше / статический инклуд выброшен
        else:
            out.append(tail[cursor:e])
            cursor = e  # прочие блоки (до входа, без src) — как есть
    out.append(tail[cursor:])
    new_tail = "".join(out)

    # --- финальный блок start() ---
    spaces_js = "['" + "','".join(spaces) + "']"
    if "</body>" in new_tail:
        new_tail = new_tail.replace(
            "</body>",
            "<script>/* KVUION-LIVE: грузим пространства и запускаем части страницы */\n"
            "KuvionData.start(" + spaces_js + ");\n</script>\n</body>",
            1,
        )
    else:
        new_tail += "\n<script>KuvionData.start(" + spaces_js + ");</script>\n"

    # --- навигация и точечные правки ---
    new_tail = new_tail.replace(TITLE_SELF, TITLE_SELF_NEW)
    if rel == "title/index.html":
        new_tail, n_fill = TITLE_LIVE_FILL_ANCHOR.subn(TITLE_LIVE_FILL, new_tail, count=1)
        if n_fill != 1:
            print(f"!! {rel}: не найдена точка вставки live-fill hero — отмена")
            return False
    if rel == "schedule/index.html":
        if SCHED_OLD not in new_tail:
            print(f"!! {rel}: не найден массив SCHED — отмена")
            return False
        new_tail = new_tail.replace(SCHED_OLD, SCHED_NEW, 1)
    new_tail, n_nav = NAV_RE.subn(
        r"\1.dataset.id){location.href='/title/?id='+encodeURIComponent(\1.dataset.id)",
        new_tail,
    )
    if rel == "person/index.html":
        new_tail = new_tail.replace(
            "let pnMode='seiyuu';",
            "let pnMode=PERSONS.seiyuu?'seiyuu':'people';",
        )
        new_tail = new_tail.replace(
            "let PN=PERSONS.seiyuu;",
            "let PN=PERSONS.seiyuu||PERSONS.people;",
        )

    result = head + new_tail
    # --- самопроверка ---
    if "KuvionData.page(" in result:
        print(f"!! {rel}: остался синхронный вызов page() — отмена")
        return False
    if re.search(r"kuvion-(?:search|auth)\.js\"></script>", result):
        print(f"!! {rel}: остался статический инклуд search/auth — отмена")
        return False
    path.write_text(result, encoding="utf-8")
    print(f"OK {rel}: навигаций обновлено={n_nav}")
    return True


def main() -> None:
    ok = fail = 0
    if patch_data_layer():
        ok += 1
    else:
        fail += 1
    for rel, (entries, spaces) in PAGES.items():
        if patch_page(rel, entries, spaces):
            ok += 1
        else:
            fail += 1
        if _repatch_v21(ROOT, rel):
            ok += 1
        else:
            fail += 1
        if _repatch_v22(ROOT, rel):
            ok += 1
        else:
            fail += 1
    print(f"\nИтого: {ok} шагов ОК, {fail} с ошибками")
    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
