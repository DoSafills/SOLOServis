package ingestion

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"testing"

	"github.com/DoSafills/SOLOServis/backend/internal/httpx"
	"github.com/go-chi/chi/v5"
)

// TAL-255: la similitud decide qué pareja se propone a revisión. Los casos
// cubren lo que separa un duplicado real de dos productos distintos.
func TestNameSimilarity(t *testing.T) {
	cases := []struct {
		name string
		a    string
		b    string
		want float64
	}{
		{"iguales", "Refrigerador Altus 242L", "Refrigerador Altus 242L", 1},
		{"mayúsculas y espacios", "REFRIGERADOR 242L NO FROST",
			"Refrigerador  242 L No-Frost", 1},
		{"mismo nombre en otro orden", "REFRIGERADOR 242L NO FROST ALTUS 1250IN",
			"242L No Frost Altus 1250IN Refrigerador", 1},
		{"una errata", "Refrigerador Altus 242L", "Refrigerador Altuz 242L", 0.958},
		{"otra capacidad", "Refrigerador Midea 400L", "Refrigerador Midea 555L", 0.5},
		{"productos distintos", "Lavadora Samsung 11kg", "Refrigerador Midea 400L", 0.143},
		{"sin nombre", "", "Refrigerador Altus", 0},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got := nameSimilarity(tc.a, tc.b)
			if tc.want == 1 {
				if got != 1 {
					t.Fatalf("similitud = %v, quiero 1", got)
				}
				return
			}
			if diff := got - tc.want; diff > 0.05 || diff < -0.05 {
				t.Fatalf("similitud = %.3f, quiero ≈%.3f", got, tc.want)
			}
			// El umbral por defecto separa lo que se propone de lo que no.
			proposed := got >= DefaultMatchThreshold
			wantProposed := tc.want >= DefaultMatchThreshold
			if proposed != wantProposed {
				t.Fatalf("se propone = %v, quiero %v (umbral %.2f)", proposed, wantProposed, DefaultMatchThreshold)
			}
		})
	}
}

// fakeMatchStore simula el almacén de parejas: devuelve lo que el test configure
// y registra con qué argumentos se llamó.
type fakeMatchStore struct {
	scanResult  ScanResult
	scanErr     error
	scannedWith float64

	candidates []MatchCandidate
	total      int64
	listErr    error
	listedWith []string

	getErr     error
	accept     MergeResult
	acceptErr  error
	reject     MatchCandidate
	rejectErr  error
	resolvedBy []string
}

func (f *fakeMatchStore) ScanMatchCandidates(_ context.Context, minScore float64) (ScanResult, error) {
	f.scannedWith = minScore
	return f.scanResult, f.scanErr
}

func (f *fakeMatchStore) ListMatchCandidates(_ context.Context, status string, limit, offset int) ([]MatchCandidate, int64, error) {
	f.listedWith = []string{status, strconv.Itoa(limit), strconv.Itoa(offset)}
	return f.candidates, f.total, f.listErr
}

func (f *fakeMatchStore) GetMatchCandidate(_ context.Context, id int32) (MatchCandidate, error) {
	f.resolvedBy = append(f.resolvedBy, "get:"+strconv.Itoa(int(id)))
	if f.getErr != nil {
		return MatchCandidate{}, f.getErr
	}
	return MatchCandidate{ID: id}, nil
}

func (f *fakeMatchStore) AcceptMatchCandidate(_ context.Context, id int32, resolvedBy string) (MergeResult, error) {
	f.resolvedBy = append(f.resolvedBy, "accept:"+strconv.Itoa(int(id))+":"+resolvedBy)
	return f.accept, f.acceptErr
}

func (f *fakeMatchStore) RejectMatchCandidate(_ context.Context, id int32, resolvedBy string) (MatchCandidate, error) {
	f.resolvedBy = append(f.resolvedBy, "reject:"+strconv.Itoa(int(id))+":"+resolvedBy)
	return f.reject, f.rejectErr
}

// newMatchRouter monta las rutas de la revisión sin middlewares: la
// autenticación se prueba en el router de la API (TAL-78, TAL-199).
func newMatchRouter(store MatchStore) *chi.Mux {
	handler := NewMatchHandler(store, slog.New(slog.NewJSONHandler(io.Discard, nil)))
	r := chi.NewRouter()
	r.Use(httpx.RequestID)
	r.Post("/ingestion/match-candidates/scan", handler.Scan)
	r.Get("/ingestion/match-candidates", handler.List)
	r.Post("/ingestion/match-candidates/{id}/accept", handler.Accept)
	r.Post("/ingestion/match-candidates/{id}/reject", handler.Reject)
	return r
}

// callMatch hace la petición y devuelve el recorder para inspeccionar el body.
func callMatch(t *testing.T, r *chi.Mux, method, path, body string) *httptest.ResponseRecorder {
	t.Helper()
	req := httptest.NewRequest(method, path, strings.NewReader(body))
	if body != "" {
		req.Header.Set("Content-Type", "application/json")
	}
	rec := httptest.NewRecorder()
	r.ServeHTTP(rec, req)
	return rec
}

// problemCode lee el `code` de una respuesta problem+json.
func problemCode(t *testing.T, rec *httptest.ResponseRecorder) string {
	t.Helper()
	var problem struct {
		Code   string `json:"code"`
		Errors []struct {
			Field string `json:"field"`
		} `json:"errors"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &problem); err != nil {
		t.Fatalf("el body no es problem+json: %s", rec.Body.String())
	}
	return problem.Code
}

// TAL-255: el barrido usa el umbral por defecto sin body y el que se le pide
// con body; fuera de rango es 422 y un JSON roto es 400.
func TestMatchScan(t *testing.T) {
	t.Run("sin body usa el umbral por defecto", func(t *testing.T) {
		store := &fakeMatchStore{scanResult: ScanResult{Created: 3}}
		rec := callMatch(t, newMatchRouter(store), http.MethodPost, "/ingestion/match-candidates/scan", "")
		if rec.Code != http.StatusOK {
			t.Fatalf("status = %d, quiero 200 (%s)", rec.Code, rec.Body.String())
		}
		if store.scannedWith != DefaultMatchThreshold {
			t.Fatalf("minScore = %v, quiero %v", store.scannedWith, DefaultMatchThreshold)
		}
		var result ScanResult
		if err := json.Unmarshal(rec.Body.Bytes(), &result); err != nil || result.Created != 3 {
			t.Fatalf("body = %s", rec.Body.String())
		}
	})

	t.Run("con body usa el umbral pedido", func(t *testing.T) {
		store := &fakeMatchStore{}
		rec := callMatch(t, newMatchRouter(store), http.MethodPost, "/ingestion/match-candidates/scan", `{"minScore":0.9}`)
		if rec.Code != http.StatusOK || store.scannedWith != 0.9 {
			t.Fatalf("status = %d, minScore = %v", rec.Code, store.scannedWith)
		}
	})

	t.Run("JSON roto es 400", func(t *testing.T) {
		rec := callMatch(t, newMatchRouter(&fakeMatchStore{}), http.MethodPost, "/ingestion/match-candidates/scan", `{"minScore":`)
		if rec.Code != http.StatusBadRequest || problemCode(t, rec) != httpx.CodeMalformedJSON {
			t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
		}
	})

	t.Run("umbral fuera de rango es 422", func(t *testing.T) {
		rec := callMatch(t, newMatchRouter(&fakeMatchStore{}), http.MethodPost, "/ingestion/match-candidates/scan", `{"minScore":1.5}`)
		if rec.Code != http.StatusUnprocessableEntity || problemCode(t, rec) != httpx.CodeValidationFailed {
			t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
		}
	})

	t.Run("error interno es 500", func(t *testing.T) {
		store := &fakeMatchStore{scanErr: errors.New("boom")}
		rec := callMatch(t, newMatchRouter(store), http.MethodPost, "/ingestion/match-candidates/scan", "")
		if rec.Code != http.StatusInternalServerError || problemCode(t, rec) != httpx.CodeInternalError {
			t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
		}
	})
}

// TAL-255: la lista filtra por estado, pagina y devuelve el total en la cabecera.
func TestMatchList(t *testing.T) {
	t.Run("feliz con total", func(t *testing.T) {
		store := &fakeMatchStore{candidates: []MatchCandidate{{ID: 7, Status: "pending"}}, total: 12}
		rec := callMatch(t, newMatchRouter(store), http.MethodGet, "/ingestion/match-candidates?status=pending&limit=5", "")
		if rec.Code != http.StatusOK {
			t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
		}
		if got := rec.Header().Get("X-Total-Count"); got != "12" {
			t.Fatalf("X-Total-Count = %q, quiero 12", got)
		}
		if strings.Join(store.listedWith, ",") != "pending,5,0" {
			t.Fatalf("argumentos = %v", store.listedWith)
		}
	})

	t.Run("estado inválido es 400", func(t *testing.T) {
		rec := callMatch(t, newMatchRouter(&fakeMatchStore{}), http.MethodGet, "/ingestion/match-candidates?status=quiza", "")
		if rec.Code != http.StatusBadRequest || problemCode(t, rec) != httpx.CodeInvalidParameter {
			t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
		}
	})

	t.Run("limit cero es 400", func(t *testing.T) {
		rec := callMatch(t, newMatchRouter(&fakeMatchStore{}), http.MethodGet, "/ingestion/match-candidates?limit=0", "")
		if rec.Code != http.StatusBadRequest {
			t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
		}
	})

	t.Run("error interno es 500", func(t *testing.T) {
		store := &fakeMatchStore{listErr: errors.New("boom")}
		rec := callMatch(t, newMatchRouter(store), http.MethodGet, "/ingestion/match-candidates", "")
		if rec.Code != http.StatusInternalServerError {
			t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
		}
	})
}

// TAL-255: aceptar fusiona y responde qué producto sobrevivió; los conflictos
// que perderían datos son 409 y se explican, no se ejecutan.
func TestMatchAccept(t *testing.T) {
	t.Run("feliz", func(t *testing.T) {
		store := &fakeMatchStore{accept: MergeResult{CandidateID: 4, KeptProductID: "kept", MergedProductID: "gone", OffersMoved: 2}}
		rec := callMatch(t, newMatchRouter(store), http.MethodPost, "/ingestion/match-candidates/4/accept", "")
		if rec.Code != http.StatusOK {
			t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
		}
		var result MergeResult
		if err := json.Unmarshal(rec.Body.Bytes(), &result); err != nil || result.KeptProductID != "kept" || result.OffersMoved != 2 {
			t.Fatalf("body = %s", rec.Body.String())
		}
		// Sin sesión, quien resuelve es el token de servicio: no lo elige el cliente.
		if strings.Join(store.resolvedBy, ",") != "accept:4:token-de-servicio" {
			t.Fatalf("resolvedBy = %v", store.resolvedBy)
		}
	})

	cases := []struct {
		name   string
		path   string
		err    error
		status int
		code   string
	}{
		{"id inválido", "/ingestion/match-candidates/abc/accept", nil, http.StatusBadRequest, httpx.CodeInvalidParameter},
		{"no existe", "/ingestion/match-candidates/9/accept", ErrMatchCandidateNotFound, http.StatusNotFound, httpx.CodeNotFound},
		{"ya resuelta", "/ingestion/match-candidates/9/accept", ErrMatchCandidateResolved, http.StatusConflict, httpx.CodeConflict},
		{"producto borrado", "/ingestion/match-candidates/9/accept", ErrMergeProductsMissing, http.StatusConflict, httpx.CodeConflict},
		{"datos de usuario", "/ingestion/match-candidates/9/accept", ErrMergeHasUserData, http.StatusConflict, httpx.CodeConflict},
		{"url repetida", "/ingestion/match-candidates/9/accept", ErrMergeURLCollision, http.StatusConflict, httpx.CodeConflict},
		{"error interno", "/ingestion/match-candidates/9/accept", errors.New("boom"), http.StatusInternalServerError, httpx.CodeInternalError},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			store := &fakeMatchStore{acceptErr: tc.err}
			rec := callMatch(t, newMatchRouter(store), http.MethodPost, tc.path, "")
			if rec.Code != tc.status || problemCode(t, rec) != tc.code {
				t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
			}
		})
	}
}

// TAL-255: rechazar deja los productos separados y devuelve la pareja resuelta.
func TestMatchReject(t *testing.T) {
	t.Run("feliz", func(t *testing.T) {
		store := &fakeMatchStore{reject: MatchCandidate{ID: 5, Status: "rejected"}}
		rec := callMatch(t, newMatchRouter(store), http.MethodPost, "/ingestion/match-candidates/5/reject", "")
		if rec.Code != http.StatusOK {
			t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
		}
		var candidate MatchCandidate
		if err := json.Unmarshal(rec.Body.Bytes(), &candidate); err != nil || candidate.Status != "rejected" {
			t.Fatalf("body = %s", rec.Body.String())
		}
	})

	cases := []struct {
		name   string
		path   string
		err    error
		status int
		code   string
	}{
		{"id inválido", "/ingestion/match-candidates/-1/reject", nil, http.StatusBadRequest, httpx.CodeInvalidParameter},
		{"no existe", "/ingestion/match-candidates/9/reject", ErrMatchCandidateNotFound, http.StatusNotFound, httpx.CodeNotFound},
		{"ya resuelta", "/ingestion/match-candidates/9/reject", ErrMatchCandidateResolved, http.StatusConflict, httpx.CodeConflict},
		{"error interno", "/ingestion/match-candidates/9/reject", errors.New("boom"), http.StatusInternalServerError, httpx.CodeInternalError},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			store := &fakeMatchStore{rejectErr: tc.err}
			rec := callMatch(t, newMatchRouter(store), http.MethodPost, tc.path, "")
			if rec.Code != tc.status || problemCode(t, rec) != tc.code {
				t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
			}
		})
	}
}
