-- 050: elimina el producto de demostración creado por la migración 048.
--
-- Se identifica únicamente por su SKU para no borrar productos del scraper.
-- El DELETE normal conserva las cascadas de ofertas, historial, imágenes,
-- atributos y cualquier dato relacionado. Es idempotente: si el producto ya
-- fue eliminado, no cambia ninguna fila.

BEGIN;

DELETE FROM product
WHERE sku = 'SEED-WHIRLPOOL-WRS571CIHZ';

COMMIT;
