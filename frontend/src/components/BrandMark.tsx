export function BrandMark({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      aria-hidden="true"
      className={className}
    >
      <rect x="2" y="2" width="16" height="16" rx="2.5" stroke="currentColor" strokeWidth="1.5" />
      <path d="M2 8.5H18" stroke="currentColor" strokeWidth="1.5" />
      <circle cx="5.75" cy="5.25" r="1" fill="currentColor" />
      <path d="M6.25 13H13.75" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}
