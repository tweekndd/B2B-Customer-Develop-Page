"""
OpenAI Compatible Provider（V5.0 新增）

兼容所有 OpenAI API 格式的服务：
  - DeepSeek / Qwen / Moonshot / GLM / Custom
通过 api_key + base_url + model 即可接入。

base_url 支持两种形式：
  - https://api.deepseek.com        → 自动拼接 /chat/completions
  - https://.../chat/completions    → 直接使用
"""
import json
import logging
from typing import List, Optional, Dict, Any, AsyncGenerator

import httpx

from app.llm.registry import chat_url, model_ids, models_url

from app.llm.exceptions import (
    LLMAuthenticationError,
    LLMConnectionError,
    LLMContentError,
    LLMError,
    LLMModelUnavailableError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from app.llm.providers.base import BaseLLMProvider, LLMChatResult

logger = logging.getLogger("llm.openai_compatible")

# 模块级共享 httpx 客户端，复用连接池
_shared_client: Optional[httpx.AsyncClient] = None


def _get_shared_client(timeout: float = 60.0) -> httpx.AsyncClient:
    """获取或创建共享的 httpx.AsyncClient（连接池复用）"""
    global _shared_client
    if _shared_client is None or _shared_client.is_closed:
        _shared_client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            limits=httpx.Limits(
                max_connections=20,
                max_keepalive_connections=10,
                keepalive_expiry=30,
            ),
        )
    return _shared_client


class OpenAICompatibleProvider(BaseLLMProvider):
    """OpenAI 兼容协议 Provider"""

    def _build_url(self) -> str:
        url = chat_url(self.base_url)
        if not url:
            raise LLMError("未配置 Base URL")
        return url

    def _build_headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _extract_error_reason(exc: "httpx.HTTPStatusError") -> str:
        try:
            body = exc.response.json()
            err = body.get("error")
            if isinstance(err, dict):
                return err.get("message", "")
            return str(err) or ""
        except Exception:
            return exc.response.text[:100]

    def _classify_http_error(self, exc: "httpx.HTTPStatusError") -> None:
        status = exc.response.status_code
        reason = self._extract_error_reason(exc)
        if status in (401, 403):
            raise LLMAuthenticationError(f"API Key 无效或无权限（HTTP {status}）: {reason}")
        if status == 429:
            raise LLMRateLimitError(f"请求频率受限（HTTP 429）: {reason}")
        if status in (500, 502, 503, 504):
            raise LLMModelUnavailableError(f"模型/服务暂不可用（HTTP {status}）: {reason}")
        raise LLMConnectionError(f"HTTP {status}: {reason}")

    async def _post(
        self,
        payload: Dict[str, Any],
        model: str,
    ) -> LLMChatResult:
        client = _get_shared_client(self.timeout)
        try:
            response = await client.post(
                self._build_url(),
                headers=self._build_headers(),
                json=payload,
            )
        except httpx.TimeoutException as e:
            raise LLMTimeoutError(f"请求超时（>{self.timeout}s）") from e
        except httpx.HTTPError as e:
            raise LLMConnectionError(f"网络请求失败: {e}") from e

        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            self._classify_http_error(e)

        # 限制响应大小（防 OOM）
        content_length = response.headers.get("content-length")
        if content_length and int(content_length) > 10 * 1024 * 1024:  # 10MB
            raise LLMContentError("模型响应过大（>10MB），拒绝处理")

        try:
            data = response.json()
            content = data["choices"][0]["message"].get("content", "")
            finish_reason = data["choices"][0].get("finish_reason", "")
        except (KeyError, IndexError, ValueError) as e:
            raise LLMContentError(f"无法解析模型响应: {e}") from e

        return LLMChatResult(
            content=content,
            finish_reason=finish_reason,
            model=model,
            raw=data,
        )

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 4096,
    ) -> LLMChatResult:
        model = model or self.default_model
        if not self.api_key:
            raise LLMAuthenticationError("未配置 API Key")
        if not model:
            raise LLMError("未配置模型")

        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        return await self._post(payload, model)

    async def chat_stream(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 4096,
    ) -> AsyncGenerator[str, None]:
        """流式对话：逐段 yield 文本增量（OpenAI 兼容 SSE）。

        与 chat() 使用同一份配置（api_key/base_url/model），仅请求 stream=true。
        异常同样归类为 LLMError 子类抛出，由调用方决定展示。
        """
        model = model or self.default_model
        if not self.api_key:
            raise LLMAuthenticationError("未配置 API Key")
        if not model:
            raise LLMError("未配置模型")

        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        client = _get_shared_client(self.timeout)
        try:
            async with client.stream(
                "POST",
                self._build_url(),
                headers=self._build_headers(),
                json=payload,
            ) as response:
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as e:
                    self._classify_http_error(e)

                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        if data_str == "[DONE]":
                            break
                        continue
                    try:
                        chunk = json.loads(data_str)
                    except (json.JSONDecodeError, ValueError):
                        continue
                    # 部分厂商在流里返回错误对象
                    if isinstance(chunk, dict) and "error" in chunk:
                        err = chunk["error"]
                        msg = err.get("message", "") if isinstance(err, dict) else str(err)
                        raise LLMContentError(f"模型流式返回错误: {msg}")
                    try:
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        piece = delta.get("content")
                        if piece:
                            yield piece
                    except (AttributeError, IndexError, TypeError):
                        continue
        except httpx.TimeoutException as e:
            raise LLMTimeoutError(f"请求超时（>{self.timeout}s）") from e
        except httpx.HTTPError as e:
            raise LLMConnectionError(f"网络请求失败: {e}") from e

    async def test_connection(self, model: Optional[str] = None) -> str:
        """发送 "Hello" 测试消息，返回实际使用的模型名"""
        model = model or self.default_model
        messages = [{"role": "user", "content": "Hello"}]
        # 推理模型（如 DeepSeek reasoner 系）会先把输出 token 用于思考
        # （reasoning_content），max_tokens 太小会导致正式回复为空，
        # 被误判为“模型返回空内容”。这里给足预算再判断。
        result = await self.chat(messages, model=model, max_tokens=512)
        if not result.content.strip():
            raise LLMContentError("模型返回空内容，连接测试失败")
        return result.model or model

    async def list_models(self) -> List[str]:
        """通过 OpenAI 兼容的 GET /models 获取当前 Key 可用模型。"""
        if not self.api_key:
            raise LLMAuthenticationError("未配置 API Key")
        client = _get_shared_client(self.timeout)
        try:
            response = await client.get(models_url(self.base_url), headers=self._build_headers())
            response.raise_for_status()
            return model_ids(response.json())
        except httpx.TimeoutException as e:
            raise LLMTimeoutError(f"获取模型列表超时（>{self.timeout}s）") from e
        except httpx.HTTPStatusError as e:
            self._classify_http_error(e)
        except (httpx.HTTPError, ValueError) as e:
            raise LLMConnectionError(f"获取模型列表失败: {e}") from e
        return []
