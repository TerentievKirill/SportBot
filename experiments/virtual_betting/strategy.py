"""Simple virtual-staking ladder agreed for the seven-day experiment."""


def stake_for_probability(probability: float) -> int:
    """Return a fixed stake in KZT; probability is expressed as 0..1."""
    if probability < 0.50:
        return 0
    if probability < 0.55:
        return 500
    if probability < 0.60:
        return 1_000
    # 60–65%: 1,200 ₸; every further 5 percentage points adds 200 ₸.
    band = int((probability - 0.60) // 0.05)
    return 1_200 + max(0, band) * 200
