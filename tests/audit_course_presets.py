"""Compare real course paths with a normal nozzle width; no printer operations."""
from pathlib import Path
import json
import sys
import time

import numpy as np
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
from vase_studio.model import VaseModel
from vase_studio.weave import WeaveParams, validate
from vase_studio.path_geometry import PreparedPath, turn_projection_intersects
from vase_studio.support import analyze_turn


def main():
    folder = ROOT / 'process-audit'
    folder.mkdir(exist_ok=True)
    model = VaseModel(str(ROOT / 'source/示例模型/敞口容器3.stl'), unit='cm',
        layer_height=.2, line_width=.42)
    model.analyze()
    report = {'physical_print_verified': False, 'layer_height_mm': .2,
        'line_width_mm': .42, 'model_layers': model.n_layers, 'candidates': []}
    for ratio in (.03, .035, .04, .045, .05):
        p = WeaveParams(n=14, amp=1.9, amp_mode='relative', amp_ratio=ratio,
            band_rows=3, band_shift=.5, texture_frame='follow', top_ramp_h=2.,
            flat_h=model.solid_bottom_mm+1, ramp_h=11.)
        issues, _notes, _limit = validate(model, p)
        entry = {'amplitude_ratio': ratio, 'amplitude_mm': p.amplitude_range(model),
            'issues': [dict(level=i.level, message=i.msg) for i in issues]}
        prepared = PreparedPath(model, p)
        previous = None
        offsets = []
        for k in range(model.n_layers):
            xyz = np.round(prepared.turn(k), 3)
            xy = xyz[:, :2]
            if turn_projection_intersects(xy):
                entry['first_intersection_layer'] = k + 1
                break
            if previous is not None and 20 < xyz[-1, 2] < model.height - 5:
                row = analyze_turn(xy, previous, .42, mode='check', layer=k+1)
                offsets.append(row)
            previous = xy
        entry['all_turns_without_projection_intersections'] = 'first_intersection_layer' not in entry
        if offsets:
            entry['mature_support_samples'] = {
                'turns': len(offsets), 'max_distance_mm': max(r['max_distance_mm'] for r in offsets),
                'risk_length_mm': sum(r['risk_length_mm'] for r in offsets),
                'total_length_mm': sum(r['sampled_length_mm'] for r in offsets)}
        report['candidates'].append(entry)
        print(json.dumps(entry, ensure_ascii=False), flush=True)
    (folder / 'course-presets.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
