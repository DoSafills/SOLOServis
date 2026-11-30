package ingestion

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"strconv"

	"github.com/DoSafills/SOLOServis/backend/internal/authz"
	"github.com/DoSafills/SOLOServis/backend/internal/httpx"
	"github.com/go-chi/chi/v5"
)

// MatchStore es lo que necesita la revisión de productos dudosos (TAL-255):
// barrer parejas, listarlas y resolverlas. El repositorio las cumple; los tests
// usan un doble para simular cada error.
type MatchStore interface {
	ScanMatchCandidates(ctx context.Context, minScore float64) (ScanResult, error)
	ListMatchCandidates(ctx context.Context, status string, limit, offset int) ([]MatchCandidate, int64, error)
	GetMatchCandidate(ctx context.Context, id int32) (MatchCandidate, error)
	RejectMatchCandidate(ctx context.Context, id int32, resolvedBy string) (MatchCandidate, error)
	AcceptMatchCandidate(ctx context.Context, id int32, resolvedBy string) (MergeResult, error)
}

// MatchHandler atiende la revisión de parejas de productos que podrían ser el
// mismo artículo publicado en dos tiendas (TAL-255). El barrido y la lista van
// con el token del scraper o un admin; aceptar y rechazar, solo con admin.
type MatchHandler struct {
	store  MatchStore
	logger *slog.Logger
}

// NewMatchHandler arma el handler de la revisión con el almacén de parejas y el
// logger de la API.
func NewMatchHandler(store MatchStore, logger *slog.Logger) *MatchHandler {
	return &MatchHandler{store: store, logger: logger}
}

// ScanRequest es el body opcional de POST /ingestion/match-candidates/scan.
// Sin body se usa DefaultMatchThreshold.
type ScanRequest struct {
	MinScore *float64 `json:"minScore"`
}

// Scan atiende POST /ingestion/match-candidates/scan: recorre los productos de
// la misma marca y categoría y guarda las parejas dudosas. No fusiona nada y se
// puede repetir: lo que ya está guardado no se toca.
func (h *MatchHandler) Scan(w http.ResponseWriter, r *http.Request) {
	minScore := DefaultMatchThreshold
	if r.ContentLength != 0 {
		var request ScanRequest
		if err := httpx.DecodeJSON(w, r, &request, httpx.DefaultMaxBodyBytes); err != nil {
			httpx.WriteDecodeError(w, r, err)
			return
		}
		if request.MinScore != nil {
			value := *request.MinScore
			if value < MinAllowedMatchScore || value > MaxAllowedMatchScore {
				httpx.WriteValidation(w, r, []httpx.FieldError{{
					Field: "minScore", Code: "range",
					Message: fmt.Sprintf("minScore debe estar entre %.1f y %.1f", MinAllowedMatchScore, MaxAllowedMatchScore),
				}})
				return
			}
			minScore = value
		}
	}
	result, err := h.store.ScanMatchCandidates(r.Context(), minScore)
	if err != nil {
		httpx.WriteInternal(w, r, h.logger, err)
		return
	}
	writeJSON(w, http.StatusOK, result)
}

// List atiende GET /ingestion/match-candidates?status=&limit=&offset= con el
// total del estado en X-Total-Count. `status` vacío lista todos.
func (h *MatchHandler) List(w http.ResponseWriter, r *http.Request) {
	query := r.URL.Query()
	limit, offset := DefaultListLimit, 0
	status := query.Get("status")
	var v httpx.Validator
	switch status {
	case "", "pending", "accepted", "rejected":
	default:
		v.Add("status", "enum", "status debe ser pending, accepted o rejected")
	}
	if query.Has("limit") {
		value, err := strconv.Atoi(query.Get("limit"))
		switch {
		case err != nil:
			v.Add("limit", "invalid_type", "limit debe ser un número entero")
		case value < 1:
			v.Add("limit", "min", "limit debe ser mayor o igual a 1")
		case value > MaxListLimit:
			v.Add("limit", "max", fmt.Sprintf("limit no puede superar %d", MaxListLimit))
		default:
			limit = value
		}
	}
	if query.Has("offset") {
		value, err := strconv.Atoi(query.Get("offset"))
		switch {
		case err != nil:
			v.Add("offset", "invalid_type", "offset debe ser un número entero")
		case value < 0:
			v.Add("offset", "min", "offset debe ser mayor o igual a 0")
		default:
			offset = value
		}
	}
	if !v.Valid() {
		httpx.WriteProblem(w, r, http.StatusBadRequest, httpx.CodeInvalidParameter,
			"Los parámetros de la consulta no son válidos.", v.Errors()...)
		return
	}
	candidates, total, err := h.store.ListMatchCandidates(r.Context(), status, limit, offset)
	if err != nil {
		httpx.WriteInternal(w, r, h.logger, err)
		return
	}
	if candidates == nil {
		candidates = []MatchCandidate{}
	}
	w.Header().Set("X-Total-Count", strconv.FormatInt(total, 10))
	writeJSON(w, http.StatusOK, candidates)
}

// Accept atiende POST /ingestion/match-candidates/{id}/accept: fusiona la
// pareja y responde qué producto sobrevivió y cuántas ofertas se movieron.
func (h *MatchHandler) Accept(w http.ResponseWriter, r *http.Request) {
	id, ok := parseCandidateID(w, r)
	if !ok {
		return
	}
	result, err := h.store.AcceptMatchCandidate(r.Context(), id, resolverName(r.Context()))
	if err != nil {
		h.writeMatchError(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, result)
}

// Reject atiende POST /ingestion/match-candidates/{id}/reject: deja los dos
// productos separados y responde la pareja ya resuelta.
func (h *MatchHandler) Reject(w http.ResponseWriter, r *http.Request) {
	id, ok := parseCandidateID(w, r)
	if !ok {
		return
	}
	candidate, err := h.store.RejectMatchCandidate(r.Context(), id, resolverName(r.Context()))
	if err != nil {
		h.writeMatchError(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, candidate)
}

// writeMatchError traduce los errores de la revisión a problem+json: 404 si la
// pareja no existe y 409 cuando el caso ya está resuelto o la fusión perdería
// datos. El resto es 500 y queda en el log con el request_id.
func (h *MatchHandler) writeMatchError(w http.ResponseWriter, r *http.Request, err error) {
	switch {
	case errors.Is(err, ErrMatchCandidateNotFound):
		httpx.WriteProblem(w, r, http.StatusNotFound, httpx.CodeNotFound, "La pareja no existe.")
	case errors.Is(err, ErrMatchCandidateResolved):
		httpx.WriteProblem(w, r, http.StatusConflict, httpx.CodeConflict, "La pareja ya fue resuelta.")
	case errors.Is(err, ErrMergeProductsMissing):
		httpx.WriteProblem(w, r, http.StatusConflict, httpx.CodeConflict,
			"Alguno de los productos de la pareja ya no existe.")
	case errors.Is(err, ErrMergeHasUserData):
		httpx.WriteProblem(w, r, http.StatusConflict, httpx.CodeConflict,
			"Uno de los productos tiene interés, reseña, carrito o comparación: hay que fusionarlo a mano.")
	case errors.Is(err, ErrMergeURLCollision):
		httpx.WriteProblem(w, r, http.StatusConflict, httpx.CodeConflict,
			"Dos ofertas de la misma tienda apuntan a la misma URL: hay que fusionarlas a mano.")
	default:
		httpx.WriteInternal(w, r, h.logger, err)
	}
}

// parseCandidateID lee el id de la pareja desde la ruta. Si no es un entero
// positivo responde 400 y devuelve false.
func parseCandidateID(w http.ResponseWriter, r *http.Request) (int32, bool) {
	id, err := strconv.ParseInt(chi.URLParam(r, "id"), 10, 32)
	if err != nil || id <= 0 {
		httpx.WriteProblem(w, r, http.StatusBadRequest, httpx.CodeInvalidParameter,
			"El id de la pareja no es válido.",
			httpx.FieldError{Field: "id", Code: "format", Message: "id debe ser un entero positivo"})
		return 0, false
	}
	return int32(id), true
}

// resolverName deja en la auditoría quién decidió: el usuario de la sesión o,
// cuando la ruta se abrió con el token de servicio, el token mismo. No lee nada
// del body: quién resuelve no lo elige el cliente.
func resolverName(ctx context.Context) string {
	if session, ok := authz.SessionFrom(ctx); ok {
		return fmt.Sprintf("usuario:%d", session.UserID)
	}
	return "token-de-servicio"
}
