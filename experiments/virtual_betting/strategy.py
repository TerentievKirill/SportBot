"""Intentionally simple virtual-staking ladder for the experiment."""
from decimal import Decimal, ROUND_FLOOR


def stake_for_probability(probability: float) -> int:
    """Return a fixed stake in KZT; probability is expressed as 0..1."""
    value = Decimal(str(probability))
    if value < Decimal("0.50"):
        return 0
    band = int(((value - Decimal("0.50")) / Decimal("0.05")).to_integral_value(rounding=ROUND_FLOOR))
    return min(500 * (band + 1), 4_000)
