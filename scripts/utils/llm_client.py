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
     元数据 (错误类别/响应长度), 严禁向调用方返回编造的"模型输出";
  4. 安全要求 (P1): 错误信息只输出固定受控字段 (状态码/响应长度/JSON 根类型/白名单
     枚举), 绝不拼接原始响应体或模型输出原文; 上游回显的 API Key / Bearer Token 等
     凭证一律掩码, 实例当前密钥另做字面量兜底抹除, 防止经调用方日志二次泄露。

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

# 原始文本摘要截断长度 (仅保留为历史常量; 错误信息已不再拼接任何响应/输出原文)
_TEXT_EXCERPT_LEN = 300

# 错误信息脱敏: 严禁把上游回显的 API Key / Bearer Token 透传到调用方日志
_REDACTION_MASK = "<已脱敏>"

# 白名单枚举值的合法形态: 纯标识 (如 rate_limit_exceeded / invalid_api_key)
_ENUM_VALUE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,48}$")

# 已知常见 OpenAI/API 错误码/类型白名单 (严格匹配, 封闭集合):
# 只有落在此集合内的 error.type / error.code 才会被带出, 任何未知值一律丢弃,
# 杜绝上游在 error.code 里塞入自由文本 (如第三方无前缀密钥标记) 被原样回显。
_KNOWN_ERROR_ENUMS = frozenset({
    "invalid_request_error",
    "authentication_error",
    "permission_error",
    "rate_limit_error",
    "server_error",
    "api_error",
    "invalid_api_key",
    "insufficient_quota",
    "model_not_found",
    "context_length_exceeded",
    "rate_limit_exceeded",
    "bad_request",
    "unauthorized",
    "forbidden",
    "not_found",
    "internal_error",
    "service_unavailable",
})

# 按字面量兜底抹除密钥的最小长度 (过短的字面量替换会误伤正常文案)
_MIN_LITERAL_SECRET_LEN = 6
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


def _mask_literal(text: Any, secrets: Any = ()) -> str:
    """兜底掩码: 把实例当前密钥等字面量从文本中整段抹掉。

    与 redact_secrets 的"模式识别"互补: 无厂商前缀的自定义密钥 (如
    `customOpaqueMarker987654`) 无法靠前缀规则识别, 只能按字面量精确抹除。
    """
    out = redact_secrets(text)
    for secret in secrets or ():
        if isinstance(secret, str) and len(secret) >= _MIN_LITERAL_SECRET_LEN:
            out = out.replace(secret, _REDACTION_MASK)
    return out


def _root_type_name(data: Any) -> str:
    """JSON 根类型归类 (固定受控枚举, 不含任何响应内容)。"""
    if isinstance(data, dict):
        return "dict"
    if isinstance(data, list):
        return "list"
    if isinstance(data, str):
        return "str"
    return "other"


def _safe_enum_value(value: Any, api_key: str = "") -> Optional[str]:
    """仅当值属于已知错误码/类型白名单集合时返回, 否则丢弃。

    白名单目的: 只保留 `rate_limit_exceeded` / `invalid_api_key` 这类已知短枚举,
    杜绝上游把自由文本 (含回显的凭证或用户数据) 塞进 error.type / error.code。
    严格枚举匹配: 任何不在 _KNOWN_ERROR_ENUMS 内的值一律返回 None (归类为未知),
    即使它符合标识符字符形态 (如第三方无前缀密钥标记 customOpaqueMarker987654)。
    """
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not _ENUM_VALUE_RE.match(candidate):
        return None
    if candidate not in _KNOWN_ERROR_ENUMS:
        return None
    if api_key and (api_key in candidate or api_key.lower() in candidate.lower()):
        return None
    # 兜底: 若该值本身触发凭证模式 (如被塞进 sk-xxx), 一并丢弃
    if redact_secrets(candidate) != candidate:
        return None
    return candidate


def _response_length_note(resp: Any) -> str:
    """响应体长度说明 (仅数字, 不含任何原文)。"""
    try:
        return f"body_length={len(resp.text or '')}"
    except Exception:  # noqa: BLE001 - 响应体不可读时降级为固定说明
        return "body_length=<不可读>"


def _safe_error_metadata(resp: Any, api_key: str = "") -> str:
    """构造错误诊断元数据: 仅固定受控字段, 绝不含响应体内容。

    允许输出的字段是封闭集合: HTTP 状态码、响应体长度、JSON 根类型, 以及
    经白名单校验的 error.type / error.code 短枚举。响应顶层键名 (键名本身可能
    就是回显的密钥)、error.message 等自由文本一律不输出。
    """
    parts: List[str] = []

    status = getattr(resp, "status_code", None)
    if status is not None:
        parts.append(f"status={status}")

    raw = ""
    try:
        raw = resp.text or ""
    except Exception:  # noqa: BLE001 - 响应体不可读时不影响其余诊断字段
        raw = ""
    if raw:
        parts.append(f"body_length={len(raw)}")

    try:
        data = resp.json()
    except Exception:  # noqa: BLE001 - 非 JSON 响应体属常见情况, 静默降级
        data = None

    parts.append(f"root_type={_root_type_name(data)}")

    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            for field in ("type", "code"):
                safe = _safe_enum_value(err.get(field), api_key)
                if safe:
                    parts.append(f"error.{field}={safe}")

    return "; ".join(parts)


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

    def _raise_safe(self, message: str) -> None:
        """统一出口: 抛出前对消息做兜底字面量掩码, 确保永不含实例当前密钥。

        `from None` 切断隐式异常链 (__context__/__cause__): 底层 ConnectionError /
        ValueError / JSONDecodeError 的 str(e) 可能携带 URL / 请求头 / 响应体回显的
        敏感标记, 若保留异常链, traceback.format_exc() 的完整堆栈文本会再次泄漏。
        各调用点均已把 raise 移出 except 块, 使 __context__ 真正为 None。
        """
        raise LLMError(_mask_literal(message, (self.api_key,))) from None

    def _post_chat_completions(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """POST {base_url}/chat/completions, 返回响应 JSON; 任何失败显式 LLMError。"""
        self._require_api_key()
        session = self._get_session()
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        network_error: Optional[str] = None
        try:
            resp = session.post(url, headers=headers, json=payload, timeout=self.timeout)
        except Exception as e:  # noqa: BLE001 - 网络层异常统一收敛为 LLMError
            # 安全要求: 只输出异常类名; str(e) 可能携带完整 URL / 请求头回显
            network_error = f"LLM 网络请求失败: {type(e).__name__}"
        if network_error is not None:
            # 在 except 块之外抛出, 避免底层异常被挂到 LLMError.__context__
            self._raise_safe(network_error)

        status = getattr(resp, "status_code", None)
        if status is not None and not (200 <= int(status) < 300):
            # 安全要求: 绝不拼接原始响应体 (上游可能回显 Authorization/API Key),
            # 只输出状态码/长度/根类型与白名单枚举等固定受控字段。
            self._raise_safe(f"LLM HTTP 错误: {_safe_error_metadata(resp, self.api_key)}")

        data: Any = None
        json_error: Optional[str] = None
        try:
            data = resp.json()
        except Exception as e:  # noqa: BLE001
            # 安全要求: 只输出异常类名与响应长度, 不截取任何原始响应文本片段
            json_error = (
                "LLM 响应 JSON 解析失败: "
                f"{type(e).__name__}; {_response_length_note(resp)}"
            )
        if json_error is not None:
            self._raise_safe(json_error)

        if not isinstance(data, dict) or not isinstance(data.get("choices"), list) or not data["choices"]:
            self._raise_safe(
                "LLM 响应结构不符预期 (缺少 choices): "
                f"{_safe_error_metadata(resp, self.api_key)}"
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
        content: Any = None
        content_error: Optional[str] = None
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            # 安全要求: 只输出异常类名, 不回显响应结构内容
            content_error = f"LLM 响应缺少 message.content: {type(e).__name__}"
        if content_error is not None:
            self._raise_safe(content_error)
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

        解析失败显式 LLMError (只带固定说明与文本长度), 调用方决定重试或降级。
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
        parse_error: Optional[str] = None
        parsed: Any = None
        try:
            parsed = json.loads(text)
        except ValueError as e:
            # 安全要求: 绝不截取拼接模型输出的原始文本片段 (可能含凭证/用户数据)
            parse_error = (
                f"LLM 输出不是合法 JSON: {type(e).__name__}; text_length={len(text)}"
            )
        if parse_error is not None:
            self._raise_safe(parse_error)
        return parsed


def now_iso() -> str:
    """本地时区 ISO8601 时间戳 (审计留痕用)。"""
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")
