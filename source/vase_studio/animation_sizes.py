"""Shared landscape, portrait and custom animation dimension rules."""

ASPECT_RATIOS = {
    '16:9 横版': (16, 9),
    '4:3 横版': (4, 3),
    '1:1 方形': (1, 1),
    '3:4 竖版': (3, 4),
    '9:16 竖版': (9, 16),
}

SIZE_LEVELS = {
    '轻量 · 短边540': 540,
    '标准 · 短边720': 720,
    '高清 · 短边1080': 1080,
    '精细 · 短边1440': 1440,
}

MIN_SIDE = 240
MAX_SIDE = 2560
MAX_PIXELS = 2560 * 1440


def validate_dimensions(width, height, format='mp4'):
    """Validate equal resource limits in either orientation, without rounding."""
    if type(width) is not int or type(height) is not int:
        raise ValueError('动画宽度和高度请输入整数像素。')
    if not MIN_SIDE <= width <= MAX_SIDE or not MIN_SIDE <= height <= MAX_SIDE:
        raise ValueError('动画宽度和高度各应为 240～2560 像素，横版和竖版均支持。')
    if width * height > MAX_PIXELS:
        raise ValueError('动画总像素不能超过 368.64 万；请降低宽度或高度，例如 2560×1440 或 1440×2560。')
    if format not in ('mp4', 'gif'):
        raise ValueError('动画格式请选择 GIF 或 MP4。')
    if format == 'mp4' and (width % 2 or height % 2):
        raise ValueError('MP4 的宽度和高度需为偶数；请将奇数尺寸增减 1 像素。')
    return width, height


def preset_dimensions(aspect_label, level_label):
    """Keep the selected short side and round the long side to an even pixel."""
    try:
        ratio = ASPECT_RATIOS[aspect_label]
        short = SIZE_LEVELS[level_label]
    except KeyError as error:
        raise ValueError('请选择已有的画幅比例和清晰度，或使用自定义像素。') from error
    long = int(round(short * max(ratio) / min(ratio) / 2)) * 2
    dimensions = (long, short) if ratio[0] >= ratio[1] else (short, long)
    return validate_dimensions(*dimensions)
