import logging
import os
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv
from supabase import Client, create_client

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

VALID_ORDER_STATUSES = {"PENDING", "IN_PROGRESS", "COMPLETED", "CANCELLED", "FAILED"}
VALID_MACHINE_STATES = {"STOPPED", "RUNNING", "PAUSED", "EMERGENCY", "ALARM"}
VALID_PIECE_STATUSES = {"RAW_MATERIAL", "IN_PROCESSING", "INSPECTED_OK", "INSPECTED_NOK", "EXPEDITED"}

STATUS_ALIASES = {
    "ACTIVE": "IN_PROGRESS",
    "RUNNING": "IN_PROGRESS",
}

supabase: Client | None = None
if SUPABASE_URL and SUPABASE_KEY:
    try:
        supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
    except Exception as exc:
        logger.error("Failed to initialize Supabase client: %s", exc)
else:
    logger.warning("SUPABASE_URL or SUPABASE_KEY is missing from environment variables.")


def _normalize_order_status(status: str) -> str:
    upper = str(status or "").strip().upper()
    return STATUS_ALIASES.get(upper, upper)


def _normalize_machine_state(raw_state, motor_on: bool, emergency: bool) -> str:
    if emergency:
        return "EMERGENCY"
    if raw_state:
        upper = str(raw_state).strip().upper()
        if upper in VALID_MACHINE_STATES:
            return upper
        if upper in {"OK", "ACTIVE"}:
            return "RUNNING" if motor_on else "STOPPED"
        if upper in {"FAULT", "ERROR"}:
            return "ALARM"
    return "RUNNING" if motor_on else "STOPPED"


def _normalize_inspection(raw_result) -> tuple[str, str]:
    upper = str(raw_result or "PENDING").strip().upper()
    if upper in {"OK", "INSPECTED_OK", "PASS", "PASSED"}:
        return "OK", "INSPECTED_OK"
    if upper in {"NOK", "INSPECTED_NOK", "FAIL", "FAILED", "REJECTED"}:
        return "NOK", "INSPECTED_NOK"
    return "PENDING", "IN_PROCESSING"


# ==========================================
# OEE & PRODUCTION ORDERS
# ==========================================

def get_latest_oee_metrics():
    """Return the most recent OEE record from oee_metrics_hourly."""
    if not supabase:
        return None
    try:
        response = (
            supabase.table("oee_metrics_hourly")
            .select("*")
            .order("timestamp", desc=True)
            .limit(1)
            .execute()
        )
        return response.data[0] if response.data else None
    except Exception as exc:
        logger.error("Error fetching latest OEE metrics: %s", exc)
        return None


def get_active_production_orders():
    """Return all production orders currently IN_PROGRESS."""
    if not supabase:
        return []
    try:
        response = (
            supabase.table("production_orders")
            .select("*")
            .eq("status", "IN_PROGRESS")
            .order("created_at", desc=False)
            .execute()
        )
        return response.data or []
    except Exception as exc:
        logger.error("Error fetching active production orders: %s", exc)
        return []


def create_production_order(product_type, quantity_requested=10, order_id=None):
    """Create a new Production Order with initial status PENDING."""
    if not supabase:
        return None, "Supabase client not initialized"
    try:
        qty = int(quantity_requested)
        if qty <= 0:
            return None, "quantity_requested must be greater than zero"

        new_order = {
            "product_type": str(product_type),
            "quantity_requested": qty,
            "quantity_produced": 0,
            "quantity_defective": 0,
            "status": "PENDING",
        }
        if order_id:
            new_order["id"] = str(order_id)

        response = supabase.table("production_orders").insert(new_order).execute()
        return response.data[0], None
    except Exception as exc:
        logger.error("Error creating production order: %s", exc)
        return None, str(exc)


def update_production_order_status(order_id, new_status):
    """Update the status of a production order (PENDING -> IN_PROGRESS -> COMPLETED)."""
    if not supabase:
        return None, "Supabase client not initialized"

    normalized_status = _normalize_order_status(new_status)
    if normalized_status not in VALID_ORDER_STATUSES:
        return None, f"Invalid status '{new_status}'. Allowed: {sorted(VALID_ORDER_STATUSES)}"

    try:
        now_utc = datetime.now(timezone.utc).isoformat()
        update_fields = {"status": normalized_status}

        if normalized_status == "IN_PROGRESS":
            update_fields["start_time"] = now_utc
        elif normalized_status in {"COMPLETED", "CANCELLED", "FAILED"}:
            update_fields["end_time"] = now_utc

        response = (
            supabase.table("production_orders")
            .update(update_fields)
            .eq("id", order_id)
            .execute()
        )
        if not response.data:
            return None, "Production order not found"
        return response.data[0], None
    except Exception as exc:
        logger.error("Error updating production order status: %s", exc)
        return None, str(exc)


def increment_active_order(defective=False):
    """Increment quantity_produced (and optionally quantity_defective) on the active order."""
    if not supabase:
        return False
    try:
        response = (
            supabase.table("production_orders")
            .select("*")
            .eq("status", "IN_PROGRESS")
            .order("created_at", desc=False)
            .limit(1)
            .execute()
        )
        if not response.data:
            logger.info("No active production order found to increment.")
            return False

        active_order = response.data[0]
        update_fields = {
            "quantity_produced": active_order.get("quantity_produced", 0) + 1
        }
        if defective:
            update_fields["quantity_defective"] = active_order.get("quantity_defective", 0) + 1

        update_resp = (
            supabase.table("production_orders")
            .update(update_fields)
            .eq("id", active_order["id"])
            .execute()
        )
        return len(update_resp.data) > 0
    except Exception as exc:
        logger.error("Error incrementing active production order: %s", exc)
        return False


# ==========================================
# TRACEABILITY & TELEMETRY
# ==========================================

def update_piece_status(qr_code, station, status):
    """Update the latest traceability record for a qr_code, or insert a new one."""
    if not supabase:
        return False

    normalized_status = str(status or "IN_PROCESSING").strip().upper()
    if normalized_status not in VALID_PIECE_STATUSES:
        normalized_status = "IN_PROCESSING"

    try:
        existing = (
            supabase.table("pieces_traceability")
            .select("id")
            .eq("qr_code", qr_code)
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        if existing.data:
            response = (
                supabase.table("pieces_traceability")
                .update({"current_station": station, "status": normalized_status})
                .eq("id", existing.data[0]["id"])
                .execute()
            )
        else:
            response = (
                supabase.table("pieces_traceability")
                .insert(
                    {
                        "qr_code": qr_code,
                        "current_station": station,
                        "status": normalized_status,
                    }
                )
                .execute()
            )
        return len(response.data) > 0
    except Exception as exc:
        logger.error("Error updating/inserting piece status: %s", exc)
        return False


def insert_piece_traceability(payload):
    """Insert a cobot/vision inspection event enforcing uniqueness on correlation_id."""
    if not supabase:
        return "ERROR", "Supabase client not initialized"
    try:
        now_utc = datetime.now(timezone.utc).isoformat()
        raw_result = payload.get("inspection_result", payload.get("resultado", "PENDING"))
        inspection_result, piece_status = _normalize_inspection(raw_result)

        record = {
            "correlation_id": payload.get("correlation_id") or payload.get("correlationId"),
            "qr_code": payload.get("qr_code") or payload.get("qrCode"),
            "order_id": payload.get("order_id") or payload.get("orderId"),
            "current_station": payload.get("current_station")
            or payload.get("station")
            or payload.get("estacao", "ASSEMBLY_STATION"),
            "inspection_result": inspection_result,
            "quality_score": payload.get(
                "quality_score",
                payload.get("pontuacaoQualidade", payload.get("pontuacao_qualidade")),
            ),
            "status": piece_status,
            "entry_time": payload.get("entry_time", payload.get("entrada_em", now_utc)),
            "exit_time": payload.get("exit_time", payload.get("saida_em", now_utc)),
        }

        response = supabase.table("pieces_traceability").insert(record).execute()
        return "OK", response.data[0]
    except Exception as exc:
        err_msg = str(exc)
        if "23505" in err_msg or "duplicate key" in err_msg.lower():
            return "DUPLICATE", "correlation_id already registered"
        logger.error("Error inserting piece traceability: %s", exc)
        return "ERROR", err_msg


def get_traceability_by_qrcode(qr_code):
    """Return all traceability events associated with a qr_code."""
    if not supabase:
        return []
    try:
        response = (
            supabase.table("pieces_traceability")
            .select("*")
            .eq("qr_code", qr_code)
            .order("created_at", desc=True)
            .execute()
        )
        return response.data or []
    except Exception as exc:
        logger.error("Error querying traceability by QR code: %s", exc)
        return []


def insert_telemetry_log(payload):
    """Persist PLC telemetry JSON envelope into telemetry_logs with UTC timestamp."""
    if not supabase:
        return False
    try:
        motor_on = bool(
            payload.get(
                "motor_on",
                payload.get("motorLigado", payload.get("motorEsteira1", False)),
            )
        )
        emergency = bool(
            payload.get(
                "emergency_pressed",
                payload.get("emergencia", payload.get("emergenciaEstoque", False)),
            )
        )

        raw_state = payload.get("machine_state", payload.get("status"))
        if raw_state is None and "statusEstoqueOk" in payload:
            raw_state = "OK" if payload["statusEstoqueOk"] else "FAULT"

        machine_state = _normalize_machine_state(raw_state, motor_on, emergency)

        record = {
            "timestamp": payload.get("timestamp") or datetime.now(timezone.utc).isoformat(),
            "station": payload.get("station", payload.get("estacao", "STOCK_STATION")),
            "machine_state": machine_state,
            "motor_on": motor_on,
            "belt_speed": float(payload.get("belt_speed", payload.get("velocidadeEsteira", 0.0))),
            "current_piece": payload.get("current_piece", payload.get("pecaAtual", payload.get("peca_atual"))),
            "stock_position": payload.get("stock_position", payload.get("posEstoque", payload.get("pos_estoque"))),
            "gripper_closed": bool(
                payload.get("gripper_closed", payload.get("garraFechada", payload.get("garra_fechada", False)))
            ),
            "start_button_pressed": bool(payload.get("start_button_pressed", False)),
            "stop_button_pressed": bool(payload.get("stop_button_pressed", False)),
            "emergency_pressed": emergency,
            "reset_pressed": bool(payload.get("reset_pressed", False)),
            "raw_payload": payload,
        }

        response = supabase.table("telemetry_logs").insert(record).execute()
        return len(response.data) > 0
    except Exception as exc:
        logger.error("Error inserting telemetry log: %s", exc)
        return False


def get_telemetry_history(minutes=60, limit=100, offset=0):
    """Fetch paginated telemetry history within the requested time window."""
    if not supabase:
        return []
    try:
        safe_minutes = max(1, int(minutes))
        safe_limit = max(1, min(int(limit), 1000))
        safe_offset = max(0, int(offset))

        time_threshold = (datetime.now(timezone.utc) - timedelta(minutes=safe_minutes)).isoformat()
        response = (
            supabase.table("telemetry_logs")
            .select("*")
            .gte("timestamp", time_threshold)
            .order("timestamp", desc=True)
            .range(safe_offset, safe_offset + safe_limit - 1)
            .execute()
        )
        return response.data or []
    except Exception as exc:
        logger.error("Error fetching telemetry history: %s", exc)
        return []


# ==========================================
# OEE ENGINE & INVENTORY EXPEDITION
# ==========================================

def calculate_oee_window(window_minutes=5, persist=False):
    """
    Calculate OEE = Availability x Performance x Quality
    over a rolling window using telemetry_logs and pieces_traceability.
    """
    if not supabase:
        return None

    safe_window = max(1, int(window_minutes))
    now_utc = datetime.now(timezone.utc)
    window_start = now_utc - timedelta(minutes=safe_window)
    iso_start = window_start.isoformat()
    iso_now = now_utc.isoformat()

    nominal_cadence = float(os.environ.get("OEE_NOMINAL_CADENCE_PER_MIN", "1.0"))

    try:
        tel_resp = (
            supabase.table("telemetry_logs")
            .select("motor_on, emergency_pressed, machine_state")
            .gte("timestamp", iso_start)
            .execute()
        )
        telemetry_rows = tel_resp.data or []
        total_readings = len(telemetry_rows)

        if total_readings > 0:
            running_readings = sum(
                1
                for row in telemetry_rows
                if (row.get("motor_on") or row.get("machine_state") == "RUNNING")
                and not row.get("emergency_pressed")
            )
            availability_ratio = running_readings / total_readings
        else:
            availability_ratio = 0.0

        trace_resp = (
            supabase.table("pieces_traceability")
            .select("inspection_result, status")
            .gte("created_at", iso_start)
            .in_("inspection_result", ["OK", "NOK"])
            .execute()
        )
        inspections = trace_resp.data or []
        total_inspected = len(inspections)
        good_pieces = sum(1 for row in inspections if row.get("inspection_result") == "OK")
        defective_pieces = sum(1 for row in inspections if row.get("inspection_result") == "NOK")

        quality_ratio = (good_pieces / total_inspected) if total_inspected > 0 else 0.0

        operating_minutes = safe_window * availability_ratio
        theoretical_pieces = operating_minutes * nominal_cadence
        performance_ratio = (
            min(1.0, total_inspected / theoretical_pieces) if theoretical_pieces > 0 else 0.0
        )

        oee_ratio = availability_ratio * performance_ratio * quality_ratio

        availability_pct = round(availability_ratio * 100, 2)
        performance_pct = round(performance_ratio * 100, 2)
        quality_pct = round(quality_ratio * 100, 2)
        oee_pct = round(oee_ratio * 100, 2)

        if persist:
            supabase.table("oee_metrics_hourly").insert(
                {
                    "timestamp": iso_now,
                    "window_start": iso_start,
                    "window_end": iso_now,
                    "availability": availability_pct,
                    "performance": performance_pct,
                    "quality": quality_pct,
                    "oee_score": oee_pct,
                    "total_produced": total_inspected,
                    "good_produced": good_pieces,
                    "defective_produced": defective_pieces,
                }
            ).execute()

        return {
            "timestamp": iso_now,
            "availability": availability_pct,
            "performance": performance_pct,
            "quality": quality_pct,
            "oee": oee_pct,
            "window": f"{safe_window}m",
            "details": {
                "telemetry_readings": total_readings,
                "pieces_inspected": total_inspected,
                "good_pieces": good_pieces,
                "defective_pieces": defective_pieces,
                "nominal_cadence_per_min": nominal_cadence,
            },
        }
    except Exception as exc:
        logger.error("Error calculating OEE: %s", exc)
        return None


def get_inventory_stock():
    """Return all inventory items and current balances from inventory_stock."""
    if not supabase:
        return []
    try:
        response = supabase.table("inventory_stock").select("*").order("item_code").execute()
        return response.data or []
    except Exception as exc:
        logger.error("Error querying inventory stock: %s", exc)
        return []


def process_expedition_and_deduct_stock(
    item_code="MAT-RAW-01", position=1, item_name="Produced_Box"
):
    """
    1. Deduct 1 unit from raw material in inventory_stock.
    2. Register/increment the expedited finished good under storage_id=2.
    3. Send POST /api/blocks to the local Stock Manager if STOCK_MANAGER_URL is configured.
    """
    if not supabase:
        return None, "Supabase client not initialized"

    try:
        raw_lookup = (
            supabase.table("inventory_stock")
            .select("*")
            .eq("item_code", item_code)
            .execute()
        )
        if not raw_lookup.data:
            return None, f"Raw material '{item_code}' not found in inventory_stock"

        raw_item = raw_lookup.data[0]
        previous_qty = raw_item.get("quantity", 0)
        if previous_qty <= 0:
            return None, f"Insufficient balance for raw material '{item_code}'"

        new_qty = previous_qty - 1
        supabase.table("inventory_stock").update({"quantity": new_qty}).eq(
            "id", raw_item["id"]
        ).execute()

        finished_code = f"EXP_{str(item_name).strip().upper().replace(' ', '_')}"
        finished_lookup = (
            supabase.table("inventory_stock")
            .select("*")
            .eq("item_code", finished_code)
            .execute()
        )
        if finished_lookup.data:
            finished_item = finished_lookup.data[0]
            supabase.table("inventory_stock").update(
                {
                    "quantity": finished_item.get("quantity", 0) + 1,
                    "storage_id": 2,
                }
            ).eq("id", finished_item["id"]).execute()
        else:
            supabase.table("inventory_stock").insert(
                {
                    "item_code": finished_code,
                    "item_name": f"Expedited: {item_name}",
                    "description": f"Expedited item registered via MES: {item_name}",
                    "category": "FINISHED_GOOD",
                    "quantity": 1,
                    "min_quantity": 0,
                    "unit": "UNIT",
                    "storage_id": 2,
                    "location": "EXPEDITION_STATION",
                }
            ).execute()

        payload_blocks = {
            "position": int(position),
            "StorageId": 2,
            "item": item_name,
        }
        stock_manager_url = os.environ.get("STOCK_MANAGER_URL")
        bench_status = "not_configured_in_env"

        if stock_manager_url:
            try:
                local_resp = requests.post(
                    f"{stock_manager_url.rstrip('/')}/api/blocks",
                    json=payload_blocks,
                    timeout=3,
                )
                bench_status = f"sent_http_{local_resp.status_code}"
            except Exception as local_err:
                bench_status = f"local_connection_error: {local_err}"

        return {
            "deducted_item_code": item_code,
            "previous_balance": previous_qty,
            "current_balance": new_qty,
            "expedited_item_code": finished_code,
            "payload_blocks": payload_blocks,
            "local_stock_manager": bench_status,
        }, None
    except Exception as exc:
        logger.error("Error processing expedition/stock deduction: %s", exc)
        return None, str(exc)


# ==========================================
# CONNECTION SELF-TEST
# ==========================================

if __name__ == "__main__":
    print("=" * 70)
    print("   SUPABASE HTTPS CONNECTION TEST - INDUSTRY 4.0 WEB APPLICATION")
    print("=" * 70)

    if not supabase:
        print("FAILED: Supabase client not initialized. Check SUPABASE_URL and SUPABASE_KEY.")
        raise SystemExit(1)

    try:
        test_resp = supabase.table("production_orders").select("id, status").limit(5).execute()
        active_orders = get_active_production_orders()
        print(
            f"OK: Connection succeeded! Sample orders: {len(test_resp.data or [])} | "
            f"Active (IN_PROGRESS): {len(active_orders)}"
        )
    except Exception as exc:
        print(f"FAILED: Could not query Supabase ({exc})")
        raise SystemExit(1)