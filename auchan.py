import asyncio
import math
import os
import re

import httpx

SEARCH_URL = "https://www.auchan.ru/v1/search"
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
    "Content-Type": "application/json",
    "Origin": "https://www.auchan.ru",
    "Referer": "https://www.auchan.ru/",
}
PACK_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(кг|г|л|мл|шт)\b", re.I)
SKIP_RE = re.compile(
    r"фри|чипс|пюре|корм для собак|шампун|мыло|шоколад|нектар|каша|инсектицид|"
    r"корейск|кислот|декоратив|маринов|солен|колечк|соломк|резан|вешенк",
    re.I,
)
SEARCH_AS = {
    "картошка": "картофель",
    "помидоры": "помидоры",
    "овощная смесь": "овощи замороженные",
    "овощное трио": "овощи замороженные",
    "газировка": "газированная вода",
    "газ вода": "газированная вода",
    "ширатаки": "ширатаки",
    "рататуй": "рататуй",
}


def search_query(query: str) -> str:
    n = _norm(query)
    if n in SEARCH_AS:
        return SEARCH_AS[n]
    first = n.split()[0] if n else ""
    return SEARCH_AS.get(first, query)
COUNT_UNITS = {"шт", "уп", "пач", "бут", "бан", "брик", "десяток"}


def merchant_id() -> int:
    raw = os.environ.get("AUCHAN_MERCHANT_ID", "3").strip()
    return int(raw) if raw.isdigit() else 3


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").lower().replace("ё", "е")).strip()


def _products(payload: dict) -> list[dict]:
    out = []
    for block in payload.get("items") or []:
        out.extend(block.get("products") or [])
    return out


def _variants(word: str) -> set[str]:
    out = {word}
    if len(word) > 3 and word[-1] in "ыиая":
        out.add(word[:-1])
    if word == "картошка":
        out.update({"картофель", "картофел"})
    if word == "помидоры":
        out.update({"помидор", "томат", "томаты"})
    return out


def _first_word(name: str) -> str:
    parts = _norm(name).split()
    return parts[0] if parts else ""


def _word_matches(word: str, variants: set[str]) -> bool:
    endings = ("", "а", "я", "о", "е", "ы", "и", "у", "ю", "ь", "ой", "ый", "ий", "ая", "ое", "ые", "ие")
    return any(word == v or any(word == v + end for end in endings) for v in variants)


def _has_variant_word(name: str, variants: set[str]) -> bool:
    words = _norm(name).replace(",", " ").split()
    return any(_word_matches(word, variants) for word in words)


def pick_product(query: str, products: list[dict], quantity: float = 1, unit: str = "шт") -> dict | None:
    q = _norm(query)
    words = [w for w in q.split() if len(w) > 2][:2]
    variants = set()
    for word in words:
        variants |= _variants(word)
    ranked = []
    for product in products:
        name = product.get("name") or ""
        n = _norm(name)
        price = ((product.get("price") or {}).get("value"))
        stock = product.get("stock") or {}
        if not price or stock.get("not_available"):
            continue
        if SKIP_RE.search(n) and not SKIP_RE.search(q):
            continue
        if variants and not _has_variant_word(name, variants) and not any(v in n for v in variants):
            continue
        ranked.append(product)
    first = [p for p in ranked if _word_matches(_first_word(p.get("name") or ""), variants)]
    later = [p for p in ranked if _has_variant_word(p.get("name") or "", variants)]
    chosen = first or later or ranked
    need = _need(quantity, unit)
    if need and need[1] == "кг":
        weighed = [
            p for p in chosen
            if (p.get("price") or {}).get("per") in {"weight_kg", "weight_100g"}
        ]
        packed = [p for p in chosen if (parse_pack(p) or (None, None))[1] == "кг"]
        chosen = weighed or packed or chosen
    elif need and need[1] == "л":
        fit = [p for p in chosen if (parse_pack(p) or (None, None))[1] == "л"]
        chosen = fit or chosen
    if not chosen:
        return None
    return chosen[0]


def parse_pack(product: dict) -> tuple[float, str] | None:
    text = f"{product.get('package_display') or ''} {product.get('name') or ''}"
    match = PACK_RE.search(text.replace(",", "."))
    if not match:
        return None
    amount = float(match.group(1).replace(",", "."))
    unit = match.group(2).lower()
    if unit == "г":
        return amount / 1000, "кг"
    if unit == "мл":
        return amount / 1000, "л"
    return amount, unit


def _need(quantity: float, unit: str) -> tuple[float, str] | None:
    unit = (unit or "шт").strip().lower()
    if unit in {"кг", "г"}:
        return (quantity / 1000 if unit == "г" else quantity), "кг"
    if unit in {"л", "мл"}:
        return (quantity / 1000 if unit == "мл" else quantity), "л"
    if unit == "десяток":
        return quantity * 10, "шт"
    if unit in COUNT_UNITS:
        return quantity, "шт"
    return None


def estimate_line(quantity: float, unit: str, product: dict) -> dict:
    price = float((product.get("price") or {}).get("value") or 0)
    per = (product.get("price") or {}).get("per") or "item"
    need = _need(quantity, unit)
    pack = parse_pack(product)
    packs = 1.0
    note = ""
    if per == "weight_kg":
        if need and need[1] == "кг":
            kg = need[0]
        elif need and need[1] == "шт":
            kg = max(0.2, quantity * 0.2)
        else:
            kg = 1.0
        total = price * kg
        note = f"{price:.2f} ₽/кг"
    elif per == "weight_100g":
        kg = need[0] if need and need[1] == "кг" else 0.1
        total = price * kg * 10
        note = f"{price:.2f} ₽/100 г"
    else:
        if need and pack and need[1] == pack[1] and pack[0] > 0:
            packs = max(1.0, math.ceil(need[0] / pack[0] - 1e-9))
        elif need and need[1] == "шт":
            packs = max(1.0, need[0] if unit != "десяток" else quantity)
            if pack and pack[1] == "шт" and pack[0] > 0 and unit == "шт":
                packs = max(1.0, math.ceil(need[0] / pack[0] - 1e-9))
        total = price * packs
        note = f"{price:.2f} ₽"
    return {
        "auchan_name": product.get("name"),
        "auchan_url": f"https://www.auchan.ru/product/{product.get('code')}/" if product.get("code") else None,
        "unit_price": price,
        "price_per": per,
        "packs": packs,
        "line_total": round(total, 2),
        "price_note": note,
    }


async def search_product(
    client: httpx.AsyncClient, query: str, quantity: float = 1, unit: str = "шт"
) -> dict | None:
    resp = await client.post(
        SEARCH_URL,
        headers=HEADERS,
        json={
            "query": search_query(query),
            "merchantId": merchant_id(),
        },
    )
    resp.raise_for_status()
    return pick_product(query, _products(resp.json()), quantity, unit)


async def price_items(items: list[dict]) -> dict:
    timeout = httpx.Timeout(20.0)
    limits = httpx.Limits(max_connections=6)
    sem = asyncio.Semaphore(5)

    async with httpx.AsyncClient(timeout=timeout, limits=limits) as client:
        async def one(item: dict) -> dict:
            query = item.get("original_name") or item.get("name") or ""
            row = {
                "id": item["id"],
                "query": query,
                "auchan_name": None,
                "auchan_url": None,
                "unit_price": None,
                "line_total": None,
                "price_note": "не найдено",
            }
            async with sem:
                try:
                    product = await search_product(
                        client, query, float(item["quantity"]), item.get("unit") or "шт"
                    )
                    fallback = item.get("name") or ""
                    if not product and fallback and fallback != query:
                        product = await search_product(
                            client, fallback, float(item["quantity"]), item.get("unit") or "шт"
                        )
                except httpx.HTTPError:
                    row["price_note"] = "Ашан недоступен"
                    return row
            if product:
                row.update(estimate_line(float(item["quantity"]), item.get("unit") or "шт", product))
            return row

        results = await asyncio.gather(*[one(item) for item in items])
    found = sum(1 for row in results if row["line_total"] is not None)
    total = sum(row["line_total"] or 0 for row in results)
    return {
        "items": results,
        "found": found,
        "missing": len(items) - found,
        "cart_total": round(total, 2),
        "merchant_id": merchant_id(),
    }
