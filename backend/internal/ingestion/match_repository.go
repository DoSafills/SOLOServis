package ingestion

import (
	"context"
	"errors"
	"math"

	"github.com/jackc/pgx/v5"
)

// matchCandidateSelect lee una pareja con lo necesario para revisarla: los dos
// productos con su marca, categoría, tiendas y ofertas. Va separado del WHERE
// para reutilizarlo en la lista y en la lectura por id.
//
// Los productos se unen con LEFT JOIN y con COALESCE: al aceptar la pareja se
// borra el producto fusionado, y el caso resuelto tiene que seguir leyéndose
// (con el lado borrado vacío) para que quede la auditoría.
const matchCandidateSelect = `
	SELECT c.id, c.reason, c.score::float8, c.status, c.created_at, c.resolved_at, c.resolved_by,
	       COALESCE(p.public_id::text, ''), COALESCE(p.name, ''), COALESCE(b.name, ''), COALESCE(cat.slug, ''),
	       (SELECT count(DISTINCT o.store_id) FROM product_offer o WHERE o.product_id = p.id),
	       (SELECT count(*) FROM product_offer o WHERE o.product_id = p.id),
	       COALESCE(q.public_id::text, ''), COALESCE(q.name, ''), COALESCE(b2.name, ''), COALESCE(cat2.slug, ''),
	       (SELECT count(DISTINCT o.store_id) FROM product_offer o WHERE o.product_id = q.id),
	       (SELECT count(*) FROM product_offer o WHERE o.product_id = q.id)
	FROM product_match_candidate c
	LEFT JOIN product p ON p.id = c.product_id
	LEFT JOIN brand b ON b.id = p.brand_id
	LEFT JOIN categories cat ON cat.id = p.category_ref
	LEFT JOIN product q ON q.id = c.candidate_id
	LEFT JOIN brand b2 ON b2.id = q.brand_id
	LEFT JOIN categories cat2 ON cat2.id = q.category_ref`

// scanMatchCandidate arma un MatchCandidate desde una fila de
// matchCandidateSelect, en el mismo orden de columnas.
func scanMatchCandidate(row pgx.Row) (MatchCandidate, error) {
	var c MatchCandidate
	err := row.Scan(&c.ID, &c.Reason, &c.Score, &c.Status, &c.CreatedAt, &c.ResolvedAt, &c.ResolvedBy,
		&c.Product.ID, &c.Product.Name, &c.Product.Brand, &c.Product.Category, &c.Product.Stores, &c.Product.Offers,
		&c.Candidate.ID, &c.Candidate.Name, &c.Candidate.Brand, &c.Candidate.Category, &c.Candidate.Stores, &c.Candidate.Offers)
	return c, err
}

// ScanMatchCandidates busca productos de la misma marca y categoría cuyos
// nombres se parecen al menos `minScore` y guarda cada pareja nueva para
// revisión. No fusiona nada: solo propone (TAL-255).
//
// Recibe el puntaje mínimo (0..1) y devuelve el resumen del barrido. Una pareja
// ya guardada no se toca, así que una rechazada no vuelve a aparecer. Es
// idempotente y apta para repetirse.
func (r *Repository) ScanMatchCandidates(ctx context.Context, minScore float64) (ScanResult, error) {
	result := ScanResult{MinScore: minScore}
	rows, err := r.db.Query(ctx, `
		WITH grupos AS (
		    SELECT brand_id, category_ref
		    FROM product
		    WHERE active AND brand_id IS NOT NULL AND category_ref IS NOT NULL
		    GROUP BY brand_id, category_ref
		    HAVING count(*) > 1
		)
		SELECT p.id, p.name, p.brand_id, p.category_ref
		FROM product p
		JOIN grupos g ON g.brand_id = p.brand_id AND g.category_ref = p.category_ref
		WHERE p.active
		ORDER BY p.brand_id, p.category_ref, p.id`)
	if err != nil {
		return ScanResult{}, err
	}
	defer rows.Close()

	// Los productos llegan ordenados por grupo: se acumulan hasta que cambia la
	// marca o la categoría y entonces se comparan entre sí.
	var (
		group      []scannedProduct
		groupBrand int32
		groupCat   int32
		hasGroup   bool
	)
	flush := func() error {
		if len(group) < 2 {
			return nil
		}
		result.Groups++
		if len(group) > MaxMatchGroupSize {
			result.Skipped++
			return nil
		}
		for i := 0; i < len(group); i++ {
			for j := i + 1; j < len(group); j++ {
				if result.Created >= MaxCandidatesPerScan {
					continue
				}
				score := nameSimilarity(group[i].name, group[j].name)
				if score < minScore {
					continue
				}
				// Siempre el id menor primero: la tabla lo exige y así la misma
				// pareja no entra dos veces.
				low, high := group[i].id, group[j].id
				if low > high {
					low, high = high, low
				}
				inserted, err := r.insertMatchCandidate(ctx, low, high, score)
				if err != nil {
					return err
				}
				if inserted {
					result.Created++
				}
			}
		}
		return nil
	}
	for rows.Next() {
		var p scannedProduct
		var brand, category int32
		if err := rows.Scan(&p.id, &p.name, &brand, &category); err != nil {
			return ScanResult{}, err
		}
		if hasGroup && (brand != groupBrand || category != groupCat) {
			if err := flush(); err != nil {
				return ScanResult{}, err
			}
			group = group[:0]
		}
		groupBrand, groupCat, hasGroup = brand, category, true
		group = append(group, p)
		result.Products++
	}
	if err := rows.Err(); err != nil {
		return ScanResult{}, err
	}
	if err := flush(); err != nil {
		return ScanResult{}, err
	}
	return result, nil
}

// scannedProduct es el producto mínimo que necesita el barrido: id interno y
// nombre tal como lo publicó la tienda.
type scannedProduct struct {
	id   int32
	name string
}

// insertMatchCandidate guarda una pareja pendiente y devuelve true si era
// nueva. Una pareja ya guardada (pendiente, aceptada o rechazada) no se toca:
// el revisor ya la vio o ya decidió. El puntaje se redondea a los tres
// decimales que admite NUMERIC(4,3).
func (r *Repository) insertMatchCandidate(ctx context.Context, productID, candidateID int32, score float64) (bool, error) {
	rounded := math.Round(score*1000) / 1000
	tag, err := r.db.Exec(ctx, `
		INSERT INTO product_match_candidate (product_id, candidate_id, reason, score)
		VALUES ($1, $2, 'name_similar', $3::numeric)
		ON CONFLICT (product_id, candidate_id) DO NOTHING`, productID, candidateID, rounded)
	if err != nil {
		return false, err
	}
	return tag.RowsAffected() > 0, nil
}

// ListMatchCandidates devuelve las parejas de un estado, de mayor a menor
// puntaje, con el total de ese estado para el X-Total-Count. `status` vacío
// lista todos los estados.
func (r *Repository) ListMatchCandidates(ctx context.Context, status string, limit, offset int) ([]MatchCandidate, int64, error) {
	var total int64
	if err := r.db.QueryRow(ctx, `
		SELECT count(*) FROM product_match_candidate
		WHERE ($1 = '' OR status = $1)`, status).Scan(&total); err != nil {
		return nil, 0, err
	}
	rows, err := r.db.Query(ctx, matchCandidateSelect+`
		WHERE ($1 = '' OR c.status = $1)
		ORDER BY c.score DESC, c.id
		LIMIT $2 OFFSET $3`, status, limit, offset)
	if err != nil {
		return nil, 0, err
	}
	defer rows.Close()
	out := []MatchCandidate{}
	for rows.Next() {
		candidate, err := scanMatchCandidate(rows)
		if err != nil {
			return nil, 0, err
		}
		out = append(out, candidate)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, err
	}
	return out, total, nil
}

// GetMatchCandidate lee una pareja por id, o ErrMatchCandidateNotFound.
func (r *Repository) GetMatchCandidate(ctx context.Context, id int32) (MatchCandidate, error) {
	candidate, err := scanMatchCandidate(r.db.QueryRow(ctx, matchCandidateSelect+` WHERE c.id = $1`, id))
	if errors.Is(err, pgx.ErrNoRows) {
		return MatchCandidate{}, ErrMatchCandidateNotFound
	}
	return candidate, err
}

// RejectMatchCandidate marca una pareja como rechazada: los productos siguen
// separados y el barrido no vuelve a proponerla. Devuelve la pareja ya
// resuelta, o ErrMatchCandidateNotFound / ErrMatchCandidateResolved.
func (r *Repository) RejectMatchCandidate(ctx context.Context, id int32, resolvedBy string) (MatchCandidate, error) {
	tag, err := r.db.Exec(ctx, `
		UPDATE product_match_candidate
		SET status = 'rejected', resolved_at = NOW(), resolved_by = $2
		WHERE id = $1 AND status = 'pending'`, id, resolvedBy)
	if err != nil {
		return MatchCandidate{}, err
	}
	if tag.RowsAffected() == 0 {
		// No se actualizó: o no existe, o ya estaba resuelta. El revisor
		// necesita distinguirlo, así que se consulta cuál de los dos es.
		if _, err := r.GetMatchCandidate(ctx, id); err != nil {
			return MatchCandidate{}, err
		}
		return MatchCandidate{}, ErrMatchCandidateResolved
	}
	return r.GetMatchCandidate(ctx, id)
}

// AcceptMatchCandidate fusiona los dos productos de una pareja y la marca como
// aceptada. Sobrevive el que tiene más ofertas, luego más imágenes activas y,
// en empate, el de menor id; el otro mueve sus ofertas (con su historial de
// precios), imágenes y atributos y se borra.
//
// Recibe el id de la pareja y quién resuelve (para la auditoría) y devuelve qué
// producto sobrevivió. No fusiona si el producto que se borra tiene datos de
// usuario (ErrMergeHasUserData) ni si dos ofertas de la misma tienda comparten
// la URL normalizada (ErrMergeURLCollision): en los dos casos la decisión es
// manual y el producto se conserva entero.
func (r *Repository) AcceptMatchCandidate(ctx context.Context, id int32, resolvedBy string) (MergeResult, error) {
	tx, err := r.db.Begin(ctx)
	if err != nil {
		return MergeResult{}, err
	}
	defer tx.Rollback(ctx)

	var productID, candidateID int32
	var status string
	// COALESCE: un caso puede haber quedado sin producto si alguien lo borró por
	// fuera; se trata como "productos faltantes", no como error de escaneo.
	err = tx.QueryRow(ctx, `
		SELECT COALESCE(product_id, 0), COALESCE(candidate_id, 0), status
		FROM product_match_candidate WHERE id = $1
		FOR UPDATE`, id).Scan(&productID, &candidateID, &status)
	switch {
	case errors.Is(err, pgx.ErrNoRows):
		return MergeResult{}, ErrMatchCandidateNotFound
	case err != nil:
		return MergeResult{}, err
	case status != "pending":
		return MergeResult{}, ErrMatchCandidateResolved
	case productID == 0 || candidateID == 0:
		return MergeResult{}, ErrMergeProductsMissing
	}

	// Se bloquean las dos filas: nadie más mueve ofertas entre ellas mientras
	// se comparan y se mueven.
	rows, err := tx.Query(ctx, `
		SELECT p.id, p.public_id::text,
		       (SELECT count(*) FROM product_offer o WHERE o.product_id = p.id) AS ofertas,
		       (SELECT count(*) FROM product_image i WHERE i.product_id = p.id AND i.active) AS imagenes
		FROM product p
		WHERE p.id = ANY($1)
		ORDER BY ofertas DESC, imagenes DESC, p.id
		FOR UPDATE`, []int32{productID, candidateID})
	if err != nil {
		return MergeResult{}, err
	}
	type lockRow struct {
		id       int32
		publicID string
	}
	locks := make([]lockRow, 0, 2)
	for rows.Next() {
		var row lockRow
		var offers, images int32
		if err := rows.Scan(&row.id, &row.publicID, &offers, &images); err != nil {
			rows.Close()
			return MergeResult{}, err
		}
		locks = append(locks, row)
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return MergeResult{}, err
	}
	if len(locks) != 2 {
		return MergeResult{}, ErrMergeProductsMissing
	}
	keeper, merged := locks[0], locks[1]

	if err := ensureMergeableTx(ctx, tx, keeper.id, merged.id); err != nil {
		return MergeResult{}, err
	}

	// Atributos y especificaciones del que se va, solo lo que el superviviente
	// no tenga: el catálogo curado a mano no se sobrescribe.
	if _, err := tx.Exec(ctx, `
		INSERT INTO product_attribute_value (product_id, category_id, attribute_id, value, value_numeric)
		SELECT $1, v.category_id, v.attribute_id, v.value, v.value_numeric
		FROM product_attribute_value v
		WHERE v.product_id = $2
		ON CONFLICT (product_id, attribute_id) DO NOTHING`, keeper.id, merged.id); err != nil {
		return MergeResult{}, err
	}
	if _, err := tx.Exec(ctx, `
		INSERT INTO product_specification_value (product_id, specification_id, value)
		SELECT $1, s.specification_id, s.value
		FROM product_specification_value s
		WHERE s.product_id = $2
		ON CONFLICT (product_id, specification_id) DO NOTHING`, keeper.id, merged.id); err != nil {
		return MergeResult{}, err
	}
	// Las imágenes activas con URL distinta se conservan en el superviviente.
	if _, err := tx.Exec(ctx, `
		UPDATE product_image i
		SET product_id = $1
		WHERE i.product_id = $2
		  AND i.active
		  AND NOT EXISTS (
		      SELECT 1 FROM product_image k
		      WHERE k.product_id = $1 AND k.image_url = i.image_url)`, keeper.id, merged.id); err != nil {
		return MergeResult{}, err
	}
	tag, err := tx.Exec(ctx, `UPDATE product_offer SET product_id = $1 WHERE product_id = $2`, keeper.id, merged.id)
	if err != nil {
		return MergeResult{}, err
	}
	offersMoved := int32(tag.RowsAffected())
	if _, err := tx.Exec(ctx, `DELETE FROM product WHERE id = $1`, merged.id); err != nil {
		return MergeResult{}, err
	}
	if _, err := tx.Exec(ctx, `
		UPDATE product_match_candidate
		SET status = 'accepted', resolved_at = NOW(), resolved_by = $2
		WHERE id = $1`, id, resolvedBy); err != nil {
		return MergeResult{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return MergeResult{}, err
	}
	return MergeResult{
		CandidateID:     id,
		KeptProductID:   keeper.publicID,
		MergedProductID: merged.publicID,
		OffersMoved:     offersMoved,
	}, nil
}

// ensureMergeableTx comprueba que fusionar los dos productos no pierda datos:
// ni el que se borra tiene datos de usuario, ni sus ofertas chocan con las del
// superviviente en la misma tienda. Recibe los ids internos ya bloqueados.
func ensureMergeableTx(ctx context.Context, tx pgx.Tx, keeperID, mergedID int32) error {
	var hasUserData bool
	if err := tx.QueryRow(ctx, `
		SELECT EXISTS (SELECT 1 FROM product_user_interest WHERE product_id = $1)
		    OR EXISTS (SELECT 1 FROM product_review WHERE product_id = $1)
		    OR EXISTS (SELECT 1 FROM cart_item WHERE product_id = $1)
		    OR EXISTS (SELECT 1 FROM product_comparison_item WHERE product_id = $1)`, mergedID).
		Scan(&hasUserData); err != nil {
		return err
	}
	if hasUserData {
		return ErrMergeHasUserData
	}
	var collides bool
	if err := tx.QueryRow(ctx, `
		SELECT EXISTS (
		    SELECT 1
		    FROM product_offer d
		    JOIN product_offer k
		      ON k.product_id = $1
		     AND k.store_id = d.store_id
		     AND COALESCE(normalize_product_offer_url(k.product_url), '') =
		         COALESCE(normalize_product_offer_url(d.product_url), '')
		    WHERE d.product_id = $2)`, keeperID, mergedID).Scan(&collides); err != nil {
		return err
	}
	if collides {
		return ErrMergeURLCollision
	}
	return nil
}
