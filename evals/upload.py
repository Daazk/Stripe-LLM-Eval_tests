"""Загружает примеры из evals/examples.py в датасет LangSmith.

    docker compose exec api python -m evals.upload            # создать датасет
    docker compose exec api python -m evals.upload --replace  # пересоздать примеры в существующем

Источник правды: файл examples.py (его можно хранить в git и ревьюить). В LangSmith датасет хранит
версии, поэтому прошлые эксперименты остаются привязаны к той версии примеров, на которой запускались.
"""

import argparse

from langsmith import Client

from evals.examples import EXAMPLES

DATASET_NAME = "shop-chat-qa"


def to_example(item: dict) -> dict:
    reference = {k: v for k, v in item.items() if k not in ("message", "setup", "category")}
    inputs = {"message": item["message"]}
    if item.get("setup"):
        # Предыдущие реплики пользователя: раннер прогоняет их по очереди, и только потом задаёт message
        inputs["setup"] = item["setup"]
    return {"inputs": inputs, "outputs": reference, "metadata": {"category": item["category"]}}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--replace", action="store_true", help="заменить примеры в уже существующем датасете")
    args = parser.parse_args()

    client = Client()
    if client.has_dataset(dataset_name=DATASET_NAME):
        if not args.replace:
            raise SystemExit(f"Датасет «{DATASET_NAME}» уже есть. Добавьте --replace, чтобы заменить его примеры.")
        dataset = client.read_dataset(dataset_name=DATASET_NAME)
        old = [e.id for e in client.list_examples(dataset_id=dataset.id)]
        if old:
            client.delete_examples(example_ids=old)
    else:
        dataset = client.create_dataset(DATASET_NAME, description="Вопросы к чат-ассистенту магазина с проверяемыми ожиданиями")

    client.create_examples(dataset_id=dataset.id, examples=[to_example(x) for x in EXAMPLES])
    print(f"Датасет «{DATASET_NAME}»: загружено примеров {len(EXAMPLES)}")


if __name__ == "__main__":
    main()
