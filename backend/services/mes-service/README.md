# MES Service — Grupo 3 (Indústria 4.0)

Serviço backend em Python/Flask integrado ao Supabase para gestão de ordens de produção, estoque, telemetria, rastreabilidade de peças e cálculo de OEE em tempo real via Server-Sent Events (SSE).

## Stack e Configuração

* **Runtime / Framework:** Python 3, Flask, `flask-cors`, `python-dotenv`, `requests`, `supabase`
* **Porta padrão:** `5001` (definida em `PORT=5001` no `.env` para evitar conflito com serviços locais na porta `5000`)
* **Banco de dados:** Schema `public` no Supabase (`production_orders`, `inventory_stock`, `telemetry_logs`, `pieces_traceability`, `pieces`, `oee_metrics`, `oee_metrics_hourly`, `users`)

## Como executar

1. Copie `.env.example` para `.env` e preencha `SUPABASE_URL` e `SUPABASE_KEY` (nunca versione o `.env`):
   ```powershell
   Copy-Item .env.example .env