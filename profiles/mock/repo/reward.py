"""Toy reward used by the mock profile.

The builder is allowed to edit this file. In a real project this is where the
reward function / model code would live.
"""


def reward(state: dict) -> float:
    height = float(state.get("height", 0.0))
    torque = float(state.get("torque", 0.0))
    alive = 1.0 if state.get("alive", True) else 0.0
    return 2.0 * height + 0.5 * alive - 0.01 * torque
