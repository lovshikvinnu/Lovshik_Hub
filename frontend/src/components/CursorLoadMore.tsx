export function CursorLoadMore({
  hasMore,
  loading,
  onLoadMore,
  loadedCount,
}: {
  hasMore: boolean;
  loading: boolean;
  onLoadMore: () => void;
  loadedCount: number;
}) {
  if (!hasMore) {
    return (
      <div className="py-3 text-center text-xs text-ink-muted tabular-nums">
        Showing all {loadedCount} loaded record{loadedCount === 1 ? "" : "s"}.
      </div>
    );
  }
  return (
    <div className="flex items-center justify-center py-4">
      <button
        type="button"
        onClick={onLoadMore}
        disabled={loading}
        className="rounded-md border border-hairline bg-surface px-3.5 py-1.5 text-xs font-medium text-ink transition-colors duration-150 hover:border-strong hover:bg-subtle disabled:cursor-not-allowed disabled:opacity-50 tabular-nums"
      >
        {loading ? "Loading…" : `Load more (${loadedCount} loaded)`}
      </button>
    </div>
  );
}
