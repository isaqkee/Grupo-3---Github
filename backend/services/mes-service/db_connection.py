import os
import requests
from dotenv import load_dotenv
from supabase import create_client, Client
from datetime import datetime, timezone, timedelta

# Carrega as variáveis do ficheiro .env
load_dotenv()

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

# Inicializa o cliente Supabase (Comunicação via HTTPS / Porta 443 - Imune a bloqueios)
try:
    supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
except Exception as e:
    print(f"❌ Erro ao inicializar o Supabase: {e}")
    supabase = None


def get_latest_oee_metrics():
    """Lê os dados de OEE via pedido web seguro."""
    if not supabase:
        return None
    try:
        response = supabase.table('oee_metrics').select('*').order('id', desc=True).limit(1).execute()
        if response.data:
            return response.data[0]
        return None
    except Exception as e:
        print(f"❌ Erro ao buscar OEE: {e}")
        return None


def get_active_production_orders():
    """Lê as ordens de produção ativas (ACTIVE ou RUNNING)."""
    if not supabase:
        return []
    try:
        response = (
            supabase.table('production_orders')
            .select('*')
            .in_('status', ['ACTIVE', 'RUNNING'])
            .execute()
        )
        return response.data
    except Exception as e:
        print(f"❌ Erro ao buscar ordens: {e}")
        return []


def update_piece_status(qr_code, estacao, status):
    """Atualiza o estado de uma peça. Se a peça não existir, cria uma nova."""
    if not supabase:
        return False
    try:
        verificacao = supabase.table('pieces').select('id').eq('qr_code', qr_code).execute()

        if verificacao.data:
            response = supabase.table('pieces').update({
                "estacao": estacao,
                "status": status
            }).eq('qr_code', qr_code).execute()
        else:
            response = supabase.table('pieces').insert({
                "qr_code": qr_code,
                "estacao": estacao,
                "status": status
            }).execute()

        return len(response.data) > 0
    except Exception as e:
        print(f"❌ Erro ao atualizar/inserir peça: {e}")
        return False


def increment_active_order():
    """Procura a ordem de produção ativa (ACTIVE ou RUNNING) e soma +1 à quantidade produzida."""
    if not supabase:
        return False
    try:
        response = (
            supabase.table('production_orders')
            .select('*')
            .in_('status', ['ACTIVE', 'RUNNING'])
            .execute()
        )

        if not response.data:
            print("Nenhuma ordem ativa encontrada para atualizar.")
            return False

        ordem_ativa = response.data[0]
        id_ordem = ordem_ativa['id']
        qtd_atual = ordem_ativa.get('quantidade_produzida', 0)
        nova_qtd = qtd_atual + 1

        update_resp = supabase.table('production_orders').update({
            "quantidade_produzida": nova_qtd
        }).eq('id', id_ordem).execute()

        return len(update_resp.data) > 0
    except Exception as e:
        print(f"❌ Erro ao atualizar ordem de produção: {e}")
        return False


def insert_telemetry_log(payload):
    """Persiste o envelope JSON de telemetria (G1) em telemetry_logs com timestamp UTC."""
    if not supabase:
        return False
    try:
        motor_ligado = payload.get("motorLigado", payload.get("motorEsteira1", False))
        emergencia = payload.get("emergencia", payload.get("emergenciaEstoque", False))

        status = payload.get("status")
        if status is None and "statusEstoqueOk" in payload:
            status = "OK" if payload["statusEstoqueOk"] else "FAULT"

        registro = {
            "timestamp": payload.get("timestamp") or datetime.now(timezone.utc).isoformat(),
            "estacao": payload.get("estacao", "Estoque"),
            "status": status or "RUNNING",
            "motor_ligado": bool(motor_ligado),
            "peca_atual": payload.get("pecaAtual", payload.get("peca_atual")),
            "pos_estoque": payload.get("posEstoque", payload.get("pos_estoque")),
            "garra_fechada": bool(payload.get("garraFechada", payload.get("garra_fechada", False))),
            "emergencia": bool(emergencia),
            "raw_payload": payload
        }

        response = supabase.table("telemetry_logs").insert(registro).execute()
        return len(response.data) > 0
    except Exception as e:
        print(f"❌ Erro ao gravar telemetria: {e}")
        return False


def get_telemetry_history(minutes=60, limit=100, offset=0):
    """Busca o histórico de telemetria dentro da janela solicitada com paginação."""
    if not supabase:
        return []
    try:
        limite_tempo = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
        response = (
            supabase.table("telemetry_logs")
            .select("*")
            .gte("timestamp", limite_tempo)
            .order("timestamp", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
        return response.data
    except Exception as e:
        print(f"❌ Erro ao buscar histórico de telemetria: {e}")
        return []


def insert_piece_traceability(payload):
    """Grava evento de inspeção do cobot garantindo unicidade por correlation_id."""
    if not supabase:
        return "ERROR", "Supabase não inicializado"
    try:
        agora_utc = datetime.now(timezone.utc).isoformat()
        registro = {
            "correlation_id": payload["correlation_id"],
            "qr_code": payload.get("qrCode") or payload.get("qr_code"),
            "estacao": payload.get("estacao", "Montagem"),
            "resultado": payload["resultado"],
            "pontuacao_qualidade": payload.get("pontuacaoQualidade", payload.get("pontuacao_qualidade")),
            "entrada_em": payload.get("entrada_em", agora_utc),
            "saida_em": payload.get("saida_em", agora_utc)
        }

        response = supabase.table("pieces_traceability").insert(registro).execute()
        return "OK", response.data[0]
    except Exception as e:
        erro_texto = str(e)
        if "23505" in erro_texto or "duplicate key" in erro_texto.lower():
            return "DUPLICATE", "correlation_id já registado"
        print(f"❌ Erro ao gravar rastreabilidade: {e}")
        return "ERROR", erro_texto


def get_traceability_by_qrcode(qr_code):
    """Retorna todos os eventos de inspeção vinculados a um qrCode."""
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
        return response.data
    except Exception as e:
        print(f"❌ Erro ao consultar rastreabilidade: {e}")
        return []


# ==========================================
# SPRINT 3 - MOTOR DE OEE, OPS E STOCK
# ==========================================

def calculate_oee_window(window_minutes=5, persist=False):
    """
    Calcula OEE = Disponibilidade x Performance x Qualidade
    na janela deslizante a partir de telemetry_logs e pieces_traceability.
    """
    agora = datetime.now(timezone.utc)
    inicio_janela = agora - timedelta(minutes=window_minutes)
    iso_inicio = inicio_janela.isoformat()
    iso_agora = agora.isoformat()

    cadencia_nominal = float(os.environ.get("OEE_NOMINAL_CADENCE_PER_MIN", "1.0"))

    if not supabase:
        return None

    try:
        tel_resp = (
            supabase.table("telemetry_logs")
            .select("motor_ligado, emergencia, status")
            .gte("timestamp", iso_inicio)
            .execute()
        )
        telemetria = tel_resp.data or []
        total_leituras = len(telemetria)

        if total_leituras > 0:
            leituras_operando = sum(
                1 for row in telemetria
                if row.get("motor_ligado") and not row.get("emergencia")
            )
            disp_ratio = leituras_operando / total_leituras
        else:
            disp_ratio = 0.0

        trace_resp = (
            supabase.table("pieces_traceability")
            .select("resultado")
            .gte("created_at", iso_inicio)
            .execute()
        )
        inspecoes = trace_resp.data or []
        total_inspecionado = len(inspecoes)
        pecas_ok = sum(
            1 for row in inspecoes
            if str(row.get("resultado", "")).upper() == "INSPECTED_OK"
        )

        qual_ratio = (pecas_ok / total_inspecionado) if total_inspecionado > 0 else 0.0

        tempo_operando_min = window_minutes * disp_ratio
        pecas_teoricas = tempo_operando_min * cadencia_nominal
        perf_ratio = min(1.0, total_inspecionado / pecas_teoricas) if pecas_teoricas > 0 else 0.0

        oee_ratio = disp_ratio * perf_ratio * qual_ratio

        disponibilidade_pct = round(disp_ratio * 100, 2)
        performance_pct = round(perf_ratio * 100, 2)
        qualidade_pct = round(qual_ratio * 100, 2)
        oee_pct = round(oee_ratio * 100, 2)

        if persist:
            supabase.table("oee_metrics_hourly").insert({
                "janela_inicio": iso_inicio,
                "janela_fim": iso_agora,
                "disponibilidade": disponibilidade_pct,
                "desempenho": performance_pct,
                "qualidade": qualidade_pct,
                "oee": oee_pct,
                "pecas_produzidas": total_inspecionado,
                "pecas_ok": pecas_ok,
                "pecas_totais": total_inspecionado
            }).execute()

        return {
            "timestamp": iso_agora,
            "disponibilidade": disponibilidade_pct,
            "performance": performance_pct,
            "qualidade": qualidade_pct,
            "oee": oee_pct,
            "janela": f"{window_minutes}m",
            "detalhes": {
                "leituras_telemetria": total_leituras,
                "pecas_inspecionadas": total_inspecionado,
                "pecas_ok": pecas_ok,
                "cadencia_nominal_por_min": cadencia_nominal
            }
        }
    except Exception as e:
        print(f"❌ Erro ao calcular OEE: {e}")
        return None


def create_production_order(produto, quantidade_meta=10):
    """Abre uma nova Ordem de Produção com estado inicial PENDING."""
    if not supabase:
        return None, "Supabase não inicializado"
    try:
        nova_op = {
            "produto": produto,
            "quantidade_pedida": int(quantidade_meta),
            "quantidade_produzida": 0,
            "status": "PENDING"
        }
        response = supabase.table("production_orders").insert(nova_op).execute()
        return response.data[0], None
    except Exception as e:
        print(f"❌ Erro ao criar OP: {e}")
        return None, str(e)


def update_production_order_status(order_id, novo_status):
    """Atualiza o estado de uma OP (PENDING -> RUNNING -> COMPLETED)."""
    if not supabase:
        return None, "Supabase não inicializado"
    try:
        response = (
            supabase.table("production_orders")
            .update({"status": novo_status})
            .eq("id", order_id)
            .execute()
        )
        if not response.data:
            return None, "Ordem de produção não encontrada"
        return response.data[0], None
    except Exception as e:
        print(f"❌ Erro ao atualizar estado da OP: {e}")
        return None, str(e)


def get_inventory_stock():
    """Retorna todos os itens e saldos atuais de inventory_stock."""
    if not supabase:
        return []
    try:
        response = supabase.table("inventory_stock").select("*").order("id").execute()
        return response.data
    except Exception as e:
        print(f"❌ Erro ao consultar stock: {e}")
        return []


def process_expedition_and_deduct_stock(item_code="RAW_MAT_A", position=1, item_name="Caixa_Produzida"):
    """
    1. Dá baixa de 1 unidade na matéria-prima em inventory_stock.
    2. Regista/incrementa o item expedido no StorageId 2.
    3. Envia POST /api/blocks ao Gestor de Stock local se STOCK_MANAGER_URL estiver definida.
    """
    if not supabase:
        return None, "Supabase não inicializado"

    try:
        busca = (
            supabase.table("inventory_stock")
            .select("*")
            .eq("item_code", item_code)
            .execute()
        )
        if not busca.data:
            return None, f"Insumo '{item_code}' não encontrado em inventory_stock"

        insumo = busca.data[0]
        saldo_atual = insumo.get("quantity", 0)
        if saldo_atual <= 0:
            return None, f"Saldo insuficiente para o insumo '{item_code}'"

        novo_saldo = saldo_atual - 1
        agora_utc = datetime.now(timezone.utc).isoformat()

        supabase.table("inventory_stock").update({
            "quantity": novo_saldo,
            "updated_at": agora_utc
        }).eq("id", insumo["id"]).execute()

        acabado_code = f"EXP_{item_name.upper()}"
        busca_acabado = (
            supabase.table("inventory_stock")
            .select("*")
            .eq("item_code", acabado_code)
            .execute()
        )
        if busca_acabado.data:
            reg_acabado = busca_acabado.data[0]
            supabase.table("inventory_stock").update({
                "quantity": reg_acabado.get("quantity", 0) + 1,
                "storage_id": 2,
                "updated_at": agora_utc
            }).eq("id", reg_acabado["id"]).execute()
        else:
            supabase.table("inventory_stock").insert({
                "item_code": acabado_code,
                "descricao": f"Item expedido: {item_name}",
                "quantity": 1,
                "storage_id": 2,
                "updated_at": agora_utc
            }).execute()

        payload_blocks = {
            "position": int(position),
            "StorageId": 2,
            "item": item_name
        }
        stock_manager_url = os.environ.get("STOCK_MANAGER_URL")
        status_bancada = "nao_configurado_no_ambiente"

        if stock_manager_url:
            try:
                resp_local = requests.post(
                    f"{stock_manager_url.rstrip('/')}/api/blocks",
                    json=payload_blocks,
                    timeout=3
                )
                status_bancada = f"enviado_http_{resp_local.status_code}"
            except Exception as err_local:
                status_bancada = f"erro_conexao_local: {err_local}"

        return {
            "insumo_baixado": item_code,
            "saldo_anterior": saldo_atual,
            "saldo_atual": novo_saldo,
            "payload_blocks": payload_blocks,
            "gestor_estoque_local": status_bancada
        }, None
    except Exception as e:
        print(f"❌ Erro na expedição/baixa de stock: {e}")
        return None, str(e)


# ==========================================
# TESTE DE LIGAÇÃO
# ==========================================

if __name__ == '__main__':
    print("======================================================================")
    print("   TESTE DE CONEXÃO HTTPS SUPABASE - APLICAÇÃO WEB INDÚSTRIA 4.0")
    print("======================================================================")

    ordens = get_active_production_orders()
    if ordens is not None:
        print(f"✅ Conexão bem sucedida! Ordens ativas encontradas: {len(ordens)}")
    else:
        print("❌ Falha na conexão ou nenhuma ordem encontrada.")