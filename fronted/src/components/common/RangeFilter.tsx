import { useState } from "react";

interface RangeFilterProps {
  label: string;
  min: number;
  max: number;
  step?: number | "any";
  valueMin: string;
  valueMax: string;
  prefix?: string;
  suffix?: string;
  maximumFractionDigits?: number;
  onChange: (min: string, max: string) => void;
}

/**
 * Muestra un selector numérico de dos extremos. Recibe los límites disponibles,
 * los valores aplicados y un manejador de cambio; devuelve dos controles
 * accesibles que intercambian su función cuando un extremo cruza al otro.
 */
export default function RangeFilter({
  label,
  min,
  max,
  step = 1,
  valueMin,
  valueMax,
  prefix = "",
  suffix = "",
  maximumFractionDigits = 0,
  onChange,
}: RangeFilterProps) {
  /** Redondea un valor a la precisión admitida por el control del filtro. */
  const normalizeValue = (value: number) => Number(value.toFixed(step === 1 ? 0 : 2));
  const minValue = Number.isFinite(min) ? min : 0;
  const maxValue = Number.isFinite(max) ? max : minValue;
  const safeMin = normalizeValue(minValue);
  const safeMax = Math.max(safeMin, normalizeValue(maxValue));
  const [minHandle, setMinHandle] = useState<0 | 1>(0);
  const [activeHandle, setActiveHandle] = useState<0 | 1 | null>(null);

  /** Convierte un texto a un número finito y lo limita al rango disponible. */
  const parseValue = (value: string, fallback: number) => {
    if (value.trim() === "") return fallback;
    const parsed = Number(value);
    return Number.isFinite(parsed)
      ? Math.min(safeMax, Math.max(safeMin, normalizeValue(parsed)))
      : fallback;
  };
  const parsedMin = parseValue(valueMin, safeMin);
  const parsedMax = parseValue(valueMax, safeMax);
  const lower = Math.min(parsedMin, parsedMax);
  const upper = Math.max(parsedMin, parsedMax);
  const handleValues: [number, number] = minHandle === 0 ? [lower, upper] : [upper, lower];
  const rangeSize = safeMax - safeMin;
  const lowerPercent = rangeSize > 0 ? ((lower - safeMin) / rangeSize) * 100 : 0;
  const upperPercent = rangeSize > 0 ? ((upper - safeMin) / rangeSize) * 100 : 100;
  const disabled = safeMax <= safeMin;

  /** Da formato local al valor y agrega el prefijo o la unidad del filtro. */
  const formatValue = (value: number) =>
    `${prefix}${value.toLocaleString("es-CL", { maximumFractionDigits })}${suffix}`;

  /**
   * Aplica el movimiento de un extremo y conserva su identidad al cruzarse.
   * Recibe el índice del control arrastrado y su nuevo valor; no devuelve nada.
   */
  const changeHandle = (handle: 0 | 1, rawValue: number) => {
    const otherHandle = handle === 0 ? 1 : 0;
    const otherValue = handleValues[otherHandle];
    const value = Math.min(safeMax, Math.max(safeMin, normalizeValue(rawValue)));
    const nextMin = Math.min(value, otherValue);
    const nextMax = Math.max(value, otherValue);
    setMinHandle(value <= otherValue ? handle : otherHandle);
    setActiveHandle(handle);
    onChange(String(nextMin), String(nextMax));
  };

  return (
    <div className="pb-2 pt-2">
      <div className="relative h-6">
        <div className="absolute left-0 right-0 top-1/2 h-1 -translate-y-1/2 rounded-full bg-surface-3" />
        <div
          className="absolute top-1/2 h-1 -translate-y-1/2 rounded-full bg-prime"
          style={{ left: `${lowerPercent}%`, width: `${upperPercent - lowerPercent}%` }}
        />
        {([0, 1] as const).map((handle) => {
          const isMin = minHandle === handle;
          const value = handleValues[handle];
          return (
            <input
              key={handle}
              type="range"
              min={safeMin}
              max={safeMax}
              step={step}
              value={value}
              disabled={disabled}
              aria-label={`${isMin ? "Mínimo" : "Máximo"} de ${label}`}
              aria-valuetext={formatValue(value)}
              onPointerDown={() => setActiveHandle(handle)}
              onFocus={() => setActiveHandle(handle)}
              onBlur={() => setActiveHandle((current) => (current === handle ? null : current))}
              onChange={(event) => changeHandle(handle, Number(event.target.value))}
              className={`range-filter-input absolute inset-x-0 top-0 h-6 w-full cursor-grab appearance-none bg-transparent pointer-events-none focus-visible:outline-none disabled:cursor-not-allowed ${
                activeHandle === handle ? "z-30" : handle === 0 ? "z-20" : "z-10"
              } [&::-webkit-slider-runnable-track]:h-1 [&::-webkit-slider-runnable-track]:bg-transparent [&::-webkit-slider-thumb]:pointer-events-auto [&::-webkit-slider-thumb]:h-4 [&::-webkit-slider-thumb]:w-4 [&::-webkit-slider-thumb]:[margin-top:-6px] [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:border-2 [&::-webkit-slider-thumb]:border-surface [&::-webkit-slider-thumb]:bg-prime [&::-webkit-slider-thumb]:shadow-md [&::-moz-range-track]:h-1 [&::-moz-range-track]:bg-transparent [&::-moz-range-thumb]:pointer-events-auto [&::-moz-range-thumb]:h-4 [&::-moz-range-thumb]:w-4 [&::-moz-range-thumb]:rounded-full [&::-moz-range-thumb]:border-2 [&::-moz-range-thumb]:border-surface [&::-moz-range-thumb]:bg-prime [&::-moz-range-thumb]:shadow-md`}
            />
          );
        })}
      </div>
      <div className="mt-1 flex items-center justify-between gap-2 text-xs text-muted">
        <span>{formatValue(lower)}</span>
        <span>{formatValue(upper)}</span>
      </div>
    </div>
  );
}
