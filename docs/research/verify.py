"""Numerical identities, phase accumulation and camera sampling convergence."""
from study import *
from fractions import Fraction


def main():
    u=np.arange(200000)/200000
    checks={}
    for wave in ('triangle','sine','square','sawtooth'):
        a=wave_value(wave,u)
        for s in (.1,.25,.48):
            x=wave_value(wave,u-s)-a
            y=wave_value(wave,u-(1-s))-a
            assert abs(np.mean(x*x)-np.mean(y*y))<2e-4,(wave,s)
    checks['complementary_shifts_equal_ideal_mean_square']=True
    for s in (.48,.5,.52):
        p=WeaveParams(band_shift=s,band_rows=3)
        # Stay inside bands, clear of boundary tolerance and any flat section.
        for b in range(25):
            z=(b+.25)*.6
            assert abs(p.phase_at(z,.2)+b*s)<1e-9
        checks[f'period_{s}_bands']=Fraction(str(s)).denominator
    contours,h,H=fixture()
    p0=WeaveParams(amp=1.5,band_shift=0,blend_turns=0)
    p1=WeaveParams(amp=1.5,band_shift=1,blend_turns=0)
    a=PreparedPath.from_contours(contours,h,H,p0)
    b=PreparedPath.from_contours(contours,h,H,p1)
    assert np.max(abs(a.turn(20)-b.turn(20)))<1e-10
    checks['zero_and_one_equal_without_transition']=True
    p0.blend_turns=p1.blend_turns=.5
    a=PreparedPath.from_contours(contours,h,H,p0)
    b=PreparedPath.from_contours(contours,h,H,p1)
    difference=max(float(np.max(abs(a.turn(k)-b.turn(k)))) for k in range(5))
    assert difference>.1
    checks['zero_and_one_differ_with_transition_max_coordinate_mm']=difference
    renderer=GpuBeadRenderer()
    rows=[]
    try:
        for m,scale in ((384,25),(384,50),(768,50)):
            contours,h,H=fixture(m=m)
            for s in (.48,.5,.52):
                p=WeaveParams(n=14,amp=1.5,band_rows=3,band_shift=s)
                pp=PreparedPath.from_contours(contours,h,H,p)
                paths=[(k,np.round(pp.turn(k),3)) for k in range(len(contours))]
                result=render_measure(renderer,paths,.42,h,H,elevation=.4,scale=scale)
                rows.append(dict(points_per_turn=m,pixels_per_mm=scale,shift=s,**result))
                print(m,scale,s,result['transparent_roi_fraction'],flush=True)
    finally:renderer.close()
    write_csv(ROOT/'convergence.csv',rows)
    checks['convergence_rows']=len(rows)
    (ROOT/'identity-checks.json').write_text(json.dumps(checks,indent=2),encoding='utf-8')
    print(json.dumps(checks),flush=True)


if __name__=='__main__':main()
