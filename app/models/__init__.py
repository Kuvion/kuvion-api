"""Все SQLAlchemy-модели (импорт для регистрации в Base.metadata)."""
from app.models.core import CacheEntry  # noqa: F401
from app.models.users import Notification, RefreshToken, User, UserSettings  # noqa: F401
from app.models.catalog import (  # noqa: F401
    Country, Episode, ExternalId, Franchise, Genre, Person, Role, ScheduleSlot,
    Season, SimilarTitle, Title, TitleCountry, TitleGenre,
)
from app.models.players import PlayerSource, TitlePlayer, Translation, WatchProgress  # noqa: F401
from app.models.social import (  # noqa: F401
    Collection, CollectionItem, Comment, CommentLike, CommentReport, ListStatus,
    WatchHistory,
)
from app.models.manga import MangaChapter, MangaStatus, MangaTitle  # noqa: F401
