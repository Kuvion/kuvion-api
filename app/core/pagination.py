"""Пагинация и стандартные параметры списка."""


class Page:
    def __init__(self, page: int = 1, limit: int = 24):
        self.page = max(1, page)
        self.limit = min(60, max(1, limit))
        self.offset = (self.page - 1) * self.limit

    def meta(self, total: int) -> dict:
        pages = (total + self.limit - 1) // self.limit if total else 0
        return {"page": self.page, "limit": self.limit, "total": total, "pages": pages}
