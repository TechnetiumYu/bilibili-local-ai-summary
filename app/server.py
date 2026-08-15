from __future__ import annotations

import gc
import html
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config.json"
CONFIG_EXAMPLE_PATH = PROJECT_ROOT / "config.example.json"
USER_AGENT = "Mozilla/5.0 BiliLocalSummary/0.1"
BV_PATTERN = re.compile(r"BV[0-9A-Za-z]{10}")
OLLAMA_START_LOCK = threading.Lock()


def load_config() -> dict[str, Any]:
    source = CONFIG_PATH if CONFIG_PATH.exists() else CONFIG_EXAMPLE_PATH
    return json.loads(source.read_text(encoding="utf-8"))


CONFIG = load_config()
HOST = CONFIG.get("host", "127.0.0.1")
PORT = int(CONFIG.get("port", 8765))
STORAGE_ROOT = Path(CONFIG.get("storage_root", r"D:\BiliAIWorkspace")).expanduser()
if not STORAGE_ROOT.is_absolute():
    raise RuntimeError("storage_root 必须是绝对路径。")
JOBS_DIR = STORAGE_ROOT / "jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)

JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.RLock()
WORK_QUEUE: queue.Queue[str] = queue.Queue()


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def atomic_json(path: Path, value: Any) -> None:
    payload = json.dumps(value, ensure_ascii=False, indent=2)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(payload, encoding="utf-8")
    for attempt in range(8):
        try:
            temp.replace(path)
            return
        except PermissionError:
            if attempt == 7:
                break
            time.sleep(0.05 * (attempt + 1))
    # Windows Defender or an indexer can briefly hold the destination open.
    # A direct write is preferable to failing an otherwise valid GPU job.
    path.write_text(payload, encoding="utf-8")
    temp.unlink(missing_ok=True)


def persist_job(job: dict[str, Any]) -> None:
    job_dir = JOBS_DIR / job["id"]
    job_dir.mkdir(parents=True, exist_ok=True)
    atomic_json(job_dir / "job.json", job)


def update_job(job_id: str, **changes: Any) -> dict[str, Any]:
    with JOBS_LOCK:
        job = JOBS[job_id]
        job.update(changes)
        job["updated_at"] = now_iso()
        persist_job(job)
        return dict(job)


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "id", "url", "bvid", "title", "status", "stage", "progress",
        "message", "error", "created_at", "updated_at", "report_url",
        "summary_provider", "transcript_source",
    }
    return {key: value for key, value in job.items() if key in allowed}


def restore_jobs() -> None:
    for job_file in JOBS_DIR.glob("*/job.json"):
        try:
            job = json.loads(job_file.read_text(encoding="utf-8"))
            if job.get("status") in {"queued", "running"}:
                job["status"] = "failed"
                job["error"] = "本地服务上次运行时中断，请重新提交。"
            JOBS[job["id"]] = job
        except Exception:
            continue


class BilibiliClient:
    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})

    @staticmethod
    def extract_bvid(url: str) -> str:
        parsed = urlparse(url)
        if parsed.hostname not in {"www.bilibili.com", "bilibili.com"}:
            raise ValueError("目前只接受 bilibili.com 视频链接。")
        match = BV_PATTERN.search(url)
        if not match:
            raise ValueError("链接中没有找到有效 BV 号。")
        return match.group(0)

    def metadata(self, bvid: str) -> dict[str, Any]:
        response = self.session.get(
            "https://api.bilibili.com/x/web-interface/view",
            params={"bvid": bvid},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(f"B站视频信息接口失败：{payload.get('message')}")
        data = payload["data"]
        page = data["pages"][0]
        return {
            "bvid": bvid,
            "aid": data["aid"],
            "cid": page["cid"],
            "title": data["title"],
            "part": page.get("part") or data["title"],
            "duration": int(page.get("duration") or data.get("duration") or 0),
            "owner": data.get("owner", {}).get("name", ""),
            "description": data.get("desc", ""),
            "cover": data.get("pic", "").replace("http://", "https://"),
        }

    def subtitle(self, meta: dict[str, Any]) -> str | None:
        response = self.session.get(
            "https://api.bilibili.com/x/player/v2",
            params={"bvid": meta["bvid"], "cid": meta["cid"]},
            headers={"Referer": f"https://www.bilibili.com/video/{meta['bvid']}/"},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        tracks = payload.get("data", {}).get("subtitle", {}).get("subtitles", [])
        if not tracks:
            return None
        tracks.sort(key=lambda item: ("zh" not in item.get("lan", "").lower(), item.get("id", 0)))
        url = tracks[0].get("subtitle_url") or ""
        if url.startswith("//"):
            url = "https:" + url
        if not url:
            return None
        body = self.session.get(url, timeout=30).json().get("body", [])
        return "\n".join(
            f"[{format_seconds(float(item.get('from', 0)))}] {item.get('content', '').strip()}"
            for item in body if item.get("content", "").strip()
        ) or None

    def download_audio(self, meta: dict[str, Any], target: Path) -> dict[str, Any]:
        referer = f"https://www.bilibili.com/video/{meta['bvid']}/"
        response = self.session.get(
            "https://api.bilibili.com/x/player/playurl",
            params={"bvid": meta["bvid"], "cid": meta["cid"], "fnval": 16, "fourk": 1},
            headers={"Referer": referer},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(f"B站音频接口失败：{payload.get('message')}")
        tracks = payload.get("data", {}).get("dash", {}).get("audio", [])
        if not tracks:
            raise RuntimeError("没有找到可下载的独立音频流。")
        track = max(tracks, key=lambda item: int(item.get("bandwidth", 0)))
        url = track.get("baseUrl") or track.get("base_url")
        if not url:
            raise RuntimeError("音频流缺少下载地址。")
        with self.session.get(url, headers={"Referer": referer}, stream=True, timeout=120) as stream:
            stream.raise_for_status()
            with target.open("wb") as output:
                for chunk in stream.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        output.write(chunk)
        return {
            "codec": track.get("codecs", ""),
            "bandwidth": track.get("bandwidth", 0),
            "size": target.stat().st_size,
        }


def format_seconds(seconds: float) -> str:
    value = max(0, int(seconds))
    return f"{value // 60:02d}:{value % 60:02d}"


def decode_audio(path: Path) -> tuple[Any, int]:
    import av
    import numpy as np

    container = av.open(str(path))
    stream = container.streams.audio[0]
    resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
    chunks = []
    for frame in container.decode(stream):
        converted = resampler.resample(frame)
        if converted is None:
            continue
        if not isinstance(converted, list):
            converted = [converted]
        chunks.extend(item.to_ndarray().reshape(-1) for item in converted)
    if not chunks:
        raise RuntimeError("音频解码后没有得到有效采样。")
    return np.concatenate(chunks).astype(np.float32), 16000


def transcribe_local(audio_path: Path) -> tuple[str, str]:
    import torch
    from qwen_asr import Qwen3ASRModel

    asr = CONFIG["asr"]
    model_path = Path(asr["model_path"])
    if not model_path.exists():
        raise RuntimeError(f"找不到本地 ASR 模型：{model_path}")
    waveform, sample_rate = decode_audio(audio_path)
    model = Qwen3ASRModel.from_pretrained(
        str(model_path),
        dtype=torch.bfloat16,
        device_map="cuda:0" if torch.cuda.is_available() else "cpu",
        max_inference_batch_size=1,
        max_new_tokens=int(asr.get("max_new_tokens", 4096)),
    )
    try:
        chunk_seconds = max(30, int(asr.get("chunk_seconds", 120)))
        chunk_size = chunk_seconds * sample_rate
        chunks = [
            (waveform[start:start + chunk_size], sample_rate)
            for start in range(0, len(waveform), chunk_size)
        ]
        language = asr.get("language") or None
        languages = [language] * len(chunks) if language else None
        results = model.transcribe(audio=chunks, language=languages)
        transcript = "\n\n".join(
            f"[{format_seconds(index * chunk_seconds)}] {result.text.strip()}"
            for index, result in enumerate(results)
            if result.text.strip()
        )
        detected = next((result.language for result in results if result.language), language or "")
        return transcript, detected
    finally:
        del model
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


SUMMARY_SYSTEM = """你是严谨的中文内容分析员。只能依据提供的转写，不补充作者没有说过的事实。
区分个人经历、可验证事实、价值判断和广告内容。作者对世界的判断不能仅因出现在转写中就归类为可验证事实。
“作者声称某事发生过”只能作为个人陈述，不能自动成为证明普遍规律的事实论据。
输出简洁 Markdown，不要写套话，不要输出思考过程或 <think> 标签。"""


def clean_summary_output(value: str) -> str:
    value = re.sub(r"<think>[\s\S]*?</think>", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^```(?:markdown)?\s*|\s*```$", "", value.strip(), flags=re.IGNORECASE)
    return value.strip()


def main_content_prompt(title: str, transcript: str) -> str:
    return f"""你现在只做“内容压缩”，不要评价视频，也不要列观点清单。

请把视频《{title}》按原讲述顺序压缩为 600～1000 个中文字符、5～8 个连贯的短段落。必须覆盖：
1. 作者开头提出的问题和视频范围；
2. 作者讲述的每个关键人生选择，以及当时的处境、做法、结果；
3. 作者如何从这些经历逐步推导出最终看法；
4. 产品或广告怎样插入论述，以及它宣称解决什么问题；
5. 视频结尾给出的完整收束。

只复述转写中实际出现的内容。不要添加标题，不要只写抽象结论，不要把“被调剂”等经历改写成主动选择。

转写如下：
{transcript}"""


def split_transcript_sections(transcript: str) -> list[tuple[str, str]]:
    matches = list(re.finditer(r"(?m)^\[(\d{2,}:\d{2})\]\s*", transcript))
    if not matches:
        return [("未定位", transcript.strip())]
    sections = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(transcript)
        text = transcript[start:end].strip()
        if text:
            sections.append((match.group(1), text))
    return sections


def group_transcript_for_summary(transcript: str, max_chars: int) -> list[tuple[str, str, str]]:
    max_chars = max(2000, max_chars)
    groups: list[tuple[str, str, str]] = []
    entries: list[tuple[str, str]] = []
    current_chars = 0

    def flush() -> None:
        nonlocal entries, current_chars
        if not entries:
            return
        groups.append((entries[0][0], entries[-1][0], "\n".join(text for _, text in entries)))
        entries = []
        current_chars = 0

    for timestamp, section in split_transcript_sections(transcript):
        prefix = f"[{timestamp}] "
        available = max(1, max_chars - len(prefix))
        pieces = [section[index:index + available] for index in range(0, len(section), available)] or [""]
        for piece in pieces:
            entry = prefix + piece
            if entries and current_chars + len(entry) + 1 > max_chars:
                flush()
            entries.append((timestamp, entry))
            current_chars += len(entry) + 1
    flush()
    return groups or [("未定位", "未定位", transcript[:max_chars])]


def content_chunk_prompt(title: str, start: str, end: str, transcript: str) -> str:
    return f"""请把视频《{title}》从 {start} 到 {end} 的这段转写压缩成一份 250～500 个中文字符的顺序笔记。
保留本段发生或讨论的关键事情、作者的实际论点、使用的例子或依据、重要限定条件，以及广告植入（如有）。
只记录转写里明确出现的内容，不评价，不补充外部事实，不输出标题。

本段转写：
{transcript}"""


def main_content_from_notes_prompt(title: str, notes: str) -> str:
    return f"""下面是视频《{title}》按真实时间顺序生成的分段笔记。请据此写成 600～1000 个中文字符、3～6 个连贯短段落的“内容精简版”。
覆盖开头问题、主要叙事和关键选择、作者如何得到最终看法、广告如何插入（如有）以及结尾收束。
不要只写结论，不要逐条罗列论点，不要添加笔记中没有的事实，不要输出标题。

分段笔记：
{notes}"""


def overall_analysis_from_notes_prompt(title: str, notes: str) -> str:
    return f"""请只依据下面的分段笔记，对视频《{title}》做整体论证审查。不要复述全文，也不要重新逐条列论点，只输出以下部分：

# 整体论证结构
说明作者如何从经历或材料推导到一般结论，哪些连接充分，哪些存在逻辑跳跃。
# 主要论证风险
汇总幸存者偏差、以偏概全、因果倒置、缺失证据、营销植入或容易被误解之处。
# 可执行建议
只保留审查后仍然合理的建议，并说明适用条件。
# 仍需核实
列出不应仅凭本视频相信的内容。
# 原视频观看建议
最后给出“值得 / 只看部分 / 不必看”和简短理由。

分段笔记：
{notes}"""


def argument_section_prompt(title: str, timestamp: str, section: str) -> str:
    return f"""只分析视频《{title}》在 {timestamp} 开始的这一段转写。
穷举本段所有具有实际意义的独立论点；纯叙事经历不是论点，但作者从经历推出的一般结论是论点。语义重复的可以合并，不同论点必须分开。

每条使用以下字段，标题中必须直接写作者的实际论点，禁止复制模板说明文字：

### 论点：实际论点内容
- **论点类型**：可验证事实主张 / 因果主张 / 个人经验概括 / 价值判断 / 建议 / 广告主张
- **作者提供的论据**：本段实际出现的经历、例子、数据或推理；没有就写“未提供”
- **论据类型**：个人经历 / 类比例子 / 数据 / 权威资料 / 逻辑推演 / 产品宣传 / 未提供
- **隐含前提**：论点成立所依赖但作者未说明的条件
- **合理性判断**：强 / 部分合理 / 证据不足 / 不成立
- **判断理由**：论据是否支持论点、能否推广、是否有替代解释
- **仍需什么证据**：提高可信度所需的材料

不要输出或猜测时间戳，程序会使用真实的 {timestamp}。如果本段确实没有独立论点，只输出“本段没有独立论点”。

本段转写：
{section}"""


def overall_analysis_prompt(title: str, transcript: str) -> str:
    return f"""请对视频《{title}》做整体论证审查。不要逐条列论点，也不要复述全文，只输出以下部分：

# 整体论证结构
说明作者如何从个人经历推导到一般结论，哪些环节连接充分，哪些存在逻辑跳跃。

# 主要论证风险
汇总幸存者偏差、以偏概全、因果倒置、缺失证据、营销植入或容易被误解之处。

# 可执行建议
只保留经过上述审计后仍然合理的建议，并说明适用条件。

# 仍需核实
列出不应仅凭本视频相信的内容。

# 原视频观看建议
最后给出“值得 / 只看部分 / 不必看”和简短理由。

转写如下：
{transcript}"""


def comment_prompt(title: str, transcript: str) -> str:
    return f"""请为 B 站视频《{title}》拟一条可以直接发布在评论区的中文评论。

要求：
- 像真实观众看完后的回应，不要提到 AI、转写、总结、报告或提示词；
- 针对视频中一至两个具体内容，写出自己的理解、共鸣、补充思考或善意疑问；
- 评论者不是视频作者。严禁把作者的经历改写成“我曾经……”“我选择……”等评论者自己的经历；提及作者经历时使用“你提到……”“视频里讲到……”；
- 不要只复述结论，不要使用“受益匪浅”“干货满满”等空泛套话；
- 作者的个人经历只能按个人经历回应，不得改写成已经证实的普遍事实；
- 不替未经核实的产品或广告背书，不虚构视频没有出现的细节；
- 语气真诚、自然、有礼貌，可以赞同，也可以保留意见；
- 长短由内容决定，不设固定字数；只输出评论正文，不加标题、引号、Markdown 或备选版本。

视频转写如下：
{transcript}"""


def ollama_base_url(settings: dict[str, Any]) -> str:
    return settings.get("ollama_url", "http://127.0.0.1:11434").rstrip("/")


def ollama_is_ready(settings: dict[str, Any]) -> bool:
    try:
        return requests.get(ollama_base_url(settings) + "/api/version", timeout=1).ok
    except requests.RequestException:
        return False


def find_ollama_executable(settings: dict[str, Any]) -> Path:
    configured = str(settings.get("ollama_executable", "")).strip()
    candidates = []
    if configured:
        candidates.append(Path(configured))
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Ollama" / "ollama.exe")
    discovered = shutil.which("ollama")
    if discovered:
        candidates.append(Path(discovered))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise RuntimeError("找不到 Ollama 可执行文件，请确认 Ollama 已安装。")


def ensure_ollama_running(settings: dict[str, Any], wait_seconds: int = 30) -> None:
    if ollama_is_ready(settings):
        return
    with OLLAMA_START_LOCK:
        if ollama_is_ready(settings):
            return
        executable = find_ollama_executable(settings)
        environment = os.environ.copy()
        models_path = str(settings.get("ollama_models_path", "")).strip()
        if models_path:
            environment["OLLAMA_MODELS"] = models_path
        environment["OLLAMA_FLASH_ATTENTION"] = (
            "1" if settings.get("ollama_flash_attention", True) else "0"
        )
        environment["OLLAMA_KV_CACHE_TYPE"] = str(settings.get("ollama_kv_cache_type", "q4_0"))
        environment["OLLAMA_KEEP_ALIVE"] = str(settings.get("ollama_keep_alive", "30m"))
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(
            [str(executable), "serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=environment,
            creationflags=creationflags,
        )
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if ollama_is_ready(settings):
                return
            time.sleep(0.5)
    raise RuntimeError(f"Ollama 启动失败，{ollama_base_url(settings)} 在 {wait_seconds} 秒内未就绪。")


def call_ollama(prompt: str, settings: dict[str, Any]) -> str:
    url = ollama_base_url(settings) + "/api/chat"
    options = {
        "temperature": float(settings.get("temperature", 0.2)),
        "num_ctx": int(settings.get("ollama_num_ctx", 16384)),
        "num_batch": int(settings.get("ollama_num_batch", 128)),
        "num_gpu": int(settings.get("ollama_num_gpu", 999)),
        "num_predict": int(settings.get("max_new_tokens", 3000)),
    }
    payload = {
        "model": settings.get("ollama_model", "qwen3:4b"),
        "stream": False,
        "think": bool(settings.get("ollama_think", False)),
        "keep_alive": settings.get("ollama_keep_alive", "30m"),
        "messages": [
            {"role": "system", "content": SUMMARY_SYSTEM},
            {"role": "user", "content": prompt},
        ],
        "options": options,
    }
    for attempt in range(2):
        ensure_ollama_running(settings)
        try:
            response = requests.post(url, json=payload, timeout=1800)
            break
        except requests.ConnectionError:
            if attempt == 1:
                raise
            time.sleep(0.5)
    response.raise_for_status()
    return clean_summary_output(response.json()["message"]["content"])


def extract_responses_text(payload: dict[str, Any]) -> str:
    if payload.get("output_text"):
        return str(payload["output_text"]).strip()
    parts = []
    for item in payload.get("output", []):
        if item.get("type") != "message":
            continue
        for content in item.get("content", []):
            if content.get("type") == "output_text" and content.get("text"):
                parts.append(str(content["text"]))
    if not parts:
        raise RuntimeError("OpenAI Responses API 未返回文本内容。")
    return "\n".join(parts).strip()


def call_openai_responses(prompt: str, settings: dict[str, Any]) -> str:
    env_name = settings.get("openai_api_key_env", "OPENAI_API_KEY")
    api_key = os.environ.get(env_name, "")
    if not api_key:
        raise RuntimeError(f"环境变量 {env_name} 未配置。")
    url = settings.get("openai_base_url", "https://api.openai.com/v1").rstrip("/") + "/responses"
    response = requests.post(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": settings.get("openai_model", "gpt-5.6"),
            "instructions": SUMMARY_SYSTEM,
            "input": prompt,
            "max_output_tokens": int(settings.get("max_new_tokens", 3000)),
        },
        timeout=600,
    )
    response.raise_for_status()
    return clean_summary_output(extract_responses_text(response.json()))


def call_deepseek_compatible(prompt: str, settings: dict[str, Any]) -> str:
    env_name = settings.get("deepseek_api_key_env", "DEEPSEEK_API_KEY")
    api_key = os.environ.get(env_name, "")
    if not api_key:
        raise RuntimeError(f"环境变量 {env_name} 未配置。")
    url = settings.get("deepseek_base_url", "https://api.deepseek.com/v1").rstrip("/") + "/chat/completions"
    response = requests.post(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": settings.get("deepseek_model", "deepseek-chat"),
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": SUMMARY_SYSTEM},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=600,
    )
    response.raise_for_status()
    return clean_summary_output(response.json()["choices"][0]["message"]["content"])


def call_transformers(prompt: str, settings: dict[str, Any]) -> str:
    return call_transformers_many([prompt], settings)[0]


def call_transformers_many(prompts: list[str], settings: dict[str, Any]) -> list[str]:
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    model_path = Path(settings.get("model_path", ""))
    if not model_path.exists():
        raise RuntimeError(f"找不到本地总结模型：{model_path}")
    tokenizer = AutoTokenizer.from_pretrained(str(model_path), local_files_only=True)
    model = AutoModelForCausalLM.from_pretrained(
        str(model_path),
        dtype=torch.bfloat16 if torch.cuda.is_available() else torch.float32,
        device_map="cuda:0" if torch.cuda.is_available() else "cpu",
        attn_implementation=settings.get("attn_implementation", "sdpa"),
        local_files_only=True,
    )
    try:
        results = []
        for prompt in prompts:
            messages = [
                {"role": "system", "content": SUMMARY_SYSTEM},
                {"role": "user", "content": prompt},
            ]
            try:
                rendered = tokenizer.apply_chat_template(
                    messages,
                    tokenize=False,
                    add_generation_prompt=True,
                    enable_thinking=False,
                )
            except TypeError:
                rendered = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
            inputs = tokenizer(rendered, return_tensors="pt").to(model.device)
            with torch.inference_mode():
                output = model.generate(
                    **inputs,
                    max_new_tokens=int(settings.get("max_new_tokens", 3000)),
                    do_sample=False,
                    repetition_penalty=1.05,
                )
            generated = output[0][inputs.input_ids.shape[1]:]
            results.append(clean_summary_output(tokenizer.decode(generated, skip_special_tokens=True)))
        return results
    finally:
        del model
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def fallback_summary(title: str, transcript: str) -> str:
    sentences = [part.strip() for part in re.split(r"(?<=[。！？])", transcript) if len(part.strip()) >= 12]
    signals = ("总结", "本质", "所以", "因此", "选择", "应该", "发现", "认为", "最后")
    ranked = sorted(
        enumerate(sentences),
        key=lambda pair: (sum(signal in pair[1] for signal in signals), len(pair[1])),
        reverse=True,
    )
    chosen_indices = sorted(index for index, _ in ranked[:6])
    chosen = [sentences[index] for index in chosen_indices]
    if sentences:
        step = max(1, len(sentences) // 8)
        narrative = [sentences[index] for index in range(0, len(sentences), step)][:8]
    else:
        narrative = []
    ad_terms = [term for term in ("广告", "赞助", "APP", "会员", "购买", "夸克") if term in transcript]
    bullets = "\n".join(f"- {sentence}" for sentence in chosen) or "- 转写内容过短，无法抽取观点。"
    narrative_text = "\n\n".join(narrative) or "转写内容过短，无法生成精简复述。"
    ad_note = "、".join(ad_terms) if ad_terms else "未通过关键词发现明显营销内容"
    return f"""# 内容精简版
{narrative_text}

# 主要观点及依据
{bullets}

# 论证与风险审查
- 当前为规则抽取，不能可靠判断论证是否成立。
- 营销关键词检查：{ad_note}。

# 可执行建议
- 本次生成式总结未成功，请根据报告末尾的模型错误检查本地模型或备用服务后重试。

# 仍需核实
- 所有事实性主张及产品推荐都应回到原视频或外部资料核验。

# 原视频观看建议
只看部分：本次仅生成了规则提要，建议结合完整转写核对，或排除模型错误后重新生成。"""


def call_summary_provider(candidate: str, prompts: list[str], settings: dict[str, Any]) -> tuple[list[str], str] | None:
    if candidate == "openai" and os.environ.get(settings.get("openai_api_key_env", "OPENAI_API_KEY")):
        return [call_openai_responses(prompt, settings) for prompt in prompts], f"openai:{settings.get('openai_model', 'gpt-5.6')}"
    if candidate == "deepseek" and os.environ.get(settings.get("deepseek_api_key_env", "DEEPSEEK_API_KEY")):
        return [call_deepseek_compatible(prompt, settings) for prompt in prompts], f"deepseek:{settings.get('deepseek_model', 'deepseek-chat')}"
    if candidate == "transformers" and Path(settings.get("model_path", "")).exists():
        return call_transformers_many(prompts, settings), "transformers-local"
    if candidate == "ollama":
        return [call_ollama(prompt, settings) for prompt in prompts], "ollama-local"
    return None


def summarize(title: str, transcript: str) -> tuple[str, str, str]:
    settings = CONFIG.get("summary", {})
    limit = int(settings.get("max_input_chars", 30000))
    clipped = transcript[:limit]
    sections = split_transcript_sections(clipped)
    summary_groups = group_transcript_for_summary(clipped, int(settings.get("summary_chunk_chars", 6000)))
    chunk_prompts = [content_chunk_prompt(title, start, end, text) for start, end, text in summary_groups]
    section_prompts = [argument_section_prompt(title, timestamp, text) for timestamp, text in sections]
    stage_one_prompts = [*chunk_prompts, *section_prompts]
    provider = settings.get("provider", "auto").lower()
    errors = []

    candidates = [provider] if provider != "auto" else ["openai", "deepseek", "transformers", "ollama"]
    for candidate in candidates:
        try:
            stage_one_result = call_summary_provider(candidate, stage_one_prompts, settings)
            if stage_one_result is None:
                continue
            stage_one_outputs, provider_name = stage_one_result
            chunk_count = len(chunk_prompts)
            chunk_outputs = stage_one_outputs[:chunk_count]
            argument_outputs = stage_one_outputs[chunk_count:]
            note_chars = max(500, int(settings.get("summary_note_chars", 1500)))
            notes = "\n\n".join(
                f"## [{start}–{end}]\n{output[:note_chars]}"
                for (start, end, _), output in zip(summary_groups, chunk_outputs)
            )
            final_prompts = [
                main_content_from_notes_prompt(title, notes),
                overall_analysis_from_notes_prompt(title, notes),
                comment_prompt(title, notes),
            ]
            final_result = call_summary_provider(candidate, final_prompts, settings)
            if final_result is None:
                continue
            final_outputs, _ = final_result
            argument_blocks = "\n\n".join(
                f"## 时间段 [{timestamp}]\n{output}"
                for (timestamp, _), output in zip(sections, argument_outputs)
            )
            report = (
                f"# 内容精简版\n{final_outputs[0]}\n\n"
                f"# 论点与论据逐条分析\n{argument_blocks}\n\n"
                f"{final_outputs[1]}"
            )
            return report, clean_summary_output(final_outputs[2]), provider_name
        except Exception as exc:
            errors.append(f"{candidate}: {exc}")

    result = fallback_summary(title, clipped)
    if errors:
        result += "\n\n> 模型调用失败：" + "；".join(errors)
    return result, "这期视频提供了一种值得参考的个人视角，但其中的经验是否适用于不同处境，还需要结合自己的情况判断。相比直接接受结论，我更想进一步了解这些选择背后的适用条件和可能的例外。", "rule-fallback"


def process_job(job_id: str) -> None:
    client = BilibiliClient()
    job_dir = JOBS_DIR / job_id
    try:
        job = update_job(job_id, status="running", stage="metadata", progress=5, message="读取视频信息")
        bvid = client.extract_bvid(job["url"])
        meta = client.metadata(bvid)
        update_job(job_id, bvid=bvid, title=meta["title"], metadata=meta, progress=10)

        update_job(job_id, stage="subtitle", progress=15, message="检查现成字幕")
        transcript = client.subtitle(meta)
        source = "bilibili-subtitle" if transcript else "qwen3-asr-local"

        if not transcript:
            audio_path = job_dir / "audio.m4s"
            update_job(job_id, stage="download", progress=25, message="下载独立音频流")
            audio_info = client.download_audio(meta, audio_path)
            update_job(job_id, audio=audio_info, progress=35)

            update_job(job_id, stage="transcribe", progress=45, message="Qwen3-ASR 正在本地转写")
            transcript, language = transcribe_local(audio_path)
            update_job(job_id, language=language, progress=78)

        (job_dir / "transcript.txt").write_text(transcript, encoding="utf-8")
        update_job(job_id, transcript_source=source, stage="summarize", progress=82, message="生成内容总结与论证审查")
        summary, suggested_comment, provider = summarize(meta["title"], transcript)
        (job_dir / "summary.md").write_text(summary, encoding="utf-8")
        (job_dir / "comment.txt").write_text(suggested_comment, encoding="utf-8")

        update_job(
            job_id,
            status="completed",
            stage="completed",
            progress=100,
            message="报告已生成",
            summary_provider=provider,
            report_url=f"http://{HOST}:{PORT}/reports/{job_id}",
        )
    except Exception as exc:
        error_text = f"{type(exc).__name__}: {exc}"
        (job_dir / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
        update_job(job_id, status="failed", stage="failed", error=error_text, message="处理失败")


def worker_loop() -> None:
    while True:
        job_id = WORK_QUEUE.get()
        try:
            process_job(job_id)
        finally:
            WORK_QUEUE.task_done()


REPORT_STYLE = """
:root{color-scheme:light;--ink:#172033;--muted:#667085;--line:#e6e9ef;--accent:#fb7299;--panel:#fff}
*{box-sizing:border-box}body{margin:0;background:#f5f7fb;color:var(--ink);font:16px/1.72 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1000px;margin:0 auto;padding:40px 20px 80px}.hero,.card{background:var(--panel);border:1px solid var(--line);border-radius:18px;box-shadow:0 8px 30px rgba(26,39,72,.06)}
.hero{padding:28px 32px;margin-bottom:20px}.card{padding:26px 30px;margin-top:18px}h1{margin:0 0 10px;font-size:30px;line-height:1.25}h2{font-size:21px;margin:0 0 14px}.meta{color:var(--muted);font-size:14px}.pill{display:inline-block;padding:4px 10px;border-radius:999px;background:#fff0f5;color:#b42355;font-size:13px;margin-right:8px}
.progress{height:9px;background:#edf0f5;border-radius:99px;overflow:hidden;margin:18px 0 8px}.progress>i{display:block;height:100%;background:linear-gradient(90deg,#fb7299,#ff9ab7);width:var(--progress)}
.markdown,.transcript{word-break:break-word}.markdown h2{margin:28px 0 10px;font-size:20px}.markdown h2:first-child{margin-top:0}.markdown p{margin:8px 0}.markdown ul,.markdown ol{padding-left:24px}.markdown li{margin:7px 0}.markdown blockquote{margin:14px 0;padding:8px 14px;border-left:4px solid #f6a2bb;background:#fff6f9;color:#596174}.transcript{white-space:pre-wrap;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:14px;max-height:520px;overflow:auto;background:#fafbfc;border-radius:12px;padding:18px}
.comment-editor{width:100%;min-height:150px;margin:12px 0;padding:16px;border:1px solid var(--line);border-radius:12px;resize:vertical;background:#fafbfc;color:var(--ink);font:16px/1.7 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}.comment-actions{display:flex;align-items:center;gap:12px}.copy-status{color:var(--muted);font-size:14px}
.error{color:#b42318;background:#fff1f0;border-color:#ffc7c2}a{color:#356ae6;text-decoration:none}button{border:0;border-radius:10px;padding:9px 14px;background:#172033;color:#fff;cursor:pointer}@media(max-width:640px){.wrap{padding:18px 12px}.hero,.card{padding:20px}h1{font-size:24px}}
"""


def inline_markdown(value: str) -> str:
    escaped = html.escape(value)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    return escaped


def markdown_to_html(value: str) -> str:
    output: list[str] = []
    list_type: str | None = None

    def close_list() -> None:
        nonlocal list_type
        if list_type:
            output.append(f"</{list_type}>")
            list_type = None

    for raw_line in value.splitlines():
        line = raw_line.strip()
        if not line:
            close_list()
            continue
        if line.startswith("# "):
            close_list()
            output.append(f"<h2>{inline_markdown(line[2:])}</h2>")
            continue
        if line.startswith("## "):
            close_list()
            output.append(f"<h3>{inline_markdown(line[3:])}</h3>")
            continue
        if line.startswith("### "):
            close_list()
            output.append(f"<h4>{inline_markdown(line[4:])}</h4>")
            continue
        unordered = re.match(r"^[-*]\s+(.+)$", line)
        ordered = re.match(r"^\d+[.)]\s+(.+)$", line)
        if unordered or ordered:
            wanted = "ul" if unordered else "ol"
            if list_type != wanted:
                close_list()
                output.append(f"<{wanted}>")
                list_type = wanted
            output.append(f"<li>{inline_markdown((unordered or ordered).group(1))}</li>")
            continue
        close_list()
        if line.startswith("> "):
            output.append(f"<blockquote>{inline_markdown(line[2:])}</blockquote>")
        else:
            output.append(f"<p>{inline_markdown(line)}</p>")
    close_list()
    return "\n".join(output)


def transcript_to_html(value: str, video_url: str) -> str:
    escaped = html.escape(value)

    def link_timestamp(match: re.Match[str]) -> str:
        minutes, seconds = int(match.group(1)), int(match.group(2))
        target = f"{video_url.split('?', 1)[0]}?t={minutes * 60 + seconds}"
        return f'<a href="{html.escape(target)}" target="_blank" rel="noreferrer">[{minutes:02d}:{seconds:02d}]</a>'

    return re.sub(r"\[(\d{2,}):(\d{2})\]", link_timestamp, escaped)


def render_report(job: dict[str, Any]) -> str:
    job_dir = JOBS_DIR / job["id"]
    summary = (job_dir / "summary.md").read_text(encoding="utf-8") if (job_dir / "summary.md").exists() else ""
    transcript = (job_dir / "transcript.txt").read_text(encoding="utf-8") if (job_dir / "transcript.txt").exists() else ""
    suggested_comment = (job_dir / "comment.txt").read_text(encoding="utf-8") if (job_dir / "comment.txt").exists() else ""
    title = html.escape(job.get("title") or job.get("bvid") or "处理中")
    status = html.escape(job.get("message", ""))
    progress = int(job.get("progress", 0))
    source = html.escape(job.get("transcript_source", "等待中"))
    provider = html.escape(job.get("summary_provider", "等待中"))
    error_block = ""
    if job.get("error"):
        error_block = f'<section class="card error"><h2>处理失败</h2><div>{html.escape(job["error"])}</div></section>'
    done_blocks = ""
    if job.get("status") == "completed":
        comment_block = ""
        if suggested_comment:
            comment_block = f"""
            <section class="card"><h2>推荐评论</h2><div class="meta">可直接编辑，确认措辞后再发布到 B 站。</div>
            <textarea id="suggested-comment" class="comment-editor">{html.escape(suggested_comment)}</textarea>
            <div class="comment-actions"><button type="button" onclick="copySuggestedComment()">复制评论</button><span id="copy-status" class="copy-status"></span></div></section>
            <script>
            async function copySuggestedComment() {{
              const editor = document.querySelector('#suggested-comment');
              const status = document.querySelector('#copy-status');
              try {{
                await navigator.clipboard.writeText(editor.value);
                status.textContent = '已复制';
              }} catch (_) {{
                editor.select();
                document.execCommand('copy');
                status.textContent = '已复制';
              }}
            }}
            </script>"""
        done_blocks = f"""
        <section class="card"><h2>AI 内容分析</h2><div class="markdown">{markdown_to_html(summary)}</div></section>
        <section class="card"><h2>完整转写</h2><div class="transcript">{transcript_to_html(transcript, job.get('url', ''))}</div></section>
        {comment_block}
        """
    poll_script = "" if job.get("status") in {"completed", "failed"} else f"""
    <script>
    let previous = {progress};
    setInterval(async () => {{
      const response = await fetch('/api/jobs/{job['id']}');
      const job = await response.json();
      document.querySelector('.progress i').style.width = job.progress + '%';
      document.querySelector('#status').textContent = job.message || job.stage;
      if (job.status === 'completed' || job.status === 'failed') location.reload();
      previous = job.progress;
    }}, 2000);
    </script>"""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} · 本地视频分析</title><style>{REPORT_STYLE}</style></head>
    <body><main class="wrap"><section class="hero"><span class="pill">本地处理</span><span class="pill">{html.escape(job.get('status',''))}</span><h1>{title}</h1>
    <div class="meta">{html.escape(job.get('bvid',''))} · 转写：{source} · 总结：{provider}</div>
    <div class="progress" style="--progress:{progress}%"><i></i></div><div id="status">{status}</div></section>{error_block}{done_blocks}</main>{poll_script}</body></html>"""


def render_dashboard() -> str:
    with JOBS_LOCK:
        jobs = sorted(JOBS.values(), key=lambda item: item.get("created_at", ""), reverse=True)
    cards = "".join(
        f'<section class="card"><a href="/reports/{job["id"]}"><h2>{html.escape(job.get("title") or job.get("bvid") or job["id"])}</h2></a><div class="meta">{html.escape(job.get("status", ""))} · {html.escape(job.get("created_at", ""))}</div></section>'
        for job in jobs
    ) or '<section class="card">还没有任务。请在 B站视频页面点击“AI 总结”。</section>'
    return f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>本地视频分析</title><style>{REPORT_STYLE}</style></head><body><main class="wrap"><section class="hero"><h1>本地视频分析</h1><div class="meta">Qwen3-ASR · 一键转写与总结</div></section>{cards}</main></body></html>'


class Handler(BaseHTTPRequestHandler):
    server_version = "BiliLocalSummary/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        if sys.stdout is not None:
            sys.stdout.write(f"[{now_iso()}] {fmt % args}\n")
            sys.stdout.flush()

    def cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def send_json(self, value: Any, status: int = 200) -> None:
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.cors()
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, value: str, status: int = 200) -> None:
        body = value.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.cors()
        self.end_headers()

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            self.send_html(render_dashboard())
            return
        if path == "/api/health":
            summary_settings = CONFIG.get("summary", {})
            transformers_model_path = summary_settings.get("model_path", "")
            transformers_available = bool(transformers_model_path) and Path(transformers_model_path).exists()
            ollama_available = False
            try:
                ollama_url = summary_settings.get("ollama_url", "http://127.0.0.1:11434").rstrip("/")
                ollama_available = requests.get(ollama_url + "/api/version", timeout=1).ok
            except requests.RequestException:
                pass
            self.send_json({
                "ok": True,
                "service": "bili-local-summary",
                "queue": WORK_QUEUE.qsize(),
                "providers": {
                    "openai": bool(os.environ.get(summary_settings.get("openai_api_key_env", "OPENAI_API_KEY"))),
                    "deepseek": bool(os.environ.get(summary_settings.get("deepseek_api_key_env", "DEEPSEEK_API_KEY"))),
                    "local": transformers_available,
                    "transformers": transformers_available,
                    "ollama": ollama_available,
                },
            })
            return
        match = re.fullmatch(r"/api/jobs/([0-9a-f]+)", path)
        if match:
            with JOBS_LOCK:
                job = JOBS.get(match.group(1))
            self.send_json(public_job(job), 200) if job else self.send_json({"error": "任务不存在"}, 404)
            return
        match = re.fullmatch(r"/reports/([0-9a-f]+)", path)
        if match:
            with JOBS_LOCK:
                job = JOBS.get(match.group(1))
            self.send_html(render_report(job), 200) if job else self.send_html("任务不存在", 404)
            return
        self.send_json({"error": "Not found"}, 404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path != "/api/jobs":
            self.send_json({"error": "Not found"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            url = str(payload.get("url", ""))
            bvid = BilibiliClient.extract_bvid(url)
            job_id = uuid.uuid4().hex[:16]
            job = {
                "id": job_id,
                "url": url,
                "bvid": bvid,
                "title": str(payload.get("title", ""))[:200],
                "status": "queued",
                "stage": "queued",
                "progress": 0,
                "message": "等待本地 GPU 队列",
                "error": "",
                "created_at": now_iso(),
                "updated_at": now_iso(),
                "report_url": f"http://{HOST}:{PORT}/reports/{job_id}",
            }
            with JOBS_LOCK:
                JOBS[job_id] = job
                persist_job(job)
            WORK_QUEUE.put(job_id)
            self.send_json(public_job(job), 202)
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json({"error": str(exc)}, 400)
        except Exception as exc:
            self.send_json({"error": f"{type(exc).__name__}: {exc}"}, 500)


def start_ollama_in_background() -> None:
    try:
        ensure_ollama_running(CONFIG.get("summary", {}))
    except Exception as exc:
        if sys.stderr is not None:
            print(f"Ollama 后台启动失败：{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)


def main() -> None:
    restore_jobs()
    if CONFIG.get("summary", {}).get("provider", "auto").lower() == "ollama":
        threading.Thread(
            target=start_ollama_in_background,
            daemon=True,
            name="ollama-start",
        ).start()
    worker = threading.Thread(target=worker_loop, daemon=True, name="gpu-worker")
    worker.start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    if sys.stdout is not None:
        print(f"B站本地总结服务已启动：http://{HOST}:{PORT}", flush=True)
        print("按 Ctrl+C 停止。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
