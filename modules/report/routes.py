"""API và trang báo cáo: hóa đơn và thống kê doanh thu (TV5).
"""

from flask import Blueprint, jsonify, render_template, request

from modules.admin.routes import role_required
from . import services as sv

bp = Blueprint("report", __name__)
report_bp = bp


def staff_only(fn):
    """Chỉ nhân viên/admin: dùng chung cơ chế phân quyền của TV1."""
    return role_required("staff", "admin")(fn)


# ---------------------------------------------------------------- Trang
@bp.get("/bills.html")
@staff_only
def bills_page():
    return render_template("staff/bills.html", active_nav="bills")


@bp.get("/dashboard.html")
@staff_only
def dashboard_page():
    return render_template("staff/dashboard.html", active_nav="dashboard")


# ---------------------------------------------------------------- API
@bp.get("/api/invoices")
@staff_only
def invoices():
    g = request.args

    result = sv.list_invoices(
        search=g.get("search", ""),
        date_from=g.get("from", ""),
        date_to=g.get("to", ""),
    )

    return jsonify(result)


@bp.post("/api/orders/<int:oid>/invoice")
@staff_only
def invoice_issue(oid):
    result = sv.create_invoice(oid)

    status = 200 if result.get("ok") else 400

    return jsonify(result), status


@bp.get("/api/dashboard")
@staff_only
def dash():
    g = request.args

    result = sv.dashboard_stats(
        date_from=g.get("from", ""),
        date_to=g.get("to", ""),
    )

    return jsonify(result)
