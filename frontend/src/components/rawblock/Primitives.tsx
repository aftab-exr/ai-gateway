import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode } from "react";

interface RawButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "default" | "primary" | "blue" | "danger";
  size?: "md" | "sm";
}

export function RawButton({
  variant = "default",
  size = "md",
  className = "",
  children,
  ...rest
}: RawButtonProps) {
  const variantClass = variant === "default" ? "" : `rb-btn--${variant}`;
  const sizeClass = size === "sm" ? "rb-btn--sm" : "";
  return (
    <button className={`rb-btn ${variantClass} ${sizeClass} ${className}`.trim()} {...rest}>
      {children}
    </button>
  );
}

interface RawCardProps {
  title: string;
  subtitle?: string;
  rightSlot?: ReactNode;
  heavy?: boolean;
  invertedHeader?: boolean;
  children: ReactNode;
}

export function RawCard({
  title,
  subtitle,
  rightSlot,
  heavy = false,
  invertedHeader = false,
  children,
}: RawCardProps) {
  return (
    <section className={`rb-card ${heavy ? "rb-card--heavy" : ""}`.trim()}>
      <header className={`rb-card-header ${invertedHeader ? "rb-card-header--inverted" : ""}`.trim()}>
        <div>
          <h3 style={{ fontSize: "15px", fontWeight: 700 }}>{title}</h3>
          {subtitle && (
            <div style={{ fontSize: "11px", opacity: 0.85, marginTop: "2px" }}>{subtitle}</div>
          )}
        </div>
        {rightSlot && <div>{rightSlot}</div>}
      </header>
      <div className="rb-card-body">{children}</div>
    </section>
  );
}

interface RawInputProps extends InputHTMLAttributes<HTMLInputElement> {
  label: string;
}

export function RawInput({ label, id, ...rest }: RawInputProps) {
  const inputId = id || label.toLowerCase().replace(/\s+/g, "-");
  return (
    <div className="rb-field">
      <label className="rb-label" htmlFor={inputId}>
        {label}
      </label>
      <input id={inputId} className="rb-input" {...rest} />
    </div>
  );
}

interface StatusChipProps {
  tone: "closed" | "open" | "half_open" | "ok" | "warn" | "error" | "blue" | "muted";
  label: string;
}

export function StatusChip({ tone, label }: StatusChipProps) {
  return <span className={`rb-chip rb-chip--${tone}`}>{label}</span>;
}

interface FilterChipProps {
  label: string;
  selected: boolean;
  onClick: () => void;
}

export function FilterChip({ label, selected, onClick }: FilterChipProps) {
  return (
    <button
      type="button"
      className={`rb-filter-chip ${selected ? "is-selected" : ""}`.trim()}
      onClick={onClick}
    >
      {label}
    </button>
  );
}

interface RawCheckboxProps {
  label: string;
  checked: boolean;
  onChange: (next: boolean) => void;
}

export function RawCheckbox({ label, checked, onChange }: RawCheckboxProps) {
  return (
    <div
      role="checkbox"
      aria-label={label}
      aria-checked={checked}
      tabIndex={0}
      className="rb-checkbox"
      onClick={() => onChange(!checked)}
      onKeyDown={(e) => {
        if (e.key === " " || e.key === "Enter") {
          e.preventDefault();
          onChange(!checked);
        }
      }}
    >
      <span className={`rb-checkbox-box ${checked ? "is-checked" : ""}`.trim()}>
        {checked ? "X" : ""}
      </span>
      <span>{label}</span>
    </div>
  );
}

interface RawTableProps {
  headers: string[];
  children: ReactNode;
}

export function RawTable({ headers, children }: RawTableProps) {
  return (
    <div className="rb-table-wrap">
      <table className="rb-table">
        <thead>
          <tr>
            {headers.map((h) => (
              <th key={h}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}