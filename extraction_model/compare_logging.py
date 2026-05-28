from __future__ import annotations

import re
import sys
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Iterator

from django.conf import settings
from django.utils import timezone

from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

LOG_DIRNAME = "comparison_logs"


class TeeStream:
    """Mirror stdout/stderr to both the terminal and a log file."""

    def __init__(self, *streams):
        self.streams = streams
        self.encoding = getattr(streams[0], "encoding", "utf-8")

    def write(self, data):
        text = data if isinstance(data, str) else str(data)
        for stream in self.streams:
            try:
                stream.write(text)
            except UnicodeEncodeError:
                encoding = getattr(stream, "encoding", None) or "utf-8"
                stream.write(text.encode(encoding, errors="backslashreplace").decode(encoding))
        self.flush()
        return len(text)

    def flush(self):
        for stream in self.streams:
            try:
                stream.flush()
            except Exception:
                pass

    def isatty(self):
        for stream in self.streams:
            try:
                if stream.isatty():
                    return True
            except Exception:
                continue
        return False


def _safe_log_name(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value or "").strip("._-")
    return (cleaned[:60] or fallback)


def build_compare_log_path(*, name_a: str, name_b: str, job_id: int | None = None, run_id: int | None = None) -> str:
    log_dir = Path(settings.MEDIA_ROOT) / LOG_DIRNAME
    timestamp = timezone.now().astimezone(IST).strftime("%Y%m%d_%H%M%S_%f")

    parts = ["compare"]
    if run_id is not None:
        parts.append(f"run_{run_id}")
    elif job_id is not None:
        parts.append(f"job_{job_id}")

    parts.extend(
        [
            _safe_log_name(name_a, "file_a"),
            "vs",
            _safe_log_name(name_b, "file_b"),
            timestamp,
        ]
    )
    return str(log_dir / ("__".join(parts) + ".log"))


@contextmanager
def capture_compare_logs(*, label: str, log_path: str | Path) -> Iterator[str]:
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    original_stdout = sys.stdout
    original_stderr = sys.stderr

    with log_path.open("a", encoding="utf-8", errors="replace") as log_file:
        tee_stdout = TeeStream(original_stdout, log_file)
        tee_stderr = TeeStream(original_stderr, log_file)

        with redirect_stdout(tee_stdout), redirect_stderr(tee_stderr):
            print("\n" + "=" * 80)
            print(f"[COMPARE LOG START] {label}")
            print(f"Saved to: {log_path}")
            print(f"Timestamp: {timezone.now().astimezone(IST).isoformat()}")
            print("=" * 80 + "\n")
            try:
                yield str(log_path)
            finally:
                print("\n" + "=" * 80)
                print(f"[COMPARE LOG END] {label}")
                print(f"Timestamp: {timezone.now().astimezone(IST).isoformat()}")
                print("=" * 80 + "\n")