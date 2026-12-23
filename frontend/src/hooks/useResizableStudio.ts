import { useCallback, useEffect, useRef, useState } from "react";
import type React from "react";

function readSavedWidth(storageKey: string, fallback: number): number {
  try {
    const raw = window.localStorage.getItem(storageKey);
    if (!raw) return fallback;
    const parsed = Number(raw);
    return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : fallback;
  } catch {
    return fallback;
  }
}

function writeSavedWidth(storageKey: string, width: number): void {
  try {
    window.localStorage.setItem(storageKey, String(Math.round(width)));
  } catch {
    // ignore storage errors
  }
}

export interface ResizableStudioState {
  containerRef: React.RefObject<HTMLDivElement | null>;
  studioWidth: number;
  isDragging: boolean;
  isExpanded: boolean;
  setExpanded: (value: boolean) => void;
  toggleExpanded: () => void;
  handleMouseDown: (e: React.MouseEvent<HTMLDivElement>) => void;
  handleDoubleClick: () => void;
  resetWidth: () => void;
}

export function useResizableStudio(
  storageKey: string,
  defaultWidth = 430,
  minWidth = 380,
  maxRatio = 0.62,
): ResizableStudioState {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [studioWidth, setStudioWidth] = useState<number>(() =>
    Math.max(minWidth, readSavedWidth(storageKey, defaultWidth)),
  );
  const [isDragging, setIsDragging] = useState(false);
  const [isExpanded, setExpanded] = useState(false);

  const clampWidth = useCallback(
    (candidate: number): number => {
      const containerW = containerRef.current?.getBoundingClientRect().width ?? window.innerWidth;
      const maxWidth = Math.max(minWidth, Math.floor(containerW * maxRatio));
      return Math.min(maxWidth, Math.max(minWidth, Math.round(candidate)));
    },
    [minWidth, maxRatio],
  );

  // Держим ширину в допустимых границах при изменении размера окна
  useEffect(() => {
    const syncBounds = () => {
      setStudioWidth((cur) => clampWidth(cur));
    };
    syncBounds();
    window.addEventListener("resize", syncBounds);
    return () => window.removeEventListener("resize", syncBounds);
  }, [clampWidth]);

  const widthRef = useRef(studioWidth);
  useEffect(() => {
    widthRef.current = studioWidth;
  }, [studioWidth]);

  const resetWidth = useCallback(() => {
    const next = clampWidth(defaultWidth);
    setStudioWidth(next);
    writeSavedWidth(storageKey, next);
  }, [clampWidth, defaultWidth, storageKey]);

  const handleMouseDown = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      if (e.button !== 0 || isExpanded) return;
      e.preventDefault();
      const startX = e.clientX;
      const startWidth = widthRef.current;
      const prevUserSelect = document.body.style.userSelect;
      const prevCursor = document.body.style.cursor;
      document.body.style.userSelect = "none";
      document.body.style.cursor = "col-resize";
      setIsDragging(true);

      const onMouseMove = (moveEvt: MouseEvent) => {
        // Сдвиг влево расширяет правую студию, вправо - сужает
        const delta = startX - moveEvt.clientX;
        const next = clampWidth(startWidth + delta);
        widthRef.current = next;
        setStudioWidth(next);
      };

      const onMouseUp = () => {
        document.body.style.userSelect = prevUserSelect;
        document.body.style.cursor = prevCursor;
        setIsDragging(false);
        writeSavedWidth(storageKey, widthRef.current);
        window.removeEventListener("mousemove", onMouseMove);
        window.removeEventListener("mouseup", onMouseUp);
      };

      window.addEventListener("mousemove", onMouseMove);
      window.addEventListener("mouseup", onMouseUp);
    },
    [clampWidth, isExpanded, storageKey],
  );

  const toggleExpanded = useCallback(() => {
    setExpanded((prev) => !prev);
  }, []);

  return {
    containerRef,
    studioWidth,
    isDragging,
    isExpanded,
    setExpanded,
    toggleExpanded,
    handleMouseDown,
    handleDoubleClick: resetWidth,
    resetWidth,
  };
}
