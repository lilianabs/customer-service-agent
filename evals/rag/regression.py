"""Compare product question scores with the saved baseline.

No AWS or ragas imports here, so the rule can be unit tested on its own.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class MetricCheck:
    name: str
    baseline: float
    current: float

    @property
    def drop(self) -> float:
        """How far the score fell. Negative when it improved."""
        return self.baseline - self.current


def compare_to_baseline(
    current: dict[str, float], baseline: dict[str, float], max_drop: float
) -> tuple[list[MetricCheck], list[MetricCheck]]:
    """Return (all checks, failed checks). A metric fails when it drops by more than max_drop.

    Metrics missing from either side are an error, so a renamed metric can't pass silently.
    """
    missing = set(baseline) ^ set(current)
    if missing:
        raise ValueError(f"metrics differ from the baseline: {sorted(missing)}")
    checks = [MetricCheck(name, baseline[name], current[name]) for name in baseline]
    failed = [check for check in checks if check.drop > max_drop]
    return checks, failed
