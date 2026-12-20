"""Budget tracking for Knit research sessions."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


class BudgetExceeded(Exception):
    """Raised when a budget limit is exceeded."""

    def __init__(self, message: str, counter: str, limit: float, current: float) -> None:
        self.counter = counter
        self.limit = limit
        self.current = current
        super().__init__(message)


@dataclass
class BudgetCounters:
    """Mutable counters tracked by Budget."""

    input_tokens: int = 0
    output_tokens: int = 0
    model_calls: int = 0
    tool_calls: int = 0
    elapsed_seconds: float = 0.0
    estimated_cost: float = 0.0

    def __add__(self, other: BudgetCounters) -> BudgetCounters:
        return BudgetCounters(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            model_calls=self.model_calls + other.model_calls,
            tool_calls=self.tool_calls + other.tool_calls,
            elapsed_seconds=self.elapsed_seconds + other.elapsed_seconds,
            estimated_cost=self.estimated_cost + other.estimated_cost,
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "model_calls": self.model_calls,
            "tool_calls": self.tool_calls,
            "elapsed_seconds": round(self.elapsed_seconds, 4),
            "estimated_cost": round(self.estimated_cost, 6),
        }


# Default cost per token (input / output) — conservative estimates.
_DEFAULT_COST_PER_TOKEN: dict[str, float] = {
    "input": 0.0,
    "output": 0.0,
}


class Budget:
    """Tracks resource usage and enforces limits.

    Typical usage::

        budget = Budget(max_model_calls=10, max_input_tokens=50_000)

        # Before a call:
        budget.check("model_calls")

        # After a call:
        budget.record_model_call(input_tokens=120, output_tokens=45)

        # After a tool call:
        budget.record_tool_call()

        # Context manager for elapsed time:
        with budget.timer():
            ...

        # Final snapshot:
        print(budget.counters.snapshot())
    """

    def __init__(
        self,
        *,
        max_input_tokens: int | None = None,
        max_output_tokens: int | None = None,
        max_model_calls: int | None = None,
        max_tool_calls: int | None = None,
        max_elapsed_seconds: float | None = None,
        max_estimated_cost: float | None = None,
        cost_per_input_token: float = 0.0,
        cost_per_output_token: float = 0.0,
    ) -> None:
        self._limits: dict[str, float | None] = {
            "input_tokens": max_input_tokens,
            "output_tokens": max_output_tokens,
            "model_calls": max_model_calls,
            "tool_calls": max_tool_calls,
            "elapsed_seconds": max_elapsed_seconds,
            "estimated_cost": max_estimated_cost,
        }
        self._cost_per_input_token = cost_per_input_token
        self._cost_per_output_token = cost_per_output_token
        self._counters = BudgetCounters()
        self._start_time: float | None = None

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def counters(self) -> BudgetCounters:
        return self._counters

    @property
    def input_tokens(self) -> int:
        return self._counters.input_tokens

    @property
    def output_tokens(self) -> int:
        return self._counters.output_tokens

    @property
    def model_calls(self) -> int:
        return self._counters.model_calls

    @property
    def tool_calls(self) -> int:
        return self._counters.tool_calls

    @property
    def elapsed_seconds(self) -> float:
        return self._counters.elapsed_seconds

    @property
    def estimated_cost(self) -> float:
        return self._counters.estimated_cost

    # ------------------------------------------------------------------
    # Limit checking
    # ------------------------------------------------------------------

    def check(self, counter: str) -> None:
        """Raise BudgetExceeded if *counter* has reached its limit."""
        limit = self._limits.get(counter)
        if limit is None:
            return
        current = getattr(self._counters, counter)
        if current >= limit:
            raise BudgetExceeded(
                f"Budget limit reached for '{counter}': "
                f"{current} >= {limit}",
                counter=counter,
                limit=limit,
                current=current,
            )

    def check_all(self) -> None:
        """Check every counter that has a limit set."""
        for name in self._limits:
            self.check(name)

    def remaining(self, counter: str) -> float | None:
        """Return remaining allowance for *counter*, or None if unlimited."""
        limit = self._limits.get(counter)
        if limit is None:
            return None
        current = getattr(self._counters, counter)
        return max(0.0, limit - current)

    def remaining_all(self) -> dict[str, float | None]:
        return {name: self.remaining(name) for name in self._limits}

    def is_exhausted(self) -> bool:
        """Return True if *any* limited counter has reached its limit."""
        for name, limit in self._limits.items():
            if limit is not None and getattr(self._counters, name) >= limit:
                return True
        return False

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def record_model_call(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        """Record a completed model call and its token usage."""
        self._counters.model_calls += 1
        self._counters.input_tokens += input_tokens
        self._counters.output_tokens += output_tokens
        self._counters.estimated_cost += (
            input_tokens * self._cost_per_input_token
            + output_tokens * self._cost_per_output_token
        )

    def record_tool_call(self) -> None:
        """Record a completed tool call."""
        self._counters.tool_calls += 1

    def record_tokens(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        """Record raw token counts without incrementing model_calls."""
        self._counters.input_tokens += input_tokens
        self._counters.output_tokens += output_tokens
        self._counters.estimated_cost += (
            input_tokens * self._cost_per_input_token
            + output_tokens * self._cost_per_output_token
        )

    def record_elapsed(self, seconds: float) -> None:
        """Add *seconds* to the elapsed time counter."""
        self._counters.elapsed_seconds += seconds

    def record_cost(self, amount: float) -> None:
        """Add an explicit cost amount."""
        self._counters.estimated_cost += amount

    # ------------------------------------------------------------------
    # Timer context manager
    # ------------------------------------------------------------------

    def timer(self) -> _BudgetTimer:
        """Return a context manager that measures elapsed wall time."""
        return _BudgetTimer(self)

    # ------------------------------------------------------------------
    # Guarded execution helpers
    # ------------------------------------------------------------------

    def guard(self, counter: str) -> "_BudgetGuard":
        """Return a context manager that checks *counter* on entry."""
        return _BudgetGuard(self, counter)

    # ------------------------------------------------------------------
    # Reset / merge
    # ------------------------------------------------------------------

    def reset(self) -> None:
        """Zero all counters (limits are preserved)."""
        self._counters = BudgetCounters()
        self._start_time = None

    def merge(self, other: Budget) -> None:
        """Add all counters from *other* into this budget."""
        self._counters += other._counters

    # ------------------------------------------------------------------
    # Representation
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        parts = []
        for name, limit in self._limits.items():
            current = getattr(self._counters, name)
            if limit is not None:
                parts.append(f"{name}={current}/{limit}")
            else:
                parts.append(f"{name}={current}")
        return f"Budget({', '.join(parts)})"

    def to_dict(self) -> dict[str, Any]:
        """Return a serialisable snapshot of counters and limits."""
        return {
            "counters": self._counters.snapshot(),
            "limits": {
                k: v for k, v in self._limits.items() if v is not None
            },
        }


class _BudgetTimer:
    """Context manager that measures wall-clock time and records it."""

    def __init__(self, budget: Budget) -> None:
        self._budget = budget
        self._start: float = 0.0

    def __enter__(self) -> _BudgetTimer:
        self._start = time.monotonic()
        return self

    def __exit__(self, *args: Any) -> None:
        elapsed = time.monotonic() - self._start
        self._budget.record_elapsed(elapsed)


class _BudgetGuard:
    """Context manager that checks a budget counter on entry."""

    def __init__(self, budget: Budget, counter: str) -> None:
        self._budget = budget
        self._counter = counter

    def __enter__(self) -> _BudgetGuard:
        self._budget.check(self._counter)
        return self

    def __exit__(self, *args: Any) -> None:
        pass


def unlimited() -> Budget:
    """Return a Budget with no limits (purely observational)."""
    return Budget()


def from_limits(
    *,
    max_model_calls: int | None = None,
    max_input_tokens: int | None = None,
    max_output_tokens: int | None = None,
    max_tool_calls: int | None = None,
    max_elapsed_seconds: float | None = None,
    max_estimated_cost: float | None = None,
) -> Budget:
    """Convenience factory mirroring common limit combinations."""
    return Budget(
        max_input_tokens=max_input_tokens,
        max_output_tokens=max_output_tokens,
        max_model_calls=max_model_calls,
        max_tool_calls=max_tool_calls,
        max_elapsed_seconds=max_elapsed_seconds,
        max_estimated_cost=max_estimated_cost,
    )
