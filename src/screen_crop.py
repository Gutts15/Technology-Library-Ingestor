#!/usr/bin/env python3
"""Cut the owner's friends out of Instagram screenshots before any model sees them.

The Instagram home shows a tray of stories (photos and names of the accounts the
owner follows) above the post. Only the post itself may leave the runner: its
header (public author) and its picture. The post header is found by its menu
icon, two horizontal bars at a fixed place, so everything above it (status bar,
story tray, the previous post) and everything below the picture (likes, "liked
by" names, the next post, the owner's own photo) is cut away.

Works on pixels only, reads no text and stores nothing. When a screen that came
from Instagram has neither a recognisable post header nor a full screen video,
the answer is UNSURE and the caller must not send it.
"""
from __future__ import annotations

from typing import NamedTuple

WIDTH = 1080            # every measure below is in pixels of a 1080 px wide screen
PORTRAIT = 1.5          # height / width of a phone screen, at least
ICON_LEFT = (972, 998)
LONG_BAR, SHORT_BAR = (50, 70), (32, 52)
BAR_GAP = (16, 32)      # vertical distance between the two bars
HEADER_ABOVE = 66       # icon centre to the top of the author's picture
HEADER_BELOW = 80       # icon centre to the top of the post picture
MIN_MEDIA, MAX_MEDIA = 480, 1460
FLAT = 7                # tolerance of the app background colour
FLAT_ROWS = 10
OK, UNSURE = "ok", "unsure"


class Crop(NamedTuple):
    state: str
    top: float = 0.0      # fractions of the height
    bottom: float = 1.0
    post: bool = False


class Screen:
    """RGB24 bytes of a picture already scaled to WIDTH."""

    def __init__(self, raw: bytes, height: int) -> None:
        if height < 1 or len(raw) != WIDTH * height * 3:
            raise ValueError("screen_size_invalid")
        self.raw, self.height = raw, height

    def pixel(self, x: int, y: int) -> tuple[int, int, int]:
        at = (y * WIDTH + x) * 3
        return tuple(self.raw[at:at + 3])  # type: ignore[return-value]

    def flat(self, y: int, color: tuple[int, int, int] | None = None) -> bool:
        """The whole row has one colour (the given one, when there is one)."""
        row = self.raw[y * WIDTH * 3:(y + 1) * WIDTH * 3]
        for channel in range(3):
            low, high = min(row[channel::3]), max(row[channel::3])
            if high - low > 2 * FLAT:
                return False
            if color is not None and (low < color[channel] - FLAT or high > color[channel] + FLAT):
                return False
        return True

    def bar(self, y: int) -> tuple[int, int] | None:
        """(start, length) of the single contrasting run in the icon column."""
        base = sum(self.pixel(WIDTH - 8, y))
        start = last = -1
        count = 0
        for x in range(958, WIDTH - 12):
            if abs(sum(self.pixel(x, y)) - base) > 270:
                if start < 0:
                    start = x
                last, count = x, count + 1
        if count < 24 or last - start + 1 != count:
            return None
        return start, count


def app_background(color: tuple[int, int, int]) -> bool:
    """Grey and almost black, or almost white: the app's dark and light themes."""
    return max(color) - min(color) <= 16 and (max(color) <= 48 or min(color) >= 235)


def menu_icons(screen: Screen) -> list[int]:
    """Vertical centres of the post menu icon: a long bar over a shorter one."""
    groups: list[list[int]] = []  # [first row, last row, start, length]
    for y in range(screen.height):
        found = screen.bar(y)
        if found is None or not ICON_LEFT[0] <= found[0] <= ICON_LEFT[1]:
            continue
        if groups and y == groups[-1][1] + 1 and abs(found[1] - groups[-1][3]) <= 8:
            groups[-1][1], groups[-1][3] = y, max(groups[-1][3], found[1])
        else:
            groups.append([y, y, *found])
    bars = [g for g in groups if 2 <= g[1] - g[0] + 1 <= 12]
    centres = []
    for upper, lower in zip(bars, bars[1:]):
        distance = (lower[0] + lower[1] - upper[0] - upper[1]) / 2
        if (LONG_BAR[0] <= upper[3] <= LONG_BAR[1] and SHORT_BAR[0] <= lower[3] <= SHORT_BAR[1]
                and BAR_GAP[0] <= distance <= BAR_GAP[1] and abs(upper[2] - lower[2]) <= 5
                and upper[3] - lower[3] >= 8):
            centres.append((upper[0] + lower[1]) // 2)
    return centres


def post_crop(screen: Screen) -> Crop | None:
    """Header and picture of the first whole post on the screen."""
    icons = menu_icons(screen)
    floor = int(screen.height * 0.915)  # navigation bar, with the owner's photo
    for index, centre in enumerate(icons):
        end = min([floor, *(i - HEADER_ABOVE for i in icons[index + 1:index + 2])])
        media = centre + HEADER_BELOW
        if end - media < MIN_MEDIA:
            continue
        background = screen.pixel(5, centre)
        bottom, run = min(end, media + MAX_MEDIA), 0
        if sum(background) < 200:  # on a white app a white picture looks like background
            for y in range(media + MIN_MEDIA, bottom):
                run = run + 1 if screen.flat(y, background) else 0
                if run == FLAT_ROWS:
                    bottom = y - FLAT_ROWS
                    break
        return Crop(OK, max(0, centre - HEADER_ABOVE) / screen.height, bottom / screen.height, True)
    return None


def crop_for(screen: Screen, *, instagram: bool, cleared: bool = False) -> Crop:
    """What may be sent of this picture. UNSURE means: nothing.

    cleared: a person looked at this very file and saw no private strip in it.
    Its top and bottom bars are still cut.
    """
    if screen.height < PORTRAIT * WIDTH:
        # Not a phone screen: nothing to cut, unless the name says it should be one.
        return Crop(UNSURE if instagram else OK)
    post = post_crop(screen)
    if post is not None:
        return post
    if not instagram:
        return Crop(OK)
    # No post header. A full screen video has no story tray; any plain strip of
    # app background in the upper half may be one (or a list, a chat, a profile).
    run = 0
    for y in range(int(screen.height * 0.04), int(screen.height * 0.45)):
        run = run + 1 if screen.flat(y) and app_background(screen.pixel(5, y)) else 0
        if run == FLAT_ROWS and not cleared:
            return Crop(UNSURE)
    # Its top bar and bottom bar can show friends and the owner's own photo.
    return Crop(OK, 0.10, 0.915)
