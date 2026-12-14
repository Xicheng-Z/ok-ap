"""Verify a numeric field binding and enter one exact amount."""

from dataclasses import dataclass

# Release decision, never set by task success, environment, CLI or preferences.
AUTOMATIC_REPLACEMENT_ACCEPTED = False


@dataclass(frozen=True, repr=False)
class VerifiedQuantityInput:
    binding: tuple
    role: bytes
    interaction: object


def verified_input(executor, grid):
    """Only a live, independently approved method for this capture and role."""
    if not AUTOMATIC_REPLACEMENT_ACCEPTED:
        return None
    proof = getattr(executor, "_farm_quantity_input", None)
    if not isinstance(proof, VerifiedQuantityInput):
        return None
    device = executor.device_manager
    interaction = executor.interaction
    if (
        proof.binding != grid.scope
        or proof.role != grid.role
        or proof.interaction is not interaction
        or interaction.hwnd_window is not device.hwnd_window
        or interaction.hwnd != grid.scope[0]
        or id(device.capture_method) != grid.scope[1]
    ):
        return None
    return proof


def default_input_binding(executor, grid, proof=None):
    """Bind the natively tested digit path to this explicit default run."""
    device = getattr(executor, "device_manager", None)
    interaction = getattr(executor, "interaction", None)
    if (
        device is None
        or interaction is None
        or not grid.role
        or not callable(getattr(interaction, "replace_numeric_field_text", None))
        or interaction.hwnd_window is not device.hwnd_window
        or interaction.hwnd != grid.scope[0]
        or id(device.capture_method) != grid.scope[1]
    ):
        return None
    if proof is None:
        return VerifiedQuantityInput(grid.scope, grid.role, interaction)
    return (
        proof
        if (proof.binding == grid.scope and proof.role == grid.role and proof.interaction is interaction)
        else None
    )


def send_digits_once(interaction, digits):
    """Same non-activating native text operation for the probe and approved jobs."""
    if not digits.isascii() or not digits.isdecimal() or digits.startswith("0") or len(digits) > 6:
        return False
    return interaction.replace_numeric_field_text(digits) is True
