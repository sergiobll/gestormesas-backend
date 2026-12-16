-- =====================================================================
-- SCRIPT DE ACTUALIZACION SEGURA PARA SUPABASE (v2 -> v3)
-- Ejecuta esto en Supabase -> SQL Editor -> New Query -> Run
-- =====================================================================

ALTER TABLE restaurante ADD COLUMN IF NOT EXISTS aviso_reserva TEXT DEFAULT '';

ALTER TABLE resena ADD COLUMN IF NOT EXISTS rango_precio TEXT DEFAULT '';

ALTER TABLE mesa ADD COLUMN IF NOT EXISTS capacidad_minima INTEGER NOT NULL DEFAULT 0;
ALTER TABLE mesa ADD COLUMN IF NOT EXISTS admite_movilidad_reducida INTEGER NOT NULL DEFAULT 1;
ALTER TABLE mesa ADD COLUMN IF NOT EXISTS bloqueada_algoritmo INTEGER NOT NULL DEFAULT 0;

ALTER TABLE combinacion ADD COLUMN IF NOT EXISTS capacidad_minima INTEGER NOT NULL DEFAULT 2;

ALTER TABLE reserva ADD COLUMN IF NOT EXISTS necesita_movilidad_reducida INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS restaurante_media (
    id_media SERIAL PRIMARY KEY,
    id_restaurante INTEGER NOT NULL REFERENCES restaurante(id_restaurante) ON DELETE CASCADE,
    tipo TEXT NOT NULL CHECK (tipo IN ('FOTO', 'CARTA')),
    imagen_base64 TEXT NOT NULL,
    orden INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_media_rest_tipo ON restaurante_media(id_restaurante, tipo);

ALTER TABLE restaurante_media ENABLE ROW LEVEL SECURITY;

-- Actualizar aviso_reserva del Meson del Cerrato si existe y esta vacio
UPDATE restaurante
SET aviso_reserva = 'Según disponibilidad, tu mesa podría ubicarse en nuestra terraza (espacio cubierto y climatizado).'
WHERE LOWER(nombre) LIKE '%cerrato%' AND (aviso_reserva IS NULL OR aviso_reserva = '');

-- Permitir el mismo email una vez como ADMIN y otra vez como CLIENTE
ALTER TABLE usuario DROP CONSTRAINT IF EXISTS usuario_email_key;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'usuario_email_rol_key'
    ) THEN
        ALTER TABLE usuario ADD CONSTRAINT usuario_email_rol_key UNIQUE (email, rol);
    END IF;
END $$;
