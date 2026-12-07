"""Clip engine: download -> transcribe -> pick moments (Claude) -> render 9:16 clips with captions."""
import json, os, re, subprocess
from pathlib import Path

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")
WINDOW = 1200            # seconds of transcript per Claude call (= 1 credit of source video)
MIN_LEN, MAX_LEN = 15, 75
_whisper = None


def sh(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"{cmd[0]} failed: {r.stderr[-800:]}")
    return r.stdout


def download(url, workdir):
    out = str(workdir / "source.%(ext)s")
    try:
        sh(["yt-dlp", "--no-playlist", "--match-filter", "duration<=7200",
            "-f", "bv*[height<=1080]+ba/b[height<=1080]", "--merge-output-format", "mp4",
            "-o", out, url])
    except RuntimeError as e:
        if "confirm" in str(e) and "bot" in str(e):
            raise RuntimeError("YouTube blocked the download from our server. "
                               "Please upload the video file instead.")
        raise
    p = workdir / "source.mp4"
    if not p.exists():
        raise RuntimeError("Download produced no file. The video may be private or longer than 2 hours.")
    return p


def load_audio(path):
    """Decode audio with FFmpeg to 16 kHz mono float32 (avoids version issues in Whisper's own decoder)."""
    import numpy as np
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1",
                        "-ar", "16000", "-f", "f32le", "-"], capture_output=True)
    if r.returncode or not r.stdout:
        raise RuntimeError("Could not read audio from this video: " + r.stderr.decode(errors="ignore")[-300:])
    return np.frombuffer(r.stdout, dtype=np.float32)


def transcribe(path):
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        _whisper = WhisperModel(WHISPER_MODEL, device="auto", compute_type="auto")
    segs, _ = _whisper.transcribe(load_audio(path), word_timestamps=True, vad_filter=True)
    segments, words = [], []
    for s in segs:
        segments.append({"s": s.start, "e": s.end, "text": s.text.strip()})
        for w in s.words or []:
            words.append({"w": w.word.strip(), "s": w.start, "e": w.end})
    return segments, words


def build_prompt(n, lo, hi, transcript):
    return (
        "You pick the best moments from a video transcript for TikTok, Reels and YouTube Shorts.\n"
        f"Choose up to {n} non-overlapping moments between {lo:.0f}s and {hi:.0f}s.\n"
        f"Each moment must run {MIN_LEN} to {MAX_LEN} seconds (ideal 25 to 55), start at the beginning "
        "of a sentence, end at the end of one, and make sense without the rest of the video.\n"
        "Favor a strong opening line, a surprising claim, emotion, a story with payoff, or practical advice.\n"
        "Return ONLY a JSON array, no other text. Each item: "
        '{"start": seconds, "end": seconds, "score": 0-100, "hook": "title under 8 words", "reason": "short"}.\n\n'
        "Transcript lines look like [start-end] text:\n" + transcript
    )


def parse_json(text):
    a, b = text.find("["), text.rfind("]")
    if a < 0 or b < a:
        return []
    try:
        data = json.loads(text[a:b + 1])
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


def valid(m, lo, hi):
    try:
        s, e = float(m["start"]), float(m["end"])
    except (KeyError, TypeError, ValueError):
        return None
    s, e = max(s, lo), min(e, hi)
    if not MIN_LEN <= e - s <= MAX_LEN:
        return None
    try:
        score = int(m.get("score", 0))
    except (TypeError, ValueError):
        score = 0
    return {"start": s, "end": e, "score": score,
            "hook": str(m.get("hook", ""))[:80], "reason": str(m.get("reason", ""))[:200]}


def select(found, n):
    """Best-scoring clips first, dropping any that overlap one already chosen."""
    chosen = []
    for m in sorted(found, key=lambda x: -x["score"]):
        if all(m["end"] <= c["start"] or m["start"] >= c["end"] for c in chosen):
            chosen.append(m)
        if len(chosen) == n:
            break
    return chosen


def pick_moments(segments, per_window=3):
    import anthropic
    client = anthropic.Anthropic()          # reads ANTHROPIC_API_KEY
    end = segments[-1]["e"] if segments else 0
    found, lo = [], 0
    while lo < end:
        hi = lo + WINDOW
        lines = [f"[{s['s']:.1f}-{s['e']:.1f}] {s['text']}" for s in segments if lo <= s["s"] < hi]
        if lines:
            msg = client.messages.create(
                model=CLAUDE_MODEL, max_tokens=1500,
                messages=[{"role": "user", "content": build_prompt(per_window, lo, min(hi, end), "\n".join(lines))}])
            text = "".join(b.text for b in msg.content if b.type == "text")
            for m in parse_json(text):
                v = valid(m, lo, end)
                if v:
                    found.append(v)
        lo = hi
    return found


def ts(t):
    t = max(t, 0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def clean(t):
    return re.sub(r"[{}\\\r\n]", " ", t).strip()


ASS_HEAD = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Cap,Arial,84,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,420,1
Style: Hook,Arial,64,&H00FFFFFF,&H000000FF,&H004F5AFF,&H00000000,-1,0,0,0,100,100,0,0,3,10,0,8,70,70,180,1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""


def make_ass(words, start, end, hook, path):
    ws = [w for w in words if w["w"] and w["e"] > start and w["s"] < end]
    lines = []
    if hook:
        lines.append(f"Dialogue: 0,{ts(0)},{ts(min(3, end - start))},Hook,,0,0,0,,{clean(hook)}")
    for i in range(0, len(ws), 3):
        g = ws[i:i + 3]
        a, b = g[0]["s"] - start, g[-1]["e"] - start
        text = clean(" ".join(x["w"] for x in g)).upper()
        lines.append(f"Dialogue: 0,{ts(a)},{ts(b)},Cap,,0,0,0,,{text}")
    Path(path).write_text(ASS_HEAD + "\n".join(lines) + "\n", encoding="utf-8")


def render(src, start, end, ass, out):
    a = str(ass).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    vf = ("crop='min(iw,ih*9/16)':ih,scale=1080:1920:force_original_aspect_ratio=increase,"
          f"crop=1080:1920,setsar=1,ass='{a}'")
    sh(["ffmpeg", "-y", "-ss", f"{start:.2f}", "-i", str(src), "-t", f"{end - start:.2f}",
        "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)])


def process(url, workdir, n=4, on_step=lambda s: None, local_file=None):
    workdir.mkdir(parents=True, exist_ok=True)
    if local_file:
        src = Path(local_file)
    else:
        on_step("Downloading video")
        src = download(url, workdir)
    on_step("Transcribing audio")
    segments, words = transcribe(src)
    if not segments:
        raise RuntimeError("No speech was found in this video.")
    on_step("Finding the best moments")
    moments = select(pick_moments(segments), n)
    if not moments:
        raise RuntimeError("No clip-worthy moments were found.")
    clips = []
    for i, m in enumerate(moments, 1):
        on_step(f"Rendering clip {i} of {len(moments)}")
        ass, mp4 = workdir / f"clip_{i}.ass", workdir / f"clip_{i}.mp4"
        make_ass(words, m["start"], m["end"], m["hook"], ass)
        render(src, m["start"], m["end"], ass, mp4)
        clips.append({**m, "file": mp4.name})
    src.unlink(missing_ok=True)
    return clips
