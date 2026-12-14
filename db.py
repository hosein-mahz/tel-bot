"""SQLite access for products, orders, and conversation history."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(__file__).with_name("commerce.db")


@contextmanager
def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    """Create the database tables; load demo rows separately with seed.sql."""
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with _connect() as conn:
        conn.executescript(schema)


def make_bootstrap():
    """Create tables and idempotently load the bundled sample products."""
    init_db()
    seed = Path(__file__).with_name("seed.sql").read_text(encoding="utf-8")
    with _connect() as conn:
        conn.executescript(seed)
        count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    print(f"Product count after bootstrap: {count}")
    return count


def search_products(query: str) -> list[dict]:
    terms = (query or "").split()
    with _connect() as conn:
        if not terms:
            rows = conn.execute(
                "SELECT id, name, price, stock FROM products ORDER BY id LIMIT 20"
            ).fetchall()
        else:
            clauses = " OR ".join("name LIKE ? OR description LIKE ?" for _ in terms)
            params = [pattern for term in terms for pattern in (f"%{term}%", f"%{term}%")]
            rows = conn.execute(
                f"SELECT id, name, price, stock FROM products WHERE {clauses} "
                "ORDER BY id LIMIT 20", params
            ).fetchall()
        return [dict(row) for row in rows]


def add_product_from_channel(
    name: str, price: int, stock: int, description: str, photo_url: str | None
) -> int:
    """Save a product published to the Telegram channel and return its ID."""
    with _connect() as conn:
        cursor = conn.execute(
            "INSERT INTO products (name, price, stock, description, photo_url) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, int(price), int(stock), description, photo_url or ""),
        )
        conn.commit()
        return int(cursor.lastrowid)


def get_product(product_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        return dict(row) if row else None


def create_order(user_id, product_id, qty, customer_name, phone, address) -> dict:
    """Reserve available stock and create an order atomically."""
    qty = int(qty)
    product_id = int(product_id)
    if qty <= 0:
        raise ValueError("تعداد باید بیشتر از صفر باشد.")
    if any(not value or not str(value).strip() for value in (customer_name, phone, address)):
        raise ValueError("نام، شماره تلفن و نشانی الزامی است.")
    with _connect() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            product = conn.execute(
                "SELECT price, stock FROM products WHERE id = ?", (product_id,)
            ).fetchone()
            if product is None:
                raise ValueError("محصول پیدا نشد.")
            if product["stock"] < qty:
                raise ValueError("موجودی محصول برای این تعداد کافی نیست.")
            conn.execute("UPDATE products SET stock = stock - ? WHERE id = ?", (qty, product_id))
            cursor = conn.execute(
                "INSERT INTO orders (user_id, product_id, qty, customer_name, phone, address) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (str(user_id), product_id, qty, customer_name, phone, address),
            )
            result = {"order_id": cursor.lastrowid, "total": int(product["price"]) * qty}
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise


def log_message(user_id, role: str, content: str):
    with _connect() as conn:
        conn.execute(
            "INSERT INTO messages (user_id, role, content) VALUES (?, ?, ?)",
            (str(user_id), role, content),
        )


def get_history(user_id, limit: int = 16) -> list[dict]:
    """Return recent customer/assistant messages in chronological order."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE user_id = ? "
            "ORDER BY id DESC LIMIT ?", (str(user_id), limit)
        ).fetchall()
        return [dict(row) for row in reversed(rows)]
