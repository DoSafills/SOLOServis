-- 054: atributos de ficha comercial para comparar refrigeradores entre tiendas.

BEGIN;

INSERT INTO category_attributes
    (category_id, key, label, data_type, unit, required, comparable, filterable,
     min_value, max_value, max_length, allowed_values, display_order)
SELECT category.id, attribute.key, attribute.label, attribute.data_type, NULL,
       FALSE, FALSE, FALSE, NULL, NULL, 150, NULL, attribute.display_order
FROM categories AS category
CROSS JOIN (VALUES
    ('hecho_en', 'Hecho en', 'string', 6),
    ('condicion_producto', 'Condición del producto', 'string', 7),
    ('tipo_producto', 'Tipo', 'string', 8),
    ('alimentacion', 'Alimentación', 'string', 9),
    ('numero_certificacion', 'Número de certificación', 'string', 10)
) AS attribute(key, label, data_type, display_order)
WHERE category.slug = 'refrigeradores'
  AND category.item_type = 'product'
ON CONFLICT (category_id, key) DO NOTHING;

COMMIT;
