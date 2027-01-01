"""Optional, backend-independent OpenTelemetry instrumentation."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from inspect import signature
from time import perf_counter
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from opentelemetry.metrics import Meter
    from opentelemetry.trace import Span, Tracer

Backend = Literal["redis", "dynamodb", "kms"]
Operation = Literal["load", "create", "update", "refresh", "clear", "regenerate"]
Outcome = Literal[
    "success", "invalid_identifier", "invalid_cookie", "not_found", "rejected", "unconfirmed", "backend_error", "error"
]

_INSTRUMENTATION_SCOPE = "yet_another_flask_session"
_logger = logging.getLogger(__name__)
_INITIALISATION_WARNING = "OpenTelemetry session instrumentation could not be initialised; telemetry is disabled."


class _OperationResult:
    def __init__(self) -> None:
        self.outcome: Outcome = "success"
        self.rotated = False

    def call_backend[**Parameters, Result](
        self, call: Callable[Parameters, Result], *args: Parameters.args, **kwargs: Parameters.kwargs
    ) -> Result:
        try:
            return call(*args, **kwargs)
        except BaseException:
            self.outcome = "backend_error"
            raise


class _Instruments:
    def __init__(self, tracer: Tracer, meter: Meter) -> None:
        self.tracer = tracer
        self.created = meter.create_counter(
            f"{_INSTRUMENTATION_SCOPE}.created", unit="{session}", description="Confirmed new session records"
        )
        self.cleared = meter.create_counter(
            f"{_INSTRUMENTATION_SCOPE}.cleared", unit="{session}", description="Confirmed session deletions on clear"
        )
        self.rotated = meter.create_counter(
            f"{_INSTRUMENTATION_SCOPE}.identifiers.rotated",
            unit="{identifier}",
            description="Confirmed replacement session records",
        )
        self.unrecognised = meter.create_counter(
            f"{_INSTRUMENTATION_SCOPE}.identifiers.unrecognised",
            unit="{identifier}",
            description="Malformed or absent supplied session identifiers",
        )
        self.rejected = meter.create_counter(
            f"{_INSTRUMENTATION_SCOPE}.concurrent_writes.rejected",
            unit="{write}",
            description="Rejected writes or rotations of inactive sessions",
        )
        self.backend_failures = meter.create_counter(
            f"{_INSTRUMENTATION_SCOPE}.backend.failures",
            unit="{failure}",
            description="Session operations where a backend call failed",
        )
        duration_name = f"{_INSTRUMENTATION_SCOPE}.operation.duration"
        # An independently installed older OpenTelemetry API may not support
        # advisory histogram boundaries. The basic histogram still works.
        if "explicit_bucket_boundaries_advisory" in signature(meter.create_histogram).parameters:
            self.duration = meter.create_histogram(
                duration_name,
                unit="s",
                description="Session operation duration",
                explicit_bucket_boundaries_advisory=(
                    0.0001,
                    0.0005,
                    0.001,
                    0.005,
                    0.01,
                    0.025,
                    0.05,
                    0.1,
                    0.25,
                    0.5,
                    1,
                    5,
                    10,
                ),
            )
        else:
            self.duration = meter.create_histogram(duration_name, unit="s", description="Session operation duration")

    def record(
        self, backend: Backend, operation: Operation, result: _OperationResult, duration: float, failed: bool
    ) -> None:
        attributes = {
            f"{_INSTRUMENTATION_SCOPE}.backend": backend,
            f"{_INSTRUMENTATION_SCOPE}.operation": operation,
            f"{_INSTRUMENTATION_SCOPE}.outcome": result.outcome,
        }
        if failed:
            attributes["error.type"] = result.outcome
        self.duration.record(duration, attributes)
        # Cookie sessions have no server-side records or identifiers to count.
        # Their operations still report duration, outcome and backend failures.
        if backend == "kms":
            if result.outcome == "backend_error":
                self.backend_failures.add(1, attributes)
            return
        if operation == "create" and result.outcome == "success":
            self.created.add(1, attributes)
            if result.rotated:
                self.rotated.add(1, attributes)
        elif operation == "clear" and result.outcome == "success":
            self.cleared.add(1, attributes)
        elif operation == "load" and result.outcome in ("invalid_identifier", "not_found"):
            self.unrecognised.add(1, attributes)
        elif result.outcome == "rejected":
            self.rejected.add(1, attributes)
        elif result.outcome == "backend_error":
            self.backend_failures.add(1, attributes)


_instruments: _Instruments | None = None
try:
    import opentelemetry.metrics as metrics
    import opentelemetry.trace as trace
    from opentelemetry.trace import StatusCode

    _instruments = _Instruments(
        trace.get_tracer(_INSTRUMENTATION_SCOPE),
        metrics.get_meter(_INSTRUMENTATION_SCOPE),
    )
except ModuleNotFoundError as error:
    if error.name not in {"opentelemetry", "opentelemetry.metrics", "opentelemetry.trace"}:
        _logger.warning(_INITIALISATION_WARNING)
except Exception:
    # Optional instrumentation must not prevent a session backend importing.
    # Do not log the exception itself: provider configuration may be sensitive.
    _logger.warning(_INITIALISATION_WARNING)


@contextmanager
def session_operation(backend: Backend, operation: Operation) -> Iterator[_OperationResult]:
    result = _OperationResult()
    if _instruments is None:
        yield result
        return

    instruments = _instruments
    # Flask's usual instrumentation starts its request span after opening
    # the session. Avoid creating an orphan load trace; keep its metrics.
    span_context: AbstractContextManager[Span | None]
    if operation == "load" and not trace.get_current_span().get_span_context().is_valid:
        span_context = nullcontext()
    else:
        span_context = instruments.tracer.start_as_current_span(
            f"session.{operation}",
            attributes={f"{_INSTRUMENTATION_SCOPE}.backend": backend, f"{_INSTRUMENTATION_SCOPE}.operation": operation},
            # Exception messages, stack traces and status descriptions could contain
            # credentials, storage keys or session contents. Record categories only.
            record_exception=False,
            set_status_on_exception=False,
        )

    with span_context as span:
        start = perf_counter()
        failed = False
        try:
            yield result
        except BaseException:
            failed = True
            if result.outcome == "success":
                result.outcome = "error"
            raise
        finally:
            duration = perf_counter() - start
            if span is not None:
                span.set_attribute(f"{_INSTRUMENTATION_SCOPE}.outcome", result.outcome)
                if failed:
                    span.set_attribute("error.type", result.outcome)
                    span.set_status(StatusCode.ERROR)
            instruments.record(backend, operation, result, duration, failed)
