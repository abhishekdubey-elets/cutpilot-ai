"""Synthetic reference videos with known editing structure, for the "Edit Like This" analyser."""

from __future__ import annotations

import subprocess
from pathlib import Path

W, H, FPS = 640, 360, 25

# Ground truth for make_style_reference()
TRUTH = {
    "duration": 14.0,
    "cuts": [2.0, 4.0, 10.5],  # hard cuts
    "jump_cuts": [6.0],  # same scene, framing punches in
    "fade_black": 9.0,  # dip to black around here
    "zoom": (6.0, 8.5),  # slow zoom-in inside the punched-in shot
}


def _caption_frames(dir_: Path, words: list[str]) -> list[Path]:
    from PIL import Image, ImageDraw, ImageFont

    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 34)
    except OSError:
        try:
            font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 34)
        except OSError:
            font = ImageFont.load_default()
    out = []
    for i, w in enumerate(words):
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        text = w.upper()
        box = d.textbbox((0, 0), text, font=font, stroke_width=3)
        x, y = (W - (box[2] - box[0])) // 2, int(H * 0.78)
        d.text(
            (x, y),
            text,
            font=font,
            fill=(255, 255, 255, 255),
            stroke_width=3,
            stroke_fill=(0, 0, 0, 255),
        )
        p = dir_ / f"cap_{i:03d}.png"
        img.save(p)
        out.append(p)
    return out


def make_style_reference(path: Path, *, captions: bool = True) -> Path:
    """14 s reference: A(0-2) | B(2-4) | S(4-6) ~jump cut + punch-in~ S'(6-9, slow zoom) ~black dip~ C(9-10.5) | D(10.5-14)."""
    work = path.parent / (path.stem + "_parts")
    work.mkdir(parents=True, exist_ok=True)

    def run(*args: str) -> None:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args], check=True
        )

    enc = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-r", str(FPS)]
    run(
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={W}x{H}:rate={FPS}:duration=2",
        *enc,
        str(work / "a.mp4"),
    )
    run(
        "-f",
        "lavfi",
        "-i",
        f"smptehdbars=size={W}x{H}:rate={FPS}:duration=2",
        *enc,
        str(work / "b.mp4"),
    )
    # "Talking shot": one detailed still with sensor noise, then the same still punched in (x1.25) at the
    # jump cut, slowly zooming to x1.5, then dipping to black.
    run(
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={W * 2}x{H * 2}:rate=1:duration=1",
        "-frames:v",
        "1",
        str(work / "still.png"),
    )
    still = ["-loop", "1", "-framerate", str(FPS), "-i", str(work / "still.png")]
    run(*still, "-t", "2", "-vf", f"scale={W}:{H},noise=alls=6:allf=t", *enc, str(work / "a2.mp4"))
    run(
        *still,
        "-t",
        "3",
        "-vf",
        f"scale={W}:{H},scale=w='2*trunc(iw*(1.25+0.1*min(t,2.5))/2)':h='2*trunc(ih*(1.25+0.1*min(t,2.5))/2)':eval=frame,"
        f"crop={W}:{H},noise=alls=6:allf=t,fade=t=out:st=2.6:d=0.4",
        *enc,
        str(work / "a3.mp4"),
    )
    run(
        "-f",
        "lavfi",
        "-i",
        f"color=c=0x2266cc:size={W}x{H}:rate={FPS}:duration=1.5",
        "-vf",
        "noise=alls=30:allf=t,fade=t=in:st=0:d=0.4",
        *enc,
        str(work / "c.mp4"),
    )
    run(
        "-f",
        "lavfi",
        "-i",
        f"cellauto=size={W}x{H}:rate={FPS}:rule=110",
        "-t",
        "3.5",
        *enc,
        str(work / "d.mp4"),
    )
    order = ["a", "b", "a2", "a3", "c", "d"]
    (work / "list.txt").write_text("".join(f"file '{work / (n + '.mp4')}'\n" for n in order))
    run("-f", "concat", "-safe", "0", "-i", str(work / "list.txt"), *enc, str(work / "base.mp4"))
    if not captions:
        run(
            "-i",
            str(work / "base.mp4"),
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=14",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        )
        return path
    words = "THIS IS HOW YOU EDIT A VIDEO FAST WITH JUMP CUTS AND BIG BOLD CAPTIONS THAT POP ON EVERY WORD YOU SAY".split()
    frames = _caption_frames(work, words)
    per = TRUTH["duration"] / len(frames)
    (work / "caps.txt").write_text(
        "ffconcat version 1.0\n"
        + "".join(f"file '{p}'\nduration {per:.3f}\n" for p in frames)
        + f"file '{frames[-1]}'\n"
    )
    run(
        "-i",
        str(work / "base.mp4"),
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(work / "caps.txt"),
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=330:duration=14",
        "-filter_complex",
        "[1:v]format=rgba,setpts=PTS-STARTPTS[c];[0:v][c]overlay=0:0:eof_action=pass[v]",
        "-map",
        "[v]",
        "-map",
        "2:a",
        *enc,
        "-c:a",
        "aac",
        "-shortest",
        str(path),
    )
    return path
