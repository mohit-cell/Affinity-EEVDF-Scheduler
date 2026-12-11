#!/usr/bin/env python3
"""Generate report figures from the committed JSONL benchmark results."""
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "results" / "final"
OUT = Path(__file__).resolve().parent

FONT = "/System/Library/Fonts/Supplemental/Arial.ttf"
FONT_BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"


def font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def load_rows():
    rows = []
    for path in sorted(DATA.glob("*cpu-full.jsonl")):
        rows.extend(json.loads(line) for line in path.read_text().splitlines())
    return rows


def aggregate(rows, workload, cpus, mode, key):
    vals = []
    for row in rows:
        if row["workload"] == workload and row["cpus"] == cpus and row["mode"] == mode:
            value = row[key]
            if isinstance(value, (int, float)):
                vals.append(value)
    return mean(vals) if vals else 0.0


def draw_title(draw, title, subtitle, width):
    draw.text((70, 35), title, font=font(FONT_BOLD, 34), fill=(25, 35, 50))
    draw.text((70, 78), subtitle, font=font(FONT, 22), fill=(85, 95, 110))
    draw.line((70, 120, width - 70, 120), fill=(170, 180, 190), width=2)


def throughput_figure(rows):
    width, height = 1900, 980
    im = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(im)
    draw_title(d, "Throughput across VM sizes", "Mean software work units per second; 3 s runs, five repetitions", width)
    workloads = [("cpu", "CPU-bound"), ("sleep", "Sleeping"), ("mixed", "Mixed"), ("memory", "Memory")]
    modes = [("linux", "Linux", (35, 75, 120)), ("load", "Load-only", (215, 125, 35)), ("affinity", "Affinity", (45, 135, 90))]
    panels = [(90, 160), (980, 160), (90, 570), (980, 570)]
    for (workload, label), (x0, y0) in zip(workloads, panels):
        pw, ph = 780, 325
        d.text((x0, y0), label, font=font(FONT_BOLD, 27), fill=(30, 40, 55))
        left, top, right, bottom = x0 + 70, y0 + 45, x0 + pw - 20, y0 + ph - 50
        values = [aggregate(rows, workload, c, m, "throughput") / 1e6 for c in (1, 2, 4) for m, _, _ in modes]
        ymax = max(values) * 1.16
        for tick in range(5):
            y = bottom - (bottom - top) * tick / 4
            d.line((left, y, right, y), fill=(225, 230, 235), width=1)
            d.text((5 + x0, y - 12), f"{ymax * tick / 4:.0f}", font=font(FONT, 17), fill=(95, 105, 115))
        d.line((left, top, left, bottom), fill=(50, 60, 70), width=2)
        d.line((left, bottom, right, bottom), fill=(50, 60, 70), width=2)
        group_w = (right - left) / 3
        bar_w = group_w / 5.2
        for gi, cpus in enumerate((1, 2, 4)):
            gx = left + group_w * gi + group_w * 0.18
            for mi, (mode, _, color) in enumerate(modes):
                val = aggregate(rows, workload, cpus, mode, "throughput") / 1e6
                x1 = gx + mi * bar_w
                x2 = x1 + bar_w * 0.8
                y1 = bottom - (bottom - top) * val / ymax
                d.rectangle((x1, y1, x2, bottom), fill=color, outline=(25, 35, 45))
            d.text((gx + bar_w * 1.1, bottom + 10), f"{cpus} vCPU", font=font(FONT, 18), fill=(70, 80, 90))
        if workload == "cpu":
            lx, ly = x0 + 400, y0 + 2
            for mode, text, color in modes:
                d.rectangle((lx, ly + 5, lx + 18, ly + 23), fill=color)
                d.text((lx + 25, ly), text, font=font(FONT, 17), fill=(60, 70, 80))
                lx += 125
    im.save(OUT / "throughput_scaling.png", dpi=(220, 220))


def migration_figure(rows):
    width, height = 1450, 760
    im = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(im)
    draw_title(d, "Affinity reduces worker migrations", "Mixed workload; lower is better", width)
    left, top, right, bottom = 130, 180, width - 80, height - 130
    modes = [("linux", "Linux", (35, 75, 120)), ("load", "Load-only", (215, 125, 35)), ("affinity", "Affinity", (45, 135, 90))]
    values = [aggregate(rows, "mixed", c, m, "migrations_s") for c in (1, 2, 4) for m, _, _ in modes]
    ymax = max(values) * 1.18
    for tick in range(6):
        y = bottom - (bottom - top) * tick / 5
        d.line((left, y, right, y), fill=(225, 230, 235), width=1)
        d.text((25, y - 12), f"{ymax * tick / 5:.0f}", font=font(FONT, 20), fill=(95, 105, 115))
    d.line((left, top, left, bottom), fill=(50, 60, 70), width=2)
    d.line((left, bottom, right, bottom), fill=(50, 60, 70), width=2)
    group_w = (right - left) / 3
    bar_w = group_w / 5.2
    for gi, cpus in enumerate((1, 2, 4)):
        gx = left + group_w * gi + group_w * 0.20
        for mi, (mode, _, color) in enumerate(modes):
            val = aggregate(rows, "mixed", cpus, mode, "migrations_s")
            x1 = gx + mi * bar_w
            x2 = x1 + bar_w * 0.8
            y1 = bottom - (bottom - top) * val / ymax
            d.rectangle((x1, y1, x2, bottom), fill=color, outline=(25, 35, 45))
            d.text((x1 - 5, max(top, y1 - 28)), f"{val:.0f}", font=font(FONT, 17), fill=(45, 55, 65))
        d.text((gx + bar_w * 1.1, bottom + 16), f"{cpus} vCPU", font=font(FONT, 22), fill=(70, 80, 90))
    lx, ly = left + 450, 135
    for _, text, color in modes:
        d.rectangle((lx, ly + 5, lx + 22, ly + 27), fill=color)
        d.text((lx + 32, ly), text, font=font(FONT, 20), fill=(60, 70, 80))
        lx += 200
    im.save(OUT / "migration_tradeoff.png", dpi=(220, 220))


if __name__ == "__main__":
    rows = load_rows()
    throughput_figure(rows)
    migration_figure(rows)
    print("generated report figures from", len(rows), "rows")
