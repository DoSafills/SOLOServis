-- 052: parejas de productos que se parecen pero no lo suficiente para unirlos
-- solos (TAL-255).
--
-- La ingesta une automáticamente cuando marca + categoría + nombre normalizado
-- coinciden exactamente. Quedan los casos dudosos: el mismo artículo con las
-- palabras en otro orden, una palabra de más ("REFRIGERADOR" adelante) o una
-- abreviatura. Fusionarlos solos es peor que no fusionarlos, así que la
-- decisión queda en una persona: esta tabla guarda la pareja, el puntaje de
-- similitud y quién resolvió el caso.
--
-- Los ids de producto se ponen en NULL cuando el producto se borra (al aceptar
-- la pareja se borra el que se fusiona) y NO en cascada: el caso resuelto es la
-- auditoría de quién fusionó qué, y con cascada desaparecía justo cuando más
-- hace falta consultarlo.

BEGIN;

CREATE TABLE IF NOT EXISTS product_match_candidate (
    id           SERIAL PRIMARY KEY,
    product_id   INTEGER REFERENCES product(id) ON DELETE SET NULL,
    candidate_id INTEGER REFERENCES product(id) ON DELETE SET NULL,
    -- Por qué se propone la pareja. Hoy solo la similitud de nombre; el CHECK
    -- deja explícito que un motivo nuevo necesita su propia migración.
    reason       VARCHAR(32) NOT NULL DEFAULT 'name_similar'
                 CHECK (reason IN ('name_similar')),
    score        NUMERIC(4,3) NOT NULL CHECK (score >= 0 AND score <= 1),
    status       VARCHAR(16) NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'accepted', 'rejected')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at  TIMESTAMPTZ,
    resolved_by  VARCHAR(100),
    -- La pareja se guarda una sola vez y siempre con el id menor primero, para
    -- que (a,b) y (b,a) no entren como dos casos distintos. Un caso ya resuelto
    -- puede quedarse sin ids, así que el CHECK los tolera nulos.
    CONSTRAINT product_match_candidate_order
        CHECK (product_id IS NULL OR candidate_id IS NULL OR product_id < candidate_id),
    CONSTRAINT product_match_candidate_pair UNIQUE (product_id, candidate_id)
);

CREATE INDEX IF NOT EXISTS idx_product_match_candidate_status
    ON product_match_candidate (status, created_at DESC);

COMMIT;

