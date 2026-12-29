import type { ReactNode } from "react";

export interface KeyValueRow {
  label: string;
  value: ReactNode;
  mono?: boolean;
  labelMono?: boolean;
}

export function KeyValueTable({
  rows,
  labelWidthClass = "w-40",
}: {
  rows: ReadonlyArray<KeyValueRow>;
  labelWidthClass?: string;
}) {
  return (
    <table className="w-full text-left text-xs">
      <tbody className="divide-y divide-hairline">
        {rows.map((row) => (
          <tr key={row.label}>
            <th
              scope="row"
              className={`${labelWidthClass} px-4 py-2.5 align-top font-normal text-ink-muted ${
                row.labelMono ? "font-mono text-[11px]" : ""
              }`}
            >
              {row.label}
            </th>
            <td
              className={`break-words px-4 py-2.5 align-top text-ink ${
                row.mono ? "font-mono text-[11px] tabular-nums" : ""
              }`}
            >
              {row.value}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
