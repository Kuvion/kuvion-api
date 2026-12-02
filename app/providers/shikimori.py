"""Shikimori (приоритетный источник по аниме): метаданные, франшизы, персоны.

API: https://shikimori.io/api (и .one — зеркало). Нужен только осмысленный
User-Agent; лимит ~5 rps / 85 rpm — выдерживается рейт-лимитером.
GraphQL-эндпоинт /api/graphql даёт детали пачками по 10 — так делал старый
импортёр, это в ~10 раз быстрее REST на больших объёмах.
"""
import re

from app.core.config import get_settings
from app.providers.base import Provider, RateLimiter

_BB_RE = re.compile(r"\[[^\]]*\]")
_BR_RE = re.compile(r"\[br\]|\\n", re.IGNORECASE)


def plain_text(text: str | None) -> str | None:
    """Описание Shikimori содержит BB-коды ([character=123]…[/character], [br]).
    Для нашей БД оставляем чистый текст."""
    if not text:
        return text
    t = _BR_RE.sub("\n", text)
    t = _BB_RE.sub("", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


class ShikimoriProvider(Provider):
    name = "shikimori"

    def __init__(self):
        cfg = get_settings()
        self.base_url = cfg.shikimori_base.rstrip("/")
        super().__init__()
        self.limiter = RateLimiter(rps=0.9)

    def headers(self, cfg) -> dict:
        return {
            "User-Agent": f"{cfg.shikimori_app_name}/1.0 (api client; github.com/{cfg.frontend_repo})",
            "Accept": "application/json",
        }

    # ---------- REST ----------

    async def anime(self, shikimori_id: int | str) -> dict:
        await self.limiter.wait()
        return await self.get(f"/animes/{shikimori_id}")

    async def search(self, query: str, limit: int = 10) -> list[dict]:
        await self.limiter.wait()
        return await self.get("/animes", params={"search": query, "limit": limit})

    async def related(self, shikimori_id: int | str) -> list[dict]:
        """Связи: sequel/prequel/side_story — для таймлайна франшизы."""
        await self.limiter.wait()
        return await self.get(f"/animes/{shikimori_id}/related")

    async def franchise(self, shikimori_id: int | str) -> dict:
        """Дерево франшизы: {nodes: [{id, date, weight, type}], links: [...]}."""
        await self.limiter.wait()
        return await self.get(f"/animes/{shikimori_id}/franchise")

    async def screenshots(self, shikimori_id: int | str) -> list[dict]:
        await self.limiter.wait()
        return await self.get(f"/animes/{shikimori_id}/screenshots")

    async def roles(self, shikimori_id: int | str) -> list[dict]:
        """Персонажи + сэйю для страницы тайтла."""
        await self.limiter.wait()
        return await self.get(f"/animes/{shikimori_id}/roles")

    # ---------- GraphQL (детали пачками по 10) ----------

    GRAPHQL_FIELDS = """
        id malId name russian english japanese synonyms
        kind score status episodes
        airedOn { date } releasedOn { date }
        season description
        poster { mainUrl }
        genres { kind russian name }
        externalLinks { kind url source }
        related { relation anime { id name russian kind } }
        scoresStats { score count }
    """

    async def graphql_animes(self, ids: list[int], batch: int = 10) -> list[dict]:
        """Детали аниме пачками (как в старом shikimori_ingest.py)."""
        out: list[dict] = []
        for i in range(0, len(ids), batch):
            chunk = ids[i:i + batch]
            await self.limiter.wait()
            data = await self.post("/graphql", json={
                "query": "query($ids: [ID!]) { animes(ids: $ids, limit: %d) { %s } }"
                         % (batch, self.GRAPHQL_FIELDS),
                "variables": {"ids": [str(x) for x in chunk]},
            })
            out.extend((data or {}).get("data", {}).get("animes") or [])
        return out

    # ---------- нормализация ----------

    @staticmethod
    def map_anime(a: dict) -> dict:
        """Аниме Shikimori (REST или GraphQL) → плоский dict."""
        def _date(v):
            if isinstance(v, dict):
                return v.get("date")
            return v

        poster = a.get("poster") or {}
        return {
            "shikimori_id": a.get("id"),
            "mal_id": a.get("malId"),
            "name": a.get("name"),
            "russian": a.get("russian"),
            "english": a.get("english"),
            "japanese": a.get("japanese"),
            "synonyms": a.get("synonyms") or [],
            "kind": a.get("kind"),                    # tv | movie | ova | ...
            "score": a.get("score"),
            "status": a.get("status"),                # released | ongoing | anons
            "episodes": a.get("episodes"),
            "aired_on": _date(a.get("airedOn") or a.get("aired_on")),
            "released_on": _date(a.get("releasedOn") or a.get("released_on")),
            "season": a.get("season"),
            "description": plain_text(a.get("description")),
            "poster": poster.get("mainUrl") if isinstance(poster, dict) else poster,
            "genres": [g.get("russian") or g.get("name") for g in (a.get("genres") or [])],
        }
