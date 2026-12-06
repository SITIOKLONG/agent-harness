"""Toy dynamics model used by the mock profile."""

MASS_KG = 8.5
LEG_LENGTH_M = 0.32


def jump_height(impulse_ns: float) -> float:
    return max(0.0, impulse_ns / (MASS_KG * 9.81) - 0.05)
