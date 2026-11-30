-- 052: fusiona los productos duplicados que ya existen entre tiendas (TAL-255).
--
-- Aplica a lo que quedo duplicado el mismo criterio con el que la ingesta
-- decide ahora (marca + categoria + nombre normalizado, sin mirar la tienda).
-- La 042 hizo esta limpieza una vez (TAL-191) y los duplicados volvieron porque
-- el matcher seguia siendo local: cada corrida creaba el producto de la otra
-- tienda de nuevo. Con el matcher arreglado, esta pasada deja la base en el
-- estado que la ingesta mantiene sola.
--
-- Diferencias con la 042, a proposito:
--   * NO aborta. La 042 lanzaba excepcion si un duplicado tenia datos de
--     usuario y el runner no envuelve cada archivo en una transaccion: eso
--     detenia el despliegue. Aca el duplicado se omite con un NOTICE y queda
--     para fusionar a mano, asi que un dato de usuario nunca bloquea un deploy.
--   * Tampoco aborta si una oferta choca con el indice unico de la 009 (misma
--     tienda y misma URL normalizada): se omite ese producto completo en vez de
--     borrar sus ofertas por el ON DELETE CASCADE.
--   * Deja en el log cuantos productos se fusionaron y cuantos se omitieron.
--
-- El superviviente es el que tiene mas ofertas, luego mas imagenes activas y,
-- en empate, el de menor id. Las ofertas arrastran su historial de precios.
--
-- Idempotente: sin grupos duplicados no hace nada.

BEGIN;

CREATE OR REPLACE FUNCTION pg_temp.tal052_norm(label TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT lower(btrim(regexp_replace(label, '[[:space:]]+', ' ', 'g')))
$$;

DO $$
DECLARE
    grupo RECORD;
    keeper_id INTEGER;
    dup_ids INTEGER[];
    dup_id INTEGER;
    fusionados INTEGER := 0;
    omitidos INTEGER := 0;
    motivo TEXT;
BEGIN
    FOR grupo IN
        SELECT p.brand_id, p.category_ref, pg_temp.tal052_norm(p.name) AS nombre
        FROM product p
        WHERE p.active
          AND p.brand_id IS NOT NULL
          AND p.category_ref IS NOT NULL
        GROUP BY p.brand_id, p.category_ref, pg_temp.tal052_norm(p.name)
        HAVING count(*) > 1
    LOOP
        SELECT p.id
        INTO keeper_id
        FROM product p
        WHERE p.active
          AND p.brand_id = grupo.brand_id
          AND p.category_ref = grupo.category_ref
          AND pg_temp.tal052_norm(p.name) = grupo.nombre
        ORDER BY (SELECT count(*) FROM product_offer o WHERE o.product_id = p.id) DESC,
                 (SELECT count(*) FROM product_image i WHERE i.product_id = p.id AND i.active) DESC,
                 p.id
        LIMIT 1;

        SELECT array_agg(p.id ORDER BY p.id)
        INTO dup_ids
        FROM product p
        WHERE p.active
          AND p.brand_id = grupo.brand_id
          AND p.category_ref = grupo.category_ref
          AND pg_temp.tal052_norm(p.name) = grupo.nombre
          AND p.id <> keeper_id;

        FOREACH dup_id IN ARRAY dup_ids
        LOOP
            motivo := NULL;

            -- Datos de usuario: fusionarlos a mano, nunca en automatico.
            IF EXISTS (SELECT 1 FROM product_user_interest WHERE product_id = dup_id)
               OR EXISTS (SELECT 1 FROM product_review WHERE product_id = dup_id)
               OR EXISTS (SELECT 1 FROM cart_item WHERE product_id = dup_id)
               OR EXISTS (SELECT 1 FROM product_comparison_item WHERE product_id = dup_id) THEN
                motivo := 'tiene datos de usuario (interes, resena, carrito o comparacion)';
            END IF;

            -- Dos ofertas de la misma tienda con la misma URL normalizada chocan
            -- con el indice unico de la 009. Si se movieran igual, el ON DELETE
            -- CASCADE borraria la oferta sobrante y su historial.
            IF motivo IS NULL AND EXISTS (
                SELECT 1
                FROM product_offer d
                JOIN product_offer k
                  ON k.product_id = keeper_id
                 AND k.store_id = d.store_id
                 AND COALESCE(normalize_product_offer_url(k.product_url), '') =
                     COALESCE(normalize_product_offer_url(d.product_url), '')
                WHERE d.product_id = dup_id
            ) THEN
                motivo := 'una oferta choca con otra del superviviente en la misma tienda';
            END IF;

            IF motivo IS NOT NULL THEN
                omitidos := omitidos + 1;
                RAISE NOTICE '052: producto % NO se fusiona en %: %', dup_id, keeper_id, motivo;
                CONTINUE;
            END IF;

            INSERT INTO product_attribute_value (product_id, category_id, attribute_id, value, value_numeric)
            SELECT keeper_id, v.category_id, v.attribute_id, v.value, v.value_numeric
            FROM product_attribute_value v
            WHERE v.product_id = dup_id
            ON CONFLICT (product_id, attribute_id) DO NOTHING;

            INSERT INTO product_specification_value (product_id, specification_id, value)
            SELECT keeper_id, s.specification_id, s.value
            FROM product_specification_value s
            WHERE s.product_id = dup_id
            ON CONFLICT (product_id, specification_id) DO NOTHING;

            -- Las imagenes activas con URL distinta se conservan en el superviviente.
            UPDATE product_image i
            SET product_id = keeper_id
            WHERE i.product_id = dup_id
              AND i.active
              AND NOT EXISTS (
                  SELECT 1 FROM product_image k
                  WHERE k.product_id = keeper_id AND k.image_url = i.image_url);

            -- Las ofertas arrastran su historial de precios.
            UPDATE product_offer SET product_id = keeper_id WHERE product_id = dup_id;

            DELETE FROM product WHERE id = dup_id;

            fusionados := fusionados + 1;
            RAISE NOTICE '052: producto % fusionado en %', dup_id, keeper_id;
        END LOOP;
    END LOOP;

    RAISE NOTICE '052: % productos fusionados, % omitidos para revisar a mano', fusionados, omitidos;
END $$;

COMMIT;
