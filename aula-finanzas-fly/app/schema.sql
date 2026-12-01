-- Schema de la base de datos SQLite para Aula de Finanzas.
-- Idempotente: usa CREATE TABLE IF NOT EXISTS y ALTER TABLE ADD COLUMN protegido.
-- Ejecutado automáticamente al arrancar la app (ver app/main.py lifespan).

-- Usuarios
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    pw TEXT NOT NULL,
    name TEXT NOT NULL,
    country TEXT,
    accepted_terms_at TEXT,
    created TEXT,
    sub_status TEXT DEFAULT 'none',
    ends_at TEXT,
    sub_id TEXT,
    -- Columnas del programa de referidos (agregadas en v9)
    ref_code TEXT,
    referred_by TEXT,
    course_completed_at TEXT,
    alumni_until TEXT,
    ref_window_until TEXT
);

-- Progreso de exámenes
CREATE TABLE IF NOT EXISTS progress (
    user_id INTEGER,
    key TEXT,
    score INTEGER,
    at TEXT,
    PRIMARY KEY(user_id, key)
);

-- Posición dentro de cada lección (avatar, paso actual, etc.)
CREATE TABLE IF NOT EXISTS lesson_pos (
    user_id INTEGER,
    key TEXT,
    step INTEGER,
    sent INTEGER,
    reach INTEGER,
    done INTEGER,
    at TEXT,
    PRIMARY KEY(user_id, key)
);

-- Certificados verificables
CREATE TABLE IF NOT EXISTS certs (
    code TEXT PRIMARY KEY,
    user_id INTEGER,
    scope TEXT,
    name TEXT,
    issued TEXT,
    UNIQUE(user_id, scope)
);

-- Comisiones del programa de referidos
CREATE TABLE IF NOT EXISTS commissions (
    id INTEGER PRIMARY KEY,
    referrer_id INTEGER,
    referred_id INTEGER,
    invoice_id TEXT UNIQUE,
    amount INTEGER,
    currency TEXT,
    status TEXT DEFAULT 'pendiente',
    created TEXT
);

-- Indices útiles
CREATE UNIQUE INDEX IF NOT EXISTS ux_ref ON users(ref_code);
CREATE INDEX IF NOT EXISTS idx_users_referred_by ON users(referred_by);
CREATE INDEX IF NOT EXISTS idx_progress_user ON progress(user_id);
CREATE INDEX IF NOT EXISTS idx_lesson_pos_user ON lesson_pos(user_id);
CREATE INDEX IF NOT EXISTS idx_certs_user ON certs(user_id);
CREATE INDEX IF NOT EXISTS idx_comms_referrer ON commissions(referrer_id);
CREATE INDEX IF NOT EXISTS idx_comms_referred ON commissions(referred_id);
CREATE INDEX IF NOT EXISTS idx_comms_status ON commissions(status);
