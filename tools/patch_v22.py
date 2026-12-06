#!/usr/bin/env python3
"""v2.2 — механизм главной как в старой версии сайта (kuvion.github.io).

Применяется к index.html (главная страница) патчером patch_frontend_live.py
и standalone:  python tools/patch_v22.py <путь-к-репо-фронта>

Что делает:
  1. Ряды главной теперь строит бэкенд: /api/v1/spaces/home отдаёт rows
     как HOME_SECTIONS старой версии (В тренде / Популярное сейчас /
     Лучшие по рейтингу / Новинки / Популярные сериалы / Лучшие сериалы /
     Аниме). Статическая тройка секций (В тренде/Аниме/Новинки) заменена
     на динамический контейнер: сколько рядов прислал бэкенд — столько
     и нарисуется; пустые и неизвестные ключи пропускаются. «Все» у ряда
     ведёт в каталог с нужными фильтрами (?type=&sort=).
  2. posterCard: защита от year=null и genres=null (та же правка, что
     получила страница каталога в v2.1 — карточки бэкенда могут прийти
     без года, «null» в подписи не печатаем).

Идемпотентно: повторный запуск не меняет уже пропатченную страницу.
"""
import re
import sys
from pathlib import Path

try:  # переиспользуем правку posterCard из v2.1
    from patch_v21 import CATALOG_POSTERCARD_NEW, CATALOG_POSTERCARD_OLD
except ImportError:  # запуск из другого cwd
    import importlib.util as _ilu

    _spec = _ilu.spec_from_file_location(
        "patch_v21", Path(__file__).resolve().parent / "patch_v21.py")
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    CATALOG_POSTERCARD_OLD = _mod.CATALOG_POSTERCARD_OLD
    CATALOG_POSTERCARD_NEW = _mod.CATALOG_POSTERCARD_NEW


# --- 1. разметка: три статичные секции рядов → динамический контейнер ---
MARKUP_START = '<section class="row-group" id="sectionTrend">'
MARKUP_END = "<!-- Манга уже здесь"  # баннер манги после рядов — не трогаем
MARKUP_REPLACE = (
    '<!-- KVUION-LIVE-ROWS v2.2: ряды главной строит бэкенд — как в старой\n'
    '     версии сайта (тренды/популярное/топы/новинки/сериалы/аниме) -->\n'
    '  <div id="dynRows"></div>\n'
    '\n  '
)

# --- 2. инициализация: три жёстких ряда → динамический рендер ---
JS_OLD = (
    "buildHero();\n"
    "$('#row-continue').innerHTML=CONTINUE.map(cwCard).join('');\n"
    "$('#row-trend').innerHTML=ROWS.trend.map(posterCard).join('');\n"
    "$('#row-anime').innerHTML=ROWS.anime.map(posterCard).join('');\n"
    "$('#row-new').innerHTML=ROWS.new.map(posterCard).join('');\n"
    "wireRows();\n"
)

JS_NEW = """buildHero();
$('#row-continue').innerHTML=CONTINUE.map(cwCard).join('');
/* KVUION-LIVE-ROWS v2.2: ряды главной — как в старой версии сайта.
   Бэкенд собирает их по каталогу (популярность = голоса, топы = рейтинг);
   порядок и заголовки — константы ниже. Ряды, которых бэкенд не прислал
   (или пустые), не рисуются. */
(function(){
  const host=$('#dynRows');if(!host)return;
  const META={
    trend:{t:'В тренде',href:'/catalog/'},
    popular:{t:'Популярное сейчас',href:'/catalog/?type=film'},
    top:{t:'Лучшие по рейтингу',href:'/catalog/?type=film&sort=rating'},
    new:{t:'Новинки',href:'/catalog/?sort=year'},
    series:{t:'Популярные сериалы',href:'/catalog/?type=serial'},
    topSeries:{t:'Лучшие сериалы',href:'/catalog/?type=serial&sort=rating'},
    anime:{t:'Аниме',href:'/catalog/?type=anime'}
  };
  const CH_L='<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>';
  const CH_R='<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>';
  const ARR='<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="m12 5 7 7-7 7"/></svg>';
  const order=Object.keys(META).filter(k=>ROWS[k]&&ROWS[k].length);
  host.innerHTML=order.map(k=>`
  <section class="row-group" data-row="${k}">
    <div class="row-head">
      <h2 class="row-title">${META[k].t} <span class="rt-count">${ROWS[k].length}</span></h2>
      <a href="${META[k].href}" class="row-link">Все ${ARR}</a>
      <div class="row-arrows">
        <button class="row-arrow" data-dir="-1" aria-label="Назад">${CH_L}</button>
        <button class="row-arrow" data-dir="1" aria-label="Вперёд">${CH_R}</button>
      </div>
    </div>
    <div class="row-scroller" id="row-${k}"></div>
  </section>`).join('');
  order.forEach(k=>{$('#row-'+k).innerHTML=ROWS[k].map(posterCard).join('');});
})();
wireRows();
"""


def patch_home(text: str) -> str:
    if "KVUION-LIVE-ROWS" in text:
        return text  # уже применено

    # разметка: [sectionTrend … баннер манги) → контейнер
    start = text.find(MARKUP_START)
    if start < 0:
        raise ValueError("не найдена статичная секция «В тренде» — разметка изменилась")
    end = text.find(MARKUP_END, start)
    if end < 0:
        raise ValueError("не найден баннер манги после секций")
    text = text[:start] + MARKUP_REPLACE + text[end:]

    # инициализация
    if JS_OLD not in text:
        raise ValueError("не найден блок инициализации рядов")
    text = text.replace(JS_OLD, JS_NEW, 1)

    # posterCard: год/жанры могут отсутствовать в карточке бэкенда
    if CATALOG_POSTERCARD_OLD in text:
        text = text.replace(CATALOG_POSTERCARD_OLD, CATALOG_POSTERCARD_NEW, 1)

    return text


def repatch_v22(root: Path, rel: str) -> bool:
    """Точечные правки v2.2 для страницы (после основного патча)."""
    if rel != "index.html":
        return True  # остальным страницам пока нечего менять
    path = root / rel
    if not path.exists():
        return True
    text = path.read_text(encoding="utf-8")
    if "KVUION-LIVE-ROWS" in text:
        print(f"OK {rel}: v2.2 уже на месте")
        return True
    try:
        new_text = patch_home(text)
    except ValueError as ex:
        print(f"!! {rel}: {ex} — отмена")
        return False
    path.write_text(new_text, encoding="utf-8")
    print(f"OK {rel}: ряды главной динамические (v2.2), {len(new_text) - len(text):+d} байт")
    return True


def main() -> None:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "kuvion.github.io").resolve()
    if not repatch_v22(root, "index.html"):
        sys.exit(1)


if __name__ == "__main__":
    main()
