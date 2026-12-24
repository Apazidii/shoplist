from main import normalize_unit, parse_model_json


def test_valid_json():
    items = parse_model_json(
        '[{"name": "молоко", "quantity": 2, "unit": "л", "category": "Молочные продукты"}, {"name": "хлеб", "quantity": 1, "unit": ""}]'
    )
    assert items[0]["name"] == "молоко"
    assert items[0]["quantity"] == 2
    assert items[0]["category"] == "Молочные продукты"
    assert items[1]["name"] == "хлеб"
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
    test_unknown_category_falls_back()
    test_garbage_rejected()
    print("ok")
