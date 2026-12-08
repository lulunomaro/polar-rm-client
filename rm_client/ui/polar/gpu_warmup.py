"""One-turn GPU preparation queue with explicit context/upload/error ports.

This owner knows neither Qt widgets nor renderers or backend logging. The UI
adapter admits visible/idle/context-valid turns. Each admitted turn executes at
most one already-queued job, keeps its soft budget honest and records actual
elapsed work. No timer, thread or upload starts during construction.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from typing import Any, Callable, Iterator, Protocol

WarmupJob = tuple[str, tuple[Any, ...], dict[str, Any]]


def batch_image_prewarm_sources(
    sources,
    *,
    max_count: int = 6,
    max_bytes: int = 96 * 1024,
) -> Iterator[tuple[Any, ...]]:
    """Group small UI sprites into bounded upload batches while isolating large textures."""
    batch: list[Any] = []
    batch_bytes = 0
    seen: set[str] = set()
    for source in sources:
        key = os.fspath(source)
        if key in seen:
            continue
        seen.add(key)
        try:
            size = os.path.getsize(key)
        except OSError:
            size = 0
        if size > max_bytes:
            if batch:
                yield tuple(batch)
                batch = []
                batch_bytes = 0
            yield (source,)
            continue
        if batch and (len(batch) >= max_count or batch_bytes + size > max_bytes):
            yield tuple(batch)
            batch = []
            batch_bytes = 0
        batch.append(source)
        batch_bytes += size
    if batch:
        yield tuple(batch)


class WarmupUploads(Protocol):
    def prewarm(self, *args: Any, **kwargs: Any) -> object: ...
    def prewarm_images(self, *args: Any) -> object: ...


@dataclass
class GpuWarmupQueue:
    pending: Iterator[WarmupJob] | None = None
    last_ms: float = 0.0
    max_ms: float = 0.0
    completed: bool = False
    _steps: Iterator | None = field(default=None, repr=False)
    _steps_owner: Iterator | None = field(default=None, repr=False)

    def replace(self, jobs: Iterator[WarmupJob]) -> None:
        """Replace queued work without consuming or running either iterator."""
        self.pending = jobs
        self.completed = False
        self._steps = self._steps_owner = None

    def run_slice(
        self,
        jobs: Iterator[WarmupJob],
        *,
        uploads: WarmupUploads,
        acquire_context: Callable[[], None],
        release_context: Callable[[], None],
        report_error: Callable[[Exception], object],
        clock: Callable[[], float],
    ) -> bool:
        """Run the admitted iterator snapshot; return whether work is pending.

        The caller captures ``jobs`` before checking presentation/context gates.
        A gate or upload can replace the live queue without changing the job
        already admitted for this turn. Completion/failure retains the existing
        cancellation semantics. Context-release and error-sink failures remain
        visible to the caller instead of being converted into warmup success.
        """
        started = clock()
        try:
            acquire_context()
            # A driver upload cannot be preempted. One job may exceed 3 ms;
            # report its actual duration rather than the scheduling target.
            while clock() - started < 0.003:
                if self._steps_owner is jobs and self._steps is not None:
                    try:
                        next(self._steps)
                    except StopIteration:
                        self._steps = self._steps_owner = None
                        break
                    if self.pending is not jobs:
                        break
                    continue
                kind, args, kwargs = next(jobs)
                if kind == "text":
                    prepare = getattr(uploads, 'prewarm_steps', None)
                    if callable(prepare):
                        self._steps = iter(prepare(*args, **kwargs))
                        self._steps_owner = jobs
                        continue
                    uploads.prewarm(*args, **kwargs)
                elif kind == "image":
                    prepare_images = (
                        getattr(uploads, "prewarm_image_steps", None)
                        if getattr(uploads, "prewarm_steps", True) is not None
                        else None
                    )
                    if callable(prepare_images):
                        self._steps = iter(prepare_images(*args))
                        self._steps_owner = jobs
                        continue
                    uploads.prewarm_images(*args)
                break
        except StopIteration:
            self.pending = None
            self.completed = True
        except Exception as exc:
            self.pending = None
            self._steps = self._steps_owner = None
            self.completed = False
            report_error(exc)
        finally:
            release_context()
            self.last_ms = (clock() - started) * 1000.0
            self.max_ms = max(self.max_ms, self.last_ms)
        return self.pending is not None


class GpuWarmupField:
    """Fixed legacy queue/measurement aliases, never arbitrary window state."""
    def __init__(self, field_name: str) -> None:
        if field_name not in GpuWarmupQueue.__dataclass_fields__:
            raise ValueError(f"Unknown GPU warmup field: {field_name}")
        self.field_name = field_name

    def __get__(self, instance, owner=None):
        if instance is None:
            return self
        return getattr(instance._gpu_warmup, self.field_name)

    def __set__(self, instance, value):
        setattr(instance._gpu_warmup, self.field_name, value)
