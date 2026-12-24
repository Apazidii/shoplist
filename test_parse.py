from main import normalize_unit, parse_model_json
from products import canonical_name


def test_valid_json():
    items = parse_model_json(
        '[{"name": "молоко", "quantity": 2, "unit": "л", "category": "Молочные продукты"}, {"name": "хлеб", "quantity": 1, "unit": ""}]'
    )
    assert items[0]["name"] == "Молоко"
    assert items[0]["original_name"] == "молоко"
    assert items[0]["quantity"] == 2
    assert items[0]["category"] == "Молочные продукты"
    assert items[1]["name"] == "Хлеб"
    assert items[1]["unit"] == "шт"
    assert items[1]["category"] == "Прочее"


def test_fenced_json_and_default_qty():
    items = parse_model_json('```json\n[{"name": "яйца", "unit": "десяток"}]\n```')
    assert items[0]["quantity"] == 1
    assert items[0]["unit"] == "десяток"
    assert items[0]["category"] == "Прочее"


def test_unit_aliases_and_default():
    items = parse_model_json(
        '[{"name": "сыр", "unit": "упаковка"}, {"name": "картошка", "unit": "килограм"}, {"name": "хлеб"}]'
    )
    assert items[0]["unit"] == "уп"
    assert items[1]["unit"] == "кг"
    assert items[2]["unit"] == "шт"
    assert normalize_unit("") == "шт"
    assert normalize_unit("банка") == "бан"
    assert normalize_unit("баночка") == "бан"


def test_product_aliases_and_typos():
    assert canonical_name("малако") == "Молоко"
    assert canonical_name("молоко до 1,5% безлактозное") == "Молоко"
    assert canonical_name("картофель") == "Картошка"
    assert canonical_name("лук репчатый") == "Лук"
    assert canonical_name("огурци") == "Огурцы"
    assert canonical_name("памидоры") == "Помидоры"
    assert canonical_name("vjkjrj") == "Молоко"
    assert canonical_name("сыр творожный Sveza легкий") == "Творожный сыр"
    assert canonical_name("редкий товар xyz") == "Редкий товар xyz"


def test_unknown_category_falls_back():
    items = parse_model_json('[{"name": "соль", "category": "Космос"}]')
    assert items[0]["category"] == "Прочее"


def test_garbage_rejected():
    for raw in ("не json", "{}", "[]", '[{"quantity": 1}]', '[{"name": "соль", "quantity": 0}]'):
        try:
            parse_model_json(raw)
        except ValueError:
            continue
        raise AssertionError(f"должно отклонить: {raw!r}")


if __name__ == "__main__":
    test_valid_json()
    test_fenced_json_and_default_qty()
    test_unit_aliases_and_default()
    test_product_aliases_and_typos()
    test_unknown_category_falls_back()
    test_garbage_rejected()
    print("ok")
