from auchan import estimate_line, pick_product
from main import check_password, hash_password, new_friend_code, normalize_unit, parse_model_json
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


def test_auchan_pick_and_estimate():
    products = [
        {"name": "Картофель фри замороженный, 700 г", "price": {"value": 199, "per": "item"}, "stock": {"not_available": False}, "code": "fries"},
        {"name": "Картофель белый, вес", "price": {"value": 43, "per": "weight_kg"}, "stock": {"not_available": False}, "code": "pot"},
        {"name": "Молоко 3,2%, 950 мл", "price": {"value": 100, "per": "item"}, "stock": {"not_available": False}, "package_display": "950 мл", "code": "milk"},
        {"name": "Огурец 1 шт", "price": {"value": 50, "per": "item"}, "stock": {"not_available": False}, "code": "cuc1"},
        {"name": "Огурцы, вес", "price": {"value": 300, "per": "weight_kg"}, "stock": {"not_available": False}, "code": "cuckg"},
        {"name": "Огурец среднеплодный, 1 шт", "price": {"value": 120, "per": "item"}, "stock": {"not_available": False}, "package_display": "1 кг", "code": "cucfake"},
        {"name": "Яйцо куриное С1, 10 шт", "price": {"value": 120, "per": "item"}, "stock": {"not_available": False}, "code": "eggs10"},
        {"name": "Яйца куриные С1, 30 шт", "price": {"value": 360, "per": "item"}, "stock": {"not_available": False}, "code": "eggs30"},
        {"name": "Каша овсяная с молоком, 45 г", "price": {"value": 24, "per": "item"}, "stock": {"not_available": False}, "code": "porridge"},
        {"name": "Яйцо шоколадное, 1 шт", "price": {"value": 35, "per": "item"}, "stock": {"not_available": False}, "code": "choco"},
    ]
    potato = pick_product("Картошка", products, 3, "кг")
    assert potato["code"] == "pot"
    assert pick_product("Морковь", [
        {"name": "Морковь по-корейски, 300 г", "price": {"value": 130, "per": "item"}, "stock": {"not_available": False}, "code": "korean"},
        {"name": "Морковь мытая, вес", "price": {"value": 70, "per": "weight_kg"}, "stock": {"not_available": False}, "code": "carrot"},
    ], 4, "шт")["code"] == "carrot"
    line = estimate_line(3, "кг", potato)
    assert line["line_total"] == 129
    milk = estimate_line(2, "л", products[2])
    assert milk["packs"] == 3
    assert milk["line_total"] == 300
    eggs = pick_product("Яйца", products, 1, "шт")
    assert eggs["code"] == "eggs10"
    milk_pick = pick_product("Молоко", products, 2, "л")
    assert milk_pick["code"] == "milk"
    cuc = pick_product("Огурцы", products, 2, "кг")
    assert cuc["code"] == "cuckg"


def test_password_and_friend_code():
    stored = hash_password("secret1")
    assert check_password("secret1", stored)
    assert not check_password("secret2", stored)
    code = new_friend_code()
    assert len(code) == 8
    assert code.isalnum()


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
    test_auchan_pick_and_estimate()
    test_password_and_friend_code()
    test_unknown_category_falls_back()
    test_garbage_rejected()
    print("ok")
