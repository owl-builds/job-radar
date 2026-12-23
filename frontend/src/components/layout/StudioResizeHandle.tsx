import React from "react";

interface StudioResizeHandleProps {
  isDragging: boolean;
  onMouseDown: (e: React.MouseEvent<HTMLDivElement>) => void;
  onDoubleClick: () => void;
  testId?: string;
}

export const StudioResizeHandle: React.FC<StudioResizeHandleProps> = ({
  isDragging,
  onMouseDown,
  onDoubleClick,
  testId = "studio-resize-handle",
}) => {
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="Изменить ширину правой панели"
      data-testid={testId}
      title="Потяните для изменения ширины. Двойной клик - сбросить"
      onMouseDown={onMouseDown}
      onDoubleClick={onDoubleClick}
      className="w-[6px] shrink-0 my-5 cursor-col-resize select-none flex items-center justify-center group"
    >
      <div
        className={`h-14 w-[2px] rounded-full transition-all duration-150 ${
          isDragging ? "h-24 opacity-100" : "opacity-35 group-hover:h-24 group-hover:opacity-100"
        }`}
        style={{
          backgroundColor: isDragging ? "var(--accent-primary)" : "var(--border-strong)",
        }}
      />
    </div>
  );
};
