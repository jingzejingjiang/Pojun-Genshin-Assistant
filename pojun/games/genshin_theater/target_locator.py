"""Optional local target crops. No inferred aim point from a text prompt."""
from functools import lru_cache
from pathlib import Path
import re

TEMPLATES = Path(__file__).resolve().parents[3] / "models" / "monsters" / "targets"


@lru_cache(maxsize=12)
def _template(path, modified):
    import cv2
    import numpy as np
    image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None or min(image.shape) < 12 or max(image.shape) > 240 or image.std() < 12:
        return None
    return image


def locate(frame, label):
    if not isinstance(label, str) or not re.fullmatch(r"[\w-]{1,40}", label):
        return {"state": "no_template"}
    path = TEMPLATES / (label + ".png")
    if not path.is_file():
        return {"state": "no_template"}
    import cv2
    import numpy as np
    template = _template(path, path.stat().st_mtime_ns)
    if template is None:
        return {"state": "invalid_template"}
    # Crops are calibrated at 540p. Exclude HUD edges and the boss strip.
    w = round(540 * frame.width / frame.height)
    image = np.asarray(frame.convert("L").resize((w, 540)))
    left = round(.08*w)
    roi = image[89:455, left:round(.86*w)]
    best = None
    for scale in (1., .86, 1.16):
        patch = cv2.resize(template, None, fx=scale, fy=scale)
        h, width = patch.shape
        if h >= roi.shape[0] or width >= roi.shape[1]:
            continue
        scores = cv2.matchTemplate(roi, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < .87 or (best and best[0] >= score):
            continue
        scores[max(0,y-h//2):y+h//2+1, max(0,x-width//2):x+width//2+1] = -1
        best = score, (left+x+width/2)/w, (89+y+h/2)/540, float(scores.max())
    if best is None:
        return {"state": "searching"}
    score, x, y, second = best
    if score-second < .06:
        return {"state":"ambiguous"}
    return dict(state="candidate", x=round(x,4), y=round(y,4), score=round(score,3))


def confirm(previous, result, stamp):
    if result.get("state") != "candidate":
        return result
    if previous and 0 < stamp-previous[0] <= 800:
        other = previous[1]
        if (other.get("state") in ("candidate", "located")
                and abs(other["x"]-result["x"]) < .04 and abs(other["y"]-result["y"]) < .06):
            return dict(result, state="located")
    return result


class TargetDiscovery:
    """Discover persistent new objects near a mechanic prompt without naming them.

    The meter worker owns these small in-memory frames. No candidate from
    discovery is ever treated as a calibrated target or an input coordinate.
    """
    def __init__(self):
        self.reference = None
        self.tracks = []
        self.last = None
        self.triggered = False

    @staticmethod
    def _alignment(background, current):
        import cv2
        import numpy as np
        before = cv2.cvtColor(background, cv2.COLOR_RGB2GRAY)
        after = cv2.cvtColor(current, cv2.COLOR_RGB2GRAY)
        points = cv2.goodFeaturesToTrack(before, 100, .02, 9)
        if points is None or len(points) < 10:
            return None
        moved, valid, errors = cv2.calcOpticalFlowPyrLK(before, after, points, None,
                                                       winSize=(15,15), maxLevel=2)
        if moved is None:
            return None
        ok = (valid.ravel() == 1) & (errors.ravel() < 17)
        if ok.sum() < 10:
            return None
        transform, inliers = cv2.estimateAffinePartial2D(points[ok], moved[ok], ransacReprojThreshold=2)
        if (transform is None or inliers.sum() < max(9, ok.sum()*.64)
                or not .86 < np.linalg.norm(transform[0,:2]) < 1.16
                or abs(transform[0,1]) > .18):
            return None
        return transform

    @staticmethod
    def _objects(current, previous, transform):
        import cv2
        import numpy as np
        height, width = current.shape[:2]
        old = cv2.warpAffine(previous, transform, (width,height))
        mask = cv2.warpAffine(np.full((height,width),255,np.uint8), transform, (width,height))
        delta = cv2.absdiff(old, current).max(axis=2)
        valid = cv2.erode(mask, np.ones((9,9),np.uint8)) > 0
        changed = (delta > 44) & valid
        # Reject cuts, washes and particle fields before fitting components.
        if valid.mean() < .75 or changed.mean() > .21:
            return []
        changed = cv2.morphologyEx(changed.astype("uint8"), cv2.MORPH_OPEN, np.ones((3,3),np.uint8))
        changed = cv2.morphologyEx(changed, cv2.MORPH_CLOSE, np.ones((5,5),np.uint8))
        count, ids, stats, centers = cv2.connectedComponentsWithStats(changed)
        candidates = []
        for i in range(1, count):
            x,y,w,h,area = map(int, stats[i])
            if (min(w,h)<7 or max(w,h)>height*.31 or not .35 < w/h < 2.4
                    or area < w*h*.38 or x*y == 0 or x+w>=width or y+h>=height):
                continue
            cx, cy = centers[i]
            # Exclude the player's silhouette and the centre prompt strips.
            if abs(cx/width-.5)<.15 and cy/height>.38:
                continue
            if abs(cx/width-.5)<.31 and (cy/height<.19 or .70<cy/height<.82):
                continue
            region = ids[y:y+h,x:x+w] == i
            color = current[y:y+h,x:x+w][region].mean(axis=0)
            candidates.append((cx,cy,area,color))
        return candidates if len(candidates)<=8 else []

    def observe(self, frame, stamp, prompted):
        import cv2
        import numpy as np
        width = round(270 * frame.width / frame.height)
        left, top = round(.08*width), 45
        from PIL import Image
        small = frame.resize((width,270), Image.Resampling.BILINEAR, reducing_gap=1.5)
        current = np.asarray(small.convert("RGB"))[top:227,left:round(.86*width)].copy()
        if (self.last is None or not 0 < stamp-self.last <= 850 or self.reference is None
                or self.reference.shape != current.shape):
            self.reference, self.last, self.tracks, self.triggered = current, stamp, [], prompted
            return {}
        self.last = stamp
        if not prompted:
            if self.triggered:
                self.tracks = []
            self.reference, self.triggered = current, False
            return {}
        self.triggered = True
        transform = self._alignment(self.reference, current)
        if transform is None:
            self.tracks = []
            return {}
        objects = self._objects(current, self.reference, transform)
        inv = cv2.invertAffineTransform(transform)
        new, stable, used = [], [], set()
        for x,y,area,color in objects:
            u,v = inv @ [x,y,1]
            matches = [(j,t) for j,t in enumerate(self.tracks) if j not in used and
                       (u-t[0])**2+(v-t[1])**2 <= max(36, area*.32)
                       and .64 < area/t[2] < 1.56 and np.max(np.abs(color-t[3])) < 34]
            start, n = stamp, 1
            if len(matches) == 1:
                idx, match = matches[0]
                used.add(idx)
                start, n = match[4], match[5]+1
            new.append((u,v,area,color,start,n))
            if n>=3 and stamp-start>=350:
                stable.append(dict(x=round(float((x+left)/width),3), y=round(float((y+top)/270),3)))
        self.tracks = new
        if not stable:
            return {}
        return dict(state="suspected", candidates=stable[:4], count=len(stable))
