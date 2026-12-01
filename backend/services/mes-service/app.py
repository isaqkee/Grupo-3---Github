import json
import os
import time

from flask import Flask, Response, jsonify, request, stream_with_context
from flask_cors import CORS

from db_connection import (
    calculate_oee_window,
    create_production_order,
    get_active_production_orders,
    get_inventory_stock,
    get_latest_oee_metrics,
    get_telemetry_history,
    get_traceability_by_qrcode,
    increment_active_order,
    insert_piece_traceability,
    insert_telemetry_log,
    process_expedition_and_deduct_stock,
    update_piece_status,
    update_production_order_status,
)

app = Flask(__name__)
CORS(app)

ALLOWED_ORDER_STATUSES = {
    "PENDING",
    "IN_PROGRESS",
    "COMPLETED",
    "CANCELLED",
    "FAILED",
    "RUNNING",
    "ACTIVE",
}

LEGACY_PIECE_STATUS_MAP = {
    "APROVADA": "INSPECTED_OK",
    "OK": "INSPECTED_OK",
    "PASS": "INSPECTED_OK",
    "REPROVADA": "INSPECTED_NOK",
    "NOK": "INSPECTED_NOK",
    "FAIL": "INSPECTED_NOK",
}


# ==========================================
# HEALTH CHECK & LEGACY ROUTES (SPRINT 1 & 2)
# ==========================================

@app.route("/", methods=["GET"])
def index():
    """Welcome / Health check route."""
    return jsonify(
        {
            "status": "online",
            "service": "MES API - Group 3",
            "endpoints": [
                "/api/ordens (GET)",
                "/api/oee (GET)",
                "/api/rastreabilidade (POST)",
                "/api/iot/telemetry (POST)",
                "/api/iot/telemetry/history (GET)",
                "/api/mes/traceability (GET, POST)",
                "/api/mes/oee (GET)",
                "/api/v1/mes/oee/dashboard (GET)",
                "/api/mes/oee/stream (GET - SSE)",
                "/api/v1/mes/orders (POST)",
                "/api/v1/mes/orders/<order_id>/status (PATCH)",
                "/api/v1/mes/inventory (GET)",
                "/api/v1/mes/expedition (POST)",
            ],
        }
    ), 200


@app.route("/api/oee", methods=["GET"])
def api_get_oee():
    """Return the latest persisted OEE metrics for the dashboard."""
    oee_data = get_latest_oee_metrics()
    if oee_data:
        return jsonify(oee_data), 200
    return jsonify({"error": "No OEE data found or database unavailable."}), 503


@app.route("/api/ordens", methods=["GET"])
def api_get_orders():
    """Return all currently IN_PROGRESS production orders."""
    orders = get_active_production_orders()
    return jsonify({"active_orders": orders, "total": len(orders)}), 200


@app.route("/api/rastreabilidade", methods=["POST"])
def api_update_piece():
    """Receive a Cobot/Camera signal to update piece status (legacy Sprint 2 route)."""
    payload = request.get_json(silent=True) or {}
    qr_code = payload.get("qr_code") or payload.get("qrCode")
    station = (
        payload.get("current_station")
        or payload.get("station")
        or payload.get("estacao")
    )
    raw_status = payload.get("status")

    if not qr_code or not station or not raw_status:
        return jsonify(
            {"error": "Incomplete payload. Provide qr_code, station, and status."}
        ), 400

    normalized_status = str(raw_status).strip().upper()
    mapped_status = LEGACY_PIECE_STATUS_MAP.get(normalized_status, normalized_status)

    success = update_piece_status(qr_code, station, mapped_status)
    if success:
        if mapped_status == "INSPECTED_OK":
            increment_active_order(defective=False)
        elif mapped_status == "INSPECTED_NOK":
            increment_active_order(defective=True)

        return jsonify(
            {
                "message": f"Piece {qr_code} processed and production updated.",
                "status": mapped_status,
            }
        ), 200

    return jsonify({"error": "Failed to update piece in database."}), 500


# ==========================================
# SPRINT 3 - TELEMETRY (IOT-SERVICE)
# ==========================================

@app.route("/api/iot/telemetry", methods=["POST"])
def ingest_telemetry():
    """Persist PLC telemetry JSON payload into telemetry_logs."""
    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"error": "Invalid or empty JSON payload."}), 400

    success = insert_telemetry_log(payload)
    if success:
        return jsonify({"message": "Telemetry persisted successfully."}), 201
    return jsonify({"error": "Failed to persist telemetry in database."}), 500


@app.route("/api/iot/telemetry/history", methods=["GET"])
def telemetry_history():
    """Query telemetry history using a time window and pagination."""
    try:
        minutes = max(1, int(request.args.get("minutes", 60)))
        limit = max(1, min(int(request.args.get("limit", 100)), 500))
        offset = max(0, int(request.args.get("offset", 0)))
    except ValueError:
        return jsonify(
            {"error": "Parameters minutes, limit, and offset must be integers."}
        ), 400

    records = get_telemetry_history(minutes=minutes, limit=limit, offset=offset)
    return jsonify(
        {
            "window_minutes": minutes,
            "limit": limit,
            "offset": offset,
            "total_returned": len(records),
            "data": records,
        }
    ), 200


# ==========================================
# SPRINT 3 - UNIQUE TRACEABILITY (COBOT G2)
# ==========================================

@app.route("/api/mes/traceability", methods=["POST"])
def create_traceability():
    """Record cobot inspection events enforcing uniqueness via correlation_id."""
    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"error": "Invalid or empty JSON payload."}), 400

    correlation_id = payload.get("correlation_id") or payload.get("correlationId")
    qr_code = payload.get("qr_code") or payload.get("qrCode")
    inspection_result = payload.get("inspection_result") or payload.get("resultado")

    if not correlation_id or not qr_code or not inspection_result:
        return jsonify(
            {
                "error": (
                    "Required fields: correlation_id, qr_code (or qrCode), "
                    "and inspection_result (or resultado)."
                )
            }
        ), 400

    status_op, detail = insert_piece_traceability(payload)
    if status_op == "OK":
        return jsonify(
            {"message": "Traceability event recorded.", "record": detail}
        ), 201
    if status_op == "DUPLICATE":
        return jsonify({"error": detail}), 409
    return jsonify({"error": "Failed to record traceability.", "detail": detail}), 500


@app.route("/api/mes/traceability", methods=["GET"])
def list_traceability():
    """Query traceability history by piece QR code."""
    qr_code = request.args.get("qr_code") or request.args.get("qrCode")
    if not qr_code:
        return jsonify({"error": "Query parameter qr_code (or qrCode) is required."}), 400

    events = get_traceability_by_qrcode(qr_code)
    return jsonify({"qr_code": qr_code, "total": len(events), "events": events}), 200


# ==========================================
# SPRINT 3 - OEE ENGINE (REST + SSE)
# ==========================================

@app.route("/api/mes/oee", methods=["GET"])
@app.route("/api/v1/mes/oee/dashboard", methods=["GET"])
def api_mes_oee_realtime():
    """Return rolling-window OEE (default 5 min) with optional history persistence."""
    try:
        window = max(1, int(request.args.get("window", 5)))
    except ValueError:
        return jsonify({"error": "Parameter window must be an integer (minutes)."}), 400

    persist = str(request.args.get("persist", "false")).lower() == "true"
    result = calculate_oee_window(window_minutes=window, persist=persist)

    if result is None:
        return jsonify({"error": "Failed to calculate OEE from database."}), 500
    return jsonify(result), 200


@app.route("/api/mes/oee/stream", methods=["GET"])
def api_mes_oee_stream():
    """
    SSE endpoint (text/event-stream):
    - Publishes recalculated OEE every 5 seconds
    - Sends heartbeat comment every 15 seconds
    """
    try:
        window = max(1, int(request.args.get("window", 5)))
    except ValueError:
        window = 5

    @stream_with_context
    def event_generator():
        cycle = 0
        try:
            while True:
                cycle += 1
                oee_data = calculate_oee_window(window_minutes=window, persist=False)

                if oee_data:
                    event_payload = {
                        "timestamp": oee_data["timestamp"],
                        "availability": oee_data["availability"],
                        "performance": oee_data["performance"],
                        "quality": oee_data["quality"],
                        "oee": oee_data["oee"],
                        "window": oee_data["window"],
                    }
                    yield f"event: oee\ndata: {json.dumps(event_payload)}\n\n"

                if cycle % 3 == 0:
                    yield ": heartbeat\n\n"

                time.sleep(5)
        except GeneratorExit:
            return

    headers = {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return Response(event_generator(), headers=headers)


# ==========================================
# SPRINT 3 - PRODUCTION ORDERS & INVENTORY
# ==========================================

@app.route("/api/v1/mes/orders", methods=["POST"])
def api_create_order():
    """Create a new Production Order with initial status PENDING."""
    payload = request.get_json(silent=True) or {}
    product_type = payload.get("product_type") or payload.get("produto")

    if not product_type:
        return jsonify({"error": "Field 'product_type' is required."}), 400

    raw_qty = payload.get("quantity_requested", payload.get("quantidade_meta", 10))
    try:
        quantity_requested = int(raw_qty)
        if quantity_requested <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"error": "'quantity_requested' must be a positive integer."}), 400

    order_id = payload.get("id") or payload.get("order_id")
    order, error = create_production_order(
        product_type=product_type,
        quantity_requested=quantity_requested,
        order_id=order_id,
    )

    if error:
        return jsonify({"error": "Failed to create production order.", "detail": error}), 500
    return jsonify({"message": "Production order created.", "order": order}), 201


@app.route("/api/v1/mes/orders/<string:order_id>/status", methods=["PATCH"])
def api_update_order_status(order_id):
    """Transition order status: PENDING -> IN_PROGRESS -> COMPLETED."""
    payload = request.get_json(silent=True) or {}
    if not payload.get("status"):
        return jsonify({"error": "Field 'status' is required."}), 400

    new_status = str(payload["status"]).strip().upper()
    if new_status not in ALLOWED_ORDER_STATUSES:
        return jsonify(
            {
                "error": (
                    "Allowed statuses: PENDING, IN_PROGRESS, COMPLETED, "
                    "CANCELLED, FAILED (aliases: RUNNING, ACTIVE)."
                )
            }
        ), 400

    order, error = update_production_order_status(order_id, new_status)
    if error:
        err_lower = error.lower()
        status_code = 404 if "not found" in err_lower else 400 if "invalid" in err_lower else 500
        return jsonify({"error": error}), status_code

    effective_status = order.get("status", new_status)
    response_body = {
        "message": f"Order {order_id} updated to {effective_status}.",
        "order": order,
    }

    if effective_status == "COMPLETED":
        expedition, exp_error = process_expedition_and_deduct_stock()
        response_body["expedition"] = (
            expedition if not exp_error else {"warning": exp_error}
        )

    return jsonify(response_body), 200


@app.route("/api/v1/mes/inventory", methods=["GET"])
def api_get_inventory():
    """Return current balances of raw materials and expedited items."""
    items = get_inventory_stock()
    return jsonify({"total_items": len(items), "inventory": items}), 200


@app.route("/api/v1/mes/expedition", methods=["POST"])
def api_expedition():
    """Deduct raw material and send StorageId: 2 allocation to Stock Manager."""
    payload = request.get_json(silent=True) or {}
    item_code = payload.get("item_code", "MAT-RAW-01")
    position = payload.get("position", 1)
    item_name = payload.get("item_name") or payload.get("item", "Produced_Box")

    result, error = process_expedition_and_deduct_stock(
        item_code=item_code,
        position=position,
        item_name=item_name,
    )
    if error:
        return jsonify({"error": error}), 400
    return jsonify({"message": "Expedition processed successfully.", "details": result}), 200


# ==========================================
# SERVER ENTRYPOINT
# ==========================================

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    debug_mode = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    app.run(host="0.0.0.0", port=port, debug=debug_mode, threaded=True)