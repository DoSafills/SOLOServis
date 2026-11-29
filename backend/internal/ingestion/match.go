package ingestion

import (
	"errors"
	"math"
	"strings"
	"time"
	"unicode"
)

// DefaultMatchThreshold es el puntaje mínimo de similitud con el que se propone
// una pareja para revisión (TAL-255). Por debajo de ese valor dos productos de
// la misma marca y categoría se consideran distintos sin más: proponer todo lo
// que comparte marca convertiría la revisión en ruido.
const DefaultMatchThreshold = 0.85

// MaxMatchGroupSize acota cuántos productos de una misma marca y categoría se
// comparan entre sí en un barrido. El costo crece con el cuadrado del grupo; un
// grupo enorme suele ser una categoría mal asignada, no decenas de duplicados.
const MaxMatchGroupSize = 400

// MaxCandidatesPerScan acota cuántas parejas nuevas guarda un barrido, para que
// un catálogo recién cargado no llene la tabla de una sola vez.
const MaxCandidatesPerScan = 500

// MaxDifferentDigitsScore es el techo de similitud cuando los números de los
// dos nombres no coinciden. Queda por debajo de DefaultMatchThreshold a
// propósito: 400L y 555L son productos distintos aunque se escriban igual.
const MaxDifferentDigitsScore = 0.5

// MinAllowedMatchScore y MaxAllowedMatchScore acotan el `minScore` que acepta
// el barrido. Por debajo de 0.5 casi todo se parece; 1 exige nombres iguales.
const (
	MinAllowedMatchScore = 0.5
	MaxAllowedMatchScore = 1.0
)

var (
	// ErrMatchCandidateNotFound indica que la pareja indicada no existe.
	ErrMatchCandidateNotFound = errors.New("match candidate not found")
	// ErrMatchCandidateResolved indica que la pareja ya fue aceptada o rechazada.
	ErrMatchCandidateResolved = errors.New("match candidate already resolved")
	// ErrMergeHasUserData impide fusionar un producto con interés, reseña,
	// carrito o comparación: esa decisión se toma a mano para no perder datos.
	ErrMergeHasUserData = errors.New("product has user data")
	// ErrMergeURLCollision impide fusionar cuando dos ofertas de la misma tienda
	// comparten la URL normalizada: mover una sobre la otra rompe el índice único.
	ErrMergeURLCollision = errors.New("product offer url collision")
	// ErrMergeProductsMissing indica que alguno de los dos productos ya no existe.
	ErrMergeProductsMissing = errors.New("match candidate products missing")
)

// MatchCandidate es una pareja de productos que se parecen pero no lo
// suficiente para que la ingesta los una sola (TAL-255). El revisor decide si
// se fusionan (accept) o se dejan separados (reject).
type MatchCandidate struct {
	ID         int32            `json:"id"`
	Reason     string           `json:"reason"`
	Score      float64          `json:"score"`
	Status     string           `json:"status"`
	CreatedAt  time.Time        `json:"createdAt"`
	ResolvedAt *time.Time       `json:"resolvedAt"`
	ResolvedBy *string          `json:"resolvedBy"`
	Product    CandidateProduct `json:"product"`
	Candidate  CandidateProduct `json:"candidate"`
}

// CandidateProduct es el resumen de un producto dentro de una pareja: lo justo
// para decidir sin abrir el catálogo. `Stores` es lo que delata el caso del
// ticket, el mismo artículo repartido en dos tiendas.
type CandidateProduct struct {
	ID       string `json:"id"`
	Name     string `json:"name"`
	Brand    string `json:"brand"`
	Category string `json:"category"`
	Stores   int32  `json:"stores"`
	Offers   int32  `json:"offers"`
}

// ScanResult resume un barrido de parejas dudosas: grupos comparados, productos
// mirados, parejas nuevas y grupos omitidos por tamaño.
type ScanResult struct {
	Groups   int32   `json:"groups"`
	Products int32   `json:"products"`
	Created  int32   `json:"created"`
	Skipped  int32   `json:"skippedGroups"`
	MinScore float64 `json:"minScore"`
}

// MergeResult es el resultado de aceptar una pareja: qué producto sobrevivió,
// cuál se fusionó y cuántas ofertas se movieron. Los ids son los públicos
// (UUID), los mismos que devuelve el catálogo.
type MergeResult struct {
	CandidateID     int32  `json:"candidateId"`
	KeptProductID   string `json:"keptProductId"`
	MergedProductID string `json:"mergedProductId"`
	OffersMoved     int32  `json:"offersMoved"`
}

// normalizeProductName deja el nombre comparable entre tiendas: minúsculas y
// solo letras y dígitos, sin espacios ni puntuación. Así "REFRIGERADOR 242L No
// Frost" y "Refrigerador 242 L no frost" quedan en la misma cadena; las tildes
// se conservan porque las dos tiendas escriben el mismo texto.
func normalizeProductName(name string) string {
	var b strings.Builder
	b.Grow(len(name))
	for _, r := range strings.ToLower(name) {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			b.WriteRune(r)
		}
	}
	return b.String()
}

// nameTokens parte el nombre en palabras alfanuméricas, ya en minúsculas.
// "Refrigerador 242L No-Frost" da {refrigerador, 242l, no, frost}.
func nameTokens(name string) map[string]struct{} {
	tokens := map[string]struct{}{}
	for _, field := range strings.FieldsFunc(strings.ToLower(name), func(r rune) bool {
		return !unicode.IsLetter(r) && !unicode.IsDigit(r)
	}) {
		tokens[field] = struct{}{}
	}
	return tokens
}

// digitTokens devuelve los grupos de dígitos del nombre: 242L y 242 L dan el
// mismo {242}, y 1250IN da {1250}. En un electrodoméstico el número es la
// variante (capacidad, modelo), así que esta es la señal que separa dos
// productos parecidos.
func digitTokens(name string) map[string]struct{} {
	tokens := map[string]struct{}{}
	current := strings.Builder{}
	flush := func() {
		if current.Len() > 0 {
			tokens[current.String()] = struct{}{}
			current.Reset()
		}
	}
	for _, r := range name {
		if unicode.IsDigit(r) {
			current.WriteRune(r)
			continue
		}
		flush()
	}
	flush()
	return tokens
}

// sameDigits indica si dos nombres tienen exactamente los mismos grupos de
// dígitos. Dos listas vacías cuentan como iguales.
func sameDigits(a, b map[string]struct{}) bool {
	if len(a) != len(b) {
		return false
	}
	for token := range a {
		if _, ok := b[token]; !ok {
			return false
		}
	}
	return true
}

// nameSimilarity mide cuánto se parecen dos nombres de producto entre 0 y 1.
// Combina dos medidas y se queda con la mejor, porque fallan en casos distintos:
//
//   - Levenshtein sobre el nombre normalizado: bien para una letra de más, una
//     abreviatura o una errata.
//   - Jaccard sobre las palabras: bien cuando el mismo nombre viene en otro
//     orden ("ALTUS 1250IN REFRIGERADOR 242L"), que en Levenshtein se ve como
//     una edición en cada letra.
//
// Encima de eso hay un techo: si los números de los dos nombres no coinciden
// (400L contra 555L), el puntaje se queda en MaxDifferentDigitsScore aunque el
// texto se parezca. Son productos distintos de la misma marca, y unirlos sería
// peor que dejarlos separados. Dos nombres sin palabras dan 0.
func nameSimilarity(a, b string) float64 {
	left, right := normalizeProductName(a), normalizeProductName(b)
	if left == "" || right == "" {
		return 0
	}
	if left == right {
		return 1
	}
	longest := len(left)
	if len(right) > longest {
		longest = len(right)
	}
	editScore := 1 - float64(levenshtein(left, right))/float64(longest)
	tokenScore := jaccard(nameTokens(a), nameTokens(b))
	score := math.Max(editScore, tokenScore)
	if !sameDigits(digitTokens(a), digitTokens(b)) {
		score = math.Min(score, MaxDifferentDigitsScore)
	}
	return score
}

// jaccard devuelve el tamaño de la intersección sobre el de la unión de dos
// conjuntos de palabras: 1 si son las mismas, 0 si no comparten ninguna.
func jaccard(a, b map[string]struct{}) float64 {
	if len(a) == 0 || len(b) == 0 {
		return 0
	}
	shared := 0
	for token := range a {
		if _, ok := b[token]; ok {
			shared++
		}
	}
	union := len(a) + len(b) - shared
	if union == 0 {
		return 0
	}
	return float64(shared) / float64(union)
}

// levenshtein calcula la distancia de edición entre dos cadenas medidas en
// runas (una letra con tilde cuenta como una edición, no como dos bytes).
// Usa dos filas en vez de la matriz completa: el barrido compara muchos pares.
func levenshtein(a, b string) int {
	ar, br := []rune(a), []rune(b)
	if len(ar) == 0 {
		return len(br)
	}
	if len(br) == 0 {
		return len(ar)
	}
	previous := make([]int, len(br)+1)
	current := make([]int, len(br)+1)
	for j := range previous {
		previous[j] = j
	}
	for i := 1; i <= len(ar); i++ {
		current[0] = i
		for j := 1; j <= len(br); j++ {
			cost := 1
			if ar[i-1] == br[j-1] {
				cost = 0
			}
			current[j] = min(previous[j]+1, current[j-1]+1, previous[j-1]+cost)
		}
		previous, current = current, previous
	}
	return previous[len(br)]
}
