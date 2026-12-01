"""Hạ tầng dữ liệu riêng của TV5 (hóa đơn & báo cáo).

Mọi đối tượng CSDL do TV5 bổ sung (bảng nhật ký trạng thái đơn, trigger bảo vệ
hóa đơn) nằm trong file này và được tạo idempotent khi ứng dụng nhận request
đầu tiên (xem ``report.routes``). Nhờ vậy TV5 không phải sửa mã nguồn của
TV1-TV4, kể cả ``database/schema.sql`` và ``orders`` / ``order_items``.

Các đối tượng tạo ra:
  * tv5_order_status_log   : thời điểm + người duyệt / hủy của từng đơn
  * tv5_log_order_status   : trigger ghi nhật ký khi đơn đổi sang approved/cancelled
  * tv5_invoice_no_delete  : cấm xóa hóa đơn (chỉ được hủy)
  * tv5_invoice_immutable  : cấm sửa snapshot, ngày phát hành, mở lại hóa đơn đã hủy
  * tv5_invoice_items_*    : cấm sửa/xóa dòng hàng đã chốt; cấm thêm dòng vào
                             hóa đơn đã hủy
"""

import os
import sqlite3
import threading

from database import db_helper

_READY = set()  # các đường dẫn CSDL đã tạo xong đối tượng TV5
_LOCK = threading.Lock()

DDL = """
CREATE TABLE IF NOT EXISTS tv5_order_status_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('approved', 'cancelled')),
    from_status TEXT,
    actor_username TEXT NOT NULL DEFAULT 'system',
    created_at TEXT,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tv5_order_log
    ON tv5_order_status_log(order_id, event_type, id);

CREATE TRIGGER IF NOT EXISTS tv5_log_order_status
AFTER UPDATE OF status ON orders
WHEN NEW.status IN ('approved', 'cancelled') AND OLD.status IS NOT NEW.status
BEGIN
  INSERT INTO tv5_order_status_log(order_id, event_type, from_status, created_at)
  VALUES (NEW.id, NEW.status, OLD.status, datetime('now', 'localtime'));
END;

CREATE TRIGGER IF NOT EXISTS tv5_invoice_no_delete
BEFORE DELETE ON invoices
BEGIN
  SELECT RAISE(ABORT, 'Hóa đơn không được xóa; chỉ được hủy');
END;

CREATE TRIGGER IF NOT EXISTS tv5_invoice_immutable
BEFORE UPDATE ON invoices
WHEN NEW.order_id IS NOT OLD.order_id
  OR NEW.issued_at IS NOT OLD.issued_at
  OR (OLD.total_snapshot IS NOT NULL AND NEW.total_snapshot IS NOT OLD.total_snapshot)
  OR (OLD.customer_name_snapshot IS NOT NULL
      AND NEW.customer_name_snapshot IS NOT OLD.customer_name_snapshot)
  OR (OLD.receiver_name_snapshot IS NOT NULL
      AND NEW.receiver_name_snapshot IS NOT OLD.receiver_name_snapshot)
  OR (OLD.receiver_phone_snapshot IS NOT NULL
      AND NEW.receiver_phone_snapshot IS NOT OLD.receiver_phone_snapshot)
  OR (OLD.receiver_address_snapshot IS NOT NULL
      AND NEW.receiver_address_snapshot IS NOT OLD.receiver_address_snapshot)
  OR (OLD.status = 'voided' AND NEW.status <> 'voided')
  OR (OLD.status = 'voided' AND OLD.voided_at IS NOT NULL
      AND NEW.voided_at IS NOT OLD.voided_at)
BEGIN
  SELECT RAISE(ABORT, 'Hóa đơn là chứng từ bất biến: chỉ được chuyển từ issued sang voided');
END;

CREATE TRIGGER IF NOT EXISTS tv5_invoice_items_no_update
BEFORE UPDATE ON invoice_items
BEGIN
  SELECT RAISE(ABORT, 'Dòng hàng của hóa đơn đã chốt, không được sửa');
END;

CREATE TRIGGER IF NOT EXISTS tv5_invoice_items_no_delete
BEFORE DELETE ON invoice_items
BEGIN
  SELECT RAISE(ABORT, 'Dòng hàng của hóa đơn đã chốt, không được xóa');
END;

CREATE TRIGGER IF NOT EXISTS tv5_invoice_items_no_insert_voided
BEFORE INSERT ON invoice_items
WHEN (SELECT status FROM invoices WHERE id = NEW.invoice_id) = 'voided'
BEGIN
  SELECT RAISE(ABORT, 'Không thêm dòng hàng vào hóa đơn đã hủy');
END;
"""

# Đơn đã hủy từ trước khi có nhật ký: không biết chính xác thời điểm hủy.
# Báo cáo sẽ dùng ngày hủy hóa đơn (nếu có) hoặc ngày tạo đơn làm giá trị
# thay thế.
BACKFILL = """
INSERT INTO tv5_order_status_log(order_id, event_type, from_status, actor_username, created_at, note)
SELECT o.id, 'cancelled', CASE WHEN o.approved_at IS NULL THEN 'pending' ELSE 'approved' END,
       'unknown',
       (SELECT i.voided_at FROM invoices i WHERE i.order_id = o.id),
       'Dữ liệu cũ: không rõ thời điểm/người hủy chính xác'
  FROM orders o
 WHERE o.status = 'cancelled'
   AND NOT EXISTS (SELECT 1 FROM tv5_order_status_log l
                    WHERE l.order_id = o.id AND l.event_type = 'cancelled');
"""

# Bảng/cột do TV1-TV4 tạo (schema.sql + migration của db_helper) mà TV5 cần có sẵn.
_REQUIRED_TABLES = {"orders", "invoices", "invoice_items", "invoice_events"}
_REQUIRED_COLUMNS = {"status", "total_snapshot", "voided_at"}


def _migrate_tv5(conn):
    """Bổ sung schema TV5 cho DB cũ; không phụ thuộc init_db sửa bảng của TV1-TV4."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"orders", "invoices", "order_items", "products", "users"} <= tables:
        return False

    cols = {r[1] for r in conn.execute("PRAGMA table_info(invoices)")}
    additions = {
        "status": "TEXT NOT NULL DEFAULT 'issued' CHECK (status IN ('issued','voided'))",
        "voided_at": "TEXT",
        "void_reason": "TEXT",
        "total_snapshot": "REAL",
        "customer_name_snapshot": "TEXT",
        "receiver_name_snapshot": "TEXT",
        "receiver_phone_snapshot": "TEXT",
        "receiver_address_snapshot": "TEXT",
    }
    for name, declaration in additions.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE invoices ADD COLUMN {name} {declaration}")

    conn.executescript("""
      CREATE TABLE IF NOT EXISTS invoice_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_id INTEGER NOT NULL,
        product_id INTEGER,
        product_name TEXT NOT NULL,
        quantity INTEGER NOT NULL CHECK(quantity > 0),
        unit_price REAL NOT NULL CHECK(unit_price >= 0),
        FOREIGN KEY(invoice_id) REFERENCES invoices(id) ON DELETE CASCADE
      );
      CREATE INDEX IF NOT EXISTS idx_invoice_items_invoice ON invoice_items(invoice_id,id);
      CREATE TABLE IF NOT EXISTS invoice_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_id INTEGER NOT NULL,
        event_type TEXT NOT NULL,
        actor_username TEXT NOT NULL DEFAULT 'system',
        details TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(invoice_id) REFERENCES invoices(id) ON DELETE CASCADE
      );
      CREATE INDEX IF NOT EXISTS idx_invoice_events_invoice ON invoice_events(invoice_id,id);
    """)

    # Backfill snapshot and item details once for invoices already present.
    conn.execute("""UPDATE invoices SET
      total_snapshot=COALESCE(total_snapshot,(SELECT total FROM orders WHERE id=invoices.order_id)),
      customer_name_snapshot=COALESCE(customer_name_snapshot,(SELECT u.username FROM orders o LEFT JOIN users u ON u.id=o.customer_id WHERE o.id=invoices.order_id)),
      receiver_name_snapshot=COALESCE(receiver_name_snapshot,(SELECT receiver_name FROM orders WHERE id=invoices.order_id)),
      receiver_phone_snapshot=COALESCE(receiver_phone_snapshot,(SELECT receiver_phone FROM orders WHERE id=invoices.order_id)),
      receiver_address_snapshot=COALESCE(receiver_address_snapshot,(SELECT receiver_address FROM orders WHERE id=invoices.order_id))""")
    conn.execute("""INSERT INTO invoice_items(invoice_id,product_id,product_name,quantity,unit_price)
      SELECT i.id, oi.product_id, COALESCE(p.name,'Sản phẩm không còn trong danh mục'),oi.quantity,oi.price
      FROM invoices i JOIN order_items oi ON oi.order_id=i.order_id
      LEFT JOIN products p ON p.id=oi.product_id
      WHERE NOT EXISTS (SELECT 1 FROM invoice_items ii WHERE ii.invoice_id=i.id)""")
    conn.execute("""INSERT INTO invoice_events(invoice_id,event_type,actor_username,details,created_at)
      SELECT i.id, CASE WHEN i.status='voided' THEN 'voided' ELSE 'legacy_import' END,
             'unknown','Hóa đơn có sẵn trước khi khởi tạo nhật ký TV5',
             COALESCE(i.voided_at,i.issued_at,datetime('now','localtime'))
      FROM invoices i WHERE NOT EXISTS (SELECT 1 FROM invoice_events e WHERE e.invoice_id=i.id)""")

    conn.executescript(DDL)
    conn.executescript("""
      CREATE TRIGGER IF NOT EXISTS tv5_invoice_snapshot_after_insert
      AFTER INSERT ON invoices
      BEGIN
        UPDATE invoices SET
          total_snapshot=(SELECT total FROM orders WHERE id=NEW.order_id),
          customer_name_snapshot=(SELECT COALESCE(u.username,'Khách hàng') FROM orders o LEFT JOIN users u ON u.id=o.customer_id WHERE o.id=NEW.order_id),
          receiver_name_snapshot=(SELECT receiver_name FROM orders WHERE id=NEW.order_id),
          receiver_phone_snapshot=(SELECT receiver_phone FROM orders WHERE id=NEW.order_id),
          receiver_address_snapshot=(SELECT receiver_address FROM orders WHERE id=NEW.order_id)
        WHERE id=NEW.id;
        INSERT INTO invoice_items(invoice_id,product_id,product_name,quantity,unit_price)
        SELECT NEW.id,oi.product_id,COALESCE(p.name,'Sản phẩm không còn trong danh mục'),oi.quantity,oi.price
        FROM order_items oi LEFT JOIN products p ON p.id=oi.product_id WHERE oi.order_id=NEW.order_id;
        INSERT INTO invoice_events(invoice_id,event_type,actor_username,details,created_at)
        VALUES(NEW.id,'issued','system','Hóa đơn được phát hành',COALESCE(NEW.issued_at,datetime('now','localtime')));
      END;
      CREATE TRIGGER IF NOT EXISTS tv5_invoice_event_after_void
      AFTER UPDATE OF status ON invoices
      WHEN OLD.status='issued' AND NEW.status='voided'
      BEGIN
        INSERT INTO invoice_events(invoice_id,event_type,actor_username,details,created_at)
        VALUES(NEW.id,'voided','system',COALESCE(NEW.void_reason,'Hóa đơn bị hủy'),COALESCE(NEW.voided_at,datetime('now','localtime')));
      END;
      CREATE TRIGGER IF NOT EXISTS tv5_void_invoice_when_order_cancelled
      AFTER UPDATE OF status ON orders
      WHEN NEW.status='cancelled' AND OLD.status<>'cancelled'
      BEGIN
        UPDATE invoices SET status='voided',voided_at=datetime('now','localtime'),
          void_reason=COALESCE(NULLIF(void_reason,''),'Đơn hàng liên kết đã bị hủy')
        WHERE order_id=NEW.id AND status='issued';
      END;
    """)
    return True


def ensure_schema():
    """Tạo đối tượng CSDL của TV5 nếu chưa có. Trả về True khi đã sẵn sàng.

    Không ném lỗi: nếu CSDL chưa khởi tạo (chưa chạy init_db) thì trả về False
    và sẽ thử lại ở lần gọi sau.
    """
    path = db_helper.DB_PATH
    if path in _READY:
        return True
    if not os.path.exists(path):
        return False
    with _LOCK:
        if path in _READY:  # luồng khác vừa tạo xong trong lúc chờ khóa
            return True
        conn = sqlite3.connect(path, timeout=10)
        try:
            if not _migrate_tv5(conn):
                conn.rollback()
                return False
            conn.executescript(BACKFILL)
            conn.commit()
            _READY.add(path)
            return True
        except sqlite3.Error:
            conn.rollback()
            return False
        finally:
            conn.close()