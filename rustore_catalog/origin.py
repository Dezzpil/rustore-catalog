"""Защита записи: запрос должен прийти со страницы этого приложения и быть JSON.

Форма с чужим Origin отправляется без предзапроса, поэтому один лишь JSON-тип тела
не защищает от подделки; проверяются оба условия.
"""

from urllib.parse import urlsplit

from fastapi import HTTPException, Request


def same_origin(request: Request) -> None:
    if request.method != "POST":
        return
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, "Запись разрешена только со страницы этого приложения")
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(415, "Ожидается application/json")
