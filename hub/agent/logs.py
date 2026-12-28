"""Docker historical log reader and bounded live SSE fan-in streamer.

Plane-separation rule:
- Must NEVER import FastAPI, Starlette, SQLAlchemy, ``hub.api.*``, or ``hub.db.engine``.
- ``docker`` SDK is imported lazily inside ``_default_docker_client_factory`` only.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import json
import logging
import os
import queue
import re
import select
import socket
import threading
import time
from typing import Any

from hub.agent.docker_inspect import (
    LABEL_APP_ID,
    LABEL_COMPOSE_SERVICE,
    LABEL_MANAGED,
    DockerUnavailableError,
    _default_docker_client_factory,
    _is_docker_sdk_error,
    _safe_close,
)
from hub.agent.log_redactor import (
    DEFAULT_LINE_MAX_BYTES,
    DEFAULT_PRE_REDACT_MAX_BYTES,
    LineLogRedactor,
    RedactionState,
    truncate_utf8_bytes,
)
from hub.agent.protocol import (
    MAX_STREAM_FRAME_BYTES,
    AgentStreamFrame,
    ReadLogsParams,
    StreamLogsParams,
    write_stream_frame,
)

logger = logging.getLogger(__name__)

MAX_CONTAINERS_PER_STREAM = 16
MAX_READ_LOGS_BYTES = 2_097_152  # 2 MiB JSON budget for historical read_logs
STREAM_QUEUE_MAXSIZE = 256
DEDUP_RING_MAXLEN = 512
_MAX_LINE_BUFFER_BYTES = DEFAULT_PRE_REDACT_MAX_BYTES * 2  # 36,864 bytes no-newline cap
_STREAM_FRAME_SAFETY_MARGIN = 512

_RFC3339_PREFIX_RE = re.compile(
    r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,9}))?(Z|\+00:00) (.*)$",
    re.DOTALL,
)
_LAST_EVENT_ID_RE = re.compile(
    r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|\+00:00))\|([0-9a-f]{12})\|([0-9]+)$"
)


def _parse_ts_to_epoch_ns(ts_str: str) -> tuple[int, str] | None:
    norm = ts_str[:-1] + "+00:00" if ts_str.endswith("Z") else ts_str
    frac_ns = 0
    if "." in norm:
        head, tail = norm.split(".", 1)
        frac_str, tz = tail.split("+", 1)
        frac_padded = (frac_str + "000000000")[:9]
        frac_ns = int(frac_padded)
        iso_base = f"{head}+{tz}"
        canonical = f"{head}.{frac_padded}Z"
    else:
        iso_base = norm
        canonical = norm.replace("+00:00", "Z")
    try:
        dt = datetime.fromisoformat(iso_base)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    epoch_s = int(dt.timestamp())
    return (epoch_s * 1_000_000_000 + frac_ns), canonical


def _split_docker_timestamp(line_text: str) -> tuple[int, str, str]:
    """Split Docker ``timestamps=True`` RFC 3339 nanosecond prefix from log message."""
    match = _RFC3339_PREFIX_RE.match(line_text)
    if match is None:
        now_ns = time.time_ns()
        sec, nsec = divmod(now_ns, 1_000_000_000)
        ts_iso = datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        return now_ns, f"{ts_iso}.{nsec:09d}Z", line_text

    base_part, frac_part, _tz, msg = match.groups()
    frac_padded = ((frac_part or "") + "000000000")[:9]
    ts_raw = f"{base_part}.{frac_padded}Z"
    parsed = _parse_ts_to_epoch_ns(ts_raw)
    if parsed is None:
        return time.time_ns(), ts_raw, msg
    return parsed[0], parsed[1], msg


def parse_last_event_id(raw: str | None) -> tuple[str, int, str, int] | None:
    """Parse ``<rfc3339_ns>|<container_id12>|<seq>``; return ``None`` if malformed."""
    if not raw or not isinstance(raw, str):
        return None
    match = _LAST_EVENT_ID_RE.fullmatch(raw.strip())
    if match is None:
        return None
    ts_str, cid12, seq_str = match.groups()
    parsed = _parse_ts_to_epoch_ns(ts_str)
    if parsed is None:
        return None
    epoch_ns, canonical_ts = parsed
    return canonical_ts, epoch_ns, cid12, int(seq_str)


def _msg_digest_prefix(message: str) -> str:
    return hashlib.sha256(message.encode("utf-8", errors="replace")).hexdigest()[:16]


def _close_docker_stream(stream_obj: Any) -> None:
    """Force-close a ``docker-py`` CancellableStream and its underlying HTTP response."""
    if stream_obj is None:
        return
    for attr in ("close",):
        fn = getattr(stream_obj, attr, None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass
    resp = getattr(stream_obj, "_response", None)
    if resp is not None:
        close_resp = getattr(resp, "close", None)
        if callable(close_resp):
            try:
                close_resp()
            except Exception:
                pass
        raw = getattr(resp, "raw", None)
        if raw is not None:
            raw_close = getattr(raw, "close", None)
            if callable(raw_close):
                try:
                    raw_close()
                except Exception:
                    pass


def _is_peer_disconnected(conn: socket.socket | None) -> bool:
    """Detect closed/reset peer on an ``AF_UNIX`` socket without blocking."""
    if conn is None:
        return False
    try:
        fd = conn.fileno()
    except OSError:
        return True
    if fd < 0:
        return True
    events = select.POLLHUP | select.POLLERR | select.POLLNVAL | getattr(select, "POLLRDHUP", 0)
    try:
        poller = select.poll()
        poller.register(fd, events | select.POLLIN)
        ready = poller.poll(0)
    except OSError:
        return True
    if not ready:
        return False
    _rfd, revents = ready[0]
    if revents & events:
        return True
    if revents & select.POLLIN:
        try:
            peeked = conn.recv(1, socket.MSG_PEEK | getattr(socket, "MSG_DONTWAIT", 0))
            if peeked == b"":
                return True
        except (BlockingIOError, TimeoutError):
            return False
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                return False
            return True
    return False


def _container_meta(container: Any) -> tuple[str, str, str]:
    """Return ``(container_id12, name, service)`` strictly omitting sensitive attrs."""
    attrs = getattr(container, "attrs", None)
    if not isinstance(attrs, dict):
        attrs = {}
    config = attrs.get("Config") if isinstance(attrs.get("Config"), dict) else {}
    raw_labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
    if not raw_labels:
        fallback_labels = getattr(container, "labels", None)
        if isinstance(fallback_labels, dict):
            raw_labels = fallback_labels
    raw_cid = str(getattr(container, "id", "") or attrs.get("Id", ""))
    cid12 = raw_cid[:12] if raw_cid else "unknown00000"
    name = str(getattr(container, "name", "") or attrs.get("Name", "")).lstrip("/")
    service = str(raw_labels.get(LABEL_COMPOSE_SERVICE) or "")
    return cid12, name, service


def _parse_since_arg(since_str: str | None) -> datetime | None:
    if not since_str:
        return None
    norm = since_str[:-1] + "+00:00" if since_str.endswith("Z") else since_str
    if "." in norm:
        head, tail = norm.split(".", 1)
        frac, tz = tail.split("+", 1)
        norm = f"{head}.{frac[:6]}+{tz}"
    try:
        return datetime.fromisoformat(norm)
    except ValueError:
        return None


def _bound_log_frame(
    *,
    event_id: str,
    timestamp: str,
    container_id: str,
    service: str,
    stream_name: str,
    message: str,
    truncated: bool,
) -> AgentStreamFrame:
    """Ensure serialized JSON frame stays strictly ``<= MAX_STREAM_FRAME_BYTES``."""
    target_max = MAX_STREAM_FRAME_BYTES - _STREAM_FRAME_SAFETY_MARGIN
    cur_msg = message
    cur_trunc = truncated
    while True:
        frame = AgentStreamFrame(
            type="log",
            event_id=event_id,
            data={
                "timestamp": timestamp,
                "container_id": container_id,
                "service": service,
                "stream": stream_name,
                "message": cur_msg,
                "truncated": cur_trunc,
            },
        )
        encoded_len = len(
            json.dumps(
                frame.model_dump(mode="json"),
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        )
        if encoded_len <= target_max or not cur_msg:
            return frame
        # Trim aggressively on JSON-escaped expansion (e.g. quotes/backslashes/unicode).
        cur_bytes = len(cur_msg.encode("utf-8"))
        excess = encoded_len - target_max
        new_cap = max(0, cur_bytes - max(excess, cur_bytes // 4, 1))
        cur_msg, _ = truncate_utf8_bytes(cur_msg, new_cap)
        cur_trunc = True


def _iter_demuxed_lines(
    raw_output: Any,
    *,
    stream_filter: str,
) -> Iterator[tuple[str, bytes]]:
    """Yield ``(stream_name, line_bytes)`` across both ``demux=True`` tuples and TTY bytes."""
    buffers: dict[str, bytearray] = {"stdout": bytearray(), "stderr": bytearray()}

    def _consume(stream_name: str, chunk: bytes | bytearray | None) -> list[tuple[str, bytes]]:
        if not chunk:
            return []
        if stream_filter != "all" and stream_name != stream_filter:
            return []
        buf = buffers[stream_name]
        buf.extend(chunk)
        emitted: list[tuple[str, bytes]] = []
        while True:
            nl_idx = buf.find(b"\n")
            if nl_idx == -1:
                # Cap no-newline accumulation so memory stays strictly bounded.
                while len(buf) >= _MAX_LINE_BUFFER_BYTES:
                    emitted.append((stream_name, bytes(buf[:_MAX_LINE_BUFFER_BYTES])))
                    del buf[:_MAX_LINE_BUFFER_BYTES]
                break
            line = bytes(buf[:nl_idx])
            del buf[: nl_idx + 1]
            emitted.append((stream_name, line))
        return emitted

    if isinstance(raw_output, (bytes, bytearray)):
        for line in raw_output.splitlines():
            if stream_filter in ("all", "stdout"):
                yield ("stdout", line)
        return

    if isinstance(raw_output, tuple) and len(raw_output) == 2:
        out_b, err_b = raw_output
        if out_b:
            for line in bytes(out_b).splitlines():
                if stream_filter in ("all", "stdout"):
                    yield ("stdout", line)
        if err_b:
            for line in bytes(err_b).splitlines():
                if stream_filter in ("all", "stderr"):
                    yield ("stderr", line)
        return

    for item in raw_output:
        if isinstance(item, tuple) and len(item) == 2:
            out_chunk, err_chunk = item
            for pair in _consume("stdout", out_chunk):
                yield pair
            for pair in _consume("stderr", err_chunk):
                yield pair
        elif isinstance(item, (bytes, bytearray)):
            for pair in _consume("stdout", item):
                yield pair

    for stream_name in ("stdout", "stderr"):
        if buffers[stream_name]:
            if stream_filter == "all" or stream_filter == stream_name:
                yield (stream_name, bytes(buffers[stream_name]))
            buffers[stream_name].clear()


class _BoundedDedupRing:
    """Bounded FIFO ring deduplicating boundary overlaps on ``Last-Event-ID`` reconnect."""

    def __init__(self, maxlen: int = DEDUP_RING_MAXLEN) -> None:
        self._order: deque[tuple[str, str, str]] = deque()
        self._seen: set[tuple[str, str, str]] = set()
        self._maxlen = maxlen

    def seen_or_add(self, ts_iso: str, cid12: str, message: str) -> bool:
        key = (ts_iso, cid12, _msg_digest_prefix(message))
        if key in self._seen:
            return True
        if len(self._order) >= self._maxlen:
            evicted = self._order.popleft()
            self._seen.discard(evicted)
        self._order.append(key)
        self._seen.add(key)
        return False


@dataclass(frozen=True)
class _StreamItem:
    kind: str  # "log" | "done" | "error"
    epoch_ns: int = 0
    ts_iso: str = ""
    cid12: str = ""
    service: str = ""
    stream_name: str = ""
    message: str = ""
    truncated: bool = False
    error_message: str = ""


class LogCollector:
    """Managed container log reader and bounded live SSE streamer."""

    def __init__(
        self,
        *,
        client_factory: Callable[[], Any] | None = None,
        secret_provider: Any | None = None,
        log_redactor: LineLogRedactor | None = None,
        max_duration_s: int = 1800,
        idle_timeout_s: int = 300,
        heartbeat_s: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client_factory = (
            _default_docker_client_factory if client_factory is None else client_factory
        )
        self._secret_provider = secret_provider
        self._log_redactor = LineLogRedactor() if log_redactor is None else log_redactor
        self._max_duration_s = max_duration_s
        self._idle_timeout_s = idle_timeout_s
        self._heartbeat_s = heartbeat_s
        self._clock = clock

    def _get_exact_pattern(self, app_id: str) -> re.Pattern[str] | None:
        """Fetch fail-closed secret redaction pattern (propagates SOPS errors)."""
        if self._secret_provider is None:
            return None
        getter = getattr(self._secret_provider, "get_secret_redaction_pattern", None)
        if not callable(getter):
            return None
        return getter(app_id)

    def _list_managed_containers(
        self,
        client: Any,
        *,
        app_id: str,
        service: str | None,
    ) -> list[Any]:
        filters = [f"{LABEL_MANAGED}=true", f"{LABEL_APP_ID}={app_id}"]
        if service is not None:
            filters.append(f"{LABEL_COMPOSE_SERVICE}={service}")
        raw = client.containers.list(all=True, filters={"label": filters}) or []
        return list(raw)[:MAX_CONTAINERS_PER_STREAM]

    def read_logs(self, params: ReadLogsParams) -> dict[str, Any]:
        """Fetch, merge, redact, sort, and byte-cap historical container logs."""
        exact_pattern = self._get_exact_pattern(params.app_id)
        since_dt = _parse_since_arg(params.since)

        client: Any = None
        entries: list[tuple[tuple[int, str, int], dict[str, Any]]] = []
        services: set[str] = set()
        try:
            client = self._client_factory()
            containers = self._list_managed_containers(
                client,
                app_id=params.app_id,
                service=params.service,
            )
            for container in containers:
                cid12, _name, service = _container_meta(container)
                if service:
                    services.add(service)
                kwargs: dict[str, Any] = {
                    "stdout": params.stream in ("all", "stdout"),
                    "stderr": params.stream in ("all", "stderr"),
                    "timestamps": True,
                    "tail": params.tail,
                    "stream": False,
                    "demux": True,
                }
                if since_dt is not None:
                    kwargs["since"] = since_dt

                try:
                    raw_out = container.logs(**kwargs)
                except TypeError:
                    kwargs.pop("demux", None)
                    raw_out = container.logs(**kwargs)

                states: dict[str, RedactionState] = {
                    "stdout": RedactionState(),
                    "stderr": RedactionState(),
                }
                seq = 0
                for stream_name, line_bytes in _iter_demuxed_lines(
                    raw_out,
                    stream_filter=params.stream,
                ):
                    decoded = line_bytes.decode("utf-8", errors="replace")
                    epoch_ns, ts_iso, msg = _split_docker_timestamp(decoded)
                    redacted_msg, was_truncated = self._log_redactor.redact_line(
                        msg,
                        max_bytes=DEFAULT_LINE_MAX_BYTES,
                        pre_redact_max_bytes=DEFAULT_PRE_REDACT_MAX_BYTES,
                        exact_pattern=exact_pattern,
                        state=states[stream_name],
                    )
                    seq += 1
                    event_id = f"{ts_iso}|{cid12}|{seq}"
                    entry = {
                        "event_id": event_id,
                        "timestamp": ts_iso,
                        "container_id": cid12,
                        "service": service,
                        "stream": stream_name,
                        "message": redacted_msg,
                        "truncated": was_truncated,
                    }
                    entries.append(((epoch_ns, cid12, seq), entry))
        except DockerUnavailableError:
            raise
        except Exception as exc:
            if isinstance(exc, OSError) or _is_docker_sdk_error(exc):
                raise DockerUnavailableError("Unable to read container logs from Docker daemon.") from exc
            raise
        finally:
            if client is not None:
                _safe_close(client)

        entries.sort(key=lambda pair: pair[0])
        ordered = [pair[1] for pair in entries]
        truncated = False
        if len(ordered) > params.tail:
            ordered = ordered[-params.tail :]
            truncated = True

        # Keep newest entries while staying strictly within the 2 MiB JSON byte budget.
        total_bytes = 0
        kept_rev: list[dict[str, Any]] = []
        for entry in reversed(ordered):
            entry_bytes = len(json.dumps(entry, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) + 1
            if kept_rev and total_bytes + entry_bytes > MAX_READ_LOGS_BYTES:
                truncated = True
                break
            total_bytes += entry_bytes
            kept_rev.append(entry)
        kept_rev.reverse()

        last_event_id = kept_rev[-1]["event_id"] if kept_rev else None
        return {
            "app_id": params.app_id,
            "service": params.service,
            "services": sorted(services),
            "since": params.since,
            "tail": params.tail,
            "truncated": truncated,
            "last_event_id": last_event_id,
            "entries": kept_rev,
        }

    def stream_logs(
        self,
        params: StreamLogsParams,
        *,
        conn: socket.socket | None,
        shutdown_event: threading.Event,
        on_handshake: Callable[[dict[str, Any]], None],
        send_frame: Callable[[AgentStreamFrame], None] | None = None,
    ) -> str:
        """Stream live container logs as ``AgentStreamFrame`` items until end/disconnect.

        Returns the terminal ``end`` reason string.
        """
        emitter: Callable[[AgentStreamFrame], None]
        if send_frame is not None:
            emitter = send_frame
        else:
            assert conn is not None

            def _emit(frame: AgentStreamFrame) -> None:
                write_stream_frame(conn, frame, max_bytes=MAX_STREAM_FRAME_BYTES)

            emitter = _emit

        # 1. Fail-closed SOPS redaction pattern before handshake.
        exact_pattern = self._get_exact_pattern(params.app_id)

        # 2. Last-Event-ID takes precedence over since/tail when valid.
        parsed_last_id = parse_last_event_id(params.last_event_id)
        if parsed_last_id is not None:
            last_ts_iso, last_epoch_ns, _last_cid12, _last_seq = parsed_last_id
            effective_since_dt = _parse_since_arg(last_ts_iso)
            effective_tail = 0
        else:
            if params.last_event_id:
                logger.warning(
                    "Ignoring malformed Last-Event-ID for app_id=%s.",
                    params.app_id,
                )
            last_epoch_ns = None
            effective_since_dt = _parse_since_arg(params.since)
            effective_tail = params.tail

        client: Any = None
        cancel_event = threading.Event()
        active_streams: list[Any] = []
        streams_lock = threading.Lock()
        threads: list[threading.Thread] = []
        item_queue: queue.Queue[_StreamItem] = queue.Queue(maxsize=STREAM_QUEUE_MAXSIZE)
        # Separate unbounded control channel (capped by MAX_CONTAINERS_PER_STREAM readers)
        # so 'done' signals can never block a reader thread or be dropped on overflow.
        done_queue: queue.Queue[_StreamItem] = queue.Queue()
        dropped_counter = [0]
        dropped_lock = threading.Lock()
        dedup_ring = _BoundedDedupRing()

        def _enqueue(item: _StreamItem) -> None:
            while not cancel_event.is_set():
                try:
                    item_queue.put_nowait(item)
                    return
                except queue.Full:
                    try:
                        old = item_queue.get_nowait()
                        if old.kind == "log":
                            with dropped_lock:
                                dropped_counter[0] += 1
                    except queue.Empty:
                        pass

        def _reader_worker(container: Any, cid12: str, service: str) -> None:
            stream_obj: Any = None
            states: dict[str, RedactionState] = {
                "stdout": RedactionState(),
                "stderr": RedactionState(),
            }
            try:
                kwargs: dict[str, Any] = {
                    "stdout": params.stream in ("all", "stdout"),
                    "stderr": params.stream in ("all", "stderr"),
                    "timestamps": True,
                    "tail": effective_tail,
                    "stream": True,
                    "follow": True,
                    "demux": True,
                }
                if effective_since_dt is not None:
                    kwargs["since"] = effective_since_dt
                try:
                    stream_obj = container.logs(**kwargs)
                except TypeError:
                    kwargs.pop("demux", None)
                    stream_obj = container.logs(**kwargs)

                with streams_lock:
                    if cancel_event.is_set():
                        _close_docker_stream(stream_obj)
                        return
                    active_streams.append(stream_obj)

                for stream_name, line_bytes in _iter_demuxed_lines(
                    stream_obj,
                    stream_filter=params.stream,
                ):
                    if cancel_event.is_set():
                        break
                    decoded = line_bytes.decode("utf-8", errors="replace")
                    epoch_ns, ts_iso, msg = _split_docker_timestamp(decoded)
                    redacted_msg, was_truncated = self._log_redactor.redact_line(
                        msg,
                        max_bytes=DEFAULT_LINE_MAX_BYTES,
                        pre_redact_max_bytes=DEFAULT_PRE_REDACT_MAX_BYTES,
                        exact_pattern=exact_pattern,
                        state=states[stream_name],
                    )
                    _enqueue(
                        _StreamItem(
                            kind="log",
                            epoch_ns=epoch_ns,
                            ts_iso=ts_iso,
                            cid12=cid12,
                            service=service,
                            stream_name=stream_name,
                            message=redacted_msg,
                            truncated=was_truncated,
                        )
                    )
            except Exception as exc:
                if not cancel_event.is_set():
                    _enqueue(
                        _StreamItem(
                            kind="error",
                            cid12=cid12,
                            service=service,
                            error_message="Docker log stream interrupted."
                            if _is_docker_sdk_error(exc) or isinstance(exc, OSError)
                            else "Log reader encountered an unexpected error.",
                        )
                    )
            finally:
                _close_docker_stream(stream_obj)
                if not cancel_event.is_set():
                    done_queue.put_nowait(_StreamItem(kind="done", cid12=cid12, service=service))

        end_reason = "container_stopped"
        try:
            # Fix #2: translate pre-handshake OSError / Docker SDK errors to DockerUnavailableError.
            try:
                client = self._client_factory()
                containers = self._list_managed_containers(
                    client,
                    app_id=params.app_id,
                    service=params.service,
                )
            except DockerUnavailableError:
                raise
            except Exception as exc:
                if isinstance(exc, OSError) or _is_docker_sdk_error(exc):
                    raise DockerUnavailableError(
                        "Unable to query Docker daemon for log stream."
                    ) from exc
                raise
            metas = [_container_meta(c) for c in containers]
            services = sorted({m[2] for m in metas if m[2]})

            # 3. Handshake frame MUST be emitted before any AgentStreamFrame.
            on_handshake(
                {
                    "stream_started": True,
                    "app_id": params.app_id,
                    "services": services,
                    "max_duration_s": self._max_duration_s,
                    "idle_timeout_s": self._idle_timeout_s,
                    "heartbeat_s": self._heartbeat_s,
                }
            )

            if not containers:
                emitter(AgentStreamFrame(type="end", data={"reason": "container_stopped"}))
                return "container_stopped"

            for container, (cid12, _name, service) in zip(containers, metas, strict=True):
                t = threading.Thread(
                    target=_reader_worker,
                    args=(container, cid12, service),
                    name=f"log-reader-{params.app_id}-{cid12}",
                    daemon=True,
                )
                threads.append(t)
                t.start()

            remaining = len(threads)
            started_at = self._clock()
            last_log_at = started_at
            last_emit_at = started_at
            seq_by_container: dict[str, int] = {}

            while True:
                if shutdown_event.is_set():
                    end_reason = "agent_shutdown"
                    break
                if _is_peer_disconnected(conn):
                    end_reason = "client_disconnected"
                    break

                now = self._clock()
                if (now - started_at) >= self._max_duration_s:
                    end_reason = "max_duration_reached"
                    break
                if (now - last_log_at) >= self._idle_timeout_s:
                    end_reason = "idle_timeout"
                    break

                # Emit drop notice if bounded fan-in queue overflowed.
                with dropped_lock:
                    dropped = dropped_counter[0]
                    dropped_counter[0] = 0
                if dropped > 0:
                    emitter(
                        AgentStreamFrame(
                            type="error",
                            data={
                                "code": "STREAM_BUFFER_OVERFLOW",
                                "message": "Log stream fell behind; oldest lines dropped.",
                                "dropped": dropped,
                            },
                        )
                    )
                    last_emit_at = self._clock()

                wait_s = min(0.25, max(0.05, self._heartbeat_s - (now - last_emit_at)))
                try:
                    item = item_queue.get(timeout=wait_s)
                except queue.Empty:
                    # Drain non-blocking done signals only after data queue is empty so no logs are lost.
                    while True:
                        try:
                            done_queue.get_nowait()
                            remaining -= 1
                        except queue.Empty:
                            break
                    if remaining <= 0:
                        end_reason = "container_stopped"
                        break
                    now = self._clock()
                    if (now - last_emit_at) >= self._heartbeat_s:
                        emitter(
                            AgentStreamFrame(
                                type="heartbeat",
                                data={"ts": datetime.now(timezone.utc).isoformat()},
                            )
                        )
                        last_emit_at = now
                    continue

                if item.kind == "error":
                    emitter(
                        AgentStreamFrame(
                            type="error",
                            data={
                                "code": "LOG_STREAM_ERROR",
                                "message": item.error_message,
                                "container_id": item.cid12,
                                "service": item.service,
                            },
                        )
                    )
                    last_emit_at = self._clock()
                    continue

                # Narrow boundary dedup on Last-Event-ID reconnect: only deduplicate exact timestamp.
                if last_epoch_ns is not None:
                    if item.epoch_ns < last_epoch_ns:
                        continue
                    if item.epoch_ns == last_epoch_ns and dedup_ring.seen_or_add(
                        item.ts_iso,
                        item.cid12,
                        item.message,
                    ):
                        continue

                next_seq = seq_by_container.get(item.cid12, 0) + 1
                seq_by_container[item.cid12] = next_seq
                event_id = f"{item.ts_iso}|{item.cid12}|{next_seq}"
                emitter(
                    _bound_log_frame(
                        event_id=event_id,
                        timestamp=item.ts_iso,
                        container_id=item.cid12,
                        service=item.service,
                        stream_name=item.stream_name,
                        message=item.message,
                        truncated=item.truncated,
                    )
                )
                now = self._clock()
                last_log_at = now
                last_emit_at = now

            if end_reason != "client_disconnected":
                try:
                    emitter(AgentStreamFrame(type="end", data={"reason": end_reason}))
                except OSError:
                    end_reason = "client_disconnected"
            return end_reason
        except DockerUnavailableError:
            raise
        except OSError:
            return "client_disconnected"
        finally:
            cancel_event.set()
            with streams_lock:
                streams_copy = list(active_streams)
                active_streams.clear()
            for s in streams_copy:
                _close_docker_stream(s)
            for t in threads:
                t.join(timeout=1.0)
            if client is not None:
                _safe_close(client)
