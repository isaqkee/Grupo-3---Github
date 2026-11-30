import json
import time
from flask import Flask, jsonify, request, Response, stream_with_context
from db_connection import (
    get_active_production_orders,
    get_latest_oee_metrics,
    update_piece_status,
    increment_active_order,
    insert_telemetry_log,
    get_telemetry_history,
    insert_piece_traceability,
    get_traceability_by_qrcode,
    calculate_oee_window,
    create_production_order,
    update_production_order_status,
    get_inventory_stock,
    process_expedition_and_deduct_stock
)

app = Flask(__name__)

# ==========================================
# ROTAS DA API - SPRINT 1 & 2 (LEGADO ATIVO)
# ==========================================

@app.route('/', methods=['GET'])
def index():
    """Rota de boas-vindas / Health check."""
    return jsonify({
        "status": "online",
        "microsservico": "API MES - Grupo 3",
        "endpoints_disponiveis": [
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
            "/api/v1/mes/orders/<id>/status (PATCH)",
            "/api/v1/mes/inventory (GET)",
            "/api/v1/mes/expedition (POST)"
        ]
    }), 200


@app.route('/api/oee', methods=['GET'])
def api_get_oee():
    """Retorna os dados do OEE para o Dashboard (Grupo 4)."""
    oee_data = get_latest_oee_metrics()

    if oee_data:
        return jsonify(oee_data), 200
    return jsonify({"erro": "Nenhum dado de OEE encontrado ou falha na base de dados."}), 503


@app.route('/api/ordens', methods=['GET'])
def api_get_ordens():
    """Retorna a lista de Ordens de Produção ativas."""
    orders = get_active_production_orders()
    return jsonify({"ordens_ativas": orders, "total": len(orders)}), 200


@app.route('/api/rastreabilidade', methods=['POST'])
def api_atualizar_peca():
    """
    Recebe um sinal do Cobot/Câmara (Grupo 2) para atualizar o estado da peça (Sprint 2).
    """
    dados = request.get_json(silent=True)

    if not dados or not all(k in dados for k in ("qr_code", "estacao", "status")):
        return jsonify({"erro": "Dados incompletos. Envie qr_code, estacao e status."}), 400

    sucesso = update_piece_status(dados["qr_code"], dados["estacao"], dados["status"])

    if sucesso:
        if str(dados.get("status", "")).upper() == "APROVADA":
            increment_active_order()

        return jsonify({"mensagem": f"Peça {dados['qr_code']} processada e produção atualizada!"}), 200

    return jsonify({"erro": "Falha ao atualizar a peça na base de dados."}), 500


# ==========================================
# SPRINT 3 - TELEMETRIA (IOT-SERVICE)
# ==========================================

@app.route('/api/iot/telemetry', methods=['POST'])
def ingest_telemetry():
    """Persiste o envelope JSON de telemetria (G1) em telemetry_logs."""
    dados = request.get_json(silent=True)
    if not dados:
        return jsonify({"erro": "Payload JSON inválido ou vazio."}), 400

    sucesso = insert_telemetry_log(dados)
    if sucesso:
        return jsonify({"mensagem": "Telemetria persistida com sucesso."}), 201
    return jsonify({"erro": "Falha ao persistir telemetria na base de dados."}), 500


@app.route('/api/iot/telemetry/history', methods=['GET'])
def telemetry_history():
    """Consulta o histórico de telemetria com janela temporal e paginação."""
    try:
        minutes = int(request.args.get('minutes', 60))
        limit = min(int(request.args.get('limit', 100)), 500)
        offset = int(request.args.get('offset', 0))
    except ValueError:
        return jsonify({"erro": "Parâmetros minutes, limit e offset devem ser inteiros."}), 400

    registros = get_telemetry_history(minutes=minutes, limit=limit, offset=offset)
    return jsonify({
        "janela_minutos": minutes,
        "limit": limit,
        "offset": offset,
        "total_retornado": len(registros),
        "dados": registros
    }), 200


# ==========================================
# SPRINT 3 - RASTREABILIDADE ÚNICA (COBOT G2)
# ==========================================

@app.route('/api/mes/traceability', methods=['POST'])
def create_traceability():
    """Regista eventos de inspeção do cobot garantindo unicidade por correlation_id."""
    dados = request.get_json(silent=True)
    if not dados:
        return jsonify({"erro": "Payload JSON inválido ou vazio."}), 400

    qr_code = dados.get("qrCode") or dados.get("qr_code")
    if not dados.get("correlation_id") or not qr_code or not dados.get("resultado"):
        return jsonify({
            "erro": "Campos obrigatórios: correlation_id, qrCode (ou qr_code) e resultado."
        }), 400

    status_op, detalhe = insert_piece_traceability(dados)
    if status_op == "OK":
        return jsonify({"mensagem": "Evento de rastreabilidade registado.", "registro": detalhe}), 201
    if status_op == "DUPLICATE":
        return jsonify({"erro": detalhe}), 409
    return jsonify({"erro": "Falha ao gravar rastreabilidade.", "detalhe": detalhe}), 500


@app.route('/api/mes/traceability', methods=['GET'])
def list_traceability():
    """Consulta o histórico de rastreabilidade pelo código QR da peça."""
    qr_code = request.args.get('qrCode') or request.args.get('qr_code')
    if not qr_code:
        return jsonify({"erro": "Informe o parâmetro qrCode na consulta."}), 400

    eventos = get_traceability_by_qrcode(qr_code)
    return jsonify({
        "qrCode": qr_code,
        "total": len(eventos),
        "eventos": eventos
    }), 200


# ==========================================
# SPRINT 3 - MOTOR DE OEE (REST + SSE)
# ==========================================

@app.route('/api/mes/oee', methods=['GET'])
@app.route('/api/v1/mes/oee/dashboard', methods=['GET'])
def api_mes_oee_realtime():
    """Retorna o OEE calculado em janela deslizante (padrão 5 min) e permite gravar histórico."""
    try:
        window = int(request.args.get('window', 5))
    except ValueError:
        return jsonify({"erro": "Parâmetro window deve ser inteiro (minutos)."}), 400

    persist = str(request.args.get('persist', 'false')).lower() == 'true'
    resultado = calculate_oee_window(window_minutes=window, persist=persist)

    if resultado is None:
        return jsonify({"erro": "Falha ao calcular OEE na base de dados."}), 500
    return jsonify(resultado), 200


@app.route('/api/mes/oee/stream', methods=['GET'])
def api_mes_oee_stream():
    """
    Endpoint SSE (text/event-stream):
    - Publica OEE recalculado a cada 5s
    - Envia heartbeat a cada 15s
    """
    try:
        window = int(request.args.get('window', 5))
    except ValueError:
        window = 5

    @stream_with_context
    def event_generator():
        ciclo = 0
        try:
            while True:
                ciclo += 1
                dados_oee = calculate_oee_window(window_minutes=window, persist=False)

                if dados_oee:
                    evento = {
                        "timestamp": dados_oee["timestamp"],
                        "disponibilidade": dados_oee["disponibilidade"],
                        "performance": dados_oee["performance"],
                        "qualidade": dados_oee["qualidade"],
                        "oee": dados_oee["oee"],
                        "janela": dados_oee["janela"]
                    }
                    yield f"event: oee\ndata: {json.dumps(evento)}\n\n"

                if ciclo % 3 == 0:
                    yield ": heartbeat\n\n"

                time.sleep(5)
        except GeneratorExit:
            return

    headers = {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no"
    }
    return Response(event_generator(), headers=headers)


# ==========================================
# SPRINT 3 - GESTÃO DE OPS E STOCK
# ==========================================

@app.route('/api/v1/mes/orders', methods=['POST'])
def api_create_order():
    """Cria uma nova Ordem de Produção com estado inicial PENDING."""
    dados = request.get_json(silent=True)
    if not dados or not dados.get("produto"):
        return jsonify({"erro": "Informe pelo menos o campo 'produto'."}), 400

    quantidade_meta = dados.get("quantidade_meta", 10)
    ordem, erro = create_production_order(dados["produto"], quantidade_meta)

    if erro:
        return jsonify({"erro": "Falha ao criar OP.", "detalhe": erro}), 500
    return jsonify({"mensagem": "Ordem de produção criada.", "ordem": ordem}), 201


@app.route('/api/v1/mes/orders/<int:order_id>/status', methods=['PATCH'])
def api_update_order_status(order_id):
    """Avança o estado da OP: PENDING -> RUNNING -> COMPLETED."""
    dados = request.get_json(silent=True)
    if not dados or not dados.get("status"):
        return jsonify({"erro": "Informe o campo 'status'."}), 400

    novo_status = str(dados["status"]).upper()
    if novo_status not in ("PENDING", "RUNNING", "COMPLETED", "ACTIVE"):
        return jsonify({"erro": "Estado permitido: PENDING, RUNNING, COMPLETED ou ACTIVE."}), 400

    ordem, erro = update_production_order_status(order_id, novo_status)
    if erro:
        codigo = 404 if "não encontrada" in erro else 500
        return jsonify({"erro": erro}), codigo

    resposta = {"mensagem": f"OP {order_id} atualizada para {novo_status}.", "ordem": ordem}

    if novo_status == "COMPLETED":
        baixa, erro_baixa = process_expedition_and_deduct_stock()
        resposta["expedicao"] = baixa if not erro_baixa else {"aviso": erro_baixa}

    return jsonify(resposta), 200


@app.route('/api/v1/mes/inventory', methods=['GET'])
def api_get_inventory():
    """Consulta o saldo atual de insumos e itens expedidos."""
    itens = get_inventory_stock()
    return jsonify({"total_itens": len(itens), "estoque": itens}), 200


@app.route('/api/v1/mes/expedition', methods=['POST'])
def api_expedition():
    """Executa baixa de insumo e envia alocação StorageId: 2 para o Gestor de Stock."""
    dados = request.get_json(silent=True) or {}
    item_code = dados.get("item_code", "RAW_MAT_A")
    position = dados.get("position", 1)
    item_name = dados.get("item", "Caixa_Produzida")

    resultado, erro = process_expedition_and_deduct_stock(
        item_code=item_code,
        position=position,
        item_name=item_name
    )
    if erro:
        return jsonify({"erro": erro}), 400
    return jsonify({"mensagem": "Expedição processada com sucesso.", "detalhes": resultado}), 200


# ==========================================
# INICIALIZAÇÃO DO SERVIDOR
# ==========================================
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)