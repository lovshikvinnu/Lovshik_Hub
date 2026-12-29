import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";

export function CopyButton({
  value,
  label = "Copy",
  copiedLabel = "Copied",
  ariaLabel,
  className = "",
}: {
  value: string;
  label?: string;
  copiedLabel?: string;
  ariaLabel?: string;
  className?: string;
}) {
  const [state, setState] = useState<"idle" | "copied" | "error">("idle");
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) clearTimeout(timerRef.current);
    };
  }, []);

  async function handleCopy() {
    if (timerRef.current !== null) clearTimeout(timerRef.current);
    try {
      if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
        throw new Error("Clipboard API unavailable");
      }
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      setState("error");
    }
    timerRef.current = setTimeout(() => setState("idle"), 2000);
  }

  return (
    <button
      type="button"
      onClick={() => void handleCopy()}
      aria-label={ariaLabel ?? label}
      className={`ui-btn-secondary py-1 text-[11px] ${className}`}
    >
      {state === "copied" ? (
        <Check className="h-3 w-3 text-[var(--status-healthy)]" strokeWidth={2} aria-hidden="true" />
      ) : (
        <Copy className="h-3 w-3" strokeWidth={1.75} aria-hidden="true" />
      )}
      <span>
        {state === "copied" ? copiedLabel : state === "error" ? "Copy failed" : label}
      </span>
    </button>
  );
}
