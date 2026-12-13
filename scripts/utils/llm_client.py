#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/utils/llm_client.py
跨脚本共享的 LLM 客户端基建 (OpenAI 兼容 Chat Completions 协议)。

设计目标 (对应执行计划 Phase 1 W5-6):
  1. 为 llm_scriptgen.py (知识科普) 与 hotspot_scriptgen.py (热点快剪) 提供统一 LLM 调用入口;
  2. 仅依赖 requests (核心层已声明), 不引入 openai SDK, 适配任意 OpenAI 兼容端点
     (DeepSeek / 通义 / 本地 vLLM / OneAPI 网关等);
  3. 数据诚信承诺 (延续审计 A3): 调用失败一律显式 LLMError 并携带真实状态码与安全诊断
     元数据 (错误类别/顶层键名/长度), 严禁向调用方返回编造的"模型输出";
  4. 安全要求 (P1): 错误信息绝不拼接原始响应体, 上游回显的 API Key / Bearer Token
     等凭证一律掩码, 防止经调用方日志二次泄露。

环境变量:
  AVS_LLM_API_KEY   LLM API Key (必需; 未配置时真实调用直接 LLMError, 测试可注入假 client)
  AVS_LLM_BASE_URL  OpenAI 兼容 base_url (默认 https://api.deepseek.com/v1)
  AVS_LLM_MODEL     模型名 (默认 deepseek-chat)
  AVS_LLM_TIMEOUT   单次请求超时秒数 (默认 120)

用法:
  from utils.llm_client import LLMClient
  client = LLMClient()                      # 读取环境变量
  text = client.chat([{"role": "user", "content": "..."}])
  data = client.chat_json([...])            # 自动剥离 ```json 围栏并解析
"""

import os
import re
import json
import time
from typing import Any, Dict, List, Optional

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TIMEOUT = float(os.environ.get("AVS_LLM_TIMEOUT", "120"))

# 响应体/原始文本摘要截断长度 (错误信息用人话可读, 不刷屏)
_TEXT_EXCERPT_LEN = 300

# 错误信息脱敏: 严禁把上游回显的 API Key / Bearer Token 透传到调用方日志
_REDACTION_MASK = "<已脱敏>"
_REDACTION_PATTERNS = (
    # Authorization 头原文与各种 Bearer / Basic 凭证
    re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/=]{4,}"),
    # 常见厂商密钥前缀 (OpenAI/DeepSeek/Anthropic/Google/GitHub/AWS 等)
    re.compile(r"\bsk-[A-Za-z0-9\-_]{4,}"),
    re.compile(r"\bsk-proj-[A-Za-z0-9\-_]{4,}"),
    re.compile(r"\bsk-ant-[A-Za-z0-9\-_]{4,}"),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{10,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    # key/token/secret/password 等敏感字段的 "字段: 值" 或 JSON 键值形态
    re.compile(
        r"(?i)([\"']?[A-Za-z0-9_.\-]*(?:api[_\-]?key|apikey|access[_\-]?token"
        r"|refresh[_\-]?token|auth[_\-]?token|token|secret|password|passwd|pwd"
        r"|authorization|credential)[\"']?\s*[:=]\s*)"
        r"(\"[^\"]*\"|'[^']*'|[^\s,;&}\]]+)"
    ),
)


def redact_secrets(text: Any) -> str:
    """脱敏任意文本: 掩码 Bearer/Basic 凭证、sk-* 等密钥与 key/token/secret 字段值。"""
    if text is None:
        return ""
    out = str(text)
    for pattern in _REDACTION_PATTERNS:
        if pattern.groups >= 2:
            # 保留敏感字段名, 仅掩码其值 (便于定位问题而不泄露凭证)
            out = pattern.sub(lambda m: m.group(1) + _REDACTION_MASK, out)
        else:
            out = pattern.sub(_REDACTION_MASK, out)
    return out


def _safe_error_metadata(resp: Any) -> str:
    """构造错误诊断元数据: 仅状态码 + 错误类别 + 顶层键名 + 长度, 不含任何响应体内容。

    上游 4xx/5xx 常在响应体里回显请求头 (含 Authorization), 因此这里绝不拼接原始
    响应体; 解析 JSON 时也只取 error.type / error.code 这类枚举字段, 且二次脱敏。
    """
    parts: List[str] = []
    status = getattr(resp, "status_code", None)
    if status is not None:
        parts.append(f"status={status}")

    raw = ""
    try:
        raw = resp.text or ""
    except Exception:  # noqa: BLE001 - 响应体不可读时不影响诊断信息输出
        raw = ""
    if raw:
        parts.append(f"body_length={len(raw)}")

    try:
        data = resp.json()
    except Exception:  # noqa: BLE001 - 非 JSON 响应体属常见情况, 静默降级
        data = None

    if isinstance(data, dict):
        parts.append("top_level_keys=" + ",".join(sorted(str(k) for k in data.keys())))
        err = data.get("error")
        if isinstance(err, dict):
            for field in ("type", "code", "status"):
                value = err.get(field)
                if isinstance(value, (str, int)) and str(value).strip():
                    parts.append(f"error.{field}={redact_secrets(str(value).strip())[:80]}")
        elif isinstance(err, str) and err.strip():
            parts.append(f"error={redact_secrets(err.strip())[:80]}")

    return "; ".join(parts) if parts else "<无可用诊断信息>"


class LLMError(Exception):
    """LLM 调用失败 (未配置凭证 / 网络错误 / HTTP 非 2xx / 响应结构不符 / JSON 解析失败)。

    设计原则 (延续审计 A3 数据诚信): 模型不可用时必须显式报错,
    由调用方决定降级策略 (跳过该话题/终止流水线); 严禁伪造模型输出。
    """


class LLMClient:
    """OpenAI 兼容 Chat Completions 客户端 (session 可注入, 便于离线测试)。"""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
        session: Any = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("AVS_LLM_API_KEY", "").strip()
        self.base_url = (base_url or os.environ.get("AVS_LLM_BASE_URL", "").strip() or DEFAULT_BASE_URL).rstrip("/")
        self.model = model or os.environ.get("AVS_LLM_MODEL", "").strip() or DEFAULT_MODEL
        self.timeout = timeout if timeout is not None else DEFAULT_TIMEOUT
        # session 注入点: 生产环境为 requests.Session; 测试可注入伪 session
        self._session = session

    # -- 内部工具 -----------------------------------------------------------

    def _get_session(self) -> Any:
        if self._session is not None:
            return self._session
        import requests  # 延迟导入: --help 等无需 requests 的场景不被阻断
        return requests.Session()

    def _require_api_key(self) -> None:
        if not self.api_key:
            raise LLMError(
                "未配置 LLM API Key: 请设置环境变量 AVS_LLM_API_KEY "
                "(对应端点的 API Key; 未配置时按数据诚信原则拒绝发起调用, 绝不伪造输出)"
            )

    def _post_chat_completions(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """POST {base_url}/chat/completions, 返回响应 JSON; 任何失败显式 LLMError。"""
        self._require_api_key()
        session = self._get_session()
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            resp = session.post(url, headers=headers, json=payload, timeout=self.timeout)
        except Exception as e:  # noqa: BLE001 - 网络层异常统一收敛为 LLMError
            raise LLMError(f"LLM 网络请求失败: {type(e).__name__}: {e}")

        status = getattr(resp, "status_code", None)
        if status is not None and not (200 <= int(status) < 300):
            # 安全要求: 绝不拼接原始响应体 (上游可能回显 Authorization/API Key),
            # 只输出状态码、错误类别、顶层键名与长度等安全诊断元数据。
            raise LLMError(f"LLM HTTP 错误: {_safe_error_metadata(resp)}")

        try:
            data = resp.json()
        except Exception as e:  # noqa: BLE001
            raise LLMError(f"LLM 响应 JSON 解析失败: {type(e).__name__}: {redact_secrets(e)[:_TEXT_EXCERPT_LEN]}")

        if not isinstance(data, dict) or not isinstance(data.get("choices"), list) or not data["choices"]:
            raise LLMError(
                "LLM 响应结构不符预期 (缺少 choices): "
                f"{_safe_error_metadata(resp)}; 实际类型={type(data).__name__}"
            )
        return data

    # -- 公开 API -----------------------------------------------------------

    def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> str:
        """对话补全, 返回助手文本内容; 失败显式 LLMError (绝不返回编造文本)。"""
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        data = self._post_chat_completions(payload)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"LLM 响应缺少 message.content: {e}")
        if not isinstance(content, str) or not content.strip():
            raise LLMError("LLM 返回内容为空 (拒绝将空输出当作有效生成结果)")
        return content

    def chat_json(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.4,
        max_tokens: int = 4096,
    ) -> Any:
        """对话补全并解析为 JSON; 自动剥离 ```json ... ``` 围栏。

        解析失败显式 LLMError (携带原始文本摘要), 调用方决定重试或降级。
        """
        content = self.chat(messages, temperature=temperature, max_tokens=max_tokens)
        text = content.strip()
        if text.startswith("```"):
            # 剥离 ```json / ``` 围栏 (兼容首行 language 标记)
            lines = text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        try:
            return json.loads(text)
        except ValueError as e:
            raise LLMError(
                f"LLM 输出不是合法 JSON: {e}\n原始文本摘要: {text[:_TEXT_EXCERPT_LEN]}"
            )


def now_iso() -> str:
    """本地时区 ISO8601 时间戳 (审计留痕用)。"""
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")
