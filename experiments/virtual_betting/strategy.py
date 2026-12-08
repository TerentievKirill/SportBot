"""Intentionally simple virtual-staking ladder for the experiment."""


def stake_for_probability(probability: float) -> int:
    """Return a fixed stake in KZT; probability is expressed as 0..1."""
    if not 0.50 <= probability:
        return 0
    # 50–55%: 500; each additional 5 pp adds 500, capped at 4,000.
    band = int((probability - 0.50) / 0.05)
    return min(500 * (band + 1), 4_000)
