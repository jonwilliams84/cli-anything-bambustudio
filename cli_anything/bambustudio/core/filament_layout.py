"""Shape of the per-filament lists in ``project_settings.config``.

Bambu Studio stores one value per filament slot, or one per *extruder variant* of each
slot (``Direct Drive Standard``, ``Direct Drive High Flow``) for the keys in
:data:`VARIANT_KEYS`. ``filament_self_index`` says which slot each variant entry belongs
to. The key sets mirror ``s_Preset_filament_options`` (``Preset.cpp``) and
``filament_options_with_variant`` (``PrintConfig.cpp``) at ``v02.09.02.62``.

What a wrong length does was measured on 02.09.02.62 and 02.07.01.62 (see BAMBUSTUDIO.md):

* ``filament_settings_id`` too short, or ``inherits_group`` not ``n + 2``: the exe reads
  past the end and opens its modal "Out of Memory" window (02.09) or dies (02.07);
* ``flush_volumes_matrix`` not ``n * n`` per nozzle, or more colours than other slots:
  ``CLI_SLICING_ERROR`` (-100) with no reason given;
* any other short list: ``Success.``, but the missing slots print with slot 1's value;
* ``filament_self_index`` missing, or not listing every slot: ``Success.``, but slots print
  with another slot's variant values, nozzle temperature included.
"""

from __future__ import annotations

from typing import Any

VARIANT_KEYS = frozenset(
    """
    filament_flow_ratio filament_max_volumetric_speed filament_ramming_volumetric_speed
    filament_pre_cooling_temperature filament_ramming_travel_time
    filament_ramming_volumetric_speed_nc filament_pre_cooling_temperature_nc
    filament_ramming_travel_time_nc filament_extruder_variant filament_retraction_length
    filament_retract_length_nc filament_retract_length_toolchange
    filament_retract_restart_extra_toolchange filament_z_hop filament_z_hop_types
    filament_retract_restart_extra filament_retraction_speed filament_deretraction_speed
    filament_retraction_minimum_travel filament_retract_when_changing_layer filament_wipe
    filament_wipe_distance filament_retract_before_wipe filament_long_retractions_when_cut
    filament_retraction_distances_when_cut long_retractions_when_ec
    retraction_distances_when_ec nozzle_temperature_initial_layer nozzle_temperature
    filament_flush_volumetric_speed filament_flush_temp filament_flush_temp_fast
    filament_enable_overhang_speed filament_bridge_speed filament_overhang_1_4_speed
    filament_overhang_2_4_speed filament_overhang_3_4_speed filament_overhang_4_4_speed
    filament_overhang_totally_speed override_process_overhang_speed
    volumetric_speed_coefficients filament_adaptive_volumetric_speed
    filament_preheat_temperature_delta filament_cooling_before_tower slow_down_min_speed
    """.split()
)

# One value per slot, taken from the filament preset.
PRESET_SLOT_KEYS = frozenset(
    """
    default_filament_colour required_nozzle_HRC filament_diameter filament_type
    filament_soluble filament_is_support filament_printable filament_extruder_compatibility
    filament_scarf_seam_type filament_scarf_height filament_scarf_gap filament_scarf_length
    impact_strength_z filament_prime_tower_speed_factor_curve filament_density
    filament_adhesiveness_category filament_metal_stickiness filament_cost
    filament_minimal_purge_on_wipe_tower cool_plate_temp eng_plate_temp hot_plate_temp
    textured_plate_temp cool_plate_temp_initial_layer eng_plate_temp_initial_layer
    hot_plate_temp_initial_layer textured_plate_temp_initial_layer
    supertack_plate_temp_initial_layer supertack_plate_temp effect_plate_temp_initial_layer
    effect_plate_temp circle_compensation_speed counter_coef_1 counter_coef_2 counter_coef_3
    hole_coef_1 hole_coef_2 hole_coef_3 counter_limit_min counter_limit_max hole_limit_min
    hole_limit_max diameter_limit temperature_vitrification reduce_fan_stop_start_freq
    slow_down_for_layer_cooling no_slow_down_for_cooling_on_outwalls cooling_slowdown_logic
    cooling_perimeter_transition_distance fan_min_speed fan_max_speed
    enable_overhang_bridge_fan overhang_fan_speed ironing_fan_speed pre_start_fan_time
    overhang_fan_threshold overhang_threshold_participating_cooling
    close_fan_the_first_x_layers first_x_layer_part_fan_speed
    close_additional_fan_first_x_layers close_optional_fan_first_x_layers
    first_x_layer_fan_speed first_x_layer_optional_fan_speed full_fan_speed_layer
    additional_fan_full_speed_layer optional_fan_full_speed_layer fan_cooling_layer_time
    slow_down_layer_time filament_start_gcode filament_end_gcode activate_air_filtration
    during_print_exhaust_fan_speed complete_print_exhaust_fan_speed filament_vendor
    additional_cooling_fan_speed optional_cooling_fan_speed nozzle_temperature_range_low
    nozzle_temperature_range_high enable_pressure_advance pressure_advance
    chamber_temperatures fins_extrude_safe_temp filament_shrink
    filament_velocity_adaptation_factor filament_change_length filament_change_length_nc
    filament_idle_travel_cooling_enabled filament_prime_volume filament_prime_volume_nc
    filament_pre_heating_enabled filament_tower_interface_pre_extrusion_dist
    filament_tower_interface_pre_extrusion_length filament_tower_ironing_area
    filament_tower_interface_purge_volume filament_tower_interface_print_temp
    min_temperature_when_ec filament_dev_ams_drying_heat_distortion_temperature
    filament_dev_chamber_drying_bed_temperature filament_dev_chamber_drying_time
    filament_dev_drying_softening_temperature filament_dev_drying_cooling_temperature
    """.split()
)

# One value per slot, owned by the project rather than the preset.
PROJECT_SLOT_KEYS = frozenset(
    """
    filament_colour filament_colour_type filament_multi_colour filament_ids
    filament_settings_id filament_map filament_map_2 filament_volume_map filament_nozzle_map
    filament_is_mixed
    """.split()
)

SLOT_KEYS = PRESET_SLOT_KEYS | PROJECT_SLOT_KEYS
# [process, filament 1..n, printer]
GROUP_KEYS = ("different_settings_to_system", "inherits_group")

STANDARD_VARIANT = "Direct Drive Standard"


def slot_count(settings: dict[str, Any]) -> int:
    """Filament slots as the slicer counts them: one per ``filament_colour``."""
    for key in ("filament_colour", "filament_settings_id", "filament_type"):
        v = settings.get(key)
        if isinstance(v, list) and v:
            return len(v)
    return 1


def nozzle_count(settings: dict[str, Any]) -> int:
    v = settings.get("nozzle_diameter")
    return len(v) if isinstance(v, list) and v else 1


def self_index(settings: dict[str, Any]) -> list[int] | None:
    v = settings.get("filament_self_index")
    if not isinstance(v, list) or not v:
        return None
    try:
        return [int(str(x)) for x in v]
    except ValueError:
        return None


def slicer_index(settings: dict[str, Any]) -> list[int] | None:
    """The part of ``filament_self_index`` the slicer can use.

    It looks up a position by slot AND ``filament_extruder_variant``, so positions past the end
    of that list are never found (measured: without the list only slot 1's are).
    """
    index = self_index(settings)
    if index is None:
        return None
    names = settings.get("filament_extruder_variant")
    return index[: max(1, len(names) if isinstance(names, list) else 1)]


def variant_position(index: list[int] | None, slot: int) -> int:
    """List position the slicer reads for ``slot`` (1-based) of a variant key.

    With no index the lists are one-per-slot (G-code from before 02.00). A slot the index
    does not name falls back to position 0, which is what the exe does.
    """
    if index is None:
        return slot - 1
    return index.index(slot) if slot in index else 0


def slot_value(values: Any, slot: int, key: str, index: list[int] | None) -> Any:
    """Value of ``key`` the slicer uses for ``slot``; short lists fall back to entry 0."""
    if not isinstance(values, list):
        return values
    if not values:
        return None
    pos = variant_position(index, slot) if key in VARIANT_KEYS else slot - 1
    return values[pos] if pos < len(values) else values[0]


def index_is_complete(index: list[int] | None, n: int) -> bool:
    return index is None or sorted(set(index)) == list(range(1, n + 1))


def _finding(code: str, severity: str, message: str, **extra: Any) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "message": message,
        "fix": "cli-anything-bambustudio project retarget <file> --preset NAME  "
        "(rebuilds every per-filament list)",
        **extra,
    }


def lint_lengths(settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Per-filament lists whose length does not fit the number of filament slots.

    ``blocks_slicing`` marks the ones seen to crash or fail the real slicer.
    """
    if not isinstance(settings.get("filament_colour"), list):
        return []
    n = slot_count(settings)
    out = []

    def wrong(key: str, expected: int, effect: str, severity: str = "error", blocks: bool = True):
        out.append(
            _finding(
                "FILAMENT_LIST_LENGTH",
                severity,
                f"{key} has {len(settings[key])} values; {n} filament slot(s) need {expected}. {effect}",
                key=key,
                actual=len(settings[key]),
                expected=expected,
                blocks_slicing=blocks,
            )
        )

    ids = settings.get("filament_settings_id")
    if isinstance(ids, list) and len(ids) < n:
        wrong(
            "filament_settings_id",
            n,
            'Bambu Studio 02.09 opens a modal "Out of Memory" window on this',
        )
    group = settings.get("inherits_group")
    if isinstance(group, list) and group and len(group) != n + 2:
        wrong(
            "inherits_group",
            n + 2,
            'Bambu Studio 02.09 opens a modal "Out of Memory" window on this',
        )
    diff = settings.get("different_settings_to_system")
    if isinstance(diff, list) and diff and len(diff) != n + 2:
        wrong(
            "different_settings_to_system",
            n + 2,
            "It slices, but Bambu Studio attributes the changed settings to the wrong preset",
            "warning",
            False,
        )
    matrix = settings.get("flush_volumes_matrix")
    want = n * n * nozzle_count(settings)
    if isinstance(matrix, list) and matrix and len(matrix) != want:
        fatal = n > 1 or len(matrix) < want
        wrong(
            "flush_volumes_matrix",
            want,
            "Bambu Studio fails the slice with CLI_SLICING_ERROR (-100)"
            if fatal
            else "Harmless with a single filament",
            "error" if fatal else "warning",
            fatal,
        )

    index = self_index(settings)
    short, long = [], []
    for key in sorted(SLOT_KEYS | VARIANT_KEYS):
        v = settings.get(key)
        if key == "filament_settings_id" and isinstance(v, list) and len(v) < n:
            continue  # reported above
        # A single value is Bambu Studio's own "same for every slot" form.
        if not isinstance(v, list) or len(v) <= 1:
            continue
        ok = {n}
        if key in VARIANT_KEYS and index is not None and len(index) > n:
            # Bambu Studio up to 02.04 saved slow_down_min_speed per slot.
            ok = {len(index), n} if key == "slow_down_min_speed" else {len(index)}
        if len(v) in ok:
            continue
        (short if len(v) < max(ok) else long).append(f"{key} ({len(v)}, expected {max(ok)})")
    if short:
        out.append(
            _finding(
                "FILAMENT_LIST_LENGTH",
                "error",
                f"{len(short)} per-filament list(s) are too short for {n} slot(s): "
                + ", ".join(short)
                + ". Bambu Studio says Success and prints the missing slots with slot 1's value",
                keys=[s.split(" ")[0] for s in short],
                blocks_slicing=False,
            )
        )
    if long:
        out.append(
            _finding(
                "FILAMENT_LIST_LENGTH",
                "warning",
                f"{len(long)} per-filament list(s) are longer than {n} slot(s) need: "
                + ", ".join(long),
                keys=[s.split(" ")[0] for s in long],
                blocks_slicing=False,
            )
        )
    usable = slicer_index(settings)
    if n > 1 and (usable is None or not index_is_complete(usable, n)):
        # Only worth reporting when slots really differ; with equal values it is harmless.
        differ = sorted(
            k
            for k in VARIANT_KEYS
            if isinstance(settings.get(k), list) and len(set(map(str, settings[k]))) > 1
        )
        if differ:
            out.append(
                _finding(
                    "FILAMENT_INDEX_INCOMPLETE",
                    "error",
                    (
                        f"filament_self_index is {index or 'missing'} but must name every slot 1..{n}. "
                        if usable == index
                        else "filament_extruder_variant must be as long as filament_self_index "
                        f"({len(index or [])} values). "
                    )
                    + "Bambu Studio says Success and prints the slots it does not name with slot 1's "
                    "values; these differ between slots: " + ", ".join(differ),
                    keys=differ,
                    blocks_slicing=False,
                )
            )
    return out
