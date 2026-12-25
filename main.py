import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

import httpx
import psycopg
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from auchan import price_items
from products import canonical_name

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "static" / "index.html"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
CATEGORIES = [
    "Овощи и фрукты",
    "Молочные продукты",
    "Мясо и рыба",
    "Хлеб и выпечка",
    "Бакалея",
    "Заморозка",
    "Напитки",
    "Сладости",
    "Бытовая химия",
    "Прочее",
]
CATEGORY_SET = set(CATEGORIES)
SESSION_COOKIE = "shoplist_session"
PBKDF2_ROUNDS = 200_000
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
VISIBLE_LISTS = """
    owner_id = %s
    OR owner_id IN (SELECT friend_id FROM friendships WHERE user_id = %s)
"""

@asynccontextmanager
async def lifespan(_app: FastAPI):
    wait_db()
    init_db()
    migrate_sqlite()
    yield


app = FastAPI(lifespan=lifespan)


def load_dotenv(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_dotenv()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
SQLITE_PATH = Path(os.environ.get("SHOPLIST_DB") or (ROOT / "shoplist.db"))


def wait_db() -> None:
    if not DATABASE_URL:
        raise RuntimeError("Не задан DATABASE_URL")
    last_error = None
    for _ in range(30):
        try:
            with psycopg.connect(DATABASE_URL) as conn:
                conn.execute("SELECT 1")
            return
        except psycopg.Error as exc:
            last_error = exc
            time.sleep(1)
    raise RuntimeError("Postgres недоступен") from last_error


@contextmanager
def db():
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        yield conn


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS
    )
    return f"{salt}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
        got = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), digest)


def new_friend_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))


def normalize_email(value: str) -> str:
    return value.strip().lower()


def init_db() -> None:
    with db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                friend_code TEXT NOT NULL UNIQUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS friendships (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                friend_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                PRIMARY KEY (user_id, friend_id),
                CHECK (user_id <> friend_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lists (
                id SERIAL PRIMARY KEY,
                title TEXT NOT NULL,
                source_text TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "ALTER TABLE lists ADD COLUMN IF NOT EXISTS owner_id INTEGER REFERENCES users(id) ON DELETE CASCADE"
        )
        first = conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()
        if first:
            conn.execute(
                "UPDATE lists SET owner_id = %s WHERE owner_id IS NULL",
                (first["id"],),
            )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS items (
                id SERIAL PRIMARY KEY,
                list_id INTEGER NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                quantity DOUBLE PRECISION NOT NULL,
                unit TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'Прочее',
                checked INTEGER NOT NULL DEFAULT 0,
                original_name TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            "ALTER TABLE items ADD COLUMN IF NOT EXISTS original_name TEXT NOT NULL DEFAULT ''"
        )
        conn.execute("UPDATE items SET original_name = name WHERE original_name = ''")
        for row in conn.execute("SELECT id, original_name FROM items").fetchall():
            conn.execute(
                "UPDATE items SET name = %s WHERE id = %s",
                (canonical_name(row["original_name"]), row["id"]),
            )


def migrate_sqlite() -> None:
    if not SQLITE_PATH.exists():
        return
    with db() as conn:
        if conn.execute("SELECT COUNT(*) AS n FROM lists").fetchone()["n"]:
            return
    src = sqlite3.connect(SQLITE_PATH)
    src.row_factory = sqlite3.Row
    try:
        lists = src.execute(
            "SELECT id, title, source_text, created_at FROM lists"
        ).fetchall()
        items = src.execute(
            """
            SELECT id, list_id, name, quantity, unit, category, checked
            FROM items WHERE list_id IS NOT NULL
            """
        ).fetchall()
    except sqlite3.Error:
        return
    finally:
        src.close()
    if not lists:
        return
    with db() as conn:
        conn.executemany(
            """
            INSERT INTO lists (id, title, source_text, created_at)
            VALUES (%s, %s, %s, %s)
            """,
            [(r["id"], r["title"], r["source_text"], r["created_at"]) for r in lists],
        )
        if items:
            conn.executemany(
                """
                INSERT INTO items (id, list_id, name, original_name, quantity, unit, category, checked)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        r["id"],
                        r["list_id"],
                        canonical_name(r["name"]),
                        r["name"],
                        r["quantity"],
                        r["unit"],
                        r["category"] if "category" in r.keys() else "Прочее",
                        r["checked"],
                    )
                    for r in items
                ],
            )
        conn.execute(
            "SELECT setval(pg_get_serial_sequence('lists', 'id'), COALESCE((SELECT MAX(id) FROM lists), 1))"
        )
        conn.execute(
            "SELECT setval(pg_get_serial_sequence('items', 'id'), COALESCE((SELECT MAX(id) FROM items), 1))"
        )


class RegisterIn(BaseModel):
    email: str = Field(min_length=3)
    name: str = Field(min_length=1)
    password: str = Field(min_length=6)


class LoginIn(BaseModel):
    email: str = Field(min_length=3)
    password: str = Field(min_length=1)


class FriendIn(BaseModel):
    code: str = Field(min_length=1)


class ListIn(BaseModel):
    title: str = Field(min_length=1)
    text: str = ""


class ListPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1)
    text: str | None = None


class ItemPatch(BaseModel):
    checked: bool | None = None
    name: str | None = Field(default=None, min_length=1)
    quantity: float | None = Field(default=None, gt=0)
    unit: str | None = None
    category: str | None = None


def normalize_category(value: str | None) -> str:
    name = (value or "").strip()
    for cat in CATEGORIES:
        if cat.lower() == name.lower():
            return cat
    return "Прочее"


UNIT_ALIASES = {
    "шт": "шт",
    "штука": "шт",
    "штуки": "шт",
    "штук": "шт",
    "pcs": "шт",
    "кг": "кг",
    "килограмм": "кг",
    "килограмма": "кг",
    "килограммов": "кг",
    "килограм": "кг",
    "kg": "кг",
    "г": "г",
    "гр": "г",
    "грамм": "г",
    "грамма": "г",
    "граммов": "г",
    "g": "г",
    "л": "л",
    "литр": "л",
    "литра": "л",
    "литров": "л",
    "l": "л",
    "мл": "мл",
    "миллилитр": "мл",
    "миллилитра": "мл",
    "миллилитров": "мл",
    "уп": "уп",
    "упак": "уп",
    "упаковка": "уп",
    "упаковки": "уп",
    "упаковок": "уп",
    "пач": "пач",
    "пачка": "пач",
    "пачки": "пач",
    "пачек": "пач",
    "бут": "бут",
    "бутылка": "бут",
    "бутылки": "бут",
    "бутылок": "бут",
    "бан": "бан",
    "банка": "бан",
    "банки": "бан",
    "банок": "бан",
    "баночка": "бан",
    "баночки": "бан",
    "баночек": "бан",
    "брик": "брик",
    "брикет": "брик",
    "брикета": "брик",
    "брикетов": "брик",
}


def normalize_unit(value: str | None) -> str:
    raw = (value or "").strip().lower().rstrip(".")
    if not raw:
        return "шт"
    return UNIT_ALIASES.get(raw, (value or "").strip())


def row_to_item(row: dict) -> dict:
    return {
        "id": row["id"],
        "name": canonical_name(row["original_name"] or row["name"]),
        "original_name": row["original_name"] or row["name"],
        "quantity": row["quantity"],
        "unit": normalize_unit(row["unit"]),
        "category": row["category"],
        "checked": bool(row["checked"]),
    }


def user_from_request(conn, request: Request) -> dict:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        raise HTTPException(401, "Нужно войти")
    row = conn.execute(
        """
        SELECT u.id, u.email, u.name, u.friend_code
        FROM sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token = %s
        """,
        (token,),
    ).fetchone()
    if not row:
        raise HTTPException(401, "Нужно войти")
    return row


def set_session(response: Response, conn, user_id: int) -> None:
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO sessions (token, user_id) VALUES (%s, %s)",
        (token, user_id),
    )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 365,
        path="/",
    )


def user_payload(conn, user: dict) -> dict:
    friends = conn.execute(
        """
        SELECT u.id, u.name, u.email
        FROM friendships f
        JOIN users u ON u.id = f.friend_id
        WHERE f.user_id = %s
        ORDER BY u.name, u.id
        """,
        (user["id"],),
    ).fetchall()
    return {
        "id": user["id"],
        "email": user["email"],
        "name": user["name"],
        "friend_code": user["friend_code"],
        "friends": [
            {"id": r["id"], "name": r["name"], "email": r["email"]} for r in friends
        ],
    }


def unique_friend_code(conn) -> str:
    for _ in range(20):
        code = new_friend_code()
        if not conn.execute(
            "SELECT 1 FROM users WHERE friend_code = %s", (code,)
        ).fetchone():
            return code
    raise HTTPException(500, "Не удалось выдать код дружбы")


def get_list_or_404(conn, list_id: int, user_id: int) -> dict:
    row = conn.execute(
        f"""
        SELECT id, title, source_text, created_at, owner_id
        FROM lists
        WHERE id = %s AND ({VISIBLE_LISTS})
        """,
        (list_id, user_id, user_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Список не найден")
    return row


def list_items(conn, list_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, name, original_name, quantity, unit, category, checked
        FROM items WHERE list_id = %s ORDER BY id
        """,
        (list_id,),
    ).fetchall()
    items = [row_to_item(r) for r in rows]
    order = {name: i for i, name in enumerate(CATEGORIES)}
    items.sort(key=lambda it: (order.get(it["category"], 99), it["id"]))
    return items


def list_payload(conn, list_id: int, user_id: int) -> dict:
    row = get_list_or_404(conn, list_id, user_id)
    return {
        "id": row["id"],
        "title": row["title"],
        "source_text": row["source_text"],
        "created_at": row["created_at"],
        "items": list_items(conn, list_id),
    }


def replace_items(conn, list_id: int, items: list[dict]) -> None:
    conn.execute("DELETE FROM items WHERE list_id = %s", (list_id,))
    conn.cursor().executemany(
        """
        INSERT INTO items (list_id, name, original_name, quantity, unit, category, checked)
        VALUES (%s, %s, %s, %s, %s, %s, 0)
        """,
        [
            (
                list_id,
                it["name"],
                it.get("original_name") or it["name"],
                it["quantity"],
                it["unit"],
                it["category"],
            )
            for it in items
        ],
    )


def parse_model_json(raw: str) -> list[dict]:
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("модель вернула не JSON") from exc
    if isinstance(data, dict) and "items" in data:
        data = data["items"]
    if not isinstance(data, list) or not data:
        raise ValueError("ожидался непустой список позиций")
    items = []
    for i, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise ValueError(f"позиция {i + 1} не объект")
        name = str(entry.get("name", "")).strip()
        if not name:
            raise ValueError(f"позиция {i + 1} без названия")
        quantity = entry.get("quantity", 1)
        try:
            quantity = float(quantity)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"позиция {i + 1}: плохое количество") from exc
        if quantity <= 0:
            raise ValueError(f"позиция {i + 1}: количество должно быть больше 0")
        unit = normalize_unit(entry.get("unit"))
        items.append(
            {
                "name": canonical_name(name),
                "original_name": name,
                "quantity": quantity,
                "unit": unit,
                "category": normalize_category(entry.get("category")),
            }
        )
    return items


PROMPT = (
    "Разбери список покупок. Верни только JSON-массив объектов:\n"
    '[{"name": "...", "quantity": 1, "unit": "...", "category": "..."}]\n'
    "Правила:\n"
    "- не добавляй позиции, которых нет в тексте\n"
    "- quantity — число; если количество не указано, ставь 1\n"
    "- unit — короткая единица: шт, кг, г, л, мл, уп, пач, бут, бан; если не указано, ставь шт\n"
    "- category — строго одно из: " + ", ".join(CATEGORIES) + "\n"
    "- без пояснений и без markdown\n"
    "Текст:\n"
)


async def ask_deepseek(text: str) -> str:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise HTTPException(500, "Не задан DEEPSEEK_API_KEY")
    payload = {
        "model": "deepseek-chat",
        "messages": [
            {
                "role": "system",
                "content": "Ты разбираешь списки покупок. Отвечай только JSON.",
            },
            {"role": "user", "content": PROMPT + text},
        ],
        "temperature": 0,
    }
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                DEEPSEEK_URL,
                headers={"Authorization": f"Bearer {key}"},
                json=payload,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Не удалось связаться с DeepSeek") from exc
    if resp.status_code >= 400:
        raise HTTPException(502, f"DeepSeek вернул ошибку {resp.status_code}")
    try:
        return resp.json()["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise HTTPException(502, "Непонятный ответ DeepSeek") from exc


async def parse_text(text: str) -> list[dict]:
    raw = await ask_deepseek(text.strip())
    try:
        return parse_model_json(raw)
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/")
def index():
    return FileResponse(INDEX)


@app.post("/api/register")
def register(body: RegisterIn, response: Response):
    email = normalize_email(body.email)
    name = body.name.strip()
    if not EMAIL_RE.match(email):
        raise HTTPException(400, "Некорректная почта")
    if not name:
        raise HTTPException(400, "Укажите имя")
    with db() as conn:
        if conn.execute("SELECT 1 FROM users WHERE email = %s", (email,)).fetchone():
            raise HTTPException(409, "Эта почта уже занята")
        user_id = conn.execute(
            """
            INSERT INTO users (email, name, password_hash, friend_code)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (email, name, hash_password(body.password), unique_friend_code(conn)),
        ).fetchone()["id"]
        conn.execute(
            "UPDATE lists SET owner_id = %s WHERE owner_id IS NULL",
            (user_id,),
        )
        set_session(response, conn, user_id)
        user = conn.execute(
            "SELECT id, email, name, friend_code FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
        return user_payload(conn, user)


@app.post("/api/login")
def login(body: LoginIn, response: Response):
    email = normalize_email(body.email)
    with db() as conn:
        user = conn.execute(
            "SELECT id, email, name, friend_code, password_hash FROM users WHERE email = %s",
            (email,),
        ).fetchone()
        if not user or not check_password(body.password, user["password_hash"]):
            raise HTTPException(401, "Неверная почта или пароль")
        set_session(response, conn, user["id"])
        return user_payload(conn, user)


@app.post("/api/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(SESSION_COOKIE, "")
    with db() as conn:
        if token:
            conn.execute("DELETE FROM sessions WHERE token = %s", (token,))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@app.get("/api/me")
def me(request: Request):
    with db() as conn:
        return user_payload(conn, user_from_request(conn, request))


@app.post("/api/friends")
def add_friend(body: FriendIn, request: Request):
    code = body.code.strip().upper().replace(" ", "")
    with db() as conn:
        user = user_from_request(conn, request)
        friend = conn.execute(
            "SELECT id, email, name, friend_code FROM users WHERE friend_code = %s",
            (code,),
        ).fetchone()
        if not friend:
            raise HTTPException(404, "Код дружбы не найден")
        if friend["id"] == user["id"]:
            raise HTTPException(400, "Это ваш собственный код")
        conn.execute(
            """
            INSERT INTO friendships (user_id, friend_id) VALUES (%s, %s)
            ON CONFLICT DO NOTHING
            """,
            (user["id"], friend["id"]),
        )
        conn.execute(
            """
            INSERT INTO friendships (user_id, friend_id) VALUES (%s, %s)
            ON CONFLICT DO NOTHING
            """,
            (friend["id"], user["id"]),
        )
        return user_payload(conn, user)


@app.get("/api/lists")
def get_lists(request: Request):
    with db() as conn:
        user = user_from_request(conn, request)
        rows = conn.execute(
            f"""
            SELECT l.id, l.title, l.created_at,
                   COUNT(i.id) AS item_count,
                   COALESCE(SUM(i.checked), 0) AS checked_count
            FROM lists l
            LEFT JOIN items i ON i.list_id = l.id
            WHERE {VISIBLE_LISTS.replace("owner_id", "l.owner_id")}
            GROUP BY l.id
            ORDER BY l.id DESC
            """,
            (user["id"], user["id"]),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "title": r["title"],
            "created_at": r["created_at"],
            "item_count": r["item_count"],
            "checked_count": r["checked_count"],
        }
        for r in rows
    ]


@app.post("/api/lists")
async def create_list(body: ListIn, request: Request):
    with db() as conn:
        user_from_request(conn, request)
    items = await parse_text(body.text) if body.text.strip() else []
    with db() as conn:
        user = user_from_request(conn, request)
        list_id = conn.execute(
            "INSERT INTO lists (title, source_text, owner_id) VALUES (%s, %s, %s) RETURNING id",
            (body.title.strip(), body.text.strip(), user["id"]),
        ).fetchone()["id"]
        if items:
            replace_items(conn, list_id, items)
        return list_payload(conn, list_id, user["id"])


@app.get("/api/lists/{list_id}")
def get_list(list_id: int, request: Request):
    with db() as conn:
        user = user_from_request(conn, request)
        return list_payload(conn, list_id, user["id"])


@app.post("/api/lists/{list_id}/auchan")
async def auchan_prices(list_id: int, request: Request):
    with db() as conn:
        user = user_from_request(conn, request)
        payload = list_payload(conn, list_id, user["id"])
    return await price_items(payload["items"])


@app.patch("/api/lists/{list_id}")
async def patch_list(list_id: int, body: ListPatch, request: Request):
    with db() as conn:
        user = user_from_request(conn, request)
        get_list_or_404(conn, list_id, user["id"])
    items = None
    if body.text is not None and body.text.strip():
        items = await parse_text(body.text)
    with db() as conn:
        user = user_from_request(conn, request)
        get_list_or_404(conn, list_id, user["id"])
        if body.title is not None:
            conn.execute(
                "UPDATE lists SET title = %s WHERE id = %s",
                (body.title.strip(), list_id),
            )
        if body.text is not None:
            conn.execute(
                "UPDATE lists SET source_text = %s WHERE id = %s",
                (body.text.strip(), list_id),
            )
            if items is None:
                conn.execute("DELETE FROM items WHERE list_id = %s", (list_id,))
            else:
                replace_items(conn, list_id, items)
        return list_payload(conn, list_id, user["id"])


@app.delete("/api/lists/{list_id}")
def delete_list(list_id: int, request: Request):
    with db() as conn:
        user = user_from_request(conn, request)
        get_list_or_404(conn, list_id, user["id"])
        conn.execute("DELETE FROM items WHERE list_id = %s", (list_id,))
        conn.execute("DELETE FROM lists WHERE id = %s", (list_id,))
    return {"ok": True}


@app.patch("/api/lists/{list_id}/items/{item_id}")
def patch_item(list_id: int, item_id: int, body: ItemPatch, request: Request):
    fields = []
    values: list = []
    if body.checked is not None:
        fields.append("checked = %s")
        values.append(int(body.checked))
    if body.name is not None:
        typed = body.name.strip()
        fields.append("original_name = %s")
        values.append(typed)
        fields.append("name = %s")
        values.append(canonical_name(typed))
    if body.quantity is not None:
        fields.append("quantity = %s")
        values.append(body.quantity)
    if body.unit is not None:
        fields.append("unit = %s")
        values.append(normalize_unit(body.unit))
    if body.category is not None:
        fields.append("category = %s")
        values.append(normalize_category(body.category))
    if not fields:
        raise HTTPException(400, "Нечего обновлять")
    with db() as conn:
        user = user_from_request(conn, request)
        get_list_or_404(conn, list_id, user["id"])
        values.extend([item_id, list_id])
        cur = conn.execute(
            f"UPDATE items SET {', '.join(fields)} WHERE id = %s AND list_id = %s",
            values,
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "Позиция не найдена")
        return list_payload(conn, list_id, user["id"])


@app.delete("/api/lists/{list_id}/items/{item_id}")
def delete_item(list_id: int, item_id: int, request: Request):
    with db() as conn:
        user = user_from_request(conn, request)
        get_list_or_404(conn, list_id, user["id"])
        cur = conn.execute(
            "DELETE FROM items WHERE id = %s AND list_id = %s",
            (item_id, list_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "Позиция не найдена")
        return list_payload(conn, list_id, user["id"])
