"""Bambu-format configuration and ASCII G-code serialization, offline.

Profile values and option types are pinned to Bambu Studio commit
56a57d00a591360cf41bf21383915ee5bf357be5 (AGPL-3.0).
The compatibility header selects its configuration reader without claiming
that Bambu Studio generated our toolpaths. It does not authorize a printer.
"""
from __future__ import annotations

import math

from . import __version__
from .machine_start import _manifest, _resolve, supports_official, filament_profile_name
from .profiles import FILAMENT_D, MATERIALS, PRINTERS


# Option types from the pinned PrintConfig.cpp, limited to bundled profiles
# and the options written below. Profile metadata is deliberately excluded.
_CONFIG_TYPES = {'activate_air_filtration': 'coBools',
 'additional_cooling_fan_speed': 'coInts',
 'additional_fan_full_speed_layer': 'coInts',
 'auxiliary_fan': 'coBool',
 'bed_exclude_area': 'coPoints',
 'best_object_pos': 'coPoint',
 'bottom_shell_layers': 'coInt',
 'chamber_temperatures': 'coInts',
 'circle_compensation_speed': 'coFloats',
 'close_additional_fan_first_x_layers': 'coInts',
 'close_fan_the_first_x_layers': 'coInts',
 'compatible_printers': 'coStrings',
 'complete_print_exhaust_fan_speed': 'coInts',
 'cool_plate_temp': 'coInts',
 'cool_plate_temp_initial_layer': 'coInts',
 'cooling_filter_enabled': 'coBool',
 'cooling_perimeter_transition_distance': 'coFloats',
 'cooling_slowdown_logic': 'coEnums',
 'counter_coef_1': 'coFloats',
 'counter_coef_2': 'coFloats',
 'counter_coef_3': 'coFloats',
 'counter_limit_max': 'coFloats',
 'counter_limit_min': 'coFloats',
 'curr_bed_type': 'coEnum',
 'default_filament_profile': 'coStrings',
 'default_nozzle_volume_type': 'coEnums',
 'default_print_profile': 'coString',
 'default_wipe_tower_pos': 'coPoint',
 'deretraction_speed': 'coFloats',
 'diameter_limit': 'coFloats',
 'during_print_exhaust_fan_speed': 'coInts',
 'enable_long_retraction_when_cut': 'coInt',
 'enable_pre_heating': 'coBool',
 'enable_prime_tower': 'coBool',
 'enable_support': 'coBool',
 'eng_plate_temp': 'coInts',
 'eng_plate_temp_initial_layer': 'coInts',
 'extruder_clearance_dist_to_rod': 'coFloat',
 'extruder_clearance_height_to_lid': 'coFloat',
 'extruder_clearance_height_to_rod': 'coFloat',
 'extruder_clearance_max_radius': 'coFloat',
 'extruder_colour': 'coStrings',
 'extruder_max_nozzle_count': 'coInts',
 'extruder_offset': 'coPoints',
 'extruder_printable_area': 'coPointsGroups',
 'extruder_printable_height': 'coFloats',
 'extruder_type': 'coEnums',
 'extruder_variant_list': 'coStrings',
 'fan_cooling_layer_time': 'coInts',
 'fan_direction': 'coEnum',
 'fan_max_speed': 'coInts',
 'fan_min_speed': 'coInts',
 'farthest_point_timelapse': 'coBool',
 'filament_adaptive_volumetric_speed': 'coBools',
 'filament_adhesiveness_category': 'coInts',
 'filament_change_length': 'coFloats',
 'filament_colour': 'coStrings',
 'filament_cooling_before_tower': 'coFloats',
 'filament_cost': 'coFloats',
 'filament_density': 'coFloats',
 'filament_dev_ams_drying_ams_limitations': 'coStrings',
 'filament_dev_ams_drying_heat_distortion_temperature': 'coFloats',
 'filament_dev_ams_drying_temperature': 'coFloats',
 'filament_dev_ams_drying_time': 'coFloats',
 'filament_dev_chamber_drying_bed_temperature': 'coFloats',
 'filament_dev_chamber_drying_time': 'coFloats',
 'filament_dev_drying_cooling_temperature': 'coFloats',
 'filament_dev_drying_softening_temperature': 'coFloats',
 'filament_diameter': 'coFloats',
 'filament_extruder_compatibility': 'coInts',
 'filament_extruder_variant': 'coStrings',
 'filament_flow_ratio': 'coFloats',
 'filament_flush_temp': 'coInts',
 'filament_flush_temp_fast': 'coInts',
 'filament_flush_volumetric_speed': 'coFloats',
 'filament_ids': 'coStrings',
 'filament_is_support': 'coBools',
 'filament_map': 'coInts',
 'filament_max_volumetric_speed': 'coFloats',
 'filament_metal_stickiness': 'coEnums',
 'filament_minimal_purge_on_wipe_tower': 'coFloats',
 'filament_pre_cooling_temperature': 'coInts',
 'filament_pre_cooling_temperature_nc': 'coInts',
 'filament_pre_heating_enabled': 'coBools',
 'filament_preheat_temperature_delta': 'coFloats',
 'filament_prime_volume': 'coFloats',
 'filament_prime_volume_nc': 'coFloats',
 'filament_printable': 'coInts',
 'filament_ramming_travel_time': 'coFloats',
 'filament_ramming_travel_time_nc': 'coFloats',
 'filament_ramming_volumetric_speed': 'coFloats',
 'filament_ramming_volumetric_speed_nc': 'coFloats',
 'filament_retract_length_nc': 'coFloats',
 'filament_scarf_gap': 'coFloatsOrPercents',
 'filament_scarf_height': 'coFloatsOrPercents',
 'filament_scarf_length': 'coFloats',
 'filament_scarf_seam_type': 'coEnums',
 'filament_settings_id': 'coStrings',
 'filament_shrink': 'coPercents',
 'filament_soluble': 'coBools',
 'filament_tower_interface_pre_extrusion_dist': 'coFloats',
 'filament_tower_interface_pre_extrusion_length': 'coFloats',
 'filament_tower_interface_print_temp': 'coInts',
 'filament_tower_interface_purge_volume': 'coFloats',
 'filament_tower_ironing_area': 'coFloats',
 'filament_type': 'coStrings',
 'filament_velocity_adaptation_factor': 'coFloats',
 'filament_vendor': 'coStrings',
 'fins_extrude_safe_temp': 'coInts',
 'first_x_layer_fan_speed': 'coFloats',
 'full_fan_speed_layer': 'coInts',
 'gcode_flavor': 'coEnum',
 'grab_length': 'coFloats',
 'group_algo_with_time': 'coBool',
 'head_wrap_detect_zone': 'coPoints',
 'hole_coef_1': 'coFloats',
 'hole_coef_2': 'coFloats',
 'hole_coef_3': 'coFloats',
 'hole_limit_max': 'coFloats',
 'hole_limit_min': 'coFloats',
 'hot_plate_temp': 'coInts',
 'hot_plate_temp_initial_layer': 'coInts',
 'hotend_cooling_rate': 'coFloats',
 'hotend_cooling_rate_on_rack': 'coFloats',
 'hotend_heating_rate': 'coFloats',
 'impact_strength_z': 'coFloats',
 'inherits': 'coString',
 'initial_layer_line_width': 'coFloat',
 'initial_layer_print_height': 'coFloat',
 'initial_layer_speed': 'coFloats',
 'inner_wall_line_width': 'coFloat',
 'layer_height': 'coFloat',
 'line_width': 'coFloat',
 'long_retractions_when_cut': 'coBools',
 'long_retractions_when_ec': 'coBools',
 'machine_bed_mass_Y': 'coFloat',
 'machine_hotend_change_time': 'coFloat',
 'machine_load_filament_time': 'coFloat',
 'machine_max_acceleration_e': 'coFloats',
 'machine_max_acceleration_extruding': 'coFloats',
 'machine_max_acceleration_retracting': 'coFloats',
 'machine_max_acceleration_travel': 'coFloats',
 'machine_max_acceleration_x': 'coFloats',
 'machine_max_acceleration_y': 'coFloats',
 'machine_max_acceleration_z': 'coFloats',
 'machine_max_force_Y': 'coFloat',
 'machine_max_jerk_e': 'coFloats',
 'machine_max_jerk_x': 'coFloats',
 'machine_max_jerk_y': 'coFloats',
 'machine_max_jerk_z': 'coFloats',
 'machine_max_printed_mass': 'coFloat',
 'machine_max_speed_e': 'coFloats',
 'machine_max_speed_x': 'coFloats',
 'machine_max_speed_y': 'coFloats',
 'machine_max_speed_z': 'coFloats',
 'machine_min_extruding_rate': 'coFloats',
 'machine_min_travel_rate': 'coFloats',
 'machine_prepare_compensation_time': 'coFloat',
 'machine_switch_extruder_time': 'coFloat',
 'machine_unload_filament_time': 'coFloat',
 'master_extruder_id': 'coInt',
 'max_layer_height': 'coFloats',
 'min_layer_height': 'coFloats',
 'no_slow_down_for_cooling_on_outwalls': 'coBools',
 'nozzle_diameter': 'coFloats',
 'nozzle_flush_dataset': 'coInts',
 'nozzle_height': 'coFloat',
 'nozzle_temperature': 'coInts',
 'nozzle_temperature_initial_layer': 'coInts',
 'nozzle_temperature_range_high': 'coInts',
 'nozzle_temperature_range_low': 'coInts',
 'nozzle_volume': 'coFloats',
 'nozzle_volume_type': 'coEnums',
 'outer_wall_line_width': 'coFloat',
 'outer_wall_speed': 'coFloats',
 'overhang_fan_speed': 'coInts',
 'overhang_fan_threshold': 'coEnums',
 'override_process_overhang_speed': 'coBools',
 'physical_extruder_map': 'coInts',
 'print_in_clockwise': 'coBool',
 'print_settings_id': 'coString',
 'printable_area': 'coPoints',
 'printable_height': 'coFloat',
 'printer_extruder_id': 'coInts',
 'printer_extruder_variant': 'coStrings',
 'printer_model': 'coString',
 'printer_settings_id': 'coString',
 'printer_structure': 'coEnum',
 'printer_technology': 'coEnum',
 'printer_variant': 'coString',
 'reduce_fan_stop_start_freq': 'coBools',
 'required_nozzle_HRC': 'coInts',
 'retract_before_wipe': 'coPercents',
 'retract_length_toolchange': 'coFloats',
 'retract_lift_above': 'coFloats',
 'retract_lift_below': 'coFloats',
 'retract_restart_extra': 'coFloats',
 'retract_restart_extra_toolchange': 'coFloats',
 'retract_when_changing_layer': 'coBools',
 'retraction_distances_when_cut': 'coFloats',
 'retraction_distances_when_ec': 'coFloats',
 'retraction_length': 'coFloats',
 'retraction_minimum_travel': 'coFloats',
 'retraction_speed': 'coFloats',
 'scan_first_layer': 'coBool',
 'silent_mode': 'coBool',
 'single_extruder_multi_material': 'coBool',
 'slow_down_for_layer_cooling': 'coBools',
 'slow_down_layer_time': 'coInts',
 'slow_down_min_speed': 'coFloats',
 'sparse_infill_density': 'coPercent',
 'spiral_mode': 'coBool',
 'supertack_plate_temp': 'coInts',
 'supertack_plate_temp_initial_layer': 'coInts',
 'support_air_filtration': 'coBool',
 'support_chamber_temp_control': 'coBool',
 'support_cooling_filter': 'coBool',
 'support_fast_purge_mode': 'coBool',
 'support_object_skip_flush': 'coBool',
 'temperature_vitrification': 'coInts',
 'textured_plate_temp': 'coInts',
 'textured_plate_temp_initial_layer': 'coInts',
 'top_shell_layers': 'coInt',
 'travel_speed': 'coFloats',
 'upward_compatible_machine': 'coStrings',
 'volumetric_speed_coefficients': 'coStrings',
 'wall_loops': 'coInt',
 'wipe': 'coBools',
 'wipe_distance': 'coFloats',
 'wrapping_exclude_area': 'coPoints',
 'z_hop': 'coFloats',
 'z_hop_types': 'coEnums'}


def _escape(value):
    return (str(value).replace('\\', '\\\\').replace('\r', '\\r')
            .replace('\n', '\\n').replace('"', '\\"'))


def _strings(values):
    # Config.cpp escape_strings_cstyle: semicolons separate string elements.
    result = []
    for value in values:
        value = str(value)
        quote = not value or any(c in value for c in ' \t\\"\r\n;')
        result.append('"' + _escape(value) + '"' if quote else value)
    return ';'.join(result)


def _serialize(value, kind):
    if kind == 'coString':
        return _escape(value)
    values = value if isinstance(value, (list, tuple)) else [value]
    if kind == 'coStrings':
        return _strings(values)
    if kind == 'coPoint':
        # JSON profiles use x between coordinates; native G-code uses a comma
        # for a single point. Point arrays retain their x separators.
        point = str(values[0]).split('x') if len(values) == 1 else values
        if len(point) != 2 or not all(math.isfinite(float(v)) for v in point):
            raise ValueError('Invalid G-code point')
        return ','.join(format(float(v), '.12g') for v in point)
    if kind in ('coEnum', 'coEnums', 'coPoints'):
        return ','.join(str(v) for v in values)
    if kind == 'coPointsGroups':
        return ';'.join(','.join(map(str, v)) for v in values)
    output = []
    for item in values:
        if isinstance(item, bool):
            output.append('1' if item else '0')
            continue
        item = str(item)
        if item == 'nil':
            output.append(item)
            continue
        number = item[:-1] if item.endswith('%') else item
        numeric = float(number)
        if not math.isfinite(numeric):
            raise ValueError('Non-finite G-code configuration value')
        if kind in ('coInt', 'coInts', 'coBool', 'coBools'):
            if not numeric.is_integer() or item.endswith('%'):
                raise ValueError('Non-integral G-code integer option')
            output.append(str(int(numeric)))
        else:
            output.append(format(numeric, '.12g') + ('%' if item.endswith('%') else ''))
    return ','.join(output)


def configuration(settings, base_layers):
    """Serialize real selected profiles, then overlay actual programmed values.

    This is a single filament / single standard nozzle program. The machine
    motion-limit arrays retain their normal/silent mode entries; filament
    category arrays are reduced to the selected standard category.
    """
    printer = PRINTERS[settings.printer]
    material = MATERIALS[settings.material]
    supported = supports_official(settings.printer, settings.nozzle, settings.material)
    values = {}
    if supported:
        preset = _manifest()['profiles'][settings.printer]
        machine_name = preset['machine_names']['%.1f' % settings.nozzle]
        filament_name = filament_profile_name(settings.printer, settings.nozzle, settings.material)
        machine = _resolve('machine', machine_name)
        filament = _resolve('filament', filament_name)
        for key, value in machine.items():
            if key in _CONFIG_TYPES and not key.endswith('_gcode'):
                values[key] = value
        for key, value in filament.items():
            if key in _CONFIG_TYPES and not key.endswith('_gcode'):
                # One filament; drying matrices and compatibility lists are
                # profile-selection data, not a multi-material print job.
                if isinstance(value, list) and value:
                    value = value[:1]
                values[key] = value
        for key in ('nozzle_volume', 'retraction_length', 'retraction_speed',
                    'deretraction_speed', 'retract_length_toolchange',
                    'retract_restart_extra', 'retract_restart_extra_toolchange',
                    'nozzle_temperature', 'nozzle_temperature_initial_layer'):
            if isinstance(values.get(key), list):
                values[key] = values[key][:1]
    else:
        machine_name = '%s %.1f nozzle' % (printer['model'], settings.nozzle)
        filament_name = material['display']
    x, y, z = printer['build']
    values.update({
        'printer_technology': 'FFF', 'printer_model': printer['model'],
        'printer_variant': '%.1f' % settings.nozzle,
        'printer_settings_id': machine_name,
        'filament_settings_id': [filament_name],
        'print_settings_id': 'Vase Studio %.2fmm' % settings.layer_h,
        'gcode_flavor': 'marlin',
        'printable_area': ['0x0', '%gx0' % x, '%gx%g' % (x, y), '0x%g' % y],
        'printable_height': z, 'curr_bed_type': 'Textured PEI Plate',
        'nozzle_diameter': [settings.nozzle], 'nozzle_volume_type': ['Standard'],
        'extruder_type': ['Direct Drive'], 'extruder_offset': ['0x0'],
        'filament_map': [1], 'filament_colour': ['#287C71'],
        'filament_type': [material['filament_type']],
        'filament_ids': [material.get('filament_id', '')],
        'filament_diameter': [FILAMENT_D], 'filament_density': [settings.density],
        'filament_flow_ratio': [settings.effective_flow_ratio],
        'nozzle_temperature': [settings.t_noz_at('other')],
        'nozzle_temperature_initial_layer': [settings.t_noz_at('first')],
        'textured_plate_temp': [settings.t_bed_at('other')],
        'textured_plate_temp_initial_layer': [settings.t_bed_at('first')],
        'layer_height': settings.layer_h, 'initial_layer_print_height': settings.layer_h,
        'line_width': settings.line_w, 'initial_layer_line_width': settings.line_w,
        'outer_wall_line_width': settings.line_w, 'inner_wall_line_width': settings.line_w,
        'wall_loops': 1, 'bottom_shell_layers': base_layers, 'top_shell_layers': 0,
        'sparse_infill_density': '0%', 'spiral_mode': True,
        'enable_support': False, 'enable_prime_tower': False,
        'outer_wall_speed': settings.speed_at('other'),
        'initial_layer_speed': settings.speed_at('first'), 'travel_speed': settings.travel_speed,
        'fan_min_speed': [int(round(settings.fan_at('other')))],
        'fan_max_speed': [int(round(settings.fan_at('other')))],
        'close_fan_the_first_x_layers': [1 if settings.fan_at('first') == 0 else 0],
        'compatible_printers': [machine_name], 'upward_compatible_machine': [],
    })
    # The IDs are native profile metadata, not configuration option values.
    values.pop('filament_id', None)
    if supported:
        filament = _resolve('filament', filament_name)
        values['filament_ids'] = [filament.get('filament_id', material.get('filament_id', ''))]
    result = {}
    for key, value in values.items():
        kind = _CONFIG_TYPES.get(key)
        if kind is None:
            raise ValueError('Missing G-code option type: ' + key)
        text = _serialize(value, kind)
        text.encode('ascii')
        if '\n' in text or '\r' in text:
            raise ValueError('Invalid multiline G-code option: ' + key)
        result[key] = text
    if supported and len(result) < 80:
        raise ValueError('Incomplete Bambu G-code configuration')
    return result, supported


# Retain parser tags and the scopes used by offline replay/GH export.
_TAGS = (
    '; FEATURE: ', '; WIPE_START', '; WIPE_END', '; LAYER_HEIGHT: ',
    '; LINE_WIDTH: ', '; CHANGE_LAYER', '; Z_HEIGHT: ',
    '; layer num/total_layer_count: ', '; COLOR_CHANGE', '; PAUSE_PRINTING',
    '; CUSTOM_GCODE', '; SKIPPABLE_START', '; SKIPPABLE_END', '; SKIPTYPE: ',
    '; FilamentChangeGCodeStart', '; FilamentChangeGCodeEnd',
    '; VFLUSH_START', '; VFLUSH_END', '; FLUSH_START', '; FLUSH_END',
    ';LAYER:', '; KERNEL_BODY_START', '; KERNEL_BODY_END', '; WALL_PATH_START',
    '; WALL_PATH_END', '; EXECUTABLE_BLOCK_END',
)


def clean_program(lines):
    """Drop explanatory comments; preserve every executable command in order."""
    output = []
    roles = {'Outer wall': 'Outer wall', 'Bottom shell': 'Bottom surface'}
    for line in lines:
        line = line.strip()
        if line.startswith('; FEATURE: '):
            for old, new in roles.items():
                if line.startswith('; FEATURE: ' + old):
                    line = '; FEATURE: ' + new
                    break
        if line.startswith(';'):
            if not line.startswith(_TAGS):
                continue
        else:
            line = line.split(';', 1)[0].rstrip()
            if not line:
                continue
        line.encode('ascii')
        output.append(line)
    return output


def serialize(settings, base_layers, lines, *, layers, height, filament_mm,
              volume_cm3, weight_g, seconds):
    config, native = configuration(settings, base_layers)
    producer = ('BambuStudio-compatible; Vase Studio ' if native else 'Vase Studio ') + __version__
    seconds = int(seconds)
    time = '%dh %dm %ds' % (seconds // 3600, seconds % 3600 // 60, seconds % 60)
    header = ['; HEADER_BLOCK_START', '; ' + producer,
        '; model printing time: %s; total estimated time: %s' % (time, time),
        '; total layer number: %d' % layers,
        '; total filament length [mm] : %.2f' % filament_mm,
        # Native writer uses mm^3 for this historically named field.
        '; total filament volume [cm^3] : %.2f' % (volume_cm3 * 1000),
        '; total filament weight [g] : %.2f' % weight_g,
        '; filament_density: %.2f' % settings.density,
        '; filament_diameter: %.2f' % FILAMENT_D,
        '; max_z_height: %.3f' % height, '; filament: 1',
        '; HEADER_BLOCK_END', '', '; CONFIG_BLOCK_START']
    header.extend('; %s = %s' % item for item in sorted(config.items()))
    header += ['; CONFIG_BLOCK_END', '', '; EXECUTABLE_BLOCK_START',
               'M73 P0 R%d' % max(1, round(seconds / 60))]
    text = '\n'.join(header + clean_program(lines)) + '\n'
    text.encode('ascii')
    return text
