"""Toy dynamics model used by the mock profile."""

MASS_KG = 8.5
LEG_LENGTH_M = 0.32

# The mock builder is allowed to change this constant. The mock verifier reads
# it, so a change here is a real (if synthetic) code change rather than a note.
IMPROVEMENT = 0.0


def jump_height(impulse_ns: float) -> float:
    return max(0.0, impulse_ns / (MASS_KG * 9.81) - 0.05)
