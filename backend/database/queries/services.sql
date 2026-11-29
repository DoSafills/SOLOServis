-- name: ListServices :many
SELECT
    s.id,
    s.public_id,
    s.category_id,
    s.name,
    s.description,
    s.image_url,
    s.active,
    s.created_at,
    s.updated_at,
    sc.name AS category_name,
    parent_sc.name AS subcategory_name,
    COALESCE(srs.derived_average_rating, 0) AS rating,
    COALESCE(srs.derived_review_count, 0) AS review_count
FROM service s
JOIN service_category sc
    ON sc.id = s.category_id
LEFT JOIN service_category parent_sc
    ON parent_sc.id = sc.parent_category_id
LEFT JOIN service_rating_summary srs
    ON srs.service_id = s.id
WHERE s.active = true
ORDER BY s.id;

-- name: GetServiceByPublicID :one
SELECT
    s.id,
    s.public_id,
    s.category_id,
    s.name,
    s.description,
    s.image_url,
    s.active,
    s.created_at,
    s.updated_at,
    sc.name AS category_name,
    parent_sc.name AS subcategory_name,
    COALESCE(srs.derived_average_rating, 0) AS rating,
    COALESCE(srs.derived_review_count, 0) AS review_count
FROM service s
JOIN service_category sc
    ON sc.id = s.category_id
LEFT JOIN service_category parent_sc
    ON parent_sc.id = sc.parent_category_id
LEFT JOIN service_rating_summary srs
    ON srs.service_id = s.id
WHERE s.public_id = $1
  AND s.active = true;

-- name: ListServiceSpecifications :many
-- Los servicios nuevos guardan sus atributos en service_attribute_value
-- (unificada, issue #191). Los que ya estaban cargados siguen en
-- service_specification_value: se leen como respaldo solo cuando el servicio
-- no tiene valores en la tabla nueva, para no mezclar dos fuentes.
SELECT
    specs.name,
    specs.value
FROM (
    SELECT
        ca.label AS name,
        sav.value AS value,
        ca.display_order AS display_order,
        ca.id AS order_id
    FROM service_attribute_value sav
    JOIN category_attributes ca
        ON ca.id = sav.attribute_id
    WHERE sav.service_id = $1

    UNION ALL

    SELECT
        scs.name AS name,
        ssv.value AS value,
        scs.display_order AS display_order,
        scs.id AS order_id
    FROM service_specification_value ssv
    JOIN service_category_specification scs
        ON scs.id = ssv.specification_id
    WHERE ssv.service_id = $1
      AND NOT EXISTS (
          SELECT 1 FROM service_attribute_value sav WHERE sav.service_id = $1
      )
) AS specs
ORDER BY specs.display_order ASC, specs.order_id ASC;

-- name: ListServiceOffers :many
SELECT
    so.id,
    so.service_id,
    so.provider_id,
    p.name AS provider_name,
    so.price,
    so.currency,
    so.billing_period,
    so.installation_cost,
    so.contract_period,
    so.available,
    so.coverage_summary,
    so.additional_costs_summary,
    CAST(COALESCE(NULLIF(so.service_url, ''), NULLIF(p.website_url, ''), '') AS TEXT) AS service_url,
    so.last_updated
FROM service_offer so
JOIN provider p
    ON p.id = so.provider_id
WHERE so.service_id = $1
  AND so.available = true
  AND p.active = true
ORDER BY so.price ASC, so.id ASC;

-- name: ListServicePriceHistory :many
SELECT
    sph.service_offer_id,
    sph.price,
    sph.is_promotional,
    sph.recorded_at
FROM service_price_history sph
JOIN service_offer so
    ON so.id = sph.service_offer_id
WHERE so.service_id = $1
ORDER BY sph.recorded_at ASC, sph.id ASC;
