"""API và trang báo cáo: hóa đơn và thống kê doanh thu (TV5)."""

import csv
import io
import re
from datetime import datetime
from functools import wraps

from flask import Blueprint, Response, jsonify, render_template, request, session

from modules.admin.routes import role_required
from . import services as sv
from .schema import ensure_schema

bp = Blueprint("report", __name__)
report_bp = bp  # app.py import tên này

_ORDER_ACTION = re.compile(r"^/staff/api/orders/(\d+)/(approve|cancel)$")


# hook chung
@bp.before_app_request
def _ensure_tv5_schema():
    """Bảo đảm trigger/nhật ký của TV5 có trước mọi thao tác duyệt/hủy đơn."""
    ensure_schema()


@bp.after_app_request
def _record_order_actor(response):
    """Ghi người duyệt/hủy đơn (TV4 không lưu) vào nhật ký của TV5.

    Chỉ quan sát phản hồi thành công của TV4; không bao giờ làm hỏng request gốc.
    """
    try:
        if request.method == "POST" and response.status_code == 200:
            match = _ORDER_ACTION.match(request.path)
            if match:
                order_id, action = int(match.group(1)), match.group(2)
                sv.record_actor(order_id, action, session.get("username"))
    except Exception:  
        pass
    return response


# tiện ích
def staff_only(fn):
    """Chỉ nhân viên/admin: dùng chung cơ chế phân quyền của TV1."""
    return role_required("staff", "admin")(fn)


def bad_request_on_value_error(fn):
    """Service ném ValueError (tham số sai) -> trả JSON lỗi 400."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    return wrapper


def _found(result):
    """Kết quả service có ok=True -> 200, ngược lại -> 404."""
    return jsonify(result), (200 if result.get("ok") else 404)


def _filters():
    """(search, from, to) từ query string."""
    args = request.args
    return args.get("search", ""), args.get("from", ""), args.get("to", "")


def _safe_csv(value):
    """Chặn CSV formula injection khi mở bằng Excel/LibreOffice."""
    if value is None:
        return ""
    if isinstance(value, str) and value.lstrip().startswith(
        ("=", "+", "-", "@", "\t", "\r")
    ):
        return "'" + value
    return value


def _csv_response(filename, rows):
    """Tạo CSV UTF-8 BOM, an toàn khi mở bằng Excel."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    for row in rows:
        writer.writerow([_safe_csv(value) for value in row])
    return Response(
        "\ufeff" + buffer.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _pct(value):
    """Số % làm tròn 2 chữ số; None -> ô trống."""
    return "" if value is None else round(value, 2)


def _section(header, body):
    """Một khối trong CSV báo cáo: dòng trống + tiêu đề + các dòng dữ liệu."""
    return [[], header, *body]


# trang HTML
@bp.get("/bills.html")
@staff_only
def bills_page():
    return render_template("staff/bills.html", active_nav="bills")


@bp.get("/dashboard.html")
@staff_only
def dashboard_page():
    return render_template("staff/dashboard.html", active_nav="dashboard")


# API hóa đơn
@bp.get("/api/invoices")
@staff_only
@bad_request_on_value_error
def invoices():
    search, date_from, date_to = _filters()
    return jsonify(
        sv.list_invoices(
            search,
            date_from,
            date_to,
            page=request.args.get("page", "1"),
            page_size=request.args.get("page_size", str(sv.DEFAULT_PAGE_SIZE)),
        )
    )


@bp.get("/api/invoices/reconciliation")
@staff_only
def invoice_reconciliation():
    try:
        return jsonify(sv.invoice_reconciliation())
    except Exception:  
        msg = "Lỗi hệ thống khi đối soát. Vui lòng thử lại hoặc liên hệ quản trị viên."
        return jsonify({"ok": False, "error": msg}), 500


@bp.get("/api/invoices/<int:invoice_id>/events")
@staff_only
def invoice_events(invoice_id):
    return _found(sv.invoice_events(invoice_id))


@bp.get("/api/invoices/<int:invoice_id>")
@staff_only
def invoice_detail(invoice_id):
    return _found(sv.invoice_detail(invoice_id))


@bp.post("/api/orders/<int:oid>/invoice")
@staff_only
def invoice_issue(oid):
    result = sv.create_invoice(oid, actor_username=session.get("username", "staff"))
    return jsonify(result), (200 if result.get("ok") else 400)


_INVOICE_CSV_HEADER = [
    "Mã hóa đơn",
    "Mã đơn hàng",
    "Ngày phát hành",
    "Trạng thái",
    "Khách hàng",
    "Tên sản phẩm",
    "Số lượng",
    "Đơn giá",
    "Thành tiền",
    "Tổng hóa đơn",
]


def _invoice_csv_rows(inv):
    """Mỗi dòng hàng một dòng CSV; hóa đơn không có dòng hàng vẫn xuất 1 dòng."""
    head = [
        f'HD{inv["id"]}',
        f'#{inv["order_id"]}',
        inv["issued_at"],
        inv["status_label"],
        inv["customer"],
    ]
    lines = [
        (i["name"], i["quantity"], i["price"], i["line_total"]) for i in inv["items"]
    ] or [("", 0, 0, 0)]
    return [[*head, *line, inv["total"]] for line in lines]


@bp.get("/api/invoices/export.csv")
@staff_only
@bad_request_on_value_error
def invoices_export():
    search, date_from, date_to = _filters()
    data = sv.list_invoices(search, date_from, date_to)
    rows = [_INVOICE_CSV_HEADER]
    for inv in data["invoices"]:
        rows += _invoice_csv_rows(inv)
    return _csv_response(f"danh_sach_hoa_don_{_stamp()}.csv", rows)


# API thống kê
@bp.get("/api/dashboard")
@staff_only
@bad_request_on_value_error
def dash():
    return jsonify(
        sv.dashboard_stats(
            date_from=request.args.get("from", ""),
            date_to=request.args.get("to", ""),
        )
    )


def _dashboard_csv_rows(data):
    """Dựng toàn bộ nội dung CSV báo cáo kinh doanh từ kết quả dashboard_stats."""
    k, rng = data["kpis"], data["range"]
    order, inv = data["order_status"], data["invoice_status"]

    rows = [
        ["BÁO CÁO KINH DOANH", "Giá trị"],
        ["Từ ngày", rng["from"]],
        ["Đến ngày", rng["to"]],
        ["Doanh thu (đơn duyệt theo ngày duyệt)", k["revenue"]],
        ["Doanh thu kỳ trước", k["previous_revenue"]],
        ["Tăng trưởng doanh thu (%)", _pct(k["revenue_growth_percent"])],
        ["Đơn hàng tạo trong kỳ", k["orders"]],
        ["Đơn duyệt trong kỳ (theo ngày duyệt)", k["approved"]],
        ["Đơn hủy trong kỳ (theo ngày hủy)", k["cancelled"]],
        ["  trong đó đơn đã duyệt rồi bị hủy", k["cancelled_after_approval"]],
        ["Doanh thu hoàn lại do hủy đơn đã duyệt", k["reversed_revenue"]],
        ["Đơn chờ duyệt hiện tại", k["pending"]],
        ["Số hóa đơn phát hành trong kỳ", k["invoices"]],
        ["Đơn đã duyệt chưa có hóa đơn hiệu lực", k["uninvoiced_orders"]],
        ["Doanh thu chưa có hóa đơn hiệu lực", k["uninvoiced_revenue"]],
        ["Giá trị đơn hàng trung bình", round(k["average_order_value"], 2)],
    ]
    rows += _section(
        ["TRẠNG THÁI ĐƠN HÀNG (đơn tạo trong kỳ)", "Số lượng"],
        [
            ["Đơn chờ duyệt", order["pending"]],
            ["Đơn đã duyệt", order["approved"]],
            ["Đơn đã hủy", order["cancelled"]],
        ],
    )
    rows += _section(
        ["TRẠNG THÁI HÓA ĐƠN", "Số lượng"],
        [
            ["Hóa đơn đã phát hành", inv["issued"]],
            ["Hóa đơn đã hủy", inv["voided"]],
            ["Đơn đã duyệt thiếu hóa đơn", inv["missing"]],
            ["Hóa đơn sai trạng thái đơn", inv["invalid"]],
        ],
    )
    rows += _section(
        ["DOANH THU THEO NGÀY", "Doanh thu"],
        [[x["date"], x["revenue"]] for x in data["revenue_by_day"]],
    )
    rows += _section(
        ["SẢN PHẨM BÁN CHẠY", "Số lượng", "Doanh thu"],
        [[x["name"], x["quantity"], x["revenue"]] for x in data["top_products"]],
    )
    rows += _section(
        ["KHÁCH HÀNG GIÁ TRỊ CAO", "Số đơn", "Doanh thu"],
        [[x["username"], x["orders"], x["revenue"]] for x in data["top_customers"]],
    )
    rows += _section(
        ["SO SÁNH DOANH THU THÁNG (tháng của ngày kết thúc kỳ)", "Giá trị"],
        [
            [
                f'Doanh thu {rng["month_from"]} → {rng["month_to"]}',
                k["current_month_revenue"],
            ],
            [
                f'Doanh thu {rng["previous_month_from"]} → {rng["previous_month_to"]}',
                k["previous_month_revenue"],
            ],
            ["Tăng trưởng tháng (%)", _pct(k["month_growth_percent"])],
        ],
    )
    rows += _section(
        ["SẢN PHẨM BÁN CHẬM", "Số lượng", "Doanh thu", "Ghi chú"],
        [
            [
                x["name"],
                x["quantity"],
                x["revenue"],
                "Sản phẩm mới trong kỳ" if x["is_new"] else "",
            ]
            for x in data["slow_products"]
        ],
    )
    rows += _section(
        ["CẢNH BÁO TỒN KHO", "Tồn kho"],
        [[x["name"], x["stock"]] for x in data["low_stock"]],
    )
    return rows


@bp.get("/api/dashboard/export.csv")
@staff_only
@bad_request_on_value_error
def dashboard_export():
    data = sv.dashboard_stats(
        date_from=request.args.get("from", ""),
        date_to=request.args.get("to", ""),
    )
    rows = _dashboard_csv_rows(data)
    return _csv_response(f"bao_cao_kinh_doanh_{_stamp()}.csv", rows)
