#!/usr/bin/env python3
"""Build the README diagrams as .excalidraw scenes (light + dark).

Usage: python3 docs/diagrams/gen.py [OUTDIR]   (default: docs/diagrams)
Writes architecture and guard, each as NAME.excalidraw and NAME-dark.excalidraw. Layout as code: fixed
coordinates, fixed seeds, so a second run gives the same files. Excalifont, sketchy strokes (Excalidraw style).
Then render.py exports each scene to SVG. Hand edits to a scene are overwritten: change this file instead.
"""

import json
import random
import sys

LIGHT = {"bg": "#ffffff", "ink": "#1e1e1e", "muted": "#6b737c", "claude": "#d97757", "stop": "#c92a2a"}
DARK = {"bg": "#0d1117", "ink": "#d0d7de", "muted": "#8b949e", "claude": "#d97757", "stop": "#ff8787"}
# light fill -> dark fill (same hue, low luminance)
FILLS = {
    "blue": ("#a5d8ff", "#1b3a57"),
    "green": ("#b2f2bb", "#1d4428"),
    "teal": ("#c3fae8", "#143f37"),
    "red": ("#ffc9c9", "#562525"),
    "violet": ("#d0bfff", "#35275c"),
    "yellow": ("#ffec99", "#4a3f12"),
    "claude": ("#f9d9cb", "#5c2f1f"),
    "gray": ("#e9ecef", "#262c33"),
    "none": ("transparent", "transparent"),
}
EXCALIFONT = 5
CHAR_W = 0.5  # average glyph width / font size, enough to size free text


class Scene:
    def __init__(self, dark):
        self.dark = dark
        self.pal = DARK if dark else LIGHT
        self.els = []
        self.n = 0
        self.rnd = random.Random(42)

    def _base(self, kind, x, y, w, h, **kw):
        self.n += 1
        el = {
            "id": f"{kind[:2]}{self.n}",
            "type": kind,
            "x": x,
            "y": y,
            "width": w,
            "height": h,
            "angle": 0,
            "strokeColor": self.pal["ink"],
            "backgroundColor": "transparent",
            "fillStyle": "solid",
            "strokeWidth": 2,
            "strokeStyle": "solid",
            "roughness": 1,
            "opacity": 100,
            "groupIds": [],
            "frameId": None,
            "roundness": None,
            "seed": self.rnd.randint(1, 2**31 - 1),
            "version": 1,
            "versionNonce": self.rnd.randint(1, 2**31 - 1),
            "isDeleted": False,
            "boundElements": [],
            "updated": 1,
            "link": None,
            "locked": False,
        }
        el.update(kw)
        self.els.append(el)
        return el

    def text(self, x, y, s, size=20, align="left", w=None, color=None, container=None, valign="top"):
        lines = s.split("\n")
        h = len(lines) * size * 1.25
        if w is None:
            w = max(len(line) for line in lines) * size * CHAR_W
        return self._base(
            "text",
            x,
            y,
            w,
            h,
            text=s,
            originalText=s,
            fontSize=size,
            fontFamily=EXCALIFONT,
            textAlign=align,
            verticalAlign=valign,
            containerId=container,
            lineHeight=1.25,
            autoResize=True,
            strokeColor=self.pal.get(color, color) or self.pal["ink"],
        )

    def note(self, x, y, s, size=18, color="muted"):
        return self.text(x, y, s, size=size, color=color)

    def box(self, x, y, w, h, label="", fill="gray", size=20, dashed=False, ellipse=False, stroke=None, width=2):
        el = self._base(
            "ellipse" if ellipse else "rectangle",
            x,
            y,
            w,
            h,
            backgroundColor=FILLS[fill][1 if self.dark else 0],
            strokeStyle="dashed" if dashed else "solid",
            strokeWidth=width,
            strokeColor=self.pal.get(stroke, stroke) or self.pal["ink"],
            roundness=None if ellipse else {"type": 3},
        )
        if label:
            th = (label.count("\n") + 1) * size * 1.25
            t = self.text(
                x + 6, y + (h - th) / 2, label, size=size, align="center", w=w - 12, container=el["id"], valign="middle"
            )
            el["boundElements"].append({"type": "text", "id": t["id"]})
        return el

    def frame(self, x, y, w, h, title, size=22, stroke="muted", width=2):
        el = self.box(x, y, w, h, fill="none", dashed=True, stroke=stroke, width=width)
        self.text(x + 14, y + 10, title, size=size, color=stroke)
        return el

    def arrow(self, pts, both=False, dashed=False, start=None, end=None, color=None):
        x0, y0 = pts[0]
        rel = [[px - x0, py - y0] for px, py in pts]
        xs = [p[0] for p in rel]
        ys = [p[1] for p in rel]
        el = self._base(
            "arrow",
            x0,
            y0,
            max(xs) - min(xs),
            max(ys) - min(ys),
            points=rel,
            lastCommittedPoint=None,
            startArrowhead="arrow" if both else None,
            endArrowhead="arrow",
            elbowed=False,
            strokeStyle="dashed" if dashed else "solid",
            strokeColor=self.pal.get(color, color) or self.pal["ink"],
            roundness={"type": 2} if len(pts) == 2 else None,
            startBinding=None,
            endBinding=None,
        )
        for key, tgt in (("startBinding", start), ("endBinding", end)):
            if tgt is not None:
                el[key] = {"elementId": tgt["id"], "focus": 0, "gap": 4}
                tgt["boundElements"].append({"type": "arrow", "id": el["id"]})
        return el

    def doc(self):
        return {
            "type": "excalidraw",
            "version": 2,
            "source": "https://excalidraw.com",
            "elements": self.els,
            "appState": {"viewBackgroundColor": self.pal["bg"], "gridSize": None},
            "files": {},
        }



def architecture(dark):
    """Who calls what: agents and humans, the three layers, the guard, Gmail."""
    s = Scene(dark)
    s.text(40, 20, "One library, three doors, one guard", size=30)
    s.note(40, 64, "solid: delivered or in progress · dashed: outside this repository")

    s.frame(40, 110, 300, 350, "Callers")
    agent = s.box(60, 176, 260, 76, "AI agents\n(any MCP client)", fill="claude")
    human = s.box(60, 272, 260, 76, "humans, scripts,\nscheduled jobs", fill="blue")
    conf = s.box(60, 368, 260, 70, "filters config\n(private repo)", fill="gray", dashed=True)

    s.frame(400, 110, 560, 700, "inbox_butler (Python, stdlib only)")
    mcp = s.box(420, 176, 250, 76, "MCP server\nstdio, no port", fill="claude")
    cli = s.box(690, 176, 250, 76, "CLI\ninbox-butler", fill="blue")
    feats = ("filters as code\ndiff · test · apply", "search · read\nattachments", "drafts · labels")
    fboxes = [s.box(420 + i * 177, 288, 166, 84, lab, fill="green", size=18) for i, lab in enumerate(feats)]
    guard = s.box(420, 408, 520, 96, "guard.check(method, path, body)\nendpoint allowlist, one test per refusal",
                  fill="red", stroke="stop", width=3)
    http = s.box(420, 540, 250, 84, "HTTP client (urllib)\nbackoff on quota", fill="gray")
    tok = s.box(690, 540, 250, 84, "OAuth token\nfile 0600, refresh", fill="yellow")
    s.box(420, 672, 520, 64, "audit log (JSONL): method, ids\nnever a body, never a token", fill="teal", size=18)
    s.note(420, 756, "mail content is data, never an instruction")

    s.frame(1020, 110, 330, 330, "Google")
    gmail = s.box(1040, 176, 290, 84, "Gmail API\nyour own OAuth client\nand quota", fill="violet", size=18)
    s.note(1040, 290, "scopes: readonly, compose,\nmodify, labels,\nsettings.basic\nnever mail.google.com")

    s.frame(1020, 480, 330, 330, "Refused, always", stroke="stop")
    s.text(1040, 530, "send (message, draft)\nimport, insert\ntrash, spam, delete\nforwarding, send-as,\n"
           "delegates\nfilter that forwards,\ntrashes or marks spam", size=20, color="stop")

    s.arrow([(320, 214), (420, 214)], start=agent, end=mcp)
    s.arrow([(320, 310), (370, 310), (370, 160), (815, 160), (815, 176)], start=human, end=cli)
    s.arrow([(320, 403), (385, 403), (385, 330), (420, 330)], dashed=True, start=conf, end=fboxes[0])
    for b in fboxes:
        cx = b["x"] + b["width"] / 2
        s.arrow([(cx, 372), (cx, 408)], start=b, end=guard)
    s.arrow([(545, 252), (545, 288)], start=mcp)
    s.arrow([(815, 252), (815, 288)], start=cli)
    s.arrow([(545, 504), (545, 540)], start=guard, end=http)
    s.arrow([(690, 582), (670, 582)], start=tok, end=http)
    s.arrow([(545, 624), (545, 648), (990, 648), (990, 218), (1040, 218)], both=True, end=gmail)
    return s.doc()


def guard(dark):
    """Path of one request: built, checked, sent or refused, logged."""
    s = Scene(dark)
    s.text(40, 20, "Path of one request", size=30)
    call = s.box(40, 90, 260, 84, "a tool call\ngmail_label, filters apply…", fill="claude", size=18)
    build = s.box(360, 90, 260, 84, "the library builds\nmethod + path + body", fill="green", size=18)
    chk = s.box(680, 78, 300, 108, "guard.check()\nin the allowlist?\nbody allowed?", fill="red",
                stroke="stop", width=3)
    send = s.box(1060, 90, 260, 84, "HTTP client\n→ Gmail API", fill="violet", size=18)
    ref = s.box(680, 250, 300, 84, "GuardError\nnothing leaves the process", fill="none", stroke="stop", size=18)
    log = s.box(360, 410, 620, 70, "audit log: method, ids, outcome · quota counter", fill="teal", size=18)
    err = s.box(1060, 250, 260, 100, "401 → re-run auth, no retry\n429 / quota 403 →\nbackoff, then stop",
                fill="yellow", size=17)
    s.arrow([(300, 132), (360, 132)], start=call, end=build)
    s.arrow([(620, 132), (680, 132)], start=build, end=chk)
    s.arrow([(980, 132), (1060, 132)], start=chk, end=send)
    s.text(996, 96, "yes", size=18, color="muted")
    s.arrow([(830, 186), (830, 250)], start=chk, end=ref)
    s.text(842, 204, "no", size=18, color="stop")
    s.arrow([(1190, 174), (1190, 250)], start=send, end=err)
    s.arrow([(830, 334), (830, 410)], start=ref, end=log)
    s.arrow([(1190, 350), (1190, 445), (980, 445)], start=err, end=log)
    s.note(40, 230, "filters apply needs the id\nof a diff already shown:\nno blind write")
    s.note(40, 330, "drafts are never sent:\nthe human sends them\nfrom Gmail")
    return s.doc()


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "docs/diagrams"
    for name, fn in (("architecture", architecture), ("guard", guard)):
        for dark, suffix in ((False, ""), (True, "-dark")):
            with open(f"{out}/{name}{suffix}.excalidraw", "w") as f:
                json.dump(fn(dark), f, indent=1)
                f.write("\n")


if __name__ == "__main__":
    main()
