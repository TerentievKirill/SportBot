"""Simple virtual-staking ladder agreed for the seven-day experiment."""
from decimal import Decimal, ROUND_FLOOR


def stake_for_probability(probability: float) -> int:
    """Return a fixed stake in KZT; probability is expressed as 0..1."""
    value = Decimal(str(probability))
    if value < Decimal("0.50"):
        return 0
    if value < Decimal("0.55"):
        return 500
    if value < Decimal("0.60"):
        return 1_000
    # 60–65%: 1,200 ₸; every further 5 percentage points adds 200 ₸.
    band = int(((value - Decimal("0.60")) / Decimal("0.05")).to_integral_value(rounding=ROUND_FLOOR))
    return 1_200 + max(0, band) * 200
