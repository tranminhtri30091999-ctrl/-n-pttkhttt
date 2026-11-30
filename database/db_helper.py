import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "database.db")
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")
SEED_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seed_data.sql")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _migrate(conn):
    """Áp dụng thay đổi schema cho database đã tồn tại (idempotent)."""
    user_cols = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "is_active" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")

    order_cols = {row[1] for row in conn.execute("PRAGMA table_info(orders)")}
    if "approved_at" not in order_cols:
        conn.execute("ALTER TABLE orders ADD COLUMN approved_at TEXT")
    for column in ("receiver_name", "receiver_phone", "receiver_address"):
        if column not in order_cols:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {column} TEXT")

    product_cols = {row[1] for row in conn.execute("PRAGMA table_info(products)")}
    if "image_url" not in product_cols:
        conn.execute("ALTER TABLE products ADD COLUMN image_url TEXT DEFAULT ''")

    # Chuyển đường dẫn ảnh minh họa .svg cũ (đã thay thế) sang ảnh thật .jpg nếu tệp .jpg tồn tại.
    svg_rows = conn.execute(
        "SELECT id, image_url FROM products WHERE image_url LIKE '/static/images/products/%.svg'"
    ).fetchall()
    for row in svg_rows:
        old_url = row[1]
        new_url = old_url[:-4] + ".jpg"
        old_fs = os.path.join(BASE_DIR, old_url.lstrip("/").replace("/", os.sep))
        new_fs = os.path.join(BASE_DIR, new_url.lstrip("/").replace("/", os.sep))
        if not os.path.exists(old_fs) and os.path.exists(new_fs):
            conn.execute("UPDATE products SET image_url = ? WHERE id = ?", (new_url, row[0]))

    # Hóa đơn đi theo đơn đã duyệt: bù cho các đơn duyệt chưa phát hành hóa đơn.
    conn.execute(
        """
        INSERT OR IGNORE INTO invoices (order_id, issued_at)
        SELECT o.id, COALESCE(o.approved_at, datetime('now', 'localtime'))
          FROM orders o
         WHERE o.status = 'approved'
           AND NOT EXISTS (SELECT 1 FROM invoices i WHERE i.order_id = o.id)
        """
    )


def init_db():
    conn = get_db()
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    _migrate(conn)

    user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if user_count == 0:
        from werkzeug.security import generate_password_hash

        seed_users = [
            ("admin", "admin123", "admin"),
            ("staff", "staff123", "staff"),
            ("customer", "customer123", "customer"),
        ]
        conn.executemany(
            "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
            [(u, generate_password_hash(p), r) for u, p, r in seed_users],
        )

    product_count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    if product_count == 0 and os.path.exists(SEED_PATH):
        with open(SEED_PATH, "r", encoding="utf-8") as f:
            conn.executescript(f.read())

    conn.commit()
    conn.close()
