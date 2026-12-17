"""Модульная система: «ядро + расширения».

Модуль — пакет/файл в app/modules/ с функцией:
    def register(router: APIRouter) -> None   # подключает свои под-роутеры

Список активных модулей задаётся переменной MODULES в .env.
Убери модуль из списка — приложение стартует без него (расширение отключено).
"""

MODULE_REGISTRY: dict[str, str] = {
    # имя: путь импорта
    "auth": "app.modules.auth",
    "users": "app.modules.users",
    "catalog": "app.modules.catalog",
    "players": "app.modules.players",
    "spaces": "app.modules.spaces",
    "mylist": "app.modules.mylist",
    "history": "app.modules.history",
    "comments": "app.modules.comments",
    "collections": "app.modules.collections",
    "manga": "app.modules.manga",
    "plus": "app.modules.plus",
    "admin": "app.modules.admin",
}


def load_modules(names: list[str]):
    """Импортирует модули по списку имён, возвращает [(name, module)]."""
    import importlib

    loaded = []
    for name in names:
        path = MODULE_REGISTRY.get(name)
        if not path:
            raise RuntimeError(f"Неизвестный модуль: {name}")
        loaded.append((name, importlib.import_module(path)))
    return loaded
