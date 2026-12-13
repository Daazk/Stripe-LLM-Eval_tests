from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    # None = начать новый диалог. Диалог должен принадлежать текущему пользователю.
    conversation_id: int | None = None
    # Необязательный id запроса от браузера. Повтор с тем же id (двойная отправка, повтор после обрыва связи)
    # не запускает ход заново: сервер отдаёт уже готовый ответ. Расходы и история не удваиваются.
    request_id: UUID | None = None


class ChatAction(BaseModel):
    """Кнопка под ответом. Формируется кодом инструмента, а не текстом модели."""

    type: Literal["buy"]
    product_id: int
    product_name: str
    quantity: int
    total: str


class ChatOut(BaseModel):
    conversation_id: int
    reply: str
    actions: list[ChatAction] = []
    # id трейса в LangSmith для оценки 👍/👎. None, если трассировка выключена.
    run_id: UUID | None = None


class FeedbackIn(BaseModel):
    run_id: UUID
    score: Literal[0, 1]
    comment: str | None = Field(default=None, max_length=500)


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str


class ChatHistoryOut(BaseModel):
    """Последний диалог пользователя в виде, пригодном для показа (без служебных блоков)."""

    conversation_id: int | None = None
    messages: list[HistoryMessage] = []
    # Диалог упёрся в лимит: показываем его, но продолжать нужно в новом
    full: bool = False
