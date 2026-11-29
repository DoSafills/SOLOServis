-- 050: identidad del producto entre tiendas (TAL-255).
--
-- Un mismo articulo publicado en varias tiendas debe quedar en un solo
-- producto con una oferta por publicacion. El matcher solo cruzaba tiendas por
-- marca + modelo, y los specs no extraen `product.model`, asi que en la
-- practica cada tienda creaba su propio producto.
--
-- 1) product_offer.store_sku: el SKU que la tienda publica en ESA oferta.
--    Hasta ahora solo cabia en product.sku, que es UNIQUE: al unir el mismo
--    producto en dos tiendas, el segundo SKU se perdia y con el la unica
--    identidad exacta de esa publicacion. La oferta es su lugar correcto.
-- 2) Indice para el peldaño nuevo del matcher: misma tienda, mismo SKU.
-- 3) Indice funcional para el peldaño que cruza tiendas (marca + categoria +
--    nombre normalizado). Sin el, cada item recorre el catalogo de la marca.
--
-- Todo va en una transaccion: o queda completo o no cambia nada. Es
-- idempotente (IF NOT EXISTS en las tres sentencias).

BEGIN;

ALTER TABLE product_offer ADD COLUMN IF NOT EXISTS store_sku VARCHAR(100);

CREATE INDEX IF NOT EXISTS idx_product_offer_store_sku
    ON product_offer (store_id, lower(store_sku))
    WHERE store_sku IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_product_brand_category_name_norm
    ON product (brand_id, category_ref,
                lower(btrim(regexp_replace(name, '[[:space:]]+', ' ', 'g'))));

COMMIT;
