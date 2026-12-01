"""API và trang báo cáo: hóa đơn và thống kê doanh thu (TV5)."""

import csv
import io
from datetime import datetime

from flask import Blueprint, jsonify, render_template, request, Response

from modules.admin.routes import role_required
from . import services as sv

bp = Blueprint("report", __name__)
report_bp = bp


def staff_only(fn):
    """Chỉ nhân viên/admin: dùng chung cơ chế phân quyền của TV1."""
    return role_required("staff", "admin")(fn)


def _csv_response(filename, rows):
    """Tạo CSV UTF-8 BOM, an toàn khi mở bằng Excel."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    for row in rows:
        writer.writerow([_safe_csv(value) for value in row])
    payload = "\ufeff" + buffer.getvalue()
    return Response(
        payload,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _safe_csv(value):
    """Chặn CSV formula injection khi mở bằng Excel/LibreOffice."""
    if value is None:
        return ""
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def _filters():
    args = request.args
    return args.get("search", ""), args.get("from", ""), args.get("to", "")


@bp.get("/bills.html")
@staff_only
def bills_page():
    return render_template("staff/bills.html", active_nav="bills")


@bp.get("/dashboard.html")
@staff_only
def dashboard_page():
    return render_template("staff/dashboard.html", active_nav="dashboard")


@bp.get("/api/invoices")
@staff_only
def invoices():
    try:
        search, date_from, date_to = _filters()
        return jsonify(sv.list_invoices(search, date_from, date_to))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@bp.get("/api/invoices/<int:invoice_id>")
@staff_only
def invoice_detail(invoice_id):
    result = sv.invoice_detail(invoice_id)
    return (jsonify(result), 200) if result.get("ok") else (jsonify(result), 404)


@bp.get("/api/invoices/export.csv")
@staff_only
def invoices_export():
    try:
        search, date_from, date_to = _filters()
        data = sv.list_invoices(search, date_from, date_to)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    rows = [["Mã hóa đơn", "Mã đơn hàng", "Ngày phát hành", "Khách hàng",
             "Tên sản phẩm", "Số lượng", "Đơn giá", "Thành tiền", "Tổng hóa đơn"]]
    for invoice in data["invoices"]:
        if invoice["items"]:
            for item in invoice["items"]:
                rows.append([
                    f'HD{invoice["id"]}', f'#{invoice["order_id"]}',
                    invoice["issued_at"], invoice["customer"], item["name"],
                    item["quantity"], item["price"], item["line_total"], invoice["total"],
                ])
        else:
            rows.append([f'HD{invoice["id"]}', f'#{invoice["order_id"]}',
                         invoice["issued_at"], invoice["customer"], "", 0, 0, 0, invoice["total"]])
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return _csv_response(f"danh_sach_hoa_don_{stamp}.csv", rows)


@bp.post("/api/orders/<int:oid>/invoice")
@staff_only
def invoice_issue(oid):
    result = sv.create_invoice(oid)
    status = 200 if result.get("ok") else 400
    return jsonify(result), status


@bp.get("/api/dashboard")
@staff_only
def dash():
    try:
        return jsonify(sv.dashboard_stats(
            date_from=request.args.get("from", ""),
            date_to=request.args.get("to", ""),
        ))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@bp.get("/api/dashboard/export.csv")
@staff_only
def dashboard_export():
    try:
        data = sv.dashboard_stats(
            date_from=request.args.get("from", ""),
            date_to=request.args.get("to", ""),
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    k = data["kpis"]
    rows = [
        ["BÁO CÁO KINH DOANH", "Giá trị"],
        ["Từ ngày", data["range"]["from"]], ["Đến ngày", data["range"]["to"]],
        ["Doanh thu", k["revenue"]], ["Doanh thu kỳ trước", k["previous_revenue"]],
        ["Tăng trưởng doanh thu (%)", "" if k["revenue_growth_percent"] is None else round(k["revenue_growth_percent"], 2)],
        ["Đơn hàng tạo trong kỳ", k["orders"]], ["Đơn đã duyệt trong kỳ", k["approved"]],
        ["Đơn đã hủy trong kỳ", k["cancelled"]], ["Đơn chờ duyệt hiện tại", k["pending"]],
        ["Số hóa đơn phát hành trong kỳ", k["invoices"]],
        ["Giá trị đơn hàng trung bình", round(k["average_order_value"], 2)],
        [], ["TRẠNG THÁI ĐƠN HÀNG", "Số lượng"],
    ]
    rows.extend([[label, count] for label, count in [
        ("Chờ duyệt", data["order_status"]["pending"]),
        ("Đã duyệt", data["order_status"]["approved"]),
        ("Đã hủy", data["order_status"]["cancelled"]),
    ]])
    rows.extend([[], ["DOANH THU THEO NGÀY", "Doanh thu"]])
    rows.extend([[x["date"], x["revenue"]] for x in data["revenue_by_day"]])
    rows.extend([[], ["SẢN PHẨM BÁN CHẠY", "Số lượng", "Doanh thu"]])
    rows.extend([[x["name"], x["quantity"], x["revenue"]] for x in data["top_products"]])
    rows.extend([[], ["KHÁCH HÀNG GIÁ TRỊ CAO", "Số đơn", "Doanh thu"]])
    rows.extend([[x["username"], x["orders"], x["revenue"]] for x in data["top_customers"]])
    rows.extend([[], ["CẢNH BÁO TỒN KHO", "Tồn kho"]])
    rows.extend([[x["name"], x["stock"]] for x in data["low_stock"]])
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return _csv_response(f"bao_cao_kinh_doanh_{stamp}.csv", rows)
