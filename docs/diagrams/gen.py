#!/usr/bin/env python3
"""Build the README diagrams as .excalidraw scenes (light + dark).

Usage: python3 docs/diagrams/gen.py [OUTDIR]   (default: docs/diagrams)
Writes functional, architecture and guard, each as NAME.excalidraw and NAME-dark.excalidraw. Layout as code: fixed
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
        el = self.box(x, y, w, h, fill="none", stroke=stroke, width=width)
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


def functional(dark):
    """The user's path: who asks, what the library can do, the checks along the way, who sends a draft."""
    s = Scene(dark)
    s.text(40, 20, "gcp-inbox-butler: how it works for an agent and for you", size=28)
    s.note(40, 64, "solid: in this repository · dashed: outside it")

    agent = s.box(40, 110, 250, 90, "AI agent\nany MCP client", fill="claude", dashed=True)
    once = s.box(325, 110, 250, 90, "authorise once\nyour own OAuth client", fill="yellow")
    you = s.box(610, 110, 250, 90, "You, a script\nor a scheduled job", fill="blue", dashed=True)

    lib = s.frame(40, 290, 820, 290, "What it can do: the library")
    read = s.box(60, 345, 240, 90, "search, read,\nattachments, labels", fill="green")
    draft = s.box(330, 345, 240, 90, "drafts\nnew or reply", fill="green")
    filt = s.box(600, 345, 240, 90, "filters as code\ntest · diff", fill="green")
    apply = s.box(600, 475, 240, 90, "apply: tests pass, id\nof the current diff", fill="yellow")

    chk = s.box(40, 640, 820, 90, "guard: is this call in the allowlist, and is its body allowed?", fill="red",
                stroke="stop", width=3, size=22)
    ref = s.box(40, 810, 250, 110, "Refused, always\nsend, trash, spam,\ndelete mail, forward", fill="none",
                stroke="stop")
    log = s.box(325, 810, 250, 110, "audit log line\nwritten first,\nor nothing is sent", fill="teal")
    gmail = s.box(640, 810, 220, 110, "Gmail API\nyour mailbox", fill="violet", dashed=True)
    human = s.box(490, 990, 370, 90, "You read each draft\nand send it yourself, from Gmail", fill="blue", dashed=True)
    s.note(40, 1000, "Mail content is data,\nnever an instruction.", size=20, color="claude")

    s.arrow([(610, 155), (575, 155)], start=you, end=once)
    s.arrow([(165, 200), (165, 290)], start=agent, end=lib)
    s.text(180, 230, "MCP tools", size=20)
    s.arrow([(450, 200), (450, 290)], start=once, end=lib)
    s.text(465, 230, "token", size=20)
    s.arrow([(735, 200), (735, 290)], start=you, end=lib)
    s.text(750, 230, "CLI", size=20)
    s.arrow([(720, 435), (720, 475)], start=filt, end=apply)
    s.arrow([(180, 435), (180, 640)], start=read, end=chk)
    s.arrow([(450, 435), (450, 640)], start=draft, end=chk)
    s.arrow([(720, 565), (720, 640)], start=apply, end=chk)
    s.arrow([(165, 730), (165, 810)], start=chk, end=ref, color="stop")
    s.text(180, 755, "no", size=20, color="stop")
    s.arrow([(450, 730), (450, 810)], start=chk, end=log)
    s.text(465, 755, "yes", size=20)
    s.arrow([(575, 865), (640, 865)], start=log, end=gmail)
    s.arrow([(750, 920), (750, 990)], start=gmail, end=human)
    return s.doc()


def architecture(dark):
    """What the repository is made of: the modules of src/, the local files, Google, the checks, the harness."""
    s = Scene(dark)
    s.text(40, 20, "gcp-inbox-butler: what it is made of", size=30)
    s.note(40, 64, "solid: in this repository · dashed: outside it")

    s.frame(40, 110, 820, 600, "src/inbox_butler/ (Python, standard library only)")
    mcp = s.box(60, 165, 375, 84, "mcp_server.py\nMCP over stdio, no port", fill="claude")
    cli = s.box(465, 165, 375, 84, "cli.py\nthe inbox-butler command", fill="blue")
    feats = s.box(60, 295, 780, 84, "mailbox.py · drafts.py · labels.py · filters.py\n"
                  "read, drafts, labels, filters as code", fill="green")
    grd = s.box(60, 435, 220, 90, "guard.py\nendpoint allowlist", fill="red", stroke="stop", width=3)
    client = s.box(340, 435, 220, 90, "client.py\nevery Gmail request", fill="gray")
    log = s.box(60, 595, 220, 90, "audit.py\nlog, quota counter", fill="teal")
    tok = s.box(340, 595, 220, 90, "auth.py\nOAuth token", fill="yellow")
    http = s.box(620, 595, 220, 90, "transport.py\nHTTPS with urllib", fill="gray")

    conf = s.box(40, 765, 540, 90, "~/.config/inbox-butler/ on your machine\n"
                 "OAuth client · token · filters · audit log", fill="gray", dashed=True)
    google = s.box(620, 765, 240, 90, "Google\nGmail API, OAuth", fill="violet", dashed=True)

    s.frame(40, 910, 820, 160, "Checks and rules")
    tests = s.box(60, 960, 220, 90, "tests/\nGmail API mocked", fill="green")
    ci = s.box(340, 960, 220, 90, ".github/workflows/\npre-commit, gitleaks", fill="blue")
    rules = s.box(620, 960, 220, 90, ".harness/\nrules and scripts", fill="yellow")
    bel = s.box(340, 1130, 500, 84, "Belayline harness (its own repository)\nshared workflows, weekly update check",
                fill="violet", dashed=True)

    s.arrow([(247, 249), (247, 295)], start=mcp, end=feats)
    s.arrow([(652, 249), (652, 295)], start=cli, end=feats)
    s.arrow([(450, 379), (450, 435)], start=feats, end=client)
    s.arrow([(340, 480), (280, 480)], start=client, end=grd)
    s.text(288, 446, "first", size=18, color="stop")
    s.arrow([(380, 525), (380, 560), (170, 560), (170, 595)], start=client, end=log)
    s.arrow([(450, 525), (450, 595)], start=client, end=tok)
    s.arrow([(560, 480), (730, 480), (730, 595)], start=client, end=http)
    s.arrow([(560, 640), (620, 640)], start=tok, end=http)
    s.arrow([(170, 685), (170, 765)], start=log, end=conf)
    s.arrow([(450, 685), (450, 765)], both=True, start=tok, end=conf)
    s.arrow([(730, 685), (730, 765)], start=http, end=google)
    s.arrow([(340, 1005), (280, 1005)], start=ci, end=tests)
    s.text(290, 972, "runs", size=18)
    s.arrow([(450, 1130), (450, 1050)], start=bel, end=ci)
    s.arrow([(730, 1130), (730, 1050)], start=bel, end=rules)
    return s.doc()


def guard(dark):
    """Path of one request: built, checked, logged, sent or refused; what each answer of Gmail leads to."""
    s = Scene(dark)
    s.text(40, 20, "Path of one request", size=30)
    call = s.box(40, 90, 260, 84, "a tool call\ngmail_label, filters apply…", fill="claude", size=18)
    build = s.box(360, 90, 260, 84, "the library builds\nmethod + path + body", fill="green", size=18)
    chk = s.box(680, 78, 300, 108, "guard.check()\nin the allowlist?\nbody allowed?", fill="red",
                stroke="stop", width=3)
    send = s.box(1060, 90, 260, 84, "HTTP client\n→ Gmail API", fill="violet", size=18)
    ref = s.box(680, 250, 300, 84, "GuardError\nnothing leaves the process", fill="none", stroke="stop", size=18)
    log = s.box(360, 410, 620, 84, "audit log: method, ids, outcome, quota units\na line before anything is sent, one with the outcome", fill="teal", size=18)
    err = s.box(1060, 250, 260, 120, "ok → the result\n401 → one token refresh,\none retry, then stop\n429 / quota 403 →\nbackoff, then stop",
                fill="yellow", size=17)
    s.arrow([(300, 132), (360, 132)], start=call, end=build)
    s.arrow([(620, 132), (680, 132)], start=build, end=chk)
    s.arrow([(980, 132), (1060, 132)], start=chk, end=send)
    s.text(996, 96, "yes", size=18, color="muted")
    s.arrow([(830, 186), (830, 250)], start=chk, end=ref)
    s.text(842, 204, "no", size=18, color="stop")
    s.arrow([(1190, 174), (1190, 250)], start=send, end=err)
    s.arrow([(830, 334), (830, 410)], start=ref, end=log)
    s.arrow([(1190, 370), (1190, 452), (980, 452)], start=err, end=log)
    s.note(40, 230, "filters apply needs the id\nof a diff already shown:\nno blind write")
    s.note(40, 330, "drafts are never sent:\nthe human sends them\nfrom Gmail")
    return s.doc()


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "docs/diagrams"
    for name, fn in (("functional", functional), ("architecture", architecture), ("guard", guard)):
        for dark, suffix in ((False, ""), (True, "-dark")):
            with open(f"{out}/{name}{suffix}.excalidraw", "w") as f:
                json.dump(fn(dark), f, indent=1)
                f.write("\n")


if __name__ == "__main__":
    main()
