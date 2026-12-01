"""Nghiệp vụ hóa đơn và báo cáo TV5.

Quy ước số liệu (thống nhất giữa API, giao diện và CSV):
  * Doanh thu, số đơn đã duyệt, giá trị đơn trung bình: đơn ``approved``
    theo ``approved_at``.
  * Đơn tạo trong kỳ, phân bố trạng thái đơn: theo ``created_at``.
  * Đơn đã hủy: theo thời điểm hủy (nhật ký ``tv5_order_status_log``).
  * Đơn chờ duyệt: tồn đọng tại thời điểm xem, không phụ thuộc kỳ.
  * Hóa đơn: theo ngày phát hành (hoặc ngày hủy đối với hóa đơn đã hủy).
  * Hóa đơn là snapshot bất biến, được bảo vệ bằng trigger (xem schema.py).

Bố cục file: tiện ích -> hóa đơn -> đối soát -> thống kê.
"""

import calendar
from contextlib import contextmanager
from datetime import date, timedelta

from database.db_helper import get_db
from modules.products.services import LOW_STOCK_THRESHOLD
from .schema import ensure_schema

MAX_CHART_DAYS = 366
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
_IN_CHUNK = 500  # số id tối đa mỗi câu "IN (...)"
_BAD_DATE = "Ngày phải có định dạng YYYY-MM-DD hợp lệ"
_BAD_RANGE = "Ngày bắt đầu không được sau ngày kết thúc"


@contextmanager
def _open():
    """Mở kết nối (đảm bảo schema TV5 sẵn sàng) và luôn đóng khi xong."""
    ensure_schema()
    db = get_db()
    try:
        yield db
    finally:
        db.close()


# tiện ích chung
def _parse_date(value):
    """'YYYY-MM-DD' -> date; rỗng -> None; sai định dạng -> ValueError."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        parsed = None
    if parsed is None or parsed.isoformat() != value:
        raise ValueError(_BAD_DATE)
    return parsed


def _date_range(date_from="", date_to="", default_days=6):
    """Khoảng ngày của báo cáo; mặc định 7 ngày gần nhất, tối đa 366 ngày."""
    start, end = _parse_date(date_from), _parse_date(date_to)
    end = end or date.today()
    start = start or end - timedelta(days=default_days)
    if start > end:
        raise ValueError(_BAD_RANGE)
    if (end - start).days >= MAX_CHART_DAYS:
        raise ValueError(f"Khoảng báo cáo tối đa là {MAX_CHART_DAYS} ngày")
    return start, end


def _customer_name(name, customer_id):
    return name or f"Khách hàng #{customer_id}"


def _invoice_state(invoice_status, order_status):
    """Trạng thái hiển thị của hóa đơn: nguồn duy nhất cho list/detail/báo cáo."""
    if invoice_status == "voided":
        return "voided", "Đã hủy"
    if order_status != "approved":
        return "invalid", "Sai trạng thái đơn hàng"
    return "issued", "Đã phát hành"


def _line(name, quantity, price):
    total = round(float(price or 0) * int(quantity), 2)
    return {"name": name, "quantity": quantity, "price": price, "line_total": total}


def _growth(current, previous):
    """% tăng trưởng; None khi kỳ trước bằng 0 (không chia được)."""
    return None if not previous else (current - previous) / previous * 100


# hóa đơn
_INVOICE_SELECT = """
    SELECT i.id, i.order_id, i.issued_at, i.status, i.voided_at, i.void_reason,
           COALESCE(i.total_snapshot, o.total, 0) AS total,
           COALESCE(i.customer_name_snapshot, u.username) AS customer,
           o.customer_id AS customer_id, o.status AS order_status,
           i.receiver_name_snapshot AS receiver_name,
           i.receiver_phone_snapshot AS receiver_phone,
           i.receiver_address_snapshot AS receiver_address
      FROM invoices i JOIN orders o ON o.id = i.order_id
      LEFT JOIN users u ON u.id = o.customer_id
"""

# Các cột được tìm theo từ khóa: mã HĐ (HD5/5), mã đơn (#12/12), khách, người nhận, SĐT.
_SEARCH_FIELDS = (
    "CAST(i.id AS TEXT)",
    "('HD' || CAST(i.id AS TEXT))",
    "CAST(i.order_id AS TEXT)",
    "('#' || CAST(i.order_id AS TEXT))",
    "COALESCE(i.customer_name_snapshot, u.username, '')",
    "COALESCE(i.receiver_name_snapshot, '')",
    "COALESCE(i.receiver_phone_snapshot, '')",
)


def _search_clause(search):
    """Điều kiện WHERE cho ô tìm kiếm -> (sql | None, params)."""
    search = (search or "").strip()[:120]
    if not search:
        return None, []
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    ors = " OR ".join(f"{f} LIKE ? ESCAPE '\\'" for f in _SEARCH_FIELDS)
    return f"({ors})", [f"%{escaped}%"] * len(_SEARCH_FIELDS)


def _items_by_invoice(db, invoice_ids):
    """Dòng hàng của nhiều hóa đơn, gom theo hóa đơn (tránh truy vấn N+1)."""
    ids = list(invoice_ids)
    result = {i: [] for i in ids}
    for pos in range(0, len(ids), _IN_CHUNK):
        chunk = ids[pos : pos + _IN_CHUNK]
        marks = ",".join("?" * len(chunk))
        rows = db.execute(
            f"""SELECT invoice_id, product_name, quantity, unit_price
                  FROM invoice_items WHERE invoice_id IN ({marks})
                 ORDER BY invoice_id, id""",
            chunk,
        )
        for r in rows:
            line = _line(r["product_name"], r["quantity"], r["unit_price"])
            result[r["invoice_id"]].append(line)
    return result


def _invoice_payload(r, items):
    state, label = _invoice_state(r["status"], r["order_status"])
    return {
        "id": r["id"],
        "order_id": r["order_id"],
        "issued_at": r["issued_at"],
        "status": state,
        "status_label": label,
        "voided_at": r["voided_at"],
        "void_reason": r["void_reason"],
        "customer": _customer_name(r["customer"], r["customer_id"]),
        "receiver_name": r["receiver_name"],
        "receiver_phone": r["receiver_phone"],
        "receiver_address": r["receiver_address"],
        "total": r["total"] or 0,
        "items": items,
    }


def _issue_locked(db, order_id, actor):
    """Phát hành hóa đơn trong transaction đã khóa; trả dict kết quả.

    Hàm gọi chịu trách nhiệm commit (khi ok) hoặc rollback (khi lỗi).
    """
    order = db.execute("SELECT id, status FROM orders WHERE id=?", (order_id,))
    order = order.fetchone()
    if not order:
        return {"ok": False, "error": "Không tìm thấy đơn hàng"}
    if order["status"] != "approved":
        return {"ok": False, "error": "Chỉ phát hành hóa đơn cho đơn đã duyệt"}

    find = "SELECT id, status, issued_at FROM invoices WHERE order_id=?"
    invoice = db.execute(find, (order_id,)).fetchone()
    if invoice and invoice["status"] == "voided":
        return {
            "ok": False,
            "error": "Hóa đơn của đơn này đã bị hủy và không thể phát hành lại; "
            "cần đối soát dữ liệu đơn hàng",
        }
    if not invoice:
        db.execute(
            "INSERT INTO invoices(order_id, issued_at, status) "
            "VALUES (?, datetime('now','localtime'), 'issued')",
            (order_id,),
        )
        invoice = db.execute(find, (order_id,)).fetchone()
        db.execute(
            """UPDATE invoice_events SET actor_username=?,
                      details='Phát hành hóa đơn bổ sung từ màn hình TV5'
                WHERE invoice_id=? AND event_type='issued'""",
            (actor, invoice["id"]),
        )
    return {
        "ok": True,
        "invoice": {
            "id": invoice["id"],
            "order_id": order_id,
            "issued_at": invoice["issued_at"],
            "status": invoice["status"],
        },
    }


def create_invoice(order_id, actor_username="system"):
    """Phát hành hóa đơn cho đơn đã duyệt; idempotent với hóa đơn còn hiệu lực.

    Đơn đã hủy là trạng thái cuối nên hóa đơn đã hủy không thể phát hành lại.
    """
    actor = (actor_username or "staff")[:100]
    with _open() as db:
        try:
            db.execute("BEGIN IMMEDIATE")
            result = _issue_locked(db, order_id, actor)
            db.commit() if result["ok"] else db.rollback()
            return result
        except Exception:
            db.rollback()
            raise


def record_actor(order_id, action, username):
    """Gắn người thực hiện (duyệt/hủy) vào nhật ký sau khi TV4 xử lý xong.

    TV4 không lưu người thao tác; TV5 bổ sung từ phiên đăng nhập hiện tại
    mà không sửa mã của TV4. Chỉ ghi đè bản ghi còn là 'system'.
    """
    username = (username or "").strip()[:100]
    if not username:
        return
    approve = action == "approve"
    order_event = "approved" if approve else "cancelled"
    invoice_event = "issued" if approve else "voided"
    with _open() as db:
        db.execute(
            """UPDATE tv5_order_status_log SET actor_username=?
                WHERE actor_username='system' AND event_type=?
                  AND id=(SELECT MAX(id) FROM tv5_order_status_log
                           WHERE order_id=? AND event_type=?)""",
            (username, order_event, order_id, order_event),
        )
        db.execute(
            """UPDATE invoice_events SET actor_username=?
                WHERE actor_username='system' AND event_type=?
                  AND id=(SELECT MAX(e.id) FROM invoice_events e
                            JOIN invoices i ON i.id=e.invoice_id
                           WHERE i.order_id=? AND e.event_type=?)""",
            (username, invoice_event, order_id, invoice_event),
        )
        db.commit()


def _parse_paging(page, page_size):
    """Trả (page, page_size) hợp lệ, hoặc (None, None) nếu không phân trang."""
    if page is None and page_size is None:
        return None, None
    try:
        page = int(page if page not in (None, "") else 1)
        size = int(page_size if page_size not in (None, "") else DEFAULT_PAGE_SIZE)
    except (TypeError, ValueError) as exc:
        raise ValueError("Trang và số dòng mỗi trang phải là số nguyên") from exc
    if page < 1:
        raise ValueError("Số trang phải từ 1 trở lên")
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise ValueError(f"Số dòng mỗi trang phải từ 1 đến {MAX_PAGE_SIZE}")
    return page, size


_ACTIVE = "i.status='issued' AND o.status='approved'"  # hóa đơn còn hiệu lực
_INVOICE_JOINS = (
    "FROM invoices i JOIN orders o ON o.id=i.order_id "
    "LEFT JOIN users u ON u.id=o.customer_id"
)


def list_invoices(search="", date_from="", date_to="", page=None, page_size=None):
    """Danh sách hóa đơn theo bộ lọc.

    Chỉ số tổng hợp (``kpis``) luôn tính trên TOÀN BỘ tập hóa đơn khớp bộ lọc,
    còn ``invoices`` chỉ gồm trang được yêu cầu. Không truyền ``page``/``page_size``
    thì trả toàn bộ (dùng cho xuất CSV).
    """
    start, end = _parse_date(date_from), _parse_date(date_to)
    if start and end and start > end:
        raise ValueError(_BAD_RANGE)
    page, size = _parse_paging(page, page_size)

    clauses, params = [], []
    clause, p = _search_clause(search)
    if clause:
        clauses.append(clause)
        params += p
    if start:
        clauses.append("date(i.issued_at)>=date(?)")
        params.append(start.isoformat())
    if end:
        clauses.append("date(i.issued_at)<=date(?)")
        params.append(end.isoformat())
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    active_where = "WHERE " + " AND ".join(clauses + [_ACTIVE])
    revenue = "COALESCE(i.total_snapshot,o.total,0)"

    with _open() as db:
        agg = db.execute(
            f"""SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN {_ACTIVE} THEN 1 END),0) AS active_count,
                   COALESCE(SUM(CASE WHEN {_ACTIVE} THEN {revenue} END),0) AS revenue,
                   COALESCE(SUM(CASE WHEN i.status='voided' THEN 1 END),0) AS voided
              {_INVOICE_JOINS} {where}""",
            params,
        ).fetchone()
        item_count = db.execute(
            f"""SELECT COUNT(*) FROM invoice_items
                 WHERE invoice_id IN (SELECT i.id {_INVOICE_JOINS} {active_where})""",
            params,
        ).fetchone()[0]
        all_count = db.execute(
            f"SELECT COUNT(*) {_INVOICE_JOINS} WHERE {_ACTIVE}"
        ).fetchone()[0]

        total = agg["total"]
        order_sql = "ORDER BY datetime(i.issued_at) DESC, i.id DESC"
        if page is None:
            paging = {"page": 1, "page_size": max(total, 1), "total": total}
            paging["total_pages"] = 1
            rows = db.execute(f"{_INVOICE_SELECT} {where} {order_sql}", params)
        else:
            pages = max(1, -(-total // size))
            page = min(page, pages) 
            paging = {
                "page": page,
                "page_size": size,
                "total": total,
                "total_pages": pages,
            }
            rows = db.execute(
                f"{_INVOICE_SELECT} {where} {order_sql} LIMIT ? OFFSET ?",
                params + [size, (page - 1) * size],
            )
        rows = rows.fetchall()

        items = _items_by_invoice(db, [r["id"] for r in rows])
        return {
            "ok": True,
            "invoices": [_invoice_payload(r, items[r["id"]]) for r in rows],
            "pagination": paging,
            "kpis": {
                "count": agg["active_count"],
                "revenue": agg["revenue"],
                "all_count": all_count,
                "items": item_count,
                "voided_count": agg["voided"],
            },
        }


_EVENT_LABELS = {
    "issued": "Phát hành",
    "voided": "Hủy hóa đơn",
    "legacy_import": "Nhập từ dữ liệu cũ",
}


def invoice_events(invoice_id):
    """Nhật ký phát hành/hủy và các sự kiện lưu trữ hóa đơn."""
    with _open() as db:
        found = db.execute("SELECT 1 FROM invoices WHERE id=?", (invoice_id,))
        if not found.fetchone():
            return {"ok": False, "error": "Không tìm thấy hóa đơn"}
        rows = db.execute(
            """SELECT event_type, actor_username, details, created_at
                 FROM invoice_events WHERE invoice_id=? ORDER BY id DESC""",
            (invoice_id,),
        )
        events = [
            {
                "event_type": r["event_type"],
                "label": _EVENT_LABELS.get(r["event_type"], r["event_type"]),
                "actor": r["actor_username"],
                "details": r["details"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
        return {"ok": True, "events": events}


def invoice_detail(invoice_id):
    with _open() as db:
        r = db.execute(f"{_INVOICE_SELECT} WHERE i.id=?", (invoice_id,)).fetchone()
        if not r:
            return {"ok": False, "error": "Không tìm thấy hóa đơn"}
        items = _items_by_invoice(db, [invoice_id])[invoice_id]
        return {"ok": True, "invoice": _invoice_payload(r, items)}


# đối soát
def _group_lines(rows):
    """[(khóa, product_id, qty, giá)] -> {khóa: [(product_id, qty, giá), ...]}."""
    grouped = {}
    for key, pid, qty, price in rows:
        grouped.setdefault(key, []).append(
            (pid, int(qty), round(float(price or 0), 2))
        )
    return grouped


def _issue(base, kind, label, message, can_issue=False, **extra):
    """Tạo một dòng "vấn đề" của báo cáo đối soát."""
    return {
        **base,
        "issue_type": kind,
        "issue_label": label,
        "message": message,
        "can_issue": can_issue,
        **extra,
    }


def _check_approved_order(o, inv_lines, ord_lines):
    """Kiểm tra một đơn đã duyệt; trả dict vấn đề hoặc None nếu khớp."""
    base = {
        "order_id": o["id"],
        "customer": o["customer"],
        "approved_at": o["approved_at"],
        "order_total": o["total"] or 0,
        "invoice_id": o["invoice_id"],
        "invoice_total": o["total_snapshot"],
    }
    if not o["invoice_id"]:
        return _issue(
            base, "missing", "Thiếu hóa đơn",
            "Đơn đã duyệt chưa có hóa đơn", can_issue=True,
        )  # fmt: skip
    if o["invoice_status"] != "issued":
        return _issue(
            base, "voided", "Hóa đơn đã hủy",
            "Đơn đang ở trạng thái đã duyệt nhưng hóa đơn đã bị hủy "
            "(bất thường vì đơn hủy là trạng thái cuối)",
        )  # fmt: skip

    order_total = float(o["total"] or 0)
    snap = sorted(inv_lines.get(o["invoice_id"], []))
    real = sorted(ord_lines.get(o["id"], []))
    snap_total = sum(q * p for _, q, p in snap)
    real_total = sum(q * p for _, q, p in real)
    consistent = (
        abs(order_total - float(o["total_snapshot"] or 0)) <= 0.01
        and snap == real
        and abs(snap_total - order_total) <= 0.01
        and abs(real_total - order_total) <= 0.01
    )
    if consistent:
        return None
    return _issue(
        base, "mismatch", "Sai lệch dữ liệu",
        "Tổng tiền hoặc chi tiết snapshot không khớp đơn hàng",
    )  # fmt: skip


def _stray_invoices(db):
    """Hóa đơn "lạc": còn hiệu lực nhưng đơn không approved, hoặc mất đơn."""
    issues = []
    for a in db.execute(
        """SELECT i.id, i.order_id, o.status AS order_status,
                  COALESCE(u.username,'Khách hàng') AS customer, o.total
             FROM invoices i JOIN orders o ON o.id=i.order_id
             LEFT JOIN users u ON u.id=o.customer_id
            WHERE i.status='issued' AND o.status<>'approved'"""
    ):
        base = {
            "order_id": a["order_id"],
            "customer": a["customer"],
            "approved_at": "",
            "order_total": a["total"] or 0,
            "invoice_id": a["id"],
            "invoice_total": None,
        }
        issues.append(
            _issue(
                base, "status_mismatch", "Sai trạng thái",
                f"Hóa đơn còn hiệu lực nhưng đơn {a['order_status']}",
            )  # fmt: skip
        )
    for a in db.execute(
        """SELECT i.id, i.order_id, i.total_snapshot FROM invoices i
             LEFT JOIN orders o ON o.id=i.order_id WHERE o.id IS NULL"""
    ):
        base = {
            "order_id": a["order_id"],
            "customer": "—",
            "approved_at": "",
            "order_total": None,
            "invoice_id": a["id"],
            "invoice_total": a["total_snapshot"],
        }
        issues.append(
            _issue(
                base, "orphan", "Hóa đơn mồ côi", "Không tìm thấy đơn hàng liên kết"
            )
        )
    return issues


def invoice_reconciliation():
    """Đối soát tồn tại, trạng thái, tổng tiền và chi tiết snapshot hóa đơn."""
    with _open() as db:
        orders = db.execute(
            """SELECT o.id, o.status, o.total, o.approved_at,
                      COALESCE(u.username,'Khách hàng') AS customer,
                      i.id AS invoice_id, i.status AS invoice_status,
                      i.total_snapshot
                 FROM orders o LEFT JOIN users u ON u.id=o.customer_id
                 LEFT JOIN invoices i ON i.order_id=o.id
                WHERE o.status='approved'
                ORDER BY datetime(o.approved_at) DESC, o.id DESC"""
        ).fetchall()
        inv_lines = _group_lines(
            db.execute(
                "SELECT invoice_id, product_id, quantity, unit_price FROM invoice_items"
            )
        )
        ord_lines = _group_lines(
            db.execute("SELECT order_id, product_id, quantity, price FROM order_items")
        )

        issues = []
        for o in orders:
            issue = _check_approved_order(o, inv_lines, ord_lines)
            if issue:
                issues.append(issue)
        issues += _stray_invoices(db)

    missing = [x for x in issues if x["issue_type"] == "missing"]
    return {
        "ok": True,
        "summary": {
            "approved_orders": len(orders),
            "issued_invoices": sum(o["invoice_status"] == "issued" for o in orders),
            "missing_invoices": len(missing),
            "mismatch_count": len(issues) - len(missing),
            "total_issues": len(issues),
        },
        "issues": issues,
        "missing_invoices": missing,
    }


# thống kê
# Đơn đã hủy kèm thời điểm hủy: nhật ký TV5 -> ngày hủy hóa đơn -> ngày tạo đơn.
_CANCELLED_CTE = """
WITH c AS (
  SELECT o.id, o.total, o.approved_at,
         COALESCE(
           (SELECT MAX(l.created_at) FROM tv5_order_status_log l
             WHERE l.order_id=o.id AND l.event_type='cancelled'),
           (SELECT i.voided_at FROM invoices i WHERE i.order_id=o.id),
           o.created_at) AS cancelled_at
    FROM orders o WHERE o.status='cancelled')
"""


def _month_windows(anchor):
    """Tháng chứa ngày ``anchor`` (tính đến anchor) và tháng trước cùng số ngày."""
    month_start = anchor.replace(day=1)
    prior_end = month_start - timedelta(days=1)
    prior_start = prior_end.replace(day=1)
    last_day = calendar.monthrange(prior_start.year, prior_start.month)[1]
    prior_to = prior_start.replace(day=min(anchor.day, last_day))
    return month_start, anchor, prior_start, prior_to


def _approved_in(expr):
    """Mẫu SUM(CASE ...) cho đơn approved có approved_at trong một khoảng ngày."""
    return (
        "COALESCE(SUM(CASE WHEN date(approved_at) BETWEEN ? AND ? "
        f"THEN {expr} END), 0)"
    )


def _approved_totals(db, cur, prev, month, prior_month):
    """Doanh thu/số đơn duyệt của kỳ, kỳ trước, tháng, tháng trước (một lượt quét)."""
    return db.execute(
        f"""SELECT {_approved_in("total")} AS revenue,
                   {_approved_in("total")} AS previous_revenue,
                   {_approved_in(1)} AS approved_count,
                   {_approved_in("total")} AS month_revenue,
                   {_approved_in("total")} AS prior_month_revenue
              FROM orders WHERE status='approved'""",
        (*cur, *prev, *cur, *month, *prior_month),
    ).fetchone()


def _created_in_period(db, a, b):
    """Số đơn tạo trong kỳ, chia theo trạng thái, và số khách đã đặt."""
    return db.execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(status='approved'),0) AS approved,
                  COALESCE(SUM(status='pending'),0) AS pending,
                  COALESCE(SUM(status='cancelled'),0) AS cancelled,
                  COUNT(DISTINCT customer_id) AS customers
             FROM orders WHERE date(created_at) BETWEEN ? AND ?""",
        (a, b),
    ).fetchone()


def _cancelled_in_period(db, a, b):
    return db.execute(
        _CANCELLED_CTE
        + """
        SELECT COUNT(*) AS n,
               COALESCE(SUM(CASE WHEN approved_at IS NOT NULL THEN 1 END),0)
                   AS after_approval,
               COALESCE(SUM(CASE WHEN approved_at IS NOT NULL THEN total END),0)
                   AS reversed
          FROM c WHERE date(cancelled_at) BETWEEN ? AND ?""",
        (a, b),
    ).fetchone()


def _uninvoiced(db, a, b):
    """Đơn đã duyệt trong kỳ mà chưa có hóa đơn hiệu lực."""
    return db.execute(
        """SELECT COUNT(*) AS n, COALESCE(SUM(o.total),0) AS amount,
                  COALESCE(SUM(CASE WHEN i.id IS NULL THEN 1 END),0) AS missing
             FROM orders o LEFT JOIN invoices i ON i.order_id=o.id
            WHERE o.status='approved' AND date(o.approved_at) BETWEEN ? AND ?
              AND (i.id IS NULL OR i.status<>'issued')""",
        (a, b),
    ).fetchone()


def _invoice_status_counts(db, a, b, missing):
    counts = {"issued": 0, "voided": 0, "missing": missing, "invalid": 0}
    rows = db.execute(
        """SELECT CASE WHEN i.status='voided' THEN 'voided'
                       WHEN o.status='approved' THEN 'issued' ELSE 'invalid' END
                       AS bucket,
                  COUNT(*) AS n
             FROM invoices i JOIN orders o ON o.id=i.order_id
            WHERE (i.status='issued' AND date(i.issued_at) BETWEEN ? AND ?)
               OR (i.status='voided'
                   AND date(COALESCE(i.voided_at,i.issued_at)) BETWEEN ? AND ?)
            GROUP BY bucket""",
        (a, b, a, b),
    )
    for r in rows:
        counts[r["bucket"]] = r["n"]
    return counts


def _invoices_issued(db, a, b):
    return db.execute(
        f"""SELECT COUNT(*) {_INVOICE_JOINS}
             WHERE {_ACTIVE} AND date(i.issued_at) BETWEEN ? AND ?""",
        (a, b),
    ).fetchone()[0]


def _revenue_by_day(db, start, end):
    """Doanh thu từng ngày trong kỳ; ngày không có đơn được điền 0."""
    rows = db.execute(
        """SELECT date(approved_at) AS day, SUM(total) AS revenue FROM orders
            WHERE status='approved' AND date(approved_at) BETWEEN ? AND ?
            GROUP BY date(approved_at)""",
        (start.isoformat(), end.isoformat()),
    )
    by_day = {r["day"]: r["revenue"] or 0 for r in rows}
    days = (end - start).days + 1
    series = []
    for n in range(days):
        key = (start + timedelta(days=n)).isoformat()
        series.append({"date": key, "revenue": by_day.get(key, 0)})
    return series


def _top_products(db, a, b):
    rows = db.execute(
        """SELECT p.id, p.name, SUM(oi.quantity) AS quantity,
                  SUM(oi.quantity*oi.price) AS revenue
             FROM order_items oi JOIN orders o ON o.id=oi.order_id
             JOIN products p ON p.id=oi.product_id
            WHERE o.status='approved' AND date(o.approved_at) BETWEEN ? AND ?
            GROUP BY p.id, p.name ORDER BY quantity DESC, revenue DESC LIMIT 10""",
        (a, b),
    )
    return [dict(r) for r in rows]


def _slow_products(db, a, b):
    """10 sản phẩm bán chậm nhất.

    Sản phẩm mới (tạo sau ngày bắt đầu kỳ) chưa đủ thời gian bán nên xếp sau
    và gắn cờ ``is_new`` để không bị coi là bán chậm một cách oan.
    """
    rows = db.execute(
        """WITH sold AS (
             SELECT oi.product_id, SUM(oi.quantity) AS quantity,
                    SUM(oi.quantity*oi.price) AS revenue
               FROM order_items oi JOIN orders o ON o.id=oi.order_id
              WHERE o.status='approved' AND date(o.approved_at) BETWEEN ? AND ?
              GROUP BY oi.product_id)
           SELECT p.id, p.name, p.stock, COALESCE(s.quantity,0) AS quantity,
                  COALESCE(s.revenue,0) AS revenue,
                  CASE WHEN date(p.created_at) > date(?) THEN 1 ELSE 0 END AS is_new
             FROM products p LEFT JOIN sold s ON s.product_id=p.id
            ORDER BY is_new ASC, quantity ASC, revenue ASC, p.name ASC LIMIT 10""",
        (a, b, a),
    )
    products = [dict(r) for r in rows]
    for p in products:
        p["is_new"] = bool(p["is_new"])
    return products


def _top_customers(db, a, b):
    rows = db.execute(
        """SELECT u.id, u.username, COUNT(o.id) AS orders,
                  COALESCE(SUM(o.total),0) AS revenue
             FROM orders o JOIN users u ON u.id=o.customer_id
            WHERE o.status='approved' AND date(o.approved_at) BETWEEN ? AND ?
            GROUP BY u.id, u.username ORDER BY revenue DESC, orders DESC LIMIT 10""",
        (a, b),
    )
    return [dict(r) for r in rows]


def _low_stock(db):
    rows = db.execute(
        "SELECT id, name, stock FROM products WHERE stock<=? "
        "ORDER BY stock ASC, name LIMIT 20",
        (LOW_STOCK_THRESHOLD,),
    )
    return [dict(r) for r in rows]


def dashboard_stats(date_from="", date_to=""):
    """Toàn bộ số liệu cho trang thống kê và file CSV báo cáo."""
    start, end = _date_range(date_from, date_to)
    days = (end - start).days + 1
    prev_start, prev_end = start - timedelta(days=days), start - timedelta(days=1)

    a, b = start.isoformat(), end.isoformat()
    pa, pb = prev_start.isoformat(), prev_end.isoformat()
    m_from, m_to, pm_from, pm_to = (d.isoformat() for d in _month_windows(end))

    with _open() as db:
        rev = _approved_totals(db, (a, b), (pa, pb), (m_from, m_to), (pm_from, pm_to))
        created = _created_in_period(db, a, b)
        canceled = _cancelled_in_period(db, a, b)
        uninv = _uninvoiced(db, a, b)
        pending = db.execute(
            "SELECT COUNT(*) FROM orders WHERE status='pending'"
        ).fetchone()[0]

        revenue, previous = rev["revenue"], rev["previous_revenue"]
        approved = rev["approved_count"]
        return {
            "ok": True,
            "range": {
                "from": a,
                "to": b,
                "previous_from": pa,
                "previous_to": pb,
                "month_from": m_from,
                "month_to": m_to,
                "previous_month_from": pm_from,
                "previous_month_to": pm_to,
            },
            "kpis": {
                "revenue": revenue,
                "previous_revenue": previous,
                "revenue_growth_percent": _growth(revenue, previous),
                "orders": created["total"] or 0,
                "approved": approved,
                "cancelled": canceled["n"],
                "cancelled_after_approval": canceled["after_approval"],
                "reversed_revenue": canceled["reversed"],
                "pending": pending,
                "customers": created["customers"] or 0,
                "invoices": _invoices_issued(db, a, b),
                "uninvoiced_orders": uninv["n"],
                "uninvoiced_revenue": uninv["amount"],
                "average_order_value": revenue / approved if approved else 0,
                "current_month_revenue": rev["month_revenue"],
                "previous_month_revenue": rev["prior_month_revenue"],
                "month_growth_percent": _growth(
                    rev["month_revenue"], rev["prior_month_revenue"]
                ),
            },
            "order_status": {
                "pending": created["pending"],
                "approved": created["approved"],
                "cancelled": created["cancelled"],
            },
            "invoice_status": _invoice_status_counts(db, a, b, uninv["missing"]),
            "revenue_by_day": _revenue_by_day(db, start, end),
            "top_products": _top_products(db, a, b),
            "slow_products": _slow_products(db, a, b),
            "top_customers": _top_customers(db, a, b),
            "low_stock": _low_stock(db),
            "low_stock_threshold": LOW_STOCK_THRESHOLD,
        }
