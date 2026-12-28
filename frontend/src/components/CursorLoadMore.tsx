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
      <div className="py-3 text-center text-xs text-slate-500 tabular-nums">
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
        className="rounded-md border border-slate-700 bg-slate-900 px-4 py-1.5 text-xs font-medium text-slate-200 transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {loading ? "Loading…" : `Load more (${loadedCount} loaded)`}
      </button>
    </div>
  );
}
