"""Dimensional compatibility for formula units. Unknown stays unknown until confirmed.

The vector is (mass, length, time, current, temperature, amount) in SI exponents; ``lux`` carries a 7th
luminous-intensity exponent (``cd``) so it is never confused with another reciprocal-area quantity.
Dimensionless units (``%``, ``%RH``, ``ppm``, ``ppb``, ``pH``, ``NTU``, ``dB``) share the zero vector: this
module guards *dimensions*, not the semantics of a scale.
"""

from __future__ import annotations

from dataclasses import dataclass

# Exponents: mass, length, time, current, temperature, amount (, luminous intensity)
_BASE: dict[str, tuple[int, ...]] = {
    # ---- SI base and the units the first release shipped with
    "1": (0, 0, 0, 0, 0, 0),
    "s": (0, 0, 1, 0, 0, 0),
    "m": (0, 1, 0, 0, 0, 0),
    "kg": (1, 0, 0, 0, 0, 0),
    "A": (0, 0, 0, 1, 0, 0),
    "K": (0, 0, 0, 0, 1, 0),
    "Cel": (0, 0, 0, 0, 1, 0),
    "V": (1, 2, -3, -1, 0, 0),
    "W": (1, 2, -3, 0, 0, 0),
    "kW": (1, 2, -3, 0, 0, 0),
    "kWh": (1, 2, -2, 0, 0, 0),
    "Hz": (0, 0, -1, 0, 0, 0),
    "rpm": (0, 0, -1, 0, 0, 0),
    "%": (0, 0, 0, 0, 0, 0),
    "%RH": (0, 0, 0, 0, 0, 0),
    # ---- pressure (kg / (m s^2)): process, hydraulics, pneumatics
    "Pa": (1, -1, -2, 0, 0, 0),
    "kPa": (1, -1, -2, 0, 0, 0),
    "MPa": (1, -1, -2, 0, 0, 0),
    "bar": (1, -1, -2, 0, 0, 0),
    "psi": (1, -1, -2, 0, 0, 0),
    # ---- volumetric flow (m^3 / s) and volume (m^3): water, gas, dosing
    "L/s": (0, 3, -1, 0, 0, 0),
    "L/min": (0, 3, -1, 0, 0, 0),
    "m3/h": (0, 3, -1, 0, 0, 0),
    "m3": (0, 3, 0, 0, 0, 0),
    # ---- mass flow (kg / s): dosing, weighing, feeding
    "kg/h": (1, 0, -1, 0, 0, 0),
    # ---- velocity (m / s): conveyors, webs, machine speed
    "mm/s": (0, 1, -1, 0, 0, 0),
    # ---- power and energy (the electrical grid names)
    "MW": (1, 2, -3, 0, 0, 0),
    "kVA": (1, 2, -3, 0, 0, 0),
    "kVAR": (1, 2, -3, 0, 0, 0),
    "MWh": (1, 2, -2, 0, 0, 0),
    # ---- dimensionless ratios and log scales (scale semantics are not checked here)
    "ppm": (0, 0, 0, 0, 0, 0),
    "ppb": (0, 0, 0, 0, 0, 0),
    "pH": (0, 0, 0, 0, 0, 0),
    "NTU": (0, 0, 0, 0, 0, 0),
    "dB": (0, 0, 0, 0, 0, 0),
    # ---- illuminance (cd / m^2): the 7th exponent is luminous intensity
    "lux": (0, -2, 0, 0, 0, 0, 1),
}


@dataclass(frozen=True, slots=True)
class UnitCheck:
    compatible: bool
    result_unit: str | None
    reason: str


def same_dimension(left: str | None, right: str | None) -> bool:
    if left is None or right is None:
        return False
    if left == right:
        return True
    return _BASE.get(left) is not None and _BASE.get(left) == _BASE.get(right)


def add_units(left: str | None, right: str | None) -> UnitCheck:
    if left is None or right is None:
        return UnitCheck(False, None, "Unit is required.")
    if not same_dimension(left, right):
        return UnitCheck(False, None, "Cannot add quantities with incompatible dimensions.")
    return UnitCheck(True, left, "ok")
