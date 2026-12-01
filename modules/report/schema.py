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
_REQUIRED_COLUMNS = {"status", "total_snapshot", "voided_at"}  # của bảng invoices


def _prerequisites_ready(conn):
    """True khi CSDL đã khởi tạo và migration của db_helper đã chạy."""
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if not _REQUIRED_TABLES <= tables:
        return False
    cols = {r[1] for r in conn.execute("PRAGMA table_info(invoices)")}
    return _REQUIRED_COLUMNS <= cols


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
            if not _prerequisites_ready(conn):
                return False
            conn.executescript(DDL)
            conn.executescript(BACKFILL)
            conn.commit()
            _READY.add(path)
            return True
        except sqlite3.Error:
            conn.rollback()
            return False
        finally:
            conn.close()