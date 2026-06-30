from __future__ import annotations

import sys
import uuid
from pathlib import Path

from locust import constant, events, task
from locust import HttpUser

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    sp = str(p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from loadtests.common.config_center import LoadtestConfigCenter


_CENTER = LoadtestConfigCenter.get()
_HTTP_CFG = _CENTER.speech_recognitions_http()

_DEFAULT_HOST = str(_HTTP_CFG.base_url).rstrip("/")
_DEFAULT_PATH = f"/api/sdk/v1/{_HTTP_CFG.org}/{_HTTP_CFG.app}/speech/recognitions"
_DEFAULT_HEADERS = {
    k: v
    for k, v in (getattr(_HTTP_CFG, "headers", {}) or {}).items()
    if k.lower() != "content-type"
}

_RECOGNITION_USERNAME = str(_HTTP_CFG.username)
_AUDIO_FILE_PATH = str(_HTTP_CFG.audio_file_path)
_AUDIO_FORMAT = str(_HTTP_CFG.audio_format)
_AUDIO_SAMPLE_RATE = str(_HTTP_CFG.audio_sample_rate)
_AUDIO_BITS_PER_SAMPLE = str(_HTTP_CFG.audio_bits_per_sample)
_AUDIO_CHANNELS = str(_HTTP_CFG.audio_channels)
_REQUEST_ID_PREFIX = str(_HTTP_CFG.request_id_prefix)


@events.init_command_line_parser.add_listener
def _add_cli_args(parser):
    parser.add_argument(
        "--recognition-username",
        type=str,
        default=_RECOGNITION_USERNAME,
        help="语音识别压测使用的 username。",
    )
    parser.add_argument(
        "--audio-file-path",
        type=str,
        default=_AUDIO_FILE_PATH,
        help="语音识别压测使用的音频文件路径。",
    )
    parser.add_argument(
        "--audio-format",
        type=str,
        default=_AUDIO_FORMAT,
        help="语音识别压测使用的音频格式。",
    )
    parser.add_argument(
        "--audio-sample-rate",
        type=str,
        default=_AUDIO_SAMPLE_RATE,
        help="语音识别压测使用的音频采样率。",
    )
    parser.add_argument(
        "--audio-bits-per-sample",
        type=str,
        default=_AUDIO_BITS_PER_SAMPLE,
        help="语音识别压测使用的音频位深。",
    )
    parser.add_argument(
        "--audio-channels",
        type=str,
        default=_AUDIO_CHANNELS,
        help="语音识别压测使用的音频声道数。",
    )
    parser.add_argument(
        "--request-id-prefix",
        type=str,
        default=_REQUEST_ID_PREFIX,
        help="语音识别压测 X-REQUEST-ID 前缀。",
    )


@events.test_start.add_listener
def _on_test_start(environment, **kwargs):
    del kwargs
    global _RECOGNITION_USERNAME, _AUDIO_FILE_PATH, _AUDIO_FORMAT
    global _AUDIO_SAMPLE_RATE, _AUDIO_BITS_PER_SAMPLE, _AUDIO_CHANNELS, _REQUEST_ID_PREFIX

    opts = getattr(environment, "parsed_options", None)
    if opts is None:
        return

    cli_username = str(getattr(opts, "recognition_username", "") or "").strip()
    cli_audio_file_path = str(getattr(opts, "audio_file_path", "") or "").strip()
    cli_audio_format = str(getattr(opts, "audio_format", "") or "").strip()
    cli_audio_sample_rate = str(getattr(opts, "audio_sample_rate", "") or "").strip()
    cli_audio_bits_per_sample = str(getattr(opts, "audio_bits_per_sample", "") or "").strip()
    cli_audio_channels = str(getattr(opts, "audio_channels", "") or "").strip()
    cli_request_id_prefix = str(getattr(opts, "request_id_prefix", "") or "").strip()

    if cli_username:
        _RECOGNITION_USERNAME = cli_username
    if cli_audio_file_path:
        _AUDIO_FILE_PATH = cli_audio_file_path
    if cli_audio_format:
        _AUDIO_FORMAT = cli_audio_format
    if cli_audio_sample_rate:
        _AUDIO_SAMPLE_RATE = cli_audio_sample_rate
    if cli_audio_bits_per_sample:
        _AUDIO_BITS_PER_SAMPLE = cli_audio_bits_per_sample
    if cli_audio_channels:
        _AUDIO_CHANNELS = cli_audio_channels
    if cli_request_id_prefix:
        _REQUEST_ID_PREFIX = cli_request_id_prefix


class SpeechRecognitionsUser(HttpUser):
    abstract = False

    host = _DEFAULT_HOST
    wait_time = constant(0)

    def on_start(self):
        self.path = _DEFAULT_PATH
        self.username = _RECOGNITION_USERNAME
        audio_path = Path(_AUDIO_FILE_PATH)
        if not audio_path.is_absolute():
            audio_path = ROOT / audio_path
        self.audio_path = audio_path
        self.audio_format = _AUDIO_FORMAT
        self.audio_sample_rate = _AUDIO_SAMPLE_RATE
        self.audio_bits_per_sample = _AUDIO_BITS_PER_SAMPLE
        self.audio_channels = _AUDIO_CHANNELS
        self.request_id_prefix = _REQUEST_ID_PREFIX
        self.headers = _DEFAULT_HEADERS.copy()

        if not self.audio_path.exists():
            raise RuntimeError(f"语音识别音频文件不存在: {self.audio_path}")
        self.audio_bytes = self.audio_path.read_bytes()

    @task
    def speech_recognitions(self):
        request_id = f"{self.request_id_prefix}-{uuid.uuid4().hex}"
        headers = {**self.headers, "X-REQUEST-ID": request_id}

        data = {
            "username": self.username,
            "audio.format": self.audio_format,
            "audio.sampleRate": self.audio_sample_rate,
            "audio.bitsPerSample": self.audio_bits_per_sample,
            "audio.channels": self.audio_channels,
        }
        files = {
            "file": (self.audio_path.name, self.audio_bytes, f"audio/{self.audio_format}"),
        }

        with self.client.post(
            self.path,
            data=data,
            files=files,
            headers=headers,
            name="speech_recognitions",
            catch_response=True,
            timeout=10,
        ) as resp:
            if resp.status_code >= 400:
                snippet = (resp.text or "")[:300]
                resp.failure(
                    f"speech_recognitions failed: status={resp.status_code}, url={resp.url}, "
                    f"request_id={request_id}, body={snippet}"
                )
                return

            body = None
            try:
                body = resp.json()
            except Exception:
                body = None

            if isinstance(body, dict):
                code = body.get("code")
                if code not in (None, 0, 200, "0", "200"):
                    snippet = str(body)[:300]
                    resp.failure(
                        f"speech_recognitions failed: status={resp.status_code}, url={resp.url}, "
                        f"request_id={request_id}, code={code}, body={snippet}"
                    )
