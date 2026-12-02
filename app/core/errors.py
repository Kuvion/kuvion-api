"""Единый формат ошибок API: {"error": {"code": ..., "message": ...}}."""
from fastapi import Request
from fastapi.responses import JSONResponse

ERROR_DOCUMENTATION = "https://github.com/Kuvion/kuvion-api"


class ApiError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, details: dict | None = None):
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}
        super().__init__(message)


def error_response(code: str, message: str, status: int = 400, details: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, **({"details": details} if details else {})}},
    )


async def api_error_handler(_req: Request, exc: ApiError) -> JSONResponse:
    return error_response(exc.code, exc.message, exc.status, exc.details)


async def unhandled_error_handler(_req: Request, exc: Exception) -> JSONResponse:
    return error_response("internal_error", "Внутренняя ошибка сервера", 500)


async def not_found_handler(_req: Request, _exc: Exception) -> JSONResponse:
    return error_response("not_found", "Не найдено", 404)


async def validation_handler(_req: Request, exc: Exception) -> JSONResponse:
    try:
        details = {"fields": [f"{e.get('loc', [])[-1]}: {e.get('msg', '')}" for e in exc.errors()]}
    except Exception:
        details = {}
    return error_response("validation_error", "Неверные параметры запроса", 422, details)
