#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tests/test_llm_client.py
scripts/utils/llm_client.py 单元测试 (完全离线, 注入伪 session, 零网络):

1. 正常返回 (chat / chat_json 含 ```json 围栏剥离)
2. HTTP 非 2xx -> LLMError (仅安全诊断元数据: 状态码/错误类别/顶层键名/长度)
3. 非法 JSON -> LLMError
4. 响应缺少 choices -> LLMError (回归: 修复前此处抛 NameError)
5. 自定义 base_url (含环境变量 AVS_LLM_BASE_URL / AVS_LLM_MODEL 覆盖与尾斜杠归一)
6. 未配置 API Key / 网络异常 / 空内容等边界
7. 错误信息脱敏 (P1 安全回归: 响应体回显的 sk-* / Bearer 凭证不得透传)
8. 无厂商前缀自定义密钥 (第 2 轮复核): 4 条路径 + 2 条加固路径均不得回显该标记
"""

import os
import sys
import json
import traceback
import unittest
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(PROJECT_ROOT, "scripts")
for _p in (PROJECT_ROOT, SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from utils.llm_client import (  # noqa: E402
    LLMClient,
    LLMError,
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    _TEXT_EXCERPT_LEN,
)


class FakeResponse:
    """最小 requests.Response 替身: 仅暴露 status_code / text / json()。

    与真实 requests 保持一致: 只给 text 时 json() 会尝试解析该文本 (解析失败抛
    ValueError), 从而忠实覆盖"错误响应体是 JSON / 是纯文本"两种上游形态。
    """

    def __init__(self, status_code=200, payload=None, text=None, json_error=None):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error
        self.text = text if text is not None else (
            "" if payload is None else str(payload)
        )

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        if self._payload is None:
            # 无预置 payload 时按 requests 语义解析 text
            return json.loads(self.text)
        return self._payload


class FakeSession:
    """记录调用参数的伪 session, 按队列返回预置响应或抛异常。"""

    def __init__(self, responses=None, raise_error=None):
        self._responses = list(responses or [])
        self._raise_error = raise_error
        self.calls = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append(
            {"url": url, "headers": headers, "json": json, "timeout": timeout}
        )
        if self._raise_error is not None:
            raise self._raise_error
        if not self._responses:
            raise AssertionError("FakeSession 响应队列已空")
        return self._responses.pop(0)


def ok_payload(content="你好，这是模型输出"):
    return {
        "id": "chatcmpl-test",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
    }


def make_client(session, **kwargs):
    kwargs.setdefault("api_key", "test-key-not-real")
    kwargs.setdefault("base_url", "http://127.0.0.1:8788/v1")
    kwargs.setdefault("model", "local-test-model")
    return LLMClient(session=session, **kwargs)


class TestChatHappyPath(unittest.TestCase):

    def test_chat_returns_content_and_posts_expected_request(self):
        session = FakeSession([FakeResponse(200, ok_payload("你好"))])
        client = make_client(session)

        self.assertEqual(client.chat([{"role": "user", "content": "hi"}]), "你好")

        self.assertEqual(len(session.calls), 1)
        call = session.calls[0]
        self.assertEqual(call["url"], "http://127.0.0.1:8788/v1/chat/completions")
        self.assertEqual(call["headers"]["Authorization"], "Bearer test-key-not-real")
        self.assertEqual(call["json"]["model"], "local-test-model")
        self.assertEqual(call["json"]["messages"], [{"role": "user", "content": "hi"}])
        self.assertEqual(call["timeout"], client.timeout)

    def test_chat_json_plain_and_fenced(self):
        session = FakeSession([
            FakeResponse(200, ok_payload('{"a": 1}')),
            FakeResponse(200, ok_payload('```json\n{"b": 2}\n```')),
        ])
        client = make_client(session)

        self.assertEqual(client.chat_json([{"role": "user", "content": "x"}]), {"a": 1})
        self.assertEqual(client.chat_json([{"role": "user", "content": "x"}]), {"b": 2})


class TestErrorPaths(unittest.TestCase):

    def test_http_non_2xx_raises_llm_error_with_status_and_metadata(self):
        long_body = "x" * (_TEXT_EXCERPT_LEN + 500)
        session = FakeSession([FakeResponse(429, text=long_body)])
        client = make_client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("429", msg)
        # P1 安全要求: 不再拼接原始响应体, 只给长度等元数据
        self.assertIn("body_length", msg)
        self.assertNotIn("x" * 50, msg)
        self.assertLess(len(msg), _TEXT_EXCERPT_LEN + 100)

    def test_http_error_reports_only_whitelisted_metadata(self):
        payload = {
            "error": {"type": "rate_limit_exceeded", "code": "insufficient_quota", "message": "slow down"},
            "request_id": "req-abc",
        }
        session = FakeSession([FakeResponse(429, payload)])
        client = make_client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("status=429", msg)
        self.assertIn("error.type=rate_limit_exceeded", msg)
        self.assertIn("error.code=insufficient_quota", msg)
        self.assertIn("root_type=dict", msg)
        # 第 2 轮收口: 顶层键名本身可能就是回显密钥, 一律不输出
        self.assertNotIn("top_level_keys", msg)
        self.assertNotIn("request_id", msg)
        self.assertNotIn("req-abc", msg)
        self.assertNotIn("slow down", msg)

    def test_http_error_unknown_enum_values_dropped(self):
        """P1-2 回归: error.type / error.code 不在已知白名单内时一律丢弃 (即使形如标识符)。"""
        payload = {
            "error": {
                "type": "someVendorCustomType",
                "code": "429",
                "message": "slow down",
            }
        }
        session = FakeSession([FakeResponse(429, payload)])
        client = make_client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("status=429", msg)
        self.assertNotIn("error.type=", msg)
        self.assertNotIn("error.code=", msg)
        self.assertNotIn("someVendorCustomType", msg)

    def test_http_error_redacts_echoed_api_key_in_body(self):
        """P1 回归: 上游 4xx 回显 Authorization/API Key 时不得透传到异常文本。"""
        secret_key = "sk-test-secret-token-12345"
        bearer_value = "abcdef"
        echoed = (
            '{"error": {"type": "invalid_request_error", "message": "bad key",'
            ' "received_authorization": "Bearer ' + bearer_value + '",'
            ' "api_key": "' + secret_key + '"}}'
        )
        session = FakeSession([FakeResponse(401, text=echoed)])
        client = make_client(session, api_key=secret_key)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("401", msg)
        self.assertIn("invalid_request_error", msg)
        self.assertNotIn(secret_key, msg)
        self.assertNotIn("sk-test", msg)
        self.assertNotIn(bearer_value, msg)
        self.assertNotIn("bad key", msg)

    def test_missing_choices_redacts_secrets_in_response(self):
        """P1 回归: 200 但缺 choices 且响应含敏感标记时, 异常文本不得含原文。"""
        secret_key = "sk-test-secret-token-12345"
        bearer_value = "abcdef"
        payload = {
            "id": "chatcmpl-x",
            "echoed_headers": {"Authorization": "Bearer " + bearer_value},
            "api_key": secret_key,
            "access_token": "tok-live-98765",
            "note": "no choices here",
        }
        session = FakeSession([FakeResponse(200, payload)])
        client = make_client(session, api_key=secret_key)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("choices", msg)
        self.assertIn("root_type=dict", msg)
        self.assertNotIn("top_level_keys", msg)
        self.assertNotIn(secret_key, msg)
        self.assertNotIn("sk-test", msg)
        self.assertNotIn(bearer_value, msg)
        self.assertNotIn("tok-live-98765", msg)
        self.assertNotIn("no choices here", msg)
        self.assertNotIn("echoed_headers", msg)
        self.assertNotIn("access_token", msg)

    def test_redact_secrets_masks_common_patterns(self):
        from utils.llm_client import redact_secrets

        cases = [
            "Authorization: Bearer abcdef",
            "key sk-test-secret-token-12345 leaked",
            '{"api_key": "sk-abc123456"}',
            "token=ghp_abcdefghij1234567890",
            '{"password": "hunter2"}',
            '{"client_secret": "s3cr3t-value"}',
        ]
        for raw in cases:
            masked = redact_secrets(raw)
            for leaked in ("abcdef", "sk-test-secret-token-12345", "sk-abc123456",
                           "ghp_abcdefghij1234567890", "hunter2", "s3cr3t-value"):
                self.assertNotIn(leaked, masked, msg=f"{raw!r} -> {masked!r}")

    def test_redact_secrets_keeps_benign_text(self):
        from utils.llm_client import redact_secrets

        benign = "LLM HTTP 错误: status=429; body_length=42; error.type=rate_limit_exceeded"
        self.assertEqual(redact_secrets(benign), benign)
        self.assertEqual(redact_secrets(None), "")

    def test_invalid_json_raises_llm_error(self):
        session = FakeSession([
            FakeResponse(200, json_error=ValueError("Expecting value: line 1 column 1")),
        ])
        client = make_client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        self.assertIn("JSON", str(ctx.exception))

    def test_missing_choices_raises_llm_error_not_name_error(self):
        """回归用例: 修复前此处引用未定义常量 _ERROR_BODY_EXCERPT, 抛 NameError。"""
        session = FakeSession([
            FakeResponse(200, {"id": "x", "object": "chat.completion"}),
        ])
        client = make_client(session)

        try:
            client.chat([{"role": "user", "content": "hi"}])
        except NameError as e:  # pragma: no cover - 缺陷回归时直接失败
            self.fail(f"缺少 choices 时抛出了 NameError 而非 LLMError: {e}")
        except LLMError as e:
            self.assertIn("choices", str(e))
        else:  # pragma: no cover
            self.fail("缺少 choices 时未抛出 LLMError")

    def test_empty_choices_list_raises_llm_error(self):
        session = FakeSession([FakeResponse(200, {"choices": []})])
        client = make_client(session)
        with self.assertRaises(LLMError):
            client.chat([{"role": "user", "content": "hi"}])

    def test_non_dict_payload_raises_llm_error(self):
        session = FakeSession([FakeResponse(200, ["not-a-dict"])])
        client = make_client(session)
        with self.assertRaises(LLMError):
            client.chat([{"role": "user", "content": "hi"}])

    def test_missing_message_content_raises_llm_error(self):
        session = FakeSession([FakeResponse(200, {"choices": [{"index": 0}]})])
        client = make_client(session)
        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        self.assertIn("content", str(ctx.exception))

    def test_empty_content_rejected(self):
        session = FakeSession([FakeResponse(200, ok_payload("   "))])
        client = make_client(session)
        with self.assertRaises(LLMError):
            client.chat([{"role": "user", "content": "hi"}])

    def test_chat_json_invalid_body_raises_llm_error(self):
        session = FakeSession([FakeResponse(200, ok_payload("这不是 JSON"))])
        client = make_client(session)
        with self.assertRaises(LLMError) as ctx:
            client.chat_json([{"role": "user", "content": "hi"}])
        self.assertIn("JSON", str(ctx.exception))

    def test_network_exception_converged_to_llm_error(self):
        session = FakeSession(raise_error=ConnectionError("connection refused"))
        client = make_client(session)
        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        # 第 2 轮收口: 只输出异常类名, 不把 str(e) 的 URL/Header 回显塞进异常
        self.assertIn("ConnectionError", msg)
        self.assertNotIn("connection refused", msg)

    def test_missing_api_key_refused_without_network_call(self):
        session = FakeSession([FakeResponse(200, ok_payload())])
        client = make_client(session, api_key="")
        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        self.assertIn("AVS_LLM_API_KEY", str(ctx.exception))
        self.assertEqual(session.calls, [])  # 绝不发起请求


class TestOpaqueKeyNeverLeaks(unittest.TestCase):
    """第 2 轮复核回归: 无厂商前缀的自定义密钥 (如 customOpaqueMarker987654) 也不得出现在
    任何 LLMError 文本中 —— 覆盖评审点名的 4 条路径。
    """

    MARKER = "customOpaqueMarker987654"

    def _client(self, session, **kwargs):
        kwargs.setdefault("base_url", "http://127.0.0.1:8788/v1")
        kwargs.setdefault("model", "local-test-model")
        return LLMClient(session=session, api_key=self.MARKER, **kwargs)

    def _assert_no_marker(self, message, extra_forbidden=()):
        self.assertNotIn(self.MARKER, message)
        self.assertNotIn(self.MARKER.lower(), message.lower())
        for token in extra_forbidden:
            self.assertNotIn(token, message)

    def test_1_missing_choices_with_marker_as_top_level_key(self):
        """路径 1: HTTP 200 缺 choices, 标记作为响应顶层键名出现。"""
        payload = {self.MARKER: "value-under-opaque-key", "id": "chatcmpl-x"}
        session = FakeSession([FakeResponse(200, payload)])
        client = self._client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("choices", msg)
        self.assertIn("root_type=dict", msg)
        self._assert_no_marker(msg, extra_forbidden=("value-under-opaque-key",))

    def test_2_http_401_string_error_echoing_marker(self):
        """路径 2: HTTP 401 且 error 为字符串, 字符串内回显标记。"""
        payload = {"error": f"invalid credential {self.MARKER} rejected"}
        session = FakeSession([FakeResponse(401, payload)])
        client = self._client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("status=401", msg)
        self._assert_no_marker(msg, extra_forbidden=("invalid credential", "rejected"))

    def test_3_network_exception_text_containing_marker(self):
        """路径 3: 网络层异常 str(e) 含标记 (如 URL 里带 key 的网关)。"""
        err = ConnectionError(
            f"Failed to reach http://127.0.0.1:8788/v1?api_key={self.MARKER}"
        )
        session = FakeSession(raise_error=err)
        client = self._client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("ConnectionError", msg)
        self._assert_no_marker(msg, extra_forbidden=("Failed to reach", "127.0.0.1"))

    def test_4_chat_json_invalid_json_output_containing_marker(self):
        """路径 4: chat_json 收到含标记的非法 JSON 模型输出。"""
        session = FakeSession([
            FakeResponse(200, ok_payload(f'{{"token": "{self.MARKER}", broken')),
        ])
        client = self._client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat_json([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("JSON", msg)
        self.assertIn("text_length=", msg)
        self._assert_no_marker(msg, extra_forbidden=("broken", "原始文本摘要"))

    def test_5_marker_never_leaks_via_error_type_or_code_fields(self):
        """加固: 标记若被塞进 error.type / error.code 也须丢弃 (白名单校验)。"""
        payload = {
            "error": {
                "type": self.MARKER,
                "code": f"code-{self.MARKER}",
                "message": f"bad key {self.MARKER}",
            }
        }
        session = FakeSession([FakeResponse(403, payload)])
        client = self._client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("status=403", msg)
        self.assertNotIn("error.type=", msg)
        self.assertNotIn("error.code=", msg)
        self._assert_no_marker(msg, extra_forbidden=("bad key",))

    def test_6_marker_never_leaks_from_json_parse_failure_body(self):
        """加固: 200 但响应体非 JSON 且正文含标记时, 只报类名与长度。"""
        body = f"<html>upstream said: {self.MARKER}</html>"
        session = FakeSession([FakeResponse(200, text=body)])
        client = self._client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("JSON", msg)
        self.assertIn("body_length=", msg)
        self._assert_no_marker(msg, extra_forbidden=("upstream said",))

    def test_7_marker_never_leaks_via_traceback_of_connection_error(self):
        """P1-1 回归: 网络层异常 str(e) 含标记时, 完整 traceback 堆栈文本也不得含标记。"""
        err = ConnectionError(
            f"Failed to reach http://127.0.0.1:8788/v1?api_key={self.MARKER}"
        )
        session = FakeSession(raise_error=err)
        client = self._client(session)

        try:
            client.chat([{"role": "user", "content": "hi"}])
            self.fail("未抛出 LLMError")  # pragma: no cover
        except LLMError as e:
            self.assertIn("ConnectionError", str(e))
            self.assertIsNone(e.__cause__)
            self.assertIsNone(e.__context__)
            self._assert_no_marker(
                traceback.format_exc(),
                extra_forbidden=("Failed to reach", "127.0.0.1"),
            )

    def test_8_marker_never_leaks_via_traceback_of_value_error(self):
        """P1-1 回归: JSON 解析 / chat_json 抛 ValueError 时, 完整堆栈文本也不得含标记。"""
        session = FakeSession([
            FakeResponse(200, json_error=ValueError(f"bad json near {self.MARKER}")),
            FakeResponse(200, ok_payload(f'{{"token": "{self.MARKER}", broken')),
        ])
        client = self._client(session)

        try:
            client.chat([{"role": "user", "content": "hi"}])
            self.fail("未抛出 LLMError")  # pragma: no cover
        except LLMError as e:
            self.assertIn("JSON", str(e))
            self.assertIsNone(e.__cause__)
            self.assertIsNone(e.__context__)
            self._assert_no_marker(traceback.format_exc(), extra_forbidden=("bad json near",))

        try:
            client.chat_json([{"role": "user", "content": "hi"}])
            self.fail("未抛出 LLMError")  # pragma: no cover
        except LLMError as e:
            self.assertIn("JSON", str(e))
            self.assertIn("text_length=", str(e))
            self.assertIsNone(e.__cause__)
            self.assertIsNone(e.__context__)
            self._assert_no_marker(traceback.format_exc(), extra_forbidden=("broken",))

    def test_9_third_party_marker_in_401_error_code_never_leaks(self):
        """P1-2 回归: 401 响应把第三方无前缀标记塞进 error.code, 白名单外一律丢弃。"""
        third_party = "thirdPartyOpaqueMarker13579"
        payload = {
            "error": {
                "type": "authentication_error",
                "code": third_party,
                "message": f"invalid key {third_party}",
            }
        }
        session = FakeSession([FakeResponse(401, payload)])
        client = self._client(session)

        with self.assertRaises(LLMError) as ctx:
            client.chat([{"role": "user", "content": "hi"}])
        msg = str(ctx.exception)
        self.assertIn("status=401", msg)
        self.assertIn("error.type=authentication_error", msg)
        self.assertNotIn("error.code=", msg)
        self.assertNotIn(third_party, msg)
        self.assertNotIn(third_party.lower(), msg.lower())
        self._assert_no_marker(msg, extra_forbidden=("invalid key",))


class TestBaseUrlAndEnvConfig(unittest.TestCase):

    def test_custom_base_url_trailing_slash_normalized(self):
        session = FakeSession([FakeResponse(200, ok_payload("ok"))])
        client = make_client(session, base_url="http://127.0.0.1:8788/v1/")

        self.assertEqual(client.base_url, "http://127.0.0.1:8788/v1")
        client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(
            session.calls[0]["url"], "http://127.0.0.1:8788/v1/chat/completions"
        )

    def test_env_vars_configure_endpoint(self):
        env = {
            "AVS_LLM_API_KEY": "env-key",
            "AVS_LLM_BASE_URL": "http://127.0.0.1:8788/v1",
            "AVS_LLM_MODEL": "env-model",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            session = FakeSession([FakeResponse(200, ok_payload("ok"))])
            client = LLMClient(session=session)

            self.assertEqual(client.api_key, "env-key")
            self.assertEqual(client.base_url, "http://127.0.0.1:8788/v1")
            self.assertEqual(client.model, "env-model")

            client.chat([{"role": "user", "content": "hi"}])
            self.assertEqual(
                session.calls[0]["url"], "http://127.0.0.1:8788/v1/chat/completions"
            )
            self.assertEqual(session.calls[0]["json"]["model"], "env-model")

    def test_explicit_args_override_env_vars(self):
        env = {
            "AVS_LLM_API_KEY": "env-key",
            "AVS_LLM_BASE_URL": "http://env-host:1234/v1",
            "AVS_LLM_MODEL": "env-model",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            client = LLMClient(
                api_key="arg-key",
                base_url="http://arg-host:9999/v1",
                model="arg-model",
                timeout=7,
                session=FakeSession(),
            )
            self.assertEqual(client.api_key, "arg-key")
            self.assertEqual(client.base_url, "http://arg-host:9999/v1")
            self.assertEqual(client.model, "arg-model")
            self.assertEqual(client.timeout, 7)

    def test_defaults_when_env_absent(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            client = LLMClient(session=FakeSession())
            self.assertEqual(client.base_url, DEFAULT_BASE_URL)
            self.assertEqual(client.model, DEFAULT_MODEL)
            self.assertEqual(client.api_key, "")


if __name__ == "__main__":
    unittest.main()
