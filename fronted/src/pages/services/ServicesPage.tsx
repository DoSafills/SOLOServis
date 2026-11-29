import { useEffect, useState } from "react";
import type { Page, Service } from "../../types";
import { getServices } from "../../services/api/api";
import ServiceCard from "../../components/services/ServiceCard";
import RangeFilter from "../../components/common/RangeFilter";
import {
  Breadcrumb,
  EmptyState,
  Pagination,
  Skeleton,
  ServiceSkeletonGrid,
} from "../../components/common/ui";
import {
  type SessionStorageCodec,
  positiveIntegerSessionCodec,
  useSessionStorageState,
} from "../../hooks/useSessionStorageState";

interface Props {
  query: string;
  category?: string;
  group?: string;
  navigate: (page: Page) => void;
  favorites: Set<string>;
  compareList: Set<string>;
  cartServiceIds: ReadonlySet<string>;
  onToggleFavorite: (id: string, kind?: "product" | "service") => void;
  onToggleCompare: (id: string) => void;
  onAddServiceToCart: (service: Service) => Promise<boolean>;
}

type SortOption = "relevance" | "price-asc" | "price-desc" | "rating";

interface ServiceFilterState {
  priceMin: string;
  priceMax: string;
  selectedProviders: Set<string>;
  selectedSpecs: Record<string, Set<string>>;
  availableOnly: boolean;
}

const emptyFilters: ServiceFilterState = {
  priceMin: "",
  priceMax: "",
  selectedProviders: new Set(),
  selectedSpecs: {},
  availableOnly: false,
};

/**
 * Comprueba si un valor tiene forma de objeto para validar estado restaurado.
 * Recibe un valor desconocido y devuelve true cuando es un registro no nulo.
 */
function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/**
 * Valida el rango de precios antes de filtrar. Recibe el mínimo y el máximo
 * como texto y devuelve un mensaje en español cuando son inválidos.
 */
function getPriceRangeError(min: string, max: string): string | null {
  const minimum = min.trim() === "" ? null : Number(min);
  const maximum = max.trim() === "" ? null : Number(max);
  if (
    (minimum !== null && (!Number.isFinite(minimum) || minimum < 0)) ||
    (maximum !== null && (!Number.isFinite(maximum) || maximum < 0))
  ) {
    return "Los precios deben ser números iguales o mayores que cero.";
  }
  if (minimum !== null && maximum !== null && minimum > maximum) {
    return "El precio mínimo no puede ser mayor que el precio máximo.";
  }
  return null;
}

const serviceSortSessionCodec: SessionStorageCodec<SortOption> = {
  decode: (value) =>
    value === "relevance" || value === "price-asc" || value === "price-desc" || value === "rating"
      ? value
      : undefined,
  encode: (value) => value,
};

/**
 * Reconstruye un estado de filtros guardado en sesión.
 * @param value Valor leído de sessionStorage.
 * @returns El filtro validado, o undefined si no tiene la forma esperada.
 */
const decodeServiceFilter = (value: unknown): ServiceFilterState | undefined => {
  if (!isRecord(value)) return undefined;
  const { priceMin, priceMax, selectedProviders, selectedSpecs, availableOnly } = value;
  if (
    typeof priceMin !== "string" ||
    typeof priceMax !== "string" ||
    !Array.isArray(selectedProviders) ||
    !selectedProviders.every((provider) => typeof provider === "string") ||
    typeof availableOnly !== "boolean" ||
    !isRecord(selectedSpecs) ||
    getPriceRangeError(priceMin, priceMax) !== null
  ) {
    return undefined;
  }
  const restoredSpecs: Record<string, Set<string>> = {};
  for (const [name, values] of Object.entries(selectedSpecs)) {
    if (Array.isArray(values) && values.every((item) => typeof item === "string")) {
      restoredSpecs[name] = new Set(values);
    }
  }
  return {
    priceMin,
    priceMax,
    selectedProviders: new Set(selectedProviders),
    selectedSpecs: restoredSpecs,
    availableOnly,
  };
};

const serviceFiltersSessionCodec: SessionStorageCodec<ServiceFilterState> = {
  decode: decodeServiceFilter,
  encode: (filter) => ({
    ...filter,
    selectedProviders: [...filter.selectedProviders],
    selectedSpecs: Object.fromEntries(
      Object.entries(filter.selectedSpecs).map(([name, values]) => [name, [...values]]),
    ),
  }),
};

/**
 * Normaliza mayúsculas y espacios para comparar filtros sin distinguir
 * variaciones de escritura. Recibe el texto visible y devuelve su clave.
 */
const normalizeFilterValue = (value: string) => value.trim().toLocaleLowerCase("es");

/**
 * Construye las características y sus valores a partir de los servicios de
 * la categoría o búsqueda activa. Recibe la lista base y devuelve opciones
 * ordenadas, sin depender de los filtros seleccionados para que no desaparezcan.
 */
const getServiceSpecFilters = (services: Service[]) =>
  [...new Set(services.flatMap((service) => Object.keys(service.specs)))]
    .sort((a, b) => a.localeCompare(b, "es"))
    .map((name) => ({
      name,
      values: [
        ...new Set(
          services
            .map((service) => service.specs[name]?.trim())
            .filter((value): value is string => Boolean(value)),
        ),
      ].sort((a, b) => a.localeCompare(b, "es", { numeric: true })),
    }))
    .filter((spec) => spec.values.length > 0);

/**
 * Obtiene el rango de precios de los servicios base para dibujar el slider.
 * Recibe la lista sin filtros aplicados y devuelve límites finitos y ordenados.
 */
const getServicePriceRange = (services: Service[]) => {
  const prices = services
    .map((service) => service.monthlyPrice)
    .filter((price) => Number.isFinite(price) && price >= 0);
  if (prices.length === 0) return { min: 0, max: 0 };
  return prices.reduce(
    (range, price) => ({ min: Math.min(range.min, price), max: Math.max(range.max, price) }),
    { min: prices[0], max: prices[0] },
  );
};

interface FilterCheckboxProps {
  checked: boolean;
  label: string;
  onChange: (checked: boolean) => void;
}

/**
 * Muestra una opción de filtro con el mismo aspecto de las categorías de
 * productos. Recibe su estado, etiqueta y manejador de cambio; devuelve una
 * casilla accesible con fondo, foco y marca coherentes con la selección actual.
 */
function FilterCheckbox({ checked, label, onChange }: FilterCheckboxProps) {
  return (
    <label
      className={`flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-sm transition-colors focus-within:ring-2 focus-within:ring-prime/40 ${
        checked
          ? "bg-prime-muted font-semibold text-prime"
          : "text-muted-2 hover:bg-surface-2 hover:text-text"
      }`}
    >
      <span className="flex min-w-0 items-center gap-2">
        <input
          type="checkbox"
          checked={checked}
          onChange={(event) => onChange(event.target.checked)}
          className="sr-only"
        />
        <span
          aria-hidden="true"
          className={`flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors ${
            checked ? "border-prime bg-prime text-[#181714]" : "border-bd bg-surface-2"
          }`}
        >
          {checked && (
            <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
              <path
                d="m3.5 8 3 3 6-6"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          )}
        </span>
        <span>{label}</span>
      </span>
    </label>
  );
}

/**
 * Renderiza el catálogo de servicios y sus filtros locales. Recibe la ruta,
 * las acciones del catálogo y los estados de favoritos, comparación y carrito;
 * devuelve la página completa sin realizar escrituras ni cambiar la API.
 */
export default function ServicesPage({
  query,
  category,
  group,
  navigate,
  favorites,
  compareList,
  cartServiceIds,
  onToggleFavorite,
  onToggleCompare,
  onAddServiceToCart,
}: Props) {
  const sessionKey = `soloservice.service-search:${JSON.stringify([query, category, group])}`;
  const [services, setServices] = useState<Service[]>([]);
  const [sort, setSort] = useSessionStorageState<SortOption>(
    `${sessionKey}:sort`,
    () => "relevance",
    serviceSortSessionCodec,
  );
  const [activeFilters, setActiveFilters] = useSessionStorageState<ServiceFilterState>(
    `${sessionKey}:filters`,
    () => emptyFilters,
    serviceFiltersSessionCodec,
  );
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [page, setPage] = useSessionStorageState(
    `${sessionKey}:page`,
    () => 1,
    positiveIntegerSessionCodec,
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [filterError, setFilterError] = useState<string | null>(null);
  const perPage = 6;
  const { priceMin, priceMax, selectedProviders, selectedSpecs, availableOnly } = activeFilters;
  const [priceMinDraft, setPriceMinDraft] = useState(priceMin);
  const [priceMaxDraft, setPriceMaxDraft] = useState(priceMax);

  /**
   * Mezcla los filtros activos y vuelve a la primera página. Recibe el parche
   * a aplicar y no devuelve nada.
   */
  const updateActiveFilters = (update: Partial<ServiceFilterState>) => {
    setActiveFilters((previous) => ({ ...previous, ...update }));
    setPage(1);
  };

  /**
   * Actualiza los filtros mediante su estado anterior y vuelve a la primera
   * página. Recibe la función de transformación y no devuelve nada.
   */
  const updateActiveFiltersWith = (update: (current: ServiceFilterState) => ServiceFilterState) => {
    setActiveFilters(update);
    setPage(1);
  };

  /**
   * Aplica el rango de precio elegido en tiempo real. Recibe ambos extremos,
   * limpia el filtro cuando ocupa todo el rango disponible y valida antes de
   * filtrar; no devuelve nada.
   */
  const updatePriceRange = (nextMinValue: string, nextMaxValue: string) => {
    const nextMin = Number(nextMinValue) <= servicePriceRange.min ? "" : nextMinValue;
    const nextMax = Number(nextMaxValue) >= servicePriceRange.max ? "" : nextMaxValue;
    setPriceMinDraft(nextMin);
    setPriceMaxDraft(nextMax);

    const validationError = getPriceRangeError(nextMin, nextMax);
    if (validationError) {
      setFilterError(validationError);
      return;
    }
    setFilterError(null);
    updateActiveFilters({ priceMin: nextMin, priceMax: nextMax });
  };

  useEffect(() => {
    let cancelled = false;
    /**
     * Carga los servicios una sola vez y conserva el resultado si el componente
     * sigue montado. No recibe parámetros y no devuelve nada.
     */
    async function loadServices() {
      setLoading(true);
      setError(null);
      try {
        const result = await getServices();
        if (!cancelled) setServices(result);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Error al cargar los servicios");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void loadServices();
    return () => {
      cancelled = true;
    };
  }, []);

  const departmentServices = services.filter((service) => {
    if (category && normalizeFilterValue(service.category) !== normalizeFilterValue(category)) {
      return false;
    }
    if (
      query &&
      !service.name.toLocaleLowerCase("es").includes(query.toLocaleLowerCase("es")) &&
      !service.provider.toLocaleLowerCase("es").includes(query.toLocaleLowerCase("es")) &&
      !service.category.toLocaleLowerCase("es").includes(query.toLocaleLowerCase("es")) &&
      !service.subcategory.toLocaleLowerCase("es").includes(query.toLocaleLowerCase("es"))
    ) {
      return false;
    }
    return true;
  });

  const matchingServices = group
    ? departmentServices.filter((service) => (service.subcategory.trim() || "Servicios") === group)
    : departmentServices;
  const providers = [...new Set(matchingServices.map((service) => service.provider))].sort((a, b) =>
    a.localeCompare(b, "es"),
  );
  const specFilters = getServiceSpecFilters(matchingServices);
  const servicePriceRange = getServicePriceRange(matchingServices);
  const minimumPrice = priceMin ? Number(priceMin) : null;
  const maximumPrice = priceMax ? Number(priceMax) : null;

  let filtered = matchingServices.filter((service) => {
    if (selectedProviders.size > 0 && !selectedProviders.has(service.provider)) return false;
    if (availableOnly && (!service.offerId || service.offerId <= 0)) return false;
    if (
      minimumPrice !== null &&
      Number.isFinite(minimumPrice) &&
      service.monthlyPrice < minimumPrice
    ) {
      return false;
    }
    if (
      maximumPrice !== null &&
      Number.isFinite(maximumPrice) &&
      service.monthlyPrice > maximumPrice
    ) {
      return false;
    }
    return Object.entries(selectedSpecs).every(([name, values]) => {
      if (values.size === 0) return true;
      const value = service.specs[name];
      return value ? values.has(normalizeFilterValue(value)) : false;
    });
  });

  filtered = [...filtered].sort((first, second) => {
    if (sort === "price-asc") return first.monthlyPrice - second.monthlyPrice;
    if (sort === "price-desc") return second.monthlyPrice - first.monthlyPrice;
    if (sort === "rating") return second.rating - first.rating;
    return 0;
  });
  const paginated = filtered.slice((page - 1) * perPage, page * perPage);
  /**
   * Cuenta las restricciones activas para mostrar el acceso para limpiarlas.
   * Recibe el estado de filtros y devuelve la suma de selecciones y rangos.
   */
  const getFilterCount = (filters: ServiceFilterState) =>
    filters.selectedProviders.size +
    Object.values(filters.selectedSpecs).reduce((count, values) => count + values.size, 0) +
    Number(Boolean(filters.priceMin || filters.priceMax)) +
    Number(filters.availableOnly);

  /**
   * Alterna un proveedor y actualiza los resultados de inmediato. Recibe el
   * nombre visible del proveedor y no devuelve nada.
   */
  const toggleProvider = (provider: string) => {
    updateActiveFiltersWith((current) => {
      const next = new Set(current.selectedProviders);
      if (next.has(provider)) next.delete(provider);
      else next.add(provider);
      return { ...current, selectedProviders: next };
    });
  };

  /**
   * Alterna un valor de característica y actualiza los resultados de inmediato.
   * Recibe el nombre de la característica y el valor visible, y no devuelve nada.
   */
  const toggleSpecValue = (name: string, value: string) => {
    const normalizedValue = normalizeFilterValue(value);
    updateActiveFiltersWith((current) => {
      const next = { ...current.selectedSpecs };
      const values = new Set(next[name] ?? []);
      if (values.has(normalizedValue)) values.delete(normalizedValue);
      else values.add(normalizedValue);
      if (values.size === 0) delete next[name];
      else next[name] = values;
      return { ...current, selectedSpecs: next };
    });
  };

  /** Elimina todos los filtros y sus borradores, y vuelve a la primera página. */
  const clearFilters = () => {
    setPriceMinDraft("");
    setPriceMaxDraft("");
    setFilterError(null);
    updateActiveFilters({ ...emptyFilters });
  };
  /** Navega al catálogo completo de servicios sin consulta ni categoría. */
  const goToAllServices = () => navigate({ id: "search-services", query: "" });
  /**
   * Construye el panel de filtros para escritorio o móvil. No recibe parámetros
   * y devuelve los controles conectados al estado local, sin recargar la página.
   */
  const renderFilters = () => (
    <div className="space-y-2">
      <details className="border-b border-bd pb-2" open>
        <summary className="cursor-pointer list-none py-2 text-sm font-semibold text-text">
          Precio del servicio <span className="float-right text-muted">⌄</span>
        </summary>
        <RangeFilter
          label="Precio del servicio"
          min={servicePriceRange.min}
          max={servicePriceRange.max}
          step="any"
          valueMin={priceMinDraft}
          valueMax={priceMaxDraft}
          prefix="$"
          onChange={updatePriceRange}
        />
      </details>

      <details className="border-b border-bd pb-2">
        <summary className="cursor-pointer list-none py-2 text-sm font-semibold text-text">
          Proveedor <span className="float-right text-muted">⌄</span>
        </summary>
        <div className="max-h-48 space-y-1 overflow-y-auto pb-2 pt-1">
          {providers.map((provider) => (
            <FilterCheckbox
              key={provider}
              checked={selectedProviders.has(provider)}
              label={provider}
              onChange={() => toggleProvider(provider)}
            />
          ))}
        </div>
      </details>

      <details className="border-b border-bd pb-2">
        <summary className="cursor-pointer list-none py-2 text-sm font-semibold text-text">
          Disponibilidad <span className="float-right text-muted">⌄</span>
        </summary>
        <FilterCheckbox
          checked={availableOnly}
          label="Solo servicios con oferta"
          onChange={(checked) => updateActiveFilters({ availableOnly: checked })}
        />
      </details>

      {specFilters.length > 0 && (
        <details className="border-b border-bd pb-2" open>
          <summary className="cursor-pointer list-none py-2 text-sm font-semibold text-text">
            Características de los servicios <span className="float-right text-muted">⌄</span>
          </summary>
          <div className="max-h-72 space-y-3 overflow-y-auto pb-2 pt-1">
            {specFilters.map((spec) => (
              <fieldset key={spec.name}>
                <legend className="mb-1.5 text-xs font-semibold text-muted">{spec.name}</legend>
                <div className="space-y-1">
                  {spec.values.map((value) => (
                    <FilterCheckbox
                      key={value}
                      checked={selectedSpecs[spec.name]?.has(normalizeFilterValue(value)) ?? false}
                      label={value}
                      onChange={() => toggleSpecValue(spec.name, value)}
                    />
                  ))}
                </div>
              </fieldset>
            ))}
          </div>
        </details>
      )}

      {getFilterCount(activeFilters) > 0 && (
        <button
          type="button"
          onClick={clearFilters}
          className="pt-2 text-xs font-semibold text-prime hover:text-prime-dark"
        >
          Limpiar filtros
        </button>
      )}
    </div>
  );

  if (loading) {
    return (
      <div className="mx-auto max-w-7xl px-4 py-8">
        <Skeleton className="mb-6 h-4 w-44" />
        <div className="mb-6 border-b border-bd pb-5">
          <Skeleton className="mb-3 h-8 w-64" />
          <Skeleton className="h-4 w-80 max-w-full" />
        </div>
        <ServiceSkeletonGrid count={6} className="grid grid-cols-1 gap-4 sm:grid-cols-2" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="max-w-7xl mx-auto px-4 py-20 text-center">
        <p className="text-warn mb-4">{error}</p>
        <button
          onClick={goToAllServices}
          style={{ background: "#E8001B", color: "#0A0A0A" }}
          className="px-5 py-2 rounded-xl text-sm font-semibold"
        >
          Ver todos los servicios
        </button>
      </div>
    );
  }

  const heading =
    category ??
    (group
      ? `${group}${query ? `: ${query}` : ""}`
      : query
        ? `Resultados para "${query}"`
        : "Todos los servicios");

  return (
    <div className="max-w-7xl mx-auto px-4 py-8">
      {filterError && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center p-4">
          <button
            type="button"
            aria-label="Cerrar error"
            className="absolute inset-0 bg-black/60 backdrop-blur-sm"
            onClick={() => setFilterError(null)}
          />
          <section
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="service-filter-error-title"
            className="relative w-full max-w-md rounded-2xl border border-bd bg-surface p-6 shadow-2xl"
          >
            <div className="mb-4 flex items-start justify-between gap-4">
              <h2 id="service-filter-error-title" className="text-lg font-semibold text-text">
                Revisa los filtros del servicio
              </h2>
              <button
                type="button"
                aria-label="Cerrar"
                onClick={() => setFilterError(null)}
                className="rounded-full border border-bd p-2 text-muted transition-colors hover:text-text"
              >
                <svg
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  aria-hidden="true"
                >
                  <path d="M18 6 6 18" />
                  <path d="m6 6 12 12" />
                </svg>
              </button>
            </div>
            <p className="text-sm text-muted" role="alert">
              {filterError}
            </p>
            <div className="mt-6 flex justify-end">
              <button
                type="button"
                onClick={() => setFilterError(null)}
                className="rounded-lg bg-gradient-to-r from-prime to-prime-dark px-4 py-2 text-sm font-semibold text-[#181714] transition hover:brightness-110"
              >
                Entendido
              </button>
            </div>
          </section>
        </div>
      )}
      <Breadcrumb
        items={[
          { label: "Inicio", onClick: () => navigate({ id: "home" }) },
          { label: "Servicios", onClick: () => navigate({ id: "service-categories" }) },
          ...(category ? [{ label: category }] : []),
          ...(query ? [{ label: `"${query}"` }] : []),
        ]}
      />

      <div className="flex items-start justify-between mb-6 flex-wrap gap-3">
        <div>
          <h1 className="text-2xl font-bold text-text">
            {query && !category ? `Resultados para "${query}"` : heading}
          </h1>
          <p className="text-sm text-muted mt-1">{filtered.length} servicios encontrados</p>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <button
            type="button"
            onClick={() => setFiltersOpen(true)}
            style={{ background: "var(--color-surface)", border: "1px solid var(--color-bd)" }}
            className="lg:hidden flex items-center gap-1.5 px-3 py-2 rounded-xl text-sm text-muted-2 hover:border-prime hover:text-prime transition-all"
          >
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              aria-hidden="true"
            >
              <line x1="4" y1="6" x2="11" y2="6" />
              <line x1="8" y1="2" x2="8" y2="10" />
              <line x1="4" y1="18" x2="11" y2="18" />
              <line x1="8" y1="14" x2="8" y2="22" />
              <line x1="13" y1="12" x2="20" y2="12" />
              <line x1="16" y1="8" x2="16" y2="16" />
            </svg>
            Filtros
          </button>
          <select
            value={sort}
            onChange={(event) => {
              setSort(event.target.value as SortOption);
              setPage(1);
            }}
            style={{
              background: "var(--color-surface)",
              border: "1px solid var(--color-bd)",
              color: "var(--color-muted)",
            }}
            className="px-3 py-2 rounded-xl text-sm focus:outline-none focus:border-prime transition-colors"
          >
            <option value="relevance">Relevancia</option>
            <option value="price-asc">Precio: menor a mayor</option>
            <option value="price-desc">Precio: mayor a menor</option>
            <option value="rating">Mejor valoración</option>
          </select>
        </div>
      </div>

      <div className="flex gap-6">
        <aside className="sticky top-28 hidden max-h-[calc(100dvh-10rem)] w-60 shrink-0 self-start overflow-y-auto overscroll-contain rounded-2xl border border-bd bg-surface p-4 shadow-xl shadow-black/10 lg:block">
          <h3 className="text-sm font-semibold text-text mb-5">Filtros</h3>
          {renderFilters()}
        </aside>

        {filtersOpen && (
          <div className="fixed inset-0 z-50 lg:hidden">
            <div
              className="absolute inset-0 bg-black/60 backdrop-blur-sm"
              onClick={() => setFiltersOpen(false)}
            />
            <div className="absolute bottom-0 right-0 top-0 w-80 max-w-[90vw] overflow-y-auto overscroll-contain border-l border-bd bg-surface p-5 shadow-2xl">
              <div className="flex items-center justify-between mb-6">
                <h3 className="text-sm font-semibold text-text">Filtros</h3>
                <button
                  type="button"
                  onClick={() => setFiltersOpen(false)}
                  aria-label="Cerrar filtros"
                  className="text-muted hover:text-text transition-colors"
                >
                  <svg
                    width="18"
                    height="18"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    aria-hidden="true"
                  >
                    <path d="M18 6 6 18" />
                    <path d="m6 6 12 12" />
                  </svg>
                </button>
              </div>
              {renderFilters()}
            </div>
          </div>
        )}

        <div className="flex-1 min-w-0">
          {paginated.length === 0 ? (
            <EmptyState
              title="No encontramos servicios"
              description={`No hay servicios que coincidan con "${query}". Intenta con otros términos o elimina algunos filtros.`}
              action={{ label: "Modificar búsqueda", onClick: () => navigate({ id: "home" }) }}
            />
          ) : (
            <>
              <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                {paginated.map((service) => (
                  <ServiceCard
                    key={service.id}
                    service={service}
                    navigate={navigate}
                    isFavorite={favorites.has(service.id)}
                    isComparing={compareList.has(service.id)}
                    isInCart={cartServiceIds.has(service.id)}
                    onToggleFavorite={onToggleFavorite}
                    onToggleCompare={onToggleCompare}
                    onAddToCart={onAddServiceToCart}
                  />
                ))}
              </div>
              <Pagination
                page={page}
                total={filtered.length}
                perPage={perPage}
                onChange={setPage}
              />
            </>
          )}
        </div>
      </div>
    </div>
  );
}
