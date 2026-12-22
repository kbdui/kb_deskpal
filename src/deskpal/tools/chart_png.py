"""Fixed-size local renderer. Only validated numbers and plain labels enter the drawing API."""
from io import BytesIO
import math
import os
from pathlib import Path

from deskpal.sandbox.errors import IsolationError
from .table_data import Plot

_COLORS = ("#594FD8", "#008579", "#CA6126", "#AC4584")
_INK, _MUTED = "#1F293F", "#53627A"


def _scale(values, zero=False):
    low, high = min(values), max(values)
    if zero:
        low, high = min(0, low), max(0, high)
    if low == high:
        gap = abs(low) * .1 or 1
        low, high = low-gap, high+gap
    span = high-low
    if span < 1e-100 or span < max(abs(low), abs(high))*1e-10:
        raise IsolationError("数值范围过小，无法可靠绘制坐标刻度，请先换算单位或减去基准值。")
    unit = 10 ** math.floor(math.log10(span / 5))
    step = next(m*unit for m in (1, 2, 2.5, 5, 10, 20) if m*unit >= span/5)
    start, end = math.floor(low/step), math.ceil(high/step)
    ticks = [i*step for i in range(start, end+1)]
    return ticks, lambda v: (v-ticks[0]) / (ticks[-1]-ticks[0])


def _ticks(values):
    for digits in range(4, 15):
        labels = [format(v, f".{digits}g") for v in values]
        if len(set(labels)) == len(labels):
            return labels
    raise IsolationError("刻度精度不足，请先换算单位。")


def render(plot: Plot) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    base = Path(os.environ["SystemRoot"]) / "Fonts"
    fonts = {}

    def font(size, bold=False):
        if (size, bold) not in fonts:
            for face in (("msyhbd.ttc", "segoeuib.ttf") if bold else ("msyh.ttc", "segoeui.ttf")):
                try:
                    fonts[size, bold] = ImageFont.truetype(str(base / face), size*2)
                    break
                except OSError:
                    continue
            else:
                raise IsolationError("未找到可用的 Windows 图表字体。")
        return fonts[size, bold]

    image = Image.new("RGB", (2880, 1680), "white")
    draw = ImageDraw.Draw(image)

    def label(x, y, value, size=22, color=_MUTED, *, bold=False, anchor="lm", width=None):
        f = font(size, bold)
        if width and draw.textlength(value, font=f) > width*2:
            while value and draw.textlength(value+"…", font=f) > width*2:
                value = value[:-1]
            value += "…"
        draw.text((2*x, 2*y), value, font=f, fill=color, anchor=anchor)

    def stroke(a, b, color, width=1):
        draw.line([(2*x, 2*y) for x, y in (a, b)], fill=color, width=width*2)

    def dot(x, y, radius, color, outline=None):
        draw.ellipse(((x-radius)*2, (y-radius)*2, (x+radius)*2, (y+radius)*2),
                     fill=color, outline=outline, width=4)

    n = len(plot.x)
    kinds = {"line": "折线图", "bar": "柱状图", "scatter": "散点图"}
    label(68, 66, plot.title, 40, _INK, bold=True, width=1030)
    label(1372, 68, f"{kinds[plot.kind]}   /   {n} 条数据", 23, anchor="rm")
    for i, name in enumerate(plot.series):
        x = 80 + i*328
        dot(x, 142, 10, _COLORS[i])
        label(x+23, 142, name, 25, _INK, width=278)
    ticks, scale = _scale([v for values in plot.series.values() for v in values], plot.kind == "bar")
    legends = _ticks(ticks)
    left = max(112, 74+max(draw.textlength(s, font=font(22))/2 for s in legends))
    top, bottom, right = 225, 690, 1340
    step = (right-left)/n
    angled = (plot.kind == "bar" and any(draw.textlength(s, font=font(22)) > (step-10)*2
                                        for s in plot.labels))
    if angled:
        bottom = 615
    if plot.y_label:
        label(left, 192, plot.y_label, 21, width=right-left)
    label((left+right)/2, 794, plot.x_name, 24, _INK, anchor="mm", width=right-left)

    def y_pos(v):
        return bottom - (bottom-top)*scale(v)

    for tick, text in zip(ticks, legends):
        y = y_pos(tick)
        stroke((left, y), (right, y), "#E1E6EF")
        label(left-20, y, text, anchor="rm")
    if plot.kind == "scatter":
        xticks, xscale = _scale(plot.x)
        xlabels = _ticks(xticks)
        label_width = (right-left)/(len(xticks)-1)-14
        if any(draw.textlength(s, font=font(22)) > min(label_width, 180)*2 for s in xlabels):
            raise IsolationError("横轴数值过长，请先换算单位。")
        for tick, text in zip(xticks, xlabels):
            x = left + (right-left)*xscale(tick)
            stroke((x, top), (x, bottom), "#E1E6EF")
            label(x, bottom+39, text, anchor="mm")
        xs = [left+(right-left)*xscale(x) for x in plot.x]
    else:
        xs = [left+step*(i+.5) for i in range(n)]
        # Show every bar category. Only thin the ticks on crowded line charts.
        crowded = (plot.kind == "line" and (n > 20 or any(
            draw.textlength(s, font=font(22)) > (step-10)*2 for s in plot.labels)))
        sample = min(n, 7) if crowded else n
        indices = [round(i*(n-1)/max(1, sample-1)) for i in range(sample)]
        distance = min((xs[b]-xs[a] for a, b in zip(indices, indices[1:])), default=right-left)
        for i in indices:
            if angled:
                text = plot.labels[i]
                while draw.textlength(text, font=font(20)) > 260:
                    text = text[:-1]
                if text != plot.labels[i]:
                    text += "…"
                tile = Image.new("RGBA", (306, 64))
                ImageDraw.Draw(tile).text((300, 32), text, font=font(20), fill=_MUTED, anchor="rm")
                tile = tile.rotate(55, resample=Image.Resampling.BICUBIC, expand=True)
                image.paste(tile, (round(2*xs[i])-tile.width+30, 2*bottom+12), tile)
            else:
                label(xs[i], bottom+39, plot.labels[i], anchor="mm", width=min(178, distance-10))

    if ticks[0] <= 0 <= ticks[-1]:
        stroke((left, y_pos(0)), (right, y_pos(0)), "#AFBBCF", 2)
    for j, values in enumerate(plot.series.values()):
        color = _COLORS[j]
        points = [(x, y_pos(v)) for x, v in zip(xs, values)]
        if plot.kind == "bar":
            group = min(164, (right-left)/n*.72)
            unit = group/len(plot.series)
            for x, y in points:
                x += unit*(j+.5)-group/2
                lo, hi = sorted((y, y_pos(0)))
                if hi > lo:
                    draw.rectangle(((x-unit*.43)*2, lo*2, (x+unit*.43)*2, hi*2), fill=color)
        elif plot.kind == "line":
            if n > 1:
                draw.line([(x*2, y*2) for x, y in points], fill=color, width=9, joint="curve")
            if n <= 45:
                for x, y in points:
                    dot(x, y, 7, color, "white")
        else:
            for x, y in points:
                dot(x, y, 7 if n < 100 else 5, color, "white")
    buf = BytesIO()
    image.resize((1440, 840), Image.Resampling.LANCZOS).save(buf, "PNG")
    return buf.getvalue()
