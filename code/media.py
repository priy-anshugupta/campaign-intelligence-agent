"""Decode local assets. The model gets only frames within the delivery's played intervals."""

import base64
import hashlib
import re
from functools import lru_cache

import cv2
from sources import DATA

cv2.setNumThreads(1)


def needs_pixels(packet):
    q = packet["request"]["question"]
    return any(b["video_segment_metrics"] for b in packet["rows"]) or bool(
        re.search(
            r"creative|opening|framing|image|artwork|asset|footage|timestamp|placement review|"
            r"overlay|video|still\b|peer|render|caption|placement handoff|booth|product card|"
            r"angle|appearance|actual clip|crop|visible|storefront|placement approval|incentive",
            q,
            re.IGNORECASE,
        )
    )


def windows(b):
    return [
        (x["segment_start_ms"], x["segment_end_ms"]) for x in b["video_segment_metrics"]
    ]


@lru_cache(maxsize=96)
def decode(path, intervals, top_pct=None):
    src = (DATA / path).resolve()
    if not src.is_relative_to((DATA / "media").resolve()) or not src.is_file():
        raise ValueError("Unsafe media path")
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    images = []

    def append(frame, requested=None, actual=None):
        h, w = frame.shape[:2]
        scale = min(1, 640 / max(h, w))
        frame = cv2.resize(
            frame, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA
        )
        ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 86])
        if not ok:
            raise OSError("JPEG encoding failed")
        images.append(
            (
                {
                    "path": path,
                    "sha256": sha,
                    "frame_sha256": hashlib.sha256(jpeg).hexdigest(),
                    "requested_ms": requested,
                    "time_ms": actual,
                    "width": w,
                    "height": h,
                },
                base64.b64encode(jpeg).decode(),
            )
        )

    if src.suffix.lower() == ".jpg":
        still = cv2.imread(str(src))
        if top_pct is not None:
            if not 0 < top_pct <= 100:
                raise ValueError("Invalid signed render height")
            still = still[: still.shape[0] * top_pct // 100]
        append(still)
    else:
        video = cv2.VideoCapture(str(src))
        try:
            fps = video.get(cv2.CAP_PROP_FPS)
            if not fps:
                raise OSError("No video timeline")
            duration = video.get(cv2.CAP_PROP_FRAME_COUNT) * 1000 / fps
            for left, right in intervals or ((0, int(duration)),):
                if not 0 <= left < right <= duration + 1000 / fps:
                    raise ValueError(
                        f"Invalid window {path} {left}..{right} duration {duration}"
                    )
                fractions = (0.2, 0.65) if intervals else (0.04, 0.22, 0.45, 0.7, 0.94)
                for f in fractions:
                    target = round(left + (right - left) * f)
                    video.set(cv2.CAP_PROP_POS_MSEC, target)
                    ok, frame = video.read()
                    pts = round(video.get(cv2.CAP_PROP_POS_MSEC), 3)
                    if not ok or not left <= pts < right:
                        raise OSError(f"Frame outside range {path} {target} {pts}")
                    append(frame, target, pts)
        finally:
            video.release()
    return images


def signed_crop(packet, b):
    """Only an active render instruction can authorize a changed asset."""
    reason = (b["limit"] or {}).get("reason", "")
    question = packet["request"]["question"]
    if re.search("must run in full|no crop", reason, re.IGNORECASE):
        return None
    for terms in (reason, question):
        match = re.search(
            r"(?:only cleared render|signed placement crop)[^.]*?top (\d+)% of (?:its height|the image)",
            terms,
            re.IGNORECASE,
        )
        if match:
            return int(match[1])
    return None


def inspect(packet, selected):
    rows = packet["rows"]
    by_id = {b["delivery"]["delivery_id"]: b for b in rows}
    ids = set(selected)
    if not ids <= by_id.keys():
        raise ValueError("Requested unknown delivery")
    if needs_pixels(packet):
        ids.update(
            d
            for d, b in by_id.items()
            if b["scope"]["eligible"] or b["reference"] or b["ab_tests"]
        )
    frames, content = [], []
    seen = set()
    for key in sorted(ids):
        b = by_id[key]
        for path in b["ad"]["media_path"].splitlines():
            ranges = tuple(windows(b)) if path.endswith(".mp4") else ()
            signed = signed_crop(packet, b)
            views = [(meta, data, "historical") for meta, data in decode(path, ranges)]
            if signed and path.lower().endswith(".jpg"):
                pct = signed
                views += [
                    (meta, data, f"future signed top {pct}%")
                    for meta, data in decode(path, ranges, pct)
                ]
            for meta, data, purpose in views:
                marker = meta["frame_sha256"]
                entry = dict(
                    meta,
                    purpose=purpose,
                    delivery_id=key,
                    ad_id=b["ad"]["ad_id"],
                    intervals=ranges,
                )
                frames.append(entry)
                if marker in seen:
                    continue
                seen.add(marker)
                content.extend(
                    [
                        {
                            "type": "input_text",
                            "text": f"{path} | {purpose} | {meta['time_ms']} ms | frame {marker[:12]}",
                        },
                        {
                            "type": "input_image",
                            "image_url": "data:image/jpeg;base64," + data,
                        },
                    ]
                )
    return frames, content
