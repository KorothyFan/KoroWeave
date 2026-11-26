"""Initial texture settings and the separate course-specific profile."""
from .weave import WeaveParams


def initial_parameters(model=None):
    flat=model.solid_bottom_mm+1 if model is not None and model.kind=='container' else 0.
    ramp=min(11.,max(2.,model.height-flat-6.)) if model is not None and model.kind=='container' else 0.
    return WeaveParams(n=14,amp=1.9,band_rows=3,band_shift=.57,wave='triangle',
        amp_mode='fixed',amp_ratio=.03,band_shift_top=None,top_ramp_h=0.,
        blend_turns=0.,texture_frame='bed',flat_h=flat,ramp_h=ramp)


def course_parameters(model=None):
    """A geometric example checked on every turn, not a print certification."""
    initial = initial_parameters(model)
    return WeaveParams(n=14, amp=1.9, band_rows=3, band_shift=.5, wave='triangle',
        amp_mode='relative', amp_ratio=.035, band_shift_top=None, top_ramp_h=2.,
        blend_turns=0., texture_frame='follow', flat_h=initial.flat_h, ramp_h=initial.ramp_h)
