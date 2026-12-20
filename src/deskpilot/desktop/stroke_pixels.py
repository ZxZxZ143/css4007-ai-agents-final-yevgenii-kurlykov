"""Local pixel evidence limited to the line traversed by a drag."""

from typing import Any, Literal


def compare_stroke(
    before: Any, after: Any, rect: Any, start: tuple[int, int], end: tuple[int, int]
) -> Literal["changed", "unchanged", "unknown"]:
    if before is None or after is None:
        return "unknown"
    try:
        from PIL import Image, ImageChops, ImageDraw

        if before.size != after.size or before.size != (rect.width, rect.height):
            return "unknown"
        points = [(x - rect.left, y - rect.top) for x, y in (start, end)]
        if any(not (0 <= x < rect.width and 0 <= y < rect.height) for x, y in points):
            return "unknown"
        radius = 2
        left = max(0, min(x for x, _ in points) - radius)
        top = max(0, min(y for _, y in points) - radius)
        right = min(rect.width, max(x for x, _ in points) + radius + 1)
        bottom = min(rect.height, max(y for _, y in points) + radius + 1)
        box = (left, top, right, bottom)
        local_points = [(x - left, y - top) for x, y in points]
        mask = Image.new("L", (right - left, bottom - top), 0)
        ImageDraw.Draw(mask).line(local_points, fill=255, width=radius * 2 + 1)
        diff = ImageChops.difference(
            before.crop(box).convert("RGB"), after.crop(box).convert("RGB")
        )
        channels = [ImageChops.multiply(channel, mask) for channel in diff.split()]
        magnitude = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
        if not magnitude.getbbox():
            return "unchanged"
        # Require both a visible intensity change and spatial extent. Isolated pixels,
        # small rendering jitter, and weak colour changes remain ambiguous.
        strong = magnitude.point(lambda value: 255 if value >= 8 else 0)
        if strong.histogram()[255] < 6 or strong.width < 2 or strong.height < 2:
            return "unknown"
        w, h = strong.size
        overlap = strong.crop((0, 0, w - 1, h - 1))
        for offset_x, offset_y in ((1, 0), (0, 1), (1, 1)):
            neighbor = strong.crop((offset_x, offset_y, w - 1 + offset_x, h - 1 + offset_y))
            overlap = ImageChops.multiply(overlap, neighbor)
        return "changed" if overlap.getbbox() else "unknown"
    except Exception:
        return "unknown"
