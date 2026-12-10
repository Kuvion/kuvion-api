"""Тесты провайдеров: разбор ответов (фикстуры из реальных проб), токен Kodik.

Сеть не нужна: проверяются чистые функции маппинга и расшифровки.
"""
from base64 import b64encode
from urllib.parse import unquote

from app.providers.anilibria import AnilibriaProvider, _extract_hls
from app.providers.kodik import KodikProvider, decrypt_kodik_token
from app.providers.kinopoisk import KinopoiskProvider
from app.providers.shikimori import ShikimoriProvider, plain_text


# ---------- HLS-прокси Anilibria (модуль players) ----------

class _FakeRequest:
    """Для _rewrite_playlist нужен только url_for."""

    def url_for(self, name, **kw):
        return {
            "hls_proxy": "http://test/api/v1/players/hls",
            "hls_proxy_m3u8": "http://test/api/v1/players/hls.m3u8",
        }[name]


def test_hls_playlist_rewrite():
    from app.modules.players import _rewrite_playlist

    text = "\n".join([
        "#EXTM3U",
        '#EXT-X-KEY:METHOD=AES-128,URI="key.key"',
        "#EXTINF:10.0,",
        "seg_000.ts",                          # относительная — от плейлиста
        "https://cache-rfn.libria.fun/x/abs_00001.ts?token=1",  # абсолютная
        "#EXT-X-ENDLIST",
    ])
    out = _rewrite_playlist(
        _FakeRequest(), text, "https://cache-rfn.libria.fun/x/pl.m3u8?q=2"
    )
    lines = [l for l in out.splitlines() if l and not l.startswith("#")]
    # сегменты — через прокси, query сохранён
    assert lines == [
        "http://test/api/v1/players/hls?url=https%3A%2F%2Fcache-rfn.libria.fun%2Fx%2Fseg_000.ts",
        "http://test/api/v1/players/hls?url=https%3A%2F%2Fcache-rfn.libria.fun%2Fx%2Fabs_00001.ts%3Ftoken%3D1",
    ]
    # URI ключа тоже переписан (urljoin от плейлиста)
    key = [l for l in out.splitlines() if l.startswith("#EXT-X-KEY")][0]
    assert "url=https%3A%2F%2Fcache-rfn.libria.fun%2Fx%2Fkey.key" in key
    # тег и атрибуты не тронуты
    assert out.splitlines()[0] == "#EXTM3U"
    assert "METHOD=AES-128" in key


def test_hls_playlist_rewrite_master_variant():
    """Master-плейлист: вложенные плейлисты и EXT-X-STREAM-INF."""
    from app.modules.players import _rewrite_playlist

    text = "\n".join([
        "#EXTM3U",
        '#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=1280x720',
        "720p/index.m3u8",
    ])
    out = _rewrite_playlist(
        _FakeRequest(), text, "https://cache.libria.fun/v/master.m3u8"
    )
    seg = [l for l in out.splitlines() if l and not l.startswith("#")][0]
    assert unquote(seg).endswith("/v/720p/index.m3u8")
    assert seg.startswith("http://test/api/v1/players/hls?url=")


def test_hls_host_whitelist():
    from app.modules.players import _hls_host_allowed

    assert _hls_host_allowed("https://cache-rfn.libria.fun/a.m3u8")
    assert _hls_host_allowed("https://cache.libria.fun/a.m3u8")
    assert _hls_host_allowed("http://yae.alibria.ru/hls/1.m3u8")
    assert _hls_host_allowed("https://aniliberty.top/storage/x.jpg")
    # чужие домены и подделки под наши — нельзя (анти-SSRF)
    assert not _hls_host_allowed("https://evil.example.com/x.m3u8")
    assert not _hls_host_allowed("https://libria.fun.evil.com/x.m3u8")
    assert not _hls_host_allowed("https://evil.com/?u=https://cache.libria.fun")
    assert not _hls_host_allowed("not a url")


# ---------- прямой режим: сегменты мимо сервера ----------

def test_swap_host():
    from app.modules.players import _swap_host

    assert _swap_host(
        "https://cache-rfn.libria.fun/x/seg.ts?token=1", "cache.libria.fun"
    ) == "https://cache.libria.fun/x/seg.ts?token=1"
    # scheme и путь не трогаем
    assert _swap_host("http://a.b/c", "d.e") == "http://d.e/c"


def test_hls_playlist_rewrite_direct():
    """direct_host: сегменты — абсолютные ссылки прямо на CDN-зеркало
    с CORS, URI ключа — по-прежнему через прокси."""
    from app.modules.players import _rewrite_playlist

    text = "\n".join([
        "#EXTM3U",
        '#EXT-X-KEY:METHOD=AES-128,URI="key.key"',
        "#EXTINF:10.0,",
        "seg_000.ts",
        "https://cache-rfn.libria.fun/x/abs_00001.ts?token=1",
        "#EXT-X-ENDLIST",
    ])
    out = _rewrite_playlist(
        _FakeRequest(), text, "https://cache-rfn.libria.fun/x/pl.m3u8?q=2",
        direct_host="cache.libria.fun",
    )
    lines = [l for l in out.splitlines() if l and not l.startswith("#")]
    assert lines == [
        # относительный сегмент стал абсолютным на зеркале с CORS
        "https://cache.libria.fun/x/seg_000.ts",
        # абсолютный — хост подменён, query сохранён
        "https://cache.libria.fun/x/abs_00001.ts?token=1",
    ]
    # ключ — через прокси в обоих режимах (крошечный, зато гарантированно)
    key = [l for l in out.splitlines() if l.startswith("#EXT-X-KEY")][0]
    assert "url=https%3A%2F%2Fcache-rfn.libria.fun%2Fx%2Fkey.key" in key


class _OriginRequest(_FakeRequest):
    """Запрос с Origin браузера (для _m3u8_for_browser)."""

    def __init__(self, origin):
        self.headers = {"origin": origin} if origin else {}


def _stub_direct_ok(monkeypatch, verdicts):
    """Подменяет _direct_ok вердиктами по хосту: {host: ok}."""
    from app.modules import players

    async def fake(url, origin):
        from urllib.parse import urlparse
        return verdicts.get(urlparse(url).hostname or "", False)

    monkeypatch.setattr(players, "_direct_ok", fake)


def test_m3u8_for_browser_direct(monkeypatch):
    """CDN пускает Origin — отдаём прямую ссылку: видео мимо сервера."""
    import asyncio
    from app.modules import players
    _stub_direct_ok(monkeypatch, {"cache.libria.fun": True})
    url = asyncio.run(players._m3u8_for_browser(
        _OriginRequest("https://kuvion.github.io"),
        "https://cache.libria.fun/x/pl.m3u8?q=1"))
    assert url == "https://cache.libria.fun/x/pl.m3u8?q=1"


def test_m3u8_for_browser_twin(monkeypatch):
    """Зеркало закрыло Origin, но близнец с CORS пускает — прямая ссылка
    на близнеца (те же пути), видео мимо сервера."""
    import asyncio
    from app.modules import players
    _stub_direct_ok(monkeypatch, {"cache.libria.fun": True})
    url = asyncio.run(players._m3u8_for_browser(
        _OriginRequest("https://kuvion.github.io"),
        "https://cache-rfn.libria.fun/x/pl.m3u8?q=1"))
    assert url == "https://cache.libria.fun/x/pl.m3u8?q=1"


def test_m3u8_for_browser_proxy_fallback(monkeypatch):
    """Ни зеркало, ни близнец не пускают — плейлист через наш прокси."""
    import asyncio
    from app.modules import players
    _stub_direct_ok(monkeypatch, {})
    url = asyncio.run(players._m3u8_for_browser(
        _OriginRequest("https://kuvion.github.io"),
        "https://cache-rfn.libria.fun/x/pl.m3u8?q=1"))
    assert url.startswith("http://test/api/v1/players/hls.m3u8?url=")
    assert "cache-rfn.libria.fun" in unquote(url)


def test_m3u8_for_browser_no_origin():
    """Без Origin (curl, сервер-сервер) — всегда прокси: прямую ссылку
    браузер без CORS всё равно не прочитает."""
    import asyncio
    from app.modules import players
    url = asyncio.run(players._m3u8_for_browser(
        _OriginRequest(None), "https://cache.libria.fun/x/pl.m3u8"))
    assert url.startswith("http://test/api/v1/players/hls.m3u8?url=")


# ---------- Kodik: расшифровка публичного токена ----------

def test_decrypt_kodik_token_roundtrip():
    """Метод AnimeParsers: половины обфусцированной строки реверсируются,
    каждая декодируется из base64, результат = p2 + p1."""
    token = "abcd1234efgh5678abcd1234efgh5678"
    half = len(token) // 2
    obfuscated = (
        b64encode(token[half:].encode()).decode()[::-1]     # 2-я половина токена
        + b64encode(token[:half].encode()).decode()[::-1]   # 1-я половина токена
    )
    assert decrypt_kodik_token(obfuscated) == token


def test_kodik_embed_url():
    assert KodikProvider.embed_url("//kodik.info/serial/6647/x/720p") == \
        "https://kodik.info/serial/6647/x/720p"
    assert KodikProvider.embed_url("https://kodik.info/video/1") == "https://kodik.info/video/1"


def test_kodik_map_result():
    # фикстура — реальный ответ поиска Kodik (Наруто, shikimori_id=20)
    item = {
        "id": "serial-6647", "type": "anime-serial",
        "link": "//kodik.info/serial/6647/cd5cb18078eb1d1a96abe338b2ffeb16/720p",
        "title": "Наруто [ТВ-1]", "title_orig": "Naruto", "other_title": "ナルト",
        "translation": {"id": 609, "title": "AniDUB", "type": "voice"},
        "year": 2002, "last_season": 1, "last_episode": 220, "episodes_count": 220,
        "kinopoisk_id": "283290", "imdb_id": "tt0409591", "shikimori_id": "20",
        "quality": "DVDRip", "camrip": False,
    }
    mapped = KodikProvider.map_result(item)
    assert mapped["kodik_id"] == "serial-6647"
    assert mapped["shikimori_id"] == "20"
    assert mapped["kinopoisk_id"] == "283290"
    assert mapped["translation_title"] == "AniDUB"
    assert mapped["link"].startswith("https://")


# ---------- Shikimori ----------

def test_shikimori_plain_text():
    # BB-теги убираются, текст внутри остаётся, [br] → перевод строки
    assert plain_text("[br]Привет[character=16498]Эрен[/character]! [b]Жирный[/b]") == \
        "ПриветЭрен! Жирный"
    assert plain_text(None) is None


def test_shikimori_map_anime():
    # фикстура — реальный ответ /api/animes?search= (пробник 2026-12-01)
    raw = {
        "id": 16498, "name": "Shingeki no Kyojin", "russian": "Атака титанов",
        "aired_on": "2013-04-07", "released_on": "2013-09-29",
        "episodes": 25, "kind": "tv", "score": "8.58", "status": "released",
        "url": "/animes/16498-shingeki-no-kyojin",
    }
    mapped = ShikimoriProvider.map_anime(raw)
    assert mapped["shikimori_id"] == 16498
    assert mapped["russian"] == "Атака титанов"
    assert mapped["kind"] == "tv"
    assert mapped["aired_on"] == "2013-04-07"


def test_shikimori_map_anime_graphql_dates():
    # GraphQL отдаёт даты объектами {date: ...}
    raw = {"id": 21, "name": "One Piece", "airedOn": {"date": "1999-10-20"},
           "releasedOn": None, "kind": "tv", "episodes": 0, "status": "ongoing"}
    mapped = ShikimoriProvider.map_anime(raw)
    assert mapped["aired_on"] == "1999-10-20"
    assert mapped["released_on"] is None


# ---------- Anilibria (AniLiberty v1) ----------

def test_anilibria_extract_hls_both_shapes():
    # старый формат: hls_480/720/1080
    ep = {"hls_480": "//x/480.m3u8", "hls_720": "//x/720.m3u8", "hls_1080": "//x/1080.m3u8"}
    hls = _extract_hls(ep)
    assert hls["hd"] == "//x/720.m3u8" and hls["fhd"] == "//x/1080.m3u8"
    # новый формат: hls = {fhd, hd, sd}
    ep2 = {"hls": {"fhd": "//a.m3u8", "hd": "//b.m3u8", "sd": "//c.m3u8"}}
    assert _extract_hls(ep2)["sd"] == "//c.m3u8"


def test_anilibria_map_release():
    # фикстура по данным пробника: релиз «Магическая битва»
    raw = {
        "id": 8789, "alias": "jujutsu-kaisen",
        "names": {"main": "Магическая битва", "ru": "Магическая битва", "en": "Jujutsu Kaisen"},
        "season": {"code": "autumn", "value": "Осень"},
        "shikimori_id": 40748,
        "external_player": "//aniqit.com/serial/29602/x/720p",
        "episodes_total": 24,
        "episodes": [
            {"number": 1, "hls_480": "//e1-480.m3u8", "hls_720": "//e1-720.m3u8",
             "hls_1080": "//e1-1080.m3u8"},
            {"number": 2, "hls_480": "//e2-480.m3u8", "hls_720": "//e2-720.m3u8"},
        ],
    }
    release = AnilibriaProvider.map_release(raw)
    assert release["id"] == 8789
    assert release["alias"] == "jujutsu-kaisen"
    assert release["ru"] == "Магическая битва"
    assert release["shikimori_id"] == 40748
    assert release["has_hls"] is True
    assert release["episodes"][0]["hls"]["fhd"] == "//e1-1080.m3u8"
    # серия без 1080 всё равно даёт hd
    assert release["episodes"][1]["hls"]["hd"] == "//e2-720.m3u8"


def test_anilibria_names_string_fallback():
    release = AnilibriaProvider.map_release({"id": 1, "names": "Просто строка"})
    assert release["ru"] == "Просто строка"


# ---------- Kinopoisk ----------

def test_kinopoisk_map_film():
    # фикстура — реальный ответ v2.2/films/749374 (пробник)
    f = {
        "kinopoiskId": 749374, "imdbId": "tt2560140", "nameRu": "Атака титанов",
        "nameOriginal": "Shingeki no kyojin", "year": 2013, "type": "TV_SERIES",
        "ratingKinopoisk": 8.7, "posterUrl": "https://x/p.jpg",
        "genres": [{"genre": "аниме"}, {"genre": "драма"}],
        "countries": [{"country": "Япония"}],
    }
    m = KinopoiskProvider.map_film(f)
    assert m["kinopoisk_id"] == 749374
    assert m["name_ru"] == "Атака титанов"
    assert m["name_orig"] == "Shingeki no kyojin"
    # аниме у Кинопоиска — жанр, а не тип; сериальная запись → is_serial
    assert m["kind"] == "anime"
    assert m["is_serial"] is True
    assert m["genres"] == ["аниме", "драма"]
    assert m["countries"] == ["Япония"]
    assert m["imdb_id"] == "tt2560140"
    assert m["rating_kp"] == 8.7
    assert m["poster"] == "https://x/p.jpg"
