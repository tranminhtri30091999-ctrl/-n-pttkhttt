from flask import Blueprint, jsonify, render_template, request

from modules.admin.routes import role_required
from modules.report import services

report_bp = Blueprint("report", __name__)


@report_bp.route("/bills.html")
@role_required("staff", "admin")
def bills_page():
    return render_template("staff/bills.html", active_nav="bills")


@report_bp.route("/dashboard.html")
@role_required("staff", "admin")
def dashboard_page():
    return render_template("staff/dashboard.html", active_nav="dashboard")


@report_bp.route("/api/orders/<int:order_id>/invoice", methods=["POST"])
@role_required("staff", "admin")
def create_invoice(order_id):
    result = services.create_invoice(order_id)
    if not result.get("ok"):
        return jsonify(result), 400
    return jsonify(result)


@report_bp.route("/api/invoices", methods=["GET"])
@role_required("staff", "admin")
def list_invoices():
    result = services.list_invoices(
        search=request.args.get("search", ""),
        date_from=request.args.get("from", ""),
        date_to=request.args.get("to", ""),
    )
    return jsonify(result)


@report_bp.route("/api/dashboard", methods=["GET"])
@role_required("staff", "admin")
def dashboard_stats():
    result = services.dashboard_stats(
        date_from=request.args.get("from", ""),
        date_to=request.args.get("to", ""),
    )
    return jsonify(result)
