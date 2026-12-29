import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { HubProblemError } from "../api/client";
import { Banner } from "../components/Banner";
import { CopyButton } from "../components/CopyButton";
import { CursorLoadMore } from "../components/CursorLoadMore";
import { EmptyState } from "../components/EmptyState";
import { KeyValueTable } from "../components/KeyValueTable";
import { MetricBar, resolveThresholdTone } from "../components/MetricBar";
import { Modal } from "../components/Modal";
import { PageHeader } from "../components/PageHeader";
import { ProblemAlert } from "../components/ProblemAlert";
import { Skeleton, SkeletonBar, SkeletonRows } from "../components/Skeleton";
import { StateBadge } from "../components/StateBadge";
import {
  formatBytes,
  formatDate,
  formatGiB,
  formatTime,
  formatTimestamp,
  formatUptime,
} from "../lib/format";

function ModalHarness({ drawer = false }: { drawer?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button type="button" onClick={() => setOpen(true)}>
        Open modal
      </button>
      <Modal
        open={open}
        title="Test Dialog"
        subtitle="Keyboard focus test"
        onClose={() => setOpen(false)}
        drawer={drawer}
      >
        <input type="text" aria-label="First input" />
        <button type="button" onClick={() => setOpen(false)}>
          Confirm
        </button>
      </Modal>
    </div>
  );
}

describe("P1 Shared Formatting Utilities (src/lib/format.ts)", () => {
  it("formats timestamps, dates, times, byte sizes, GiB, and uptimes safely", () => {
    expect(formatTimestamp(null)).toBe("—");
    expect(formatTimestamp(undefined)).toBe("—");
    expect(formatTimestamp("not-a-date")).toBe("not-a-date");
    expect(formatTimestamp("2026-12-28T10:15:00Z")).not.toBe("—");

    expect(formatDate(null)).toBe("—");
    expect(formatDate("invalid")).toBe("invalid");
    expect(formatDate("2026-12-28T10:15:00Z")).not.toBe("—");

    expect(formatTime(null)).toBe("—");
    expect(formatTime("invalid")).toBe("invalid");
    expect(formatTime("2026-12-28T10:15:00Z")).not.toBe("—");

    expect(formatBytes(null)).toBe("—");
    expect(formatBytes(Number.NaN)).toBe("—");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(2048)).toBe("2.0 KiB");
    expect(formatBytes(5 * 1024 * 1024)).toBe("5.0 MiB");
    expect(formatBytes(3 * 1024 * 1024 * 1024)).toBe("3.00 GiB");

    expect(formatGiB(null)).toBe("—");
    expect(formatGiB(5 * 1024 * 1024 * 1024)).toBe("5.0");
    expect(formatGiB(5 * 1024 * 1024 * 1024, 2)).toBe("5.00");

    expect(formatUptime(null)).toBe("—");
    expect(formatUptime(-5)).toBe("0s");
    expect(formatUptime(45)).toBe("45s");
    expect(formatUptime(125)).toBe("2m 5s");
    expect(formatUptime(3700)).toBe("1h 1m");
    expect(formatUptime(90061)).toBe("1d 1h");
  });
});

describe("P1 Shared UI Primitives", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("Modal sets initial focus, traps Tab/Shift+Tab, closes on Escape, and restores focus", async () => {
    const user = userEvent.setup();
    render(<ModalHarness />);

    const opener = screen.getByRole("button", { name: "Open modal" });
    await user.click(opener);

    const dialog = await screen.findByRole("dialog", { name: "Test Dialog" });
    const closeBtn = within(dialog).getByRole("button", { name: "Close" });
    const input = within(dialog).getByLabelText("First input");
    const confirmBtn = within(dialog).getByRole("button", { name: "Confirm" });

    // First focusable element (Close button) receives initial focus.
    expect(closeBtn).toHaveFocus();

    // Forward Tab cycle wraps Confirm -> Close.
    await user.tab();
    expect(input).toHaveFocus();
    await user.tab();
    expect(confirmBtn).toHaveFocus();
    await user.tab();
    expect(closeBtn).toHaveFocus();

    // Reverse Shift+Tab wraps Close -> Confirm.
    await user.tab({ shift: true });
    expect(confirmBtn).toHaveFocus();

    // Escape closes and returns focus to opener.
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Test Dialog" })).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it("Banner renders semantic tones, roles, title, action, and dismiss callback", async () => {
    const onDismiss = vi.fn();
    const user = userEvent.setup();
    render(
      <Banner
        tone="warning"
        title="Agent degraded"
        action={<button type="button">Retry</button>}
        onDismiss={onDismiss}
      >
        Cached history remains available.
      </Banner>,
    );

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Agent degraded");
    expect(alert).toHaveTextContent("Cached history remains available.");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it("KeyValueTable renders accessible row headers and mono values", () => {
    render(
      <KeyValueTable
        rows={[
          { label: "Source URL", value: "https://example.invalid/repo.git", mono: true },
          { label: "Status", value: "Healthy" },
        ]}
      />,
    );
    const th = screen.getByRole("rowheader", { name: "Source URL" });
    expect(th).toHaveAttribute("scope", "row");
    expect(screen.getByText("https://example.invalid/repo.git")).toHaveClass("font-mono");
  });

  it("MetricBar exposes clamped progressbar ARIA attributes, indeterminate state, and threshold tones", () => {
    expect(resolveThresholdTone(null)).toBe("healthy");
    expect(resolveThresholdTone(undefined)).toBe("healthy");
    expect(resolveThresholdTone(Number.NaN)).toBe("healthy");
    expect(resolveThresholdTone(84.9)).toBe("healthy");
    expect(resolveThresholdTone(85)).toBe("warning");
    expect(resolveThresholdTone(94.9)).toBe("warning");
    expect(resolveThresholdTone(95)).toBe("critical");

    const { rerender } = render(
      <MetricBar value={40} max={100} label="RAM usage" testId="bar" />,
    );
    const progress = screen.getByRole("progressbar", { name: "RAM usage" });
    expect(progress).toHaveAttribute("aria-valuemin", "0");
    expect(progress).toHaveAttribute("aria-valuemax", "100");
    expect(progress).toHaveAttribute("aria-valuenow", "40");
    expect(screen.getByTestId("bar")).toHaveAttribute("data-tone", "healthy");

    // Threshold boundary: 84.9 -> healthy, 85 -> warning, 94.9 -> warning, 95 -> critical
    rerender(<MetricBar value={84.9} max={100} label="RAM usage" testId="bar" />);
    expect(progress).toHaveAttribute("aria-valuenow", "84.9");
    expect(screen.getByTestId("bar")).toHaveAttribute("data-tone", "healthy");

    rerender(<MetricBar value={85} max={100} label="RAM usage" testId="bar" />);
    expect(progress).toHaveAttribute("aria-valuenow", "85");
    expect(screen.getByTestId("bar")).toHaveAttribute("data-tone", "warning");

    rerender(<MetricBar value={94.9} max={100} label="RAM usage" testId="bar" />);
    expect(progress).toHaveAttribute("aria-valuenow", "94.9");
    expect(screen.getByTestId("bar")).toHaveAttribute("data-tone", "warning");

    rerender(<MetricBar value={95} max={100} label="RAM usage" testId="bar" />);
    expect(progress).toHaveAttribute("aria-valuenow", "95");
    expect(screen.getByTestId("bar")).toHaveAttribute("data-tone", "critical");

    // Over-max clamps aria-valuenow and width to 100% while preserving critical tone
    rerender(<MetricBar value={140} max={100} label="RAM usage" testId="bar" />);
    expect(progress).toHaveAttribute("aria-valuenow", "100");
    expect(screen.getByTestId("bar")).toHaveAttribute("data-tone", "critical");
    expect(screen.getByTestId("bar")).toHaveStyle({ width: "100%" });

    // Negative clamps aria-valuenow and width to 0
    rerender(<MetricBar value={-10} max={100} label="RAM usage" testId="bar" />);
    expect(progress).toHaveAttribute("aria-valuenow", "0");
    expect(screen.getByTestId("bar")).toHaveAttribute("data-tone", "healthy");
    expect(screen.getByTestId("bar")).toHaveStyle({ width: "0%" });

    // Zero clamps cleanly
    rerender(<MetricBar value={0} max={100} label="RAM usage" testId="bar" />);
    expect(progress).toHaveAttribute("aria-valuenow", "0");
    expect(screen.getByTestId("bar")).toHaveStyle({ width: "0%" });

    // Indeterminate / missing / non-finite omits aria-valuenow
    for (const missing of [null, undefined, Number.NaN, Number.POSITIVE_INFINITY]) {
      rerender(<MetricBar value={missing} max={100} label="RAM usage" testId="bar" />);
      expect(progress).not.toHaveAttribute("aria-valuenow");
      expect(screen.getByTestId("bar")).toHaveAttribute("data-tone", "healthy");
      expect(screen.getByTestId("bar")).toHaveStyle({ width: "0%" });
    }

    // Invalid max falls back safely to 100
    rerender(<MetricBar value={50} max={0} label="RAM usage" testId="bar" />);
    expect(progress).toHaveAttribute("aria-valuemax", "100");
    expect(progress).toHaveAttribute("aria-valuenow", "50");
    expect(screen.getByTestId("bar")).toHaveStyle({ width: "50%" });

    // Explicit tone override ignores numeric threshold
    rerender(<MetricBar value={99} max={100} tone="accent" label="RAM usage" testId="bar" />);
    expect(screen.getByTestId("bar")).toHaveAttribute("data-tone", "accent");
  });

  it("CopyButton handles clipboard success and unavailable fallback cleanly", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });

    const { rerender } = render(<CopyButton value="sha256:abc123" label="Copy SHA" />);
    await user.click(screen.getByRole("button", { name: "Copy SHA" }));
    expect(writeText).toHaveBeenCalledWith("sha256:abc123");
    expect(await screen.findByText("Copied")).toBeInTheDocument();

    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: undefined,
    });
    rerender(<CopyButton value="sha256:def" label="Copy Again" />);
    await user.click(screen.getByRole("button", { name: "Copy Again" }));
    expect(await screen.findByText("Copy failed")).toBeInTheDocument();
  });

  it("StateBadge, ProblemAlert, Skeleton, CursorLoadMore, EmptyState, and PageHeader render cleanly", async () => {
    const onLoadMore = vi.fn();
    const user = userEvent.setup();
    const err = new HubProblemError({
      type: "urn:lovshik-hub:problem:invalid",
      title: "Validation failed",
      status: 422,
      detail: "Bad field value.",
      instance: "/api/v1/test",
      code: "VALIDATION_ERROR",
      request_id: "req-42",
      errors: [{ field: "memory_mb", issue: "Too high." }],
    });

    render(
      <div>
        <PageHeader title="Backups" description="Repository overview" actions={<span>Action</span>} />
        <StateBadge value="running_healthy" />
        <StateBadge value="degraded" />
        <StateBadge value="failed" />
        <StateBadge value="queued" />
        <StateBadge value="stopped" />
        <StateBadge value="s3" />
        <ProblemAlert error={err} />
        <Skeleton className="h-3 w-20" />
        <SkeletonRows rows={2} columns={3} />
        <SkeletonBar />
        <EmptyState icon={<span>i</span>} title="Nothing here" description="No records." />
        <CursorLoadMore hasMore loading={false} onLoadMore={onLoadMore} loadedCount={10} />
      </div>,
    );

    expect(screen.getByRole("heading", { name: "Backups" })).toBeInTheDocument();
    expect(screen.getByText("running healthy")).toHaveAttribute("data-tone", "healthy");
    expect(screen.getByText("degraded")).toHaveAttribute("data-tone", "warning");
    expect(screen.getByText("failed")).toHaveAttribute("data-tone", "critical");
    expect(screen.getByText("queued")).toHaveAttribute("data-tone", "info");
    expect(screen.getByText("stopped")).toHaveAttribute("data-tone", "neutral");
    expect(screen.getByText("s3")).toBeInTheDocument();

    expect(screen.getByRole("alert")).toHaveTextContent("Validation failed (VALIDATION_ERROR)");
    expect(screen.getByRole("alert")).toHaveTextContent("Request ID: req-42");
    expect(screen.getByText("Too high.", { exact: false })).toBeInTheDocument();
    expect(screen.getAllByRole("status", { name: "Loading" })).toHaveLength(2);
    expect(screen.getByText("Nothing here")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Load more (10 loaded)" }));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });
});
