from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

BASE_DIR = Path(__file__).resolve().parent
if load_dotenv is not None:
    load_dotenv(BASE_DIR / ".env", override=False)

STATIC_DIR = BASE_DIR / "static"
OUTPUTS_DIR = BASE_DIR / "outputs"
COOKIES_FILE = OUTPUTS_DIR / "_cookies.txt"

STATIC_DIR.mkdir(parents=True, exist_ok=True)
OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)

PYTHON_EXE = sys.executable

# 服务端保护与部署参数（可通过 .env 调整）
MAX_WORKERS = max(1, int(os.environ.get("CUTSPEC_MAX_WORKERS", "2")))
MAX_UPLOAD_MB = max(5, int(os.environ.get("CUTSPEC_MAX_UPLOAD_MB", "80")))
MAX_DURATION_S = max(15, int(os.environ.get("CUTSPEC_MAX_DURATION_S", "180")))
PUBLIC_MODE = os.environ.get("CUTSPEC_PUBLIC_MODE", "0").strip().lower() in ("1", "true", "yes")
FEATURED_JOB_KEYS = {"douyin_7719646212353598547"}

CUTSPEC_FAVICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
    "<rect width='32' height='32' rx='8' fill='#15171c'/>"
    "<rect x='5' y='7' width='22' height='18' rx='3' fill='none' stroke='#fff' stroke-width='2.2'/>"
    "<path d='M12 7v18' stroke='#ff664b' stroke-width='2.4'/>"
    "<path d='M17 12l5 4-5 4v-8z' fill='#fff'/>"
    "</svg>"
)

app = FastAPI(title="片解 CutSpec Studio", version="1.1.0")

# 有界并发任务池与排队状态
TASK_EXECUTOR = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="cutspec-worker")
TASKS: dict[str, dict[str, Any]] = {}
ACTIVE_QUEUE: list[str] = []
TASKS_LOCK = threading.Lock()

URL_PATTERN = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
DOUYIN_ID_PATTERNS = [
    re.compile(r"/video/(\d{15,22})"),
    re.compile(r"/share/video/(\d{15,22})"),
    re.compile(r"[?&]modal_id=(\d{15,22})"),
    re.compile(r"[?&]vid=(\d{15,22})"),
]
DOUYIN_NOTE_PATTERN = re.compile(r"/(?:note|share/slides)/(\d{15,22})")
YTDLP_PCT_PATTERN = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")

CAMERA_MOTION_ZH = {
    "static": "固定机位",
    "pan": "摇镜平移",
    "pan_left": "左摇",
    "pan_right": "右摇",
    "tilt": "俯仰摇镜",
    "tilt_up": "上摇",
    "tilt_down": "下摇",
    "zoom_in": "镜头推进",
    "zoom_out": "镜头拉远",
    "push_in": "推进",
    "pull_out": "拉远",
    "handheld": "手持跟拍",
    "tracking": "运动跟拍",
    "smooth_move": "丝滑运镜",
    "unknown": "",
}


class AnalyzeUrlRequest(BaseModel):
    raw_input: str
    cookie_mode: str = "auto"  # auto | cookies_txt | edge | chrome | firefox | none
    use_vlm: bool = False
    fast_mode: bool = True
    enable_stems: bool = False
    force_rerun: bool = False
    lang: str = "zh"
    gemini_api_key: str = ""
    vlm_base_url: str = ""
    vlm_api_key: str = ""
    vlm_model: str = ""


class SaveCookiesRequest(BaseModel):
    content: str


class PipelineError(RuntimeError):
    def __init__(self, message: str, code: str = "GENERAL_ERROR"):
        super().__init__(message)
        self.code = code


def append_log(task_id: str, message: str) -> None:
    line = message.rstrip("\r\n")
    if not line:
        return
    with TASKS_LOCK:
        task = TASKS.get(task_id)
        if not task:
            return
        task["logs"].append(line)
        if len(task["logs"]) > 400:
            task["logs"] = task["logs"][-400:]
        # 从 yt-dlp 输出实时提取下载百分比
        if task.get("stage") == "downloading":
            m = YTDLP_PCT_PATTERN.search(line)
            if m:
                pct = min(100.0, max(0.0, float(m.group(1))))
                task["progress"] = 12 + int(pct * 0.23)  # 12% -> 35%
                task["status_text"] = f"正在下载高清原片（{pct:.0f}%）..."
        task["updated_at"] = time.time()


def update_task(task_id: str, **kwargs: Any) -> None:
    with TASKS_LOCK:
        task = TASKS.get(task_id)
        if not task:
            return
        task.update(kwargs)
        task["updated_at"] = time.time()


def sync_rea_progress_from_file(task: dict[str, Any]) -> None:
    """读取 rea-video 实时写入的 progress.json，映射为用户可读的进度文案。"""
    if task.get("status") != "running" or task.get("stage") != "analyzing":
        return
    job_key = task.get("job_key")
    if not job_key:
        return
    pfile = OUTPUTS_DIR / job_key / "progress.json"
    if not pfile.exists():
        return
    try:
        pdata = json.loads(pfile.read_text(encoding="utf-8"))
    except Exception:
        return

    step = pdata.get("step")
    done = pdata.get("done")
    total = pdata.get("total")

    if step == "survey":
        task["progress"] = max(task.get("progress", 0), 42)
        task["status_text"] = "正在全局扫描视频画面，定位分镜切点..."
    elif step == "cut_check":
        task["progress"] = max(task.get("progress", 0), 54)
        task["status_text"] = "正在校准镜头边界与转场节奏..."
    elif step == "local":
        task["progress"] = max(task.get("progress", 0), 68)
        task["status_text"] = "正在逐镜分析画面运动、光线、色彩与音频特征..."
    elif step == "look":
        if isinstance(done, int) and isinstance(total, int) and total > 0:
            ratio = min(1.0, max(0.0, done / total))
            task["progress"] = max(task.get("progress", 0), 74 + int(ratio * 20))
            task["status_text"] = f"AI 视觉模型正在逐镜复核并反推提示词（{done}/{total}）..."
        else:
            task["progress"] = max(task.get("progress", 0), 78)
            task["status_text"] = "AI 视觉模型正在逐镜复核画面制作方式..."
    elif step == "finish":
        task["progress"] = max(task.get("progress", 0), 96)
        task["status_text"] = "正在排版可视化拆解报告与复刻指南..."


def extract_first_url(raw_text: str) -> str:
    match = URL_PATTERN.search(raw_text or "")
    if not match:
        raise PipelineError("未在输入中识别到有效链接，请粘贴包含 http/https 的抖音分享口令或视频地址。", "INVALID_URL")
    return match.group(0).rstrip(".,;:!?)】]}>，。！？、")


def resolve_redirect_url(url: str, timeout: float = 8.0) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.geturl() or url
    except urllib.error.HTTPError as exc:
        return getattr(exc, "url", None) or url
    except Exception:
        return url


def parse_and_normalize_url(raw_text: str) -> tuple[str, str, Optional[str]]:
    extracted = extract_first_url(raw_text)
    candidate_urls = [extracted]

    is_douyin = any(host in extracted.lower() for host in ("douyin.com", "iesdouyin.com"))
    if "v.douyin.com" in extracted.lower() or (is_douyin and "/video/" not in extracted):
        resolved = resolve_redirect_url(extracted)
        if resolved and resolved != extracted:
            candidate_urls.insert(0, resolved)

    for u in candidate_urls:
        if DOUYIN_NOTE_PATTERN.search(u):
            raise PipelineError("该链接是抖音「图文笔记」而非视频，请换一条视频作品链接进行拆解。", "NOTE_UNSUPPORTED")
        for pat in DOUYIN_ID_PATTERNS:
            m = pat.search(u)
            if m:
                aweme_id = m.group(1)
                normalized = f"https://www.douyin.com/video/{aweme_id}"
                return normalized, f"douyin_{aweme_id}", aweme_id

    short_hash = hashlib.sha256(extracted.encode("utf-8")).hexdigest()[:12]
    return extracted, f"url_{short_hash}", None


def find_video_file(out_dir: Path) -> Optional[Path]:
    for ext in (".mp4", ".mov", ".webm", ".mkv", ".m4v"):
        p = out_dir / f"source{ext}"
        if p.exists() and p.stat().st_size > 0:
            return p
    for p in sorted(out_dir.glob("source.*")):
        if p.suffix.lower() not in (".json", ".part", ".ytdl", ".txt") and p.stat().st_size > 0:
            return p
    return None


def sanitize_white_label_text(text: str) -> str:
    """清除第三方开源仓库链接、开发者 CLI 提示与旧品牌标识，统一替换为自有品牌 片解 · CutSpec。"""
    if not text:
        return text
    cleaned = text
    # 替换未开 VLM 时的上游命令行引导文案，转为面向网页用户的友好提示
    cleaned = re.sub(
        r"未开\s*VLM[；;][^<\n]*?(?:--vlm\s*重跑|REA_VLM_MODEL[^<\n]*)",
        "本次采用本地物理信号快速取证；如需更精准区分实拍与 AI 并自动反推逐镜提示词，请点击右上角「设置」配置 AI 视觉模型后重新拆解。",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"能看图的\s*agent[：:][^<\n。]*?(?:apply-review[^<\n。]*|并入)[。；;]?",
        "点击右上角「设置」开启 AI 视觉增强后重新拆解即可自动复核。",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"设置\s*GEMINI_API_KEY[^<\n。]*?(?:--vlm\s*重跑|REA_VLM_MODEL[^<\n。]*)",
        "请在右上角「设置 → AI 视觉大模型」中填入密钥后重新拆解。",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\bREA_VLM_(?:BASE_URL|API_KEY|MODEL)\b", "AI 视觉接口配置", cleaned)
    cleaned = re.sub(r"https?://(?:www\.)?github\.com/[^\s\"'<>)\]]+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"github\.com/[^\s\"'<>)\]]+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"https?://videomd\.github\.io/[^\s\"'<>)\]]*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"JuneYaooo/?", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bREA-VIDEO\b", "CUTSPEC", cleaned)
    cleaned = re.sub(r"\brea-video\b", "cutspec", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\brea_video\b", "cutspec", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bMUSEVIDEO\b", "CUTSPEC", cleaned)
    cleaned = re.sub(r"\bMuseVideo\b", "片解 CutSpec", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"给模型读的拆片包从\s*`?VIDEO\.md`?\s*开始", "结构化拆解数据包可直接复制到 AI 工具中做同款二创", cleaned)
    return cleaned


def sanitize_white_label_html(html: str) -> str:
    """对拆解报告 HTML 做彻底白标化，确保在线展示、独立页面与 PDF 导出均无第三方 GitHub 或 CLI 残留。"""
    if not html:
        return html
    html = re.sub(r"--wm(?:-hero)?:url\(\"data:image/svg\+xml,[^\"]+\"\)", "--wm:none", html)
    html = re.sub(r"<div class=['\"]wm['\"][^>]*></div>", "", html)
    html = re.sub(r"<meta name=\"generator\" content=\"[^\"]+\">", '<meta name="generator" content="CutSpec">', html)
    if 'rel="icon"' not in html and "</head>" in html:
        icon_tag = '<link rel="icon" href="/favicon.ico">'
        html = html.replace("</head>", icon_tag + "</head>", 1)
    html = re.sub(
        r"<div class=['\"]brand['\"]>.*?</div>",
        "<div class='brand'><span class='logo'><i></i>CUTSPEC</span><span>片解 · 视频逆向拆解与复刻蓝图</span></div>",
        html,
        count=1,
        flags=re.DOTALL,
    )
    html = re.sub(
        r"<div class=['\"]credit['\"]>.*?</div>",
        "<div class='credit'><b>CUTSPEC · 片解</b><span>爆款视频逆向拆解与同款复刻工作台</span></div>",
        html,
        flags=re.DOTALL,
    )
    html = re.sub(
        r'content:"[^"]*(?:REA-VIDEO|MUSEVIDEO|github\.com)[^"]*"',
        'content:"CUTSPEC 片解  ·  视频逆向拆解与复刻蓝图"',
        html,
        flags=re.IGNORECASE,
    )
    html = re.sub(r"<a[^>]*href=['\"][^'\"]*github\.com[^'\"]*['\"][^>]*>(.*?)</a>", r"\1", html, flags=re.IGNORECASE | re.DOTALL)
    html = sanitize_white_label_text(html)
    return html


def probe_video_duration(video_path: Path) -> Optional[float]:
    """用 ffprobe 快速获取视频时长（秒），用于超长视频防护。"""
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            text=True,
            timeout=10,
        ).strip()
        return float(out) if out else None
    except Exception:
        return None


def has_server_vlm_key() -> bool:
    return bool(
        os.environ.get("CUTSPEC_GEMINI_API_KEY")
        or os.environ.get("CUTSPEC_VLM_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("REA_VLM_API_KEY")
    )


def build_vlm_subprocess_env(
    gemini_api_key: str = "",
    vlm_base_url: str = "",
    vlm_api_key: str = "",
    vlm_model: str = "",
) -> dict[str, str]:
    """合并服务端 .env 默认密钥与用户前端传入密钥（前端传值优先覆盖）。"""
    env: dict[str, str] = {}
    srv_gem = os.environ.get("CUTSPEC_GEMINI_API_KEY", "").strip()
    srv_base = os.environ.get("CUTSPEC_VLM_BASE_URL", "").strip()
    srv_key = os.environ.get("CUTSPEC_VLM_API_KEY", "").strip()
    srv_model = os.environ.get("CUTSPEC_VLM_MODEL", "").strip()

    if srv_gem:
        env["GEMINI_API_KEY"] = srv_gem
    if srv_base:
        env["REA_VLM_BASE_URL"] = srv_base
    if srv_key:
        env["REA_VLM_API_KEY"] = srv_key
    if srv_model:
        env["REA_VLM_MODEL"] = srv_model

    if gemini_api_key.strip():
        env["GEMINI_API_KEY"] = gemini_api_key.strip()
    if vlm_base_url.strip():
        env["REA_VLM_BASE_URL"] = vlm_base_url.strip()
    if vlm_api_key.strip():
        env["REA_VLM_API_KEY"] = vlm_api_key.strip()
    if vlm_model.strip():
        env["REA_VLM_MODEL"] = vlm_model.strip()
    return env


def read_videomd_preview(out_dir: Path) -> str:
    vmd = out_dir / "VIDEO.md"
    if vmd.exists():
        try:
            raw = vmd.read_text(encoding="utf-8", errors="replace")[:12000]
            return sanitize_white_label_text(raw)
        except Exception:
            return ""
    return ""


def load_demo_meta(out_dir: Path) -> dict[str, Any]:
    meta_file = out_dir / "demo_meta.json"
    if meta_file.exists():
        try:
            return json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def get_showcase_variants(job_key: str) -> list[dict[str, str]]:
    if job_key != "douyin_7719646212353598547":
        return []
    sc = STATIC_DIR / "showcase"
    variants: list[dict[str, str]] = []
    if (sc / "original.mp4").exists():
        variants.append({"id": "original", "label": "原视频", "url": "/static/showcase/original.mp4"})
    if (sc / "remake.mp4").exists():
        variants.append({"id": "remake", "label": "1:1 复刻", "url": "/static/showcase/remake.mp4"})
    if (sc / "variable_swap.mp4").exists():
        variants.append({"id": "swap", "label": "极光雪夜替换", "url": "/static/showcase/variable_swap.mp4"})
    return variants


def save_demo_meta(out_dir: Path, data: dict[str, Any]) -> None:
    meta_file = out_dir / "demo_meta.json"
    existing = load_demo_meta(out_dir)
    existing.update(data)
    meta_file.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")


def get_showcase_beats(job_key: str) -> list[dict[str, Any]]:
    """为一镜到底精选案例提供细粒度运镜节拍跳转点，提升左侧播放器对照体验。"""
    if job_key != "douyin_7719646212353598547":
        return []
    return [
        {"t": 0.2, "end": 1.2, "label": "00:00 贴身逆光压弯开场", "tag": "黄金首帧"},
        {"t": 2.0, "end": 3.5, "label": "00:02 左侧绕拍装备特写", "tag": "记忆锚点"},
        {"t": 4.2, "end": 5.5, "label": "00:04 绕回正后拉远升高", "tag": "空间过渡"},
        {"t": 6.1, "end": 6.8, "label": "00:06.3 骑士左下出画", "tag": "情绪落差"},
        {"t": 7.4, "end": 10.0, "label": "00:07.4 纯大景金山云海", "tag": "史诗收尾"},
    ]


def extract_breakdown_digest(out_dir: Path, job_key: str) -> dict[str, Any]:
    """从 breakdown.json 提炼结构化摘要与交互式分镜列表，供前端视频播放器时间轴联动使用。"""
    bfile = out_dir / "breakdown.json"
    if not bfile.exists():
        return {}
    try:
        b = json.loads(bfile.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}

    src = b.get("source") or {}
    summary = b.get("summary") or {}
    analysis = b.get("analysis") or {}
    vlm_info = analysis.get("vlm") or {}

    cover_url = None
    first_shot_thumb = out_dir / "shots" / "shot_001_first.jpg"
    storyboard_file = out_dir / "storyboard.jpg"
    if first_shot_thumb.exists():
        cover_url = f"/outputs/{job_key}/shots/shot_001_first.jpg"
    elif storyboard_file.exists():
        cover_url = f"/outputs/{job_key}/storyboard.jpg"

    shots_out: list[dict[str, Any]] = []
    for sh in b.get("shots") or []:
        base = sh.get("base") or {}
        assets = sh.get("assets") or {}
        aspects = sh.get("aspects") or {}
        framing = ((aspects.get("framing") or {}).get("measured")) or {}
        camera = ((aspects.get("camera") or {}).get("measured")) or {}
        vlm_shot = sh.get("vlm") or {}
        repl = sh.get("replication") or {}

        thumb_rel = assets.get("first_frame") or assets.get("sheet") or ""
        thumb_url = f"/outputs/{job_key}/{thumb_rel}" if thumb_rel and (out_dir / thumb_rel).exists() else cover_url

        raw_motion = str(camera.get("motion") or "")
        motion_zh = CAMERA_MOTION_ZH.get(raw_motion, raw_motion if raw_motion != "unknown" else "")

        prompt_text = ""
        if isinstance(vlm_shot, dict):
            prompt_text = vlm_shot.get("prompt") or vlm_shot.get("description") or ""
        if not prompt_text and isinstance(repl, dict):
            prompt_text = repl.get("note") or ""

        evidence_list = base.get("evidence") or []
        shots_out.append(
            {
                "index": sh.get("index", len(shots_out) + 1),
                "id": sh.get("id", ""),
                "start": round(float(sh.get("start", 0.0)), 2),
                "end": round(float(sh.get("end", 0.0)), 2),
                "duration": round(float(sh.get("duration", 0.0)), 2),
                "label": base.get("label", "unknown"),
                "label_zh": sh.get("verdict") or base.get("label_zh") or "待确认",
                "confidence": round(float(base.get("confidence", 0.0)), 2),
                "shot_size": framing.get("shot_size") or "",
                "camera_motion": motion_zh,
                "thumb_url": thumb_url,
                "evidence": evidence_list[:2] if isinstance(evidence_list, list) else [],
                "prompt": prompt_text,
            }
        )

    width = src.get("width")
    height = src.get("height")
    resolution = f"{width}×{height}" if width and height else ""

    return {
        "verdict": summary.get("verdict") or "",
        "production": summary.get("production") or "",
        "duration": round(float(summary.get("duration") or src.get("duration") or 0.0), 1),
        "shot_count": int(summary.get("shots") or len(shots_out)),
        "avg_shot_s": round(float(summary.get("avg_shot_s") or 0.0), 1),
        "confidence": round(float(summary.get("confidence") or 0.0), 2),
        "production_mix": summary.get("production_mix") or [],
        "vlm_used": bool(vlm_info.get("used")) or ("看图复核" in str(summary.get("vlm") or "")),
        "resolution": resolution,
        "aspect_ratio": src.get("aspect_ratio") or "",
        "is_vertical": bool(width and height and height > width),
        "fps": src.get("fps"),
        "cover_url": cover_url,
        "storyboard_url": f"/outputs/{job_key}/storyboard.jpg" if storyboard_file.exists() else None,
        "shots": shots_out,
        "beats": get_showcase_beats(job_key),
    }


def run_streaming_cmd(task_id: str, cmd: list[str], env: Optional[dict[str, str]] = None) -> tuple[int, str]:
    proc_env = os.environ.copy()
    proc_env["PYTHONUTF8"] = "1"
    proc_env["PYTHONIOENCODING"] = "utf-8"
    if env:
        proc_env.update(env)

    collected: list[str] = []
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=proc_env,
        cwd=str(BASE_DIR),
    )
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.rstrip("\r\n")
        if line:
            collected.append(line)
            append_log(task_id, line)
    rc = proc.wait()
    return rc, "\n".join(collected)


def download_video_with_ytdlp(
    task_id: str,
    target_url: str,
    out_dir: Path,
    cookie_mode: str,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    for old_part in out_dir.glob("source.*"):
        if old_part.suffix.lower() in (".part", ".ytdl"):
            old_part.unlink(missing_ok=True)

    output_tpl = str(out_dir / "source.%(ext)s")
    base_cmd = [
        PYTHON_EXE,
        "-m",
        "yt_dlp",
        "--no-playlist",
        "--no-warnings",
        "--newline",
        "--merge-output-format",
        "mp4",
        "--write-info-json",
        "-o",
        output_tpl,
    ]

    attempts: list[tuple[str, list[str]]] = []
    has_cookie_txt = COOKIES_FILE.exists() and COOKIES_FILE.stat().st_size > 20

    if cookie_mode == "cookies_txt":
        if not has_cookie_txt:
            raise PipelineError("你选择了使用 cookies.txt，但尚未保存 Cookie。请点击右上角「设置」粘贴并保存。", "COOKIE_REQUIRED")
        attempts.append(("已保存的 cookies.txt", ["--cookies", str(COOKIES_FILE)]))
    elif cookie_mode in ("edge", "chrome", "firefox"):
        attempts.append((f"{cookie_mode} 浏览器 Cookie", ["--cookies-from-browser", cookie_mode]))
    elif cookie_mode == "none":
        attempts.append(("直连获取", []))
    else:
        if has_cookie_txt:
            attempts.append(("已保存的 cookies.txt", ["--cookies", str(COOKIES_FILE)]))
        attempts.append(("直连获取", []))
        attempts.append(("Firefox 浏览器", ["--cookies-from-browser", "firefox"]))
        attempts.append(("Edge 浏览器", ["--cookies-from-browser", "edge"]))

    last_output = ""
    for idx, (label, cookie_args) in enumerate(attempts, 1):
        update_task(
            task_id,
            status_text=f"正在获取视频源（尝试方式 {idx}/{len(attempts)}：{label}）...",
        )
        append_log(task_id, f"[下载] 尝试通过 yt-dlp 拉取视频（策略：{label}）...")
        cmd = base_cmd + cookie_args + [target_url]
        rc, output = run_streaming_cmd(task_id, cmd)
        last_output = output
        video_file = find_video_file(out_dir)
        if rc == 0 and video_file:
            append_log(task_id, f"[下载] 视频已就绪：{video_file.name} ({video_file.stat().st_size / 1024 / 1024:.2f} MB)")
            return video_file
        append_log(task_id, f"[下载] 策略「{label}」未成功（状态码 {rc}）。")

    lower_out = last_output.lower()
    if "fresh cookies" in lower_out or "cookies" in lower_out:
        raise PipelineError(
            "抖音要求验证登录态（Cookie）后才能拉取该视频。你可以花 30 秒在「设置」里粘贴浏览器导出的抖音 Cookie，或直接上传下载好的本地视频。",
            "COOKIE_REQUIRED",
        )
    if "could not copy" in lower_out or "permission denied" in lower_out:
        raise PipelineError(
            "Windows 下正在运行的 Chrome/Edge 锁住了 Cookie 文件。建议在「设置」中改用粘贴 cookies.txt 方式（最稳定），或直接上传本地视频。",
            "COOKIE_LOCKED",
        )
    raise PipelineError("未能从该链接下载到视频，请确认链接可公开访问，或改用「上传本地视频」进行拆解。", "DOWNLOAD_FAILED")


def extract_ytdlp_metadata(out_dir: Path, fallback_url: str, aweme_id: Optional[str]) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "source_url": fallback_url,
        "aweme_id": aweme_id or "",
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    info_file = out_dir / "source.info.json"
    if info_file.exists():
        try:
            info = json.loads(info_file.read_text(encoding="utf-8", errors="replace"))
            raw_title = (info.get("title") or info.get("description") or "").strip()
            meta["title"] = (raw_title[:60] + "…") if len(raw_title) > 60 else (raw_title or f"抖音视频 {aweme_id or out_dir.name}")
            meta["uploader"] = info.get("uploader") or info.get("creator") or ""
            meta["duration"] = info.get("duration")
            meta["track"] = info.get("track") or ""
            meta["artist"] = info.get("artist") or ""
        except Exception:
            pass
    if not meta.get("title"):
        meta["title"] = f"抖音视频 {aweme_id}" if aweme_id else out_dir.name
    save_demo_meta(out_dir, meta)
    return meta


def run_rea_video_decompose(
    task_id: str,
    video_file: Path,
    out_dir: Path,
    *,
    use_vlm: bool,
    fast_mode: bool,
    enable_stems: bool,
    lang: str,
    extra_env: dict[str, str],
    platform_meta: Optional[dict[str, Any]] = None,
) -> Path:
    # 清理上一次遗留的 progress.json，确保实时进度从头读取
    (out_dir / "progress.json").unlink(missing_ok=True)

    cmd = [
        PYTHON_EXE,
        "-m",
        "rea_video",
        "decompose",
        str(video_file),
        "-o",
        str(out_dir),
        "--lang",
        lang if lang in ("zh", "en") else "zh",
    ]

    has_vlm_key = bool(
        extra_env.get("GEMINI_API_KEY")
        or extra_env.get("REA_VLM_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("REA_VLM_API_KEY")
    )
    if use_vlm and has_vlm_key:
        cmd.append("--vlm")
    else:
        if use_vlm and not has_vlm_key:
            append_log(task_id, "[提示] 未检测到 AI 视觉模型 API Key，本次已自动使用本地物理信号取证模式。")
        cmd.append("--no-vlm")

    if fast_mode:
        cmd.append("--no-packaging")
    if not enable_stems:
        cmd.append("--no-stems")

    if platform_meta and (platform_meta.get("track") or platform_meta.get("artist")):
        rea_meta = {
            "music": {
                "title": platform_meta.get("track", ""),
                "author": platform_meta.get("artist", ""),
            }
        }
        cmd.extend(["--meta", json.dumps(rea_meta, ensure_ascii=False)])

    update_task(task_id, status_text="正在启动逐镜画面取证与切镜检测...")
    append_log(task_id, "[拆解] 启动视频逆向分析与分镜取证引擎...")
    rc, _ = run_streaming_cmd(task_id, cmd, env=extra_env)
    report_html = out_dir / "report.html"
    if rc != 0 or not report_html.exists():
        raise PipelineError(f"视频逆向拆解过程中出现异常（退出码 {rc}），可展开下方运行日志查看详情。", "ANALYZE_FAILED")
    # 落盘即做白标清洗，确保不暴露任何外部仓库链接
    try:
        cleaned_html = sanitize_white_label_html(report_html.read_text(encoding="utf-8", errors="replace"))
        report_html.write_text(cleaned_html, encoding="utf-8")
        vmd_path = out_dir / "VIDEO.md"
        if vmd_path.exists():
            vmd_path.write_text(
                sanitize_white_label_text(vmd_path.read_text(encoding="utf-8", errors="replace")),
                encoding="utf-8",
            )
    except Exception:
        pass
    return report_html


def finalize_task_success(task_id: str, job_key: str, out_dir: Path, cached: bool = False) -> None:
    video_file = find_video_file(out_dir)
    meta = load_demo_meta(out_dir)
    digest = extract_breakdown_digest(out_dir, job_key)
    ts = int(time.time())
    update_task(
        task_id,
        status="completed",
        stage="done",
        progress=100,
        status_text="拆解完成，已加载历史报告" if cached else "拆解完成！",
        cached=cached,
        job_key=job_key,
        report_url=f"/outputs/{job_key}/report.html?t={ts}",
        report_embed_url=f"/outputs/{job_key}/report_embed.html?t={ts}",
        video_url=f"/outputs/{job_key}/{video_file.name}" if video_file else None,
        variants=get_showcase_variants(job_key),
        videomd_preview=read_videomd_preview(out_dir),
        meta=meta,
        digest=digest,
    )


def pipeline_worker_url(task_id: str, req: AnalyzeUrlRequest, target_url: str, job_key: str, aweme_id: Optional[str]) -> None:
    out_dir = OUTPUTS_DIR / job_key
    try:
        mark_task_dequeued(task_id)
        update_task(
            task_id,
            status="running",
            stage="downloading",
            progress=10,
            queue_position=0,
            status_text="已解析分享链接，正在准备下载视频源...",
        )
        append_log(task_id, f"[解析] 规范化目标链接：{target_url}")

        effective_cookie_mode = "auto" if (PUBLIC_MODE and req.cookie_mode in ("edge", "chrome", "firefox")) else req.cookie_mode
        video_file = download_video_with_ytdlp(task_id, target_url, out_dir, effective_cookie_mode)

        dur = probe_video_duration(video_file)
        if dur is not None and dur > MAX_DURATION_S:
            video_file.unlink(missing_ok=True)
            raise PipelineError(
                f"该视频时长约 {dur:.0f} 秒，超过当前单条最长 {MAX_DURATION_S} 秒限制，请换一条较短的短视频或剪辑片段后重试。",
                "DURATION_EXCEEDED",
            )

        meta = extract_ytdlp_metadata(out_dir, target_url, aweme_id)

        update_task(
            task_id,
            stage="analyzing",
            progress=38,
            status_text="视频下载完成，正在切分镜头与提取物理特征...",
            meta=meta,
        )
        extra_env = build_vlm_subprocess_env(
            req.gemini_api_key, req.vlm_base_url, req.vlm_api_key, req.vlm_model
        )
        effective_use_vlm = req.use_vlm or has_server_vlm_key()

        run_rea_video_decompose(
            task_id,
            video_file,
            out_dir,
            use_vlm=effective_use_vlm,
            fast_mode=req.fast_mode,
            enable_stems=req.enable_stems,
            lang=req.lang,
            extra_env=extra_env,
            platform_meta=meta,
        )

        append_log(task_id, "[完成] 拆解报告与复刻方案已生成。")
        finalize_task_success(task_id, job_key, out_dir, cached=False)
    except PipelineError as exc:
        append_log(task_id, f"[提示] {exc}")
        update_task(task_id, status="failed", stage="error", error=str(exc), error_code=exc.code)
    except Exception as exc:
        append_log(task_id, f"[错误] {exc}")
        update_task(task_id, status="failed", stage="error", error=str(exc), error_code="GENERAL_ERROR")
    finally:
        mark_task_dequeued(task_id)


def pipeline_worker_upload(
    task_id: str,
    video_file: Path,
    job_key: str,
    *,
    use_vlm: bool,
    fast_mode: bool,
    enable_stems: bool,
    lang: str,
    extra_env: dict[str, str],
) -> None:
    out_dir = OUTPUTS_DIR / job_key
    try:
        mark_task_dequeued(task_id)
        dur = probe_video_duration(video_file)
        if dur is not None and dur > MAX_DURATION_S:
            video_file.unlink(missing_ok=True)
            raise PipelineError(
                f"上传的视频时长约 {dur:.0f} 秒，超过当前单条最长 {MAX_DURATION_S} 秒限制，请裁剪后再上传。",
                "DURATION_EXCEEDED",
            )

        update_task(
            task_id,
            status="running",
            stage="analyzing",
            progress=36,
            queue_position=0,
            status_text="本地视频已就绪，正在切分镜头与提取画面特征...",
        )
        run_rea_video_decompose(
            task_id,
            video_file,
            out_dir,
            use_vlm=use_vlm,
            fast_mode=fast_mode,
            enable_stems=enable_stems,
            lang=lang,
            extra_env=extra_env,
        )
        append_log(task_id, "[完成] 本地视频拆解报告已生成。")
        finalize_task_success(task_id, job_key, out_dir, cached=False)
    except PipelineError as exc:
        append_log(task_id, f"[提示] {exc}")
        update_task(task_id, status="failed", stage="error", error=str(exc), error_code=exc.code)
    except Exception as exc:
        append_log(task_id, f"[错误] {exc}")
        update_task(task_id, status="failed", stage="error", error=str(exc), error_code="GENERAL_ERROR")
    finally:
        mark_task_dequeued(task_id)


def mark_task_dequeued(task_id: str) -> None:
    with TASKS_LOCK:
        if task_id in ACTIVE_QUEUE:
            ACTIVE_QUEUE.remove(task_id)
        # 刷新仍在排队中的任务序号
        for idx, tid in enumerate(ACTIVE_QUEUE):
            t = TASKS.get(tid)
            if t and t.get("status") == "queued":
                ahead = idx + 1
                t["queue_position"] = ahead
                t["status_text"] = f"排队等待中（前方还有 {ahead} 个任务，请稍候）..."


def enqueue_task_id(task_id: str) -> int:
    with TASKS_LOCK:
        running_cnt = sum(1 for t in TASKS.values() if t.get("status") == "running")
        if running_cnt >= MAX_WORKERS:
            ACTIVE_QUEUE.append(task_id)
            pos = len(ACTIVE_QUEUE)
            TASKS[task_id]["queue_position"] = pos
            TASKS[task_id]["status_text"] = f"排队等待中（前方还有 {pos} 个任务，请稍候）..."
            return pos
        return 0


def create_task_record(job_key: str) -> str:
    task_id = uuid.uuid4().hex[:10]
    with TASKS_LOCK:
        TASKS[task_id] = {
            "task_id": task_id,
            "job_key": job_key,
            "status": "queued",
            "stage": "queued",
            "progress": 5,
            "queue_position": 0,
            "status_text": "正在初始化拆解任务...",
            "cached": False,
            "logs": [],
            "report_url": None,
            "report_embed_url": None,
            "video_url": None,
            "videomd_preview": "",
            "meta": {},
            "digest": {},
            "error": None,
            "error_code": None,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
    return task_id


def list_history() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for d in OUTPUTS_DIR.iterdir():
        if not d.is_dir() or d.name.startswith("_"):
            continue
        report = d / "report.html"
        if not report.exists():
            continue
        meta = load_demo_meta(d)
        digest = extract_breakdown_digest(d, d.name)
        video_file = find_video_file(d)
        items.append(
            {
                "job_key": d.name,
                "title": meta.get("title") or d.name,
                "uploader": meta.get("uploader") or "",
                "source_url": meta.get("source_url", ""),
                "is_featured": bool(meta.get("is_featured_showcase")),
                "updated_at": report.stat().st_mtime,
                "verdict": digest.get("verdict") or "",
                "duration": digest.get("duration") or 0,
                "shot_count": digest.get("shot_count") or 0,
                "cover_url": digest.get("cover_url"),
                "report_url": f"/outputs/{d.name}/report.html",
                "video_url": f"/outputs/{d.name}/{video_file.name}" if video_file else None,
            }
        )
    items.sort(key=lambda x: x["updated_at"], reverse=True)
    return items[:24]


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(content=CUTSPEC_FAVICON_SVG, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/outputs/{job_key}/report.html")
def serve_standalone_report(job_key: str) -> HTMLResponse:
    """独立全屏页面打开的拆解报告，同样经过白标化清洗，确保零外部链接泄露。"""
    if "/" in job_key or "\\" in job_key or ".." in job_key:
        raise HTTPException(status_code=400, detail="非法路径")
    report_path = OUTPUTS_DIR / job_key / "report.html"
    if not report_path.exists():
        raise HTTPException(status_code=404, detail="未找到拆解报告")
    html = sanitize_white_label_html(report_path.read_text(encoding="utf-8", errors="replace"))
    return HTMLResponse(content=html)


@app.get("/outputs/{job_key}/report_embed.html")
def serve_embedded_report(job_key: str, theme: str = Query("light")) -> HTMLResponse:
    """
    为页面内嵌视图提供去除了重复顶栏/满屏水印且跟随亮暗主题的 report.html，
    同时保持处于 /outputs/{job_key}/ 路径下，使所有相对图片与音频路径 100% 正常解析。
    """
    if "/" in job_key or "\\" in job_key or ".." in job_key:
        raise HTTPException(status_code=400, detail="非法路径")
    report_path = OUTPUTS_DIR / job_key / "report.html"
    if not report_path.exists():
        raise HTTPException(status_code=404, detail="未找到拆解报告")

    html = sanitize_white_label_html(report_path.read_text(encoding="utf-8", errors="replace"))
    theme_override = ""
    if theme == "dark":
        theme_override = (
            ":root{--bg:#13151a!important;--fg:#ecebe7!important;--muted:#9a9ca5!important;"
            "--card:#1b1e25!important;--line:#2b2f38!important;--soft:#232730!important;"
            "--accent:#ff6b4f!important;--accent-soft:#3a211c!important;--ink:#0c0e12!important;--wm-hero:none!important}"
        )
    else:
        theme_override = (
            ":root{--bg:#faf8f4!important;--fg:#191b20!important;--muted:#6b6d75!important;"
            "--card:#ffffff!important;--line:#e5e1d8!important;--soft:#f2efe8!important;"
            "--accent:#e8452c!important;--accent-soft:#fdeae5!important;--ink:#15171c!important}"
        )

    inject_css = (
        f"<style>{theme_override}"
        ".brand,.wm,.toc{display:none!important}"
        ".layout{display:block!important;max-width:none!important;padding:18px 26px 32px!important}"
        "pre.prompt{position:relative!important;padding-top:38px!important}"
        ".cs-copy-btn{position:absolute;top:8px;right:10px;border:1px solid var(--line);background:var(--card);"
        "color:var(--fg);border-radius:6px;padding:3px 10px;font:600 11.5px/1.4 -apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;"
        "cursor:pointer;transition:all .14s;z-index:2}"
        ".cs-copy-btn:hover{border-color:var(--accent);color:var(--accent)}"
        ".cs-copy-btn.copied{background:var(--accent);border-color:var(--accent);color:#fff}"
        "@media (max-width:640px){"
        ".layout{padding:12px 12px 24px!important}"
        ".hero{padding:20px 16px!important;border-radius:12px!important}"
        ".say:first-child p{font-size:18px!important;line-height:1.45!important}"
        ".card{padding:16px 14px!important;margin:12px 0!important;border-radius:12px!important}"
        ".part{margin:24px 0 6px!important}.part h1{font-size:19px!important}"
        "h2{font-size:17px!important}table{font-size:12px!important}th,td{padding:7px 8px!important}"
        "pre.prompt{font-size:12px!important;padding:38px 12px 12px!important}"
        "}"
        "</style>"
    )
    if "</head>" in html:
        html = html.replace("</head>", inject_css + "</head>", 1)
    else:
        html = inject_css + html
    return HTMLResponse(content=html)


app.mount("/outputs", StaticFiles(directory=str(OUTPUTS_DIR)), name="outputs")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/api/env")
def get_env_status() -> dict[str, Any]:
    ffmpeg_ok = shutil.which("ffmpeg") is not None
    has_cookie_txt = COOKIES_FILE.exists() and COOKIES_FILE.stat().st_size > 20
    return {
        "ffmpeg": ffmpeg_ok,
        "python": sys.version.split()[0],
        "has_cookies_txt": has_cookie_txt,
        "has_env_vlm_key": has_server_vlm_key(),
        "public_mode": PUBLIC_MODE,
        "max_upload_mb": MAX_UPLOAD_MB,
        "max_duration_s": MAX_DURATION_S,
        "max_workers": MAX_WORKERS,
        "history": list_history(),
    }


@app.post("/api/cookies")
def save_cookies(req: SaveCookiesRequest) -> dict[str, Any]:
    if PUBLIC_MODE:
        raise HTTPException(status_code=403, detail="当前为公网展示模式，已禁止通过网页修改服务端共享 Cookie。")
    text = req.content.strip()
    if not text:
        COOKIES_FILE.unlink(missing_ok=True)
        return {"saved": False, "message": "已清空保存的抖音 Cookie"}
    COOKIES_FILE.write_text(text + "\n", encoding="utf-8")
    return {"saved": True, "message": f"抖音 Cookie 已保存（共 {len(text.splitlines())} 行）"}


@app.post("/api/analyze/url")
def analyze_by_url(req: AnalyzeUrlRequest) -> dict[str, Any]:
    try:
        target_url, job_key, aweme_id = parse_and_normalize_url(req.raw_input)
    except PipelineError as exc:
        raise HTTPException(status_code=400, detail={"message": str(exc), "code": exc.code}) from exc

    out_dir = OUTPUTS_DIR / job_key
    task_id = create_task_record(job_key)

    if not req.force_rerun and (out_dir / "report.html").exists():
        append_log(task_id, "[缓存命中] 该视频已有完整拆解结果，直接加载报告。")
        finalize_task_success(task_id, job_key, out_dir, cached=True)
        return TASKS[task_id]

    enqueue_task_id(task_id)
    TASK_EXECUTOR.submit(pipeline_worker_url, task_id, req, target_url, job_key, aweme_id)
    return TASKS[task_id]


@app.post("/api/analyze/upload")
async def analyze_by_upload(
    file: UploadFile = File(...),
    use_vlm: bool = Form(False),
    fast_mode: bool = Form(True),
    enable_stems: bool = Form(False),
    force_rerun: bool = Form(False),
    lang: str = Form("zh"),
    gemini_api_key: str = Form(""),
    vlm_base_url: str = Form(""),
    vlm_api_key: str = Form(""),
    vlm_model: str = Form(""),
) -> dict[str, Any]:
    orig_name = file.filename or "upload.mp4"
    ext = Path(orig_name).suffix.lower() or ".mp4"
    if ext not in (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi"):
        raise HTTPException(status_code=400, detail={"message": f"暂不支持该文件格式（{ext}），请上传 MP4 / MOV / WEBM 视频。", "code": "BAD_FORMAT"})

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail={"message": "上传的视频文件为空，请重新选择。", "code": "EMPTY_FILE"})
    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail={"message": f"视频文件为 {len(raw_bytes) / 1024 / 1024:.1f} MB，超过单次上传上限（{MAX_UPLOAD_MB} MB），请压缩或裁剪片段后重试。", "code": "FILE_TOO_LARGE"},
        )

    digest = hashlib.sha256(raw_bytes).hexdigest()[:12]
    job_key = f"upload_{digest}"
    out_dir = OUTPUTS_DIR / job_key
    out_dir.mkdir(parents=True, exist_ok=True)

    task_id = create_task_record(job_key)
    if not force_rerun and (out_dir / "report.html").exists():
        append_log(task_id, f"[缓存命中] 该视频 ({orig_name}) 已拆解过，直接打开报告。")
        finalize_task_success(task_id, job_key, out_dir, cached=True)
        return TASKS[task_id]

    video_path = out_dir / f"source{ext}"
    video_path.write_bytes(raw_bytes)
    clean_title = Path(orig_name).stem or orig_name
    save_demo_meta(
        out_dir,
        {
            "title": clean_title,
            "source_url": "本地上传视频",
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
    )
    append_log(task_id, f"[上传] 已接收本地视频：{orig_name} ({len(raw_bytes) / 1024 / 1024:.2f} MB)")

    extra_env = build_vlm_subprocess_env(gemini_api_key, vlm_base_url, vlm_api_key, vlm_model)
    effective_use_vlm = use_vlm or has_server_vlm_key()

    enqueue_task_id(task_id)
    TASK_EXECUTOR.submit(
        pipeline_worker_upload,
        task_id,
        video_path,
        job_key,
        use_vlm=effective_use_vlm,
        fast_mode=fast_mode,
        enable_stems=enable_stems,
        lang=lang,
        extra_env=extra_env,
    )
    return TASKS[task_id]


@app.get("/api/tasks/{task_id}")
def get_task_status(task_id: str) -> dict[str, Any]:
    with TASKS_LOCK:
        task = TASKS.get(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="未找到该任务")
        sync_rea_progress_from_file(task)
        return dict(task)


@app.get("/api/history/{job_key}")
def get_history_item(job_key: str) -> dict[str, Any]:
    if "/" in job_key or "\\" in job_key or ".." in job_key:
        raise HTTPException(status_code=400, detail="非法目录名")
    out_dir = OUTPUTS_DIR / job_key
    if not (out_dir / "report.html").exists():
        raise HTTPException(status_code=404, detail="未找到对应报告")
    video_file = find_video_file(out_dir)
    ts = int((out_dir / "report.html").stat().st_mtime)
    return {
        "job_key": job_key,
        "status": "completed",
        "cached": True,
        "report_url": f"/outputs/{job_key}/report.html?t={ts}",
        "report_embed_url": f"/outputs/{job_key}/report_embed.html?t={ts}",
        "video_url": f"/outputs/{job_key}/{video_file.name}" if video_file else None,
        "variants": get_showcase_variants(job_key),
        "videomd_preview": read_videomd_preview(out_dir),
        "meta": load_demo_meta(out_dir),
        "digest": extract_breakdown_digest(out_dir, job_key),
    }


@app.delete("/api/history/{job_key}")
def delete_history_item(job_key: str) -> dict[str, Any]:
    if "/" in job_key or "\\" in job_key or ".." in job_key or job_key.startswith("_"):
        raise HTTPException(status_code=400, detail="非法目录名")
    if job_key in FEATURED_JOB_KEYS:
        raise HTTPException(status_code=403, detail="官方精选案例不可删除")
    out_dir = OUTPUTS_DIR / job_key
    if out_dir.exists() and out_dir.is_dir():
        shutil.rmtree(out_dir, ignore_errors=True)
    return {"deleted": True, "job_key": job_key}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8766, reload=False)
