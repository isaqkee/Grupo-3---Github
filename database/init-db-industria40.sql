-- =============================================================================
-- DATABASE INITIALIZATION SCRIPT (PostgreSQL / Supabase)
-- INTEGRATED PROJECT: INDUSTRY 4.0 WEB APPLICATION - PLANT N2 (SMART 4.0)
-- MODULE: GROUP 3 (MES, DATABASE, TRACEABILITY & OEE)
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. ENUMERATED TYPES (IDEMPOTENT)
-- -----------------------------------------------------------------------------

DO $$ BEGIN
    CREATE TYPE user_role AS ENUM ('OPERATOR', 'ENGINEER', 'MANAGER', 'ADMIN');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE order_status AS ENUM ('PENDING', 'IN_PROGRESS', 'COMPLETED', 'CANCELLED', 'FAILED');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE piece_status AS ENUM ('RAW_MATERIAL', 'IN_PROCESSING', 'INSPECTED_OK', 'INSPECTED_NOK', 'EXPEDITED');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE machine_state AS ENUM ('STOPPED', 'RUNNING', 'PAUSED', 'EMERGENCY', 'ALARM');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE inventory_category AS ENUM ('RAW_MATERIAL', 'PACKAGING', 'FINISHED_GOOD');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- -----------------------------------------------------------------------------
-- 2. TRIGGER FUNCTION FOR AUTOMATIC updated_at
-- -----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- -----------------------------------------------------------------------------
-- 3. USERS AND ACCESS PROFILES (IAM - GROUP 5 & GROUP 3)
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sub_id VARCHAR(50) UNIQUE NOT NULL,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(100) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role user_role NOT NULL DEFAULT 'OPERATOR',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- -----------------------------------------------------------------------------
-- 4. PRODUCTION ORDERS (MES - GROUP 3)
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS production_orders (
    id VARCHAR(50) PRIMARY KEY DEFAULT (
        'OP-' || to_char(CURRENT_TIMESTAMP, 'YYYYMMDD-HH24MISS-') || substr(gen_random_uuid()::text, 1, 4)
    ),
    product_type VARCHAR(100) NOT NULL,
    quantity_requested INT NOT NULL CHECK (quantity_requested > 0),
    quantity_produced INT NOT NULL DEFAULT 0 CHECK (quantity_produced >= 0),
    quantity_defective INT NOT NULL DEFAULT 0 CHECK (quantity_defective >= 0),
    status order_status NOT NULL DEFAULT 'PENDING',
    created_by UUID REFERENCES users(id) ON DELETE SET NULL,
    start_time TIMESTAMP WITH TIME ZONE,
    end_time TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_production_orders_status
    ON production_orders (status);

-- -----------------------------------------------------------------------------
-- 5. PIECE TRACEABILITY & COMPUTER VISION (GROUP 2 & GROUP 3)
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS pieces_traceability (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    correlation_id VARCHAR(100) UNIQUE,
    qr_code VARCHAR(100) NOT NULL,
    order_id VARCHAR(50) REFERENCES production_orders(id) ON DELETE SET NULL,
    current_station VARCHAR(50) NOT NULL DEFAULT 'CONVEYOR_INSPECTION',
    inspection_result VARCHAR(20) NOT NULL DEFAULT 'PENDING'
        CHECK (inspection_result IN ('PENDING', 'OK', 'NOK')),
    quality_score NUMERIC(5,2) CHECK (quality_score BETWEEN 0 AND 100),
    status piece_status NOT NULL DEFAULT 'RAW_MATERIAL',
    entry_time TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    exit_time TIMESTAMP WITH TIME ZONE,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_pieces_traceability_qr_code
    ON pieces_traceability (qr_code);

CREATE INDEX IF NOT EXISTS idx_pieces_traceability_order_id
    ON pieces_traceability (order_id);

CREATE INDEX IF NOT EXISTS idx_pieces_traceability_created_at
    ON pieces_traceability (created_at DESC);

DROP TRIGGER IF EXISTS trg_pieces_traceability_updated_at ON pieces_traceability;
CREATE TRIGGER trg_pieces_traceability_updated_at
    BEFORE UPDATE ON pieces_traceability
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

-- -----------------------------------------------------------------------------
-- 6. INVENTORY & EXPEDITION MANAGEMENT (GROUP 3)
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS inventory_stock (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    item_code VARCHAR(50) UNIQUE NOT NULL,
    item_name VARCHAR(100) NOT NULL,
    description TEXT,
    category inventory_category NOT NULL DEFAULT 'RAW_MATERIAL',
    quantity INT NOT NULL DEFAULT 0 CHECK (quantity >= 0),
    min_quantity INT NOT NULL DEFAULT 10 CHECK (min_quantity >= 0),
    unit VARCHAR(20) NOT NULL DEFAULT 'UNIT',
    storage_id INT NOT NULL DEFAULT 1,
    location VARCHAR(50) NOT NULL DEFAULT 'EXPEDITION_STATION',
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_inventory_stock_category
    ON inventory_stock (category);

DROP TRIGGER IF EXISTS trg_inventory_stock_updated_at ON inventory_stock;
CREATE TRIGGER trg_inventory_stock_updated_at
    BEFORE UPDATE ON inventory_stock
    FOR EACH ROW
    EXECUTE FUNCTION set_updated_at();

-- -----------------------------------------------------------------------------
-- 7. REAL-TIME TELEMETRY & PLC LOGS (GROUP 1 & GROUP 3)
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS telemetry_logs (
    id BIGSERIAL PRIMARY KEY,
    timestamp TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    station VARCHAR(50) NOT NULL DEFAULT 'STOCK_STATION',
    machine_state machine_state NOT NULL DEFAULT 'STOPPED',
    motor_on BOOLEAN NOT NULL DEFAULT FALSE,
    belt_speed NUMERIC(5,2) NOT NULL DEFAULT 0.00,
    current_piece VARCHAR(100),
    stock_position INT,
    gripper_closed BOOLEAN NOT NULL DEFAULT FALSE,
    start_button_pressed BOOLEAN NOT NULL DEFAULT FALSE,
    stop_button_pressed BOOLEAN NOT NULL DEFAULT FALSE,
    emergency_pressed BOOLEAN NOT NULL DEFAULT FALSE,
    reset_pressed BOOLEAN NOT NULL DEFAULT FALSE,
    raw_payload JSONB
);

CREATE INDEX IF NOT EXISTS idx_telemetry_timestamp
    ON telemetry_logs (timestamp DESC);

-- -----------------------------------------------------------------------------
-- 8. OEE PERFORMANCE METRICS (GROUP 3)
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS oee_metrics_hourly (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    timestamp TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    window_start TIMESTAMP WITH TIME ZONE,
    window_end TIMESTAMP WITH TIME ZONE,
    availability NUMERIC(5,2) NOT NULL CHECK (availability BETWEEN 0 AND 100),
    performance NUMERIC(5,2) NOT NULL CHECK (performance BETWEEN 0 AND 100),
    quality NUMERIC(5,2) NOT NULL CHECK (quality BETWEEN 0 AND 100),
    oee_score NUMERIC(5,2) NOT NULL CHECK (oee_score BETWEEN 0 AND 100),
    total_produced INT NOT NULL DEFAULT 0 CHECK (total_produced >= 0),
    good_produced INT NOT NULL DEFAULT 0 CHECK (good_produced >= 0),
    defective_produced INT NOT NULL DEFAULT 0 CHECK (defective_produced >= 0)
);

CREATE INDEX IF NOT EXISTS idx_oee_metrics_timestamp
    ON oee_metrics_hourly (timestamp DESC);

-- -----------------------------------------------------------------------------
-- 9. INITIAL SEED DATA (IDEMPOTENT)
-- -----------------------------------------------------------------------------

INSERT INTO users (sub_id, name, email, password_hash, role) VALUES
    ('usr_op_01', 'Joao Operator', 'joao.operator@ficticio.edu.br', '$2b$12$eXampLeHashOperatorKey12345678901234567890123456789', 'OPERATOR'),
    ('usr_eng_01', 'Carlos Engineer', 'carlos.eng@ficticio.edu.br', '$2b$12$eXampLeHashEngineerKey12345678901234567890123456789', 'ENGINEER'),
    ('usr_mngr_01', 'Ana Manager', 'ana.manager@ficticio.edu.br', '$2b$12$eXampLeHashManagerKey12345678901234567890123456789', 'MANAGER'),
    ('usr_admin_01', 'System Admin', 'admin@ficticio.edu.br', '$2b$12$eXampLeHashAdminKey12345678901234567890123456789', 'ADMIN')
ON CONFLICT (sub_id) DO NOTHING;

INSERT INTO inventory_stock (item_code, item_name, description, category, quantity, min_quantity, unit, storage_id, location) VALUES
    ('MAT-RAW-01', 'Raw Aluminum Block', 'Unmachined aluminum block for Plant N2', 'RAW_MATERIAL', 150, 20, 'UNIT', 1, 'INPUT_STATION'),
    ('MAT-RAW-02', 'Plastic Fixing Cap', 'Protective fixing cap for assembly', 'RAW_MATERIAL', 200, 30, 'UNIT', 1, 'FEEDER_STATION'),
    ('BOX-EXP-01', 'SMART 4.0 Expedition Box', 'Shipping box for finished goods', 'PACKAGING', 80, 15, 'UNIT', 2, 'EXPEDITION_STATION'),
    ('PROD-FIN-01', 'Assembled and Inspected Unit', 'Quality-approved finished product', 'FINISHED_GOOD', 12, 5, 'UNIT', 2, 'EXPEDITION_STATION')
ON CONFLICT (item_code) DO NOTHING;

INSERT INTO production_orders (id, product_type, quantity_requested, quantity_produced, status, created_by, start_time) VALUES
    (
        'OP-2026-001',
        'Machined Block SMART 4.0',
        10,
        1,
        'IN_PROGRESS',
        (SELECT id FROM users WHERE sub_id = 'usr_mngr_01'),
        CURRENT_TIMESTAMP
    )
ON CONFLICT (id) DO NOTHING;

INSERT INTO pieces_traceability (correlation_id, qr_code, order_id, current_station, inspection_result, quality_score, status, exit_time) VALUES
    ('seed-corr-001', 'QR-SMART40-2026-001-A', 'OP-2026-001', 'EXPEDITION_STATION', 'OK', 98.50, 'INSPECTED_OK', CURRENT_TIMESTAMP),
    ('seed-corr-002', 'QR-SMART40-2026-001-B', 'OP-2026-001', 'UR_ROBOT_STATION', 'PENDING', NULL, 'IN_PROCESSING', NULL)
ON CONFLICT (correlation_id) DO NOTHING;

INSERT INTO oee_metrics_hourly (window_start, window_end, availability, performance, quality, oee_score, total_produced, good_produced, defective_produced)
SELECT
    CURRENT_TIMESTAMP - INTERVAL '1 hour',
    CURRENT_TIMESTAMP,
    95.00,
    90.00,
    98.00,
    83.79,
    50,
    49,
    1
WHERE NOT EXISTS (SELECT 1 FROM oee_metrics_hourly);

INSERT INTO telemetry_logs (station, machine_state, motor_on, belt_speed, start_button_pressed, raw_payload)
SELECT
    'STOCK_STATION',
    'RUNNING',
    TRUE,
    120.50,
    TRUE,
    '{"source": "CLP_SIEMENS_N2", "voltage": 220, "temperature_c": 38.5}'::jsonb
WHERE NOT EXISTS (SELECT 1 FROM telemetry_logs);