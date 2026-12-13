from pydantic import BaseModel, ConfigDict


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str
    price_cents: int
    category: str = "Прочее"
    currency: str = ""


class ProductPage(BaseModel):
    """Одна страница каталога."""

    items: list[ProductOut]
    total: int  # сколько товаров подходит под фильтр всего
    page: int
    pages: int  # сколько всего страниц (не меньше 1)


class CategoryOut(BaseModel):
    name: str
    count: int
