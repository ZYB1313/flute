"""七条破坏性门禁用的**真实 HTTP** 假上游服务。

为什么必须是真的 HTTP，而不是 httpx.MockTransport
---------------------------------------------
门禁 3 要验证「base_url 指向 sleep 10 秒的假服务 → 6 秒切断 → **上游连接确实被
关闭**」。「连接被关闭」是一个 **TCP 层**的事实：网关 abort 后，上游那一侧要能
**观测到**对端断开。MockTransport 是同进程内的函数调用，根本没有 TCP 连接，只能
证明「我们调了 response.aclose()」，证明不了「上游真的看到连接断了」。

所以这里在测试进程内用 uvicorn 起一个**真实的** HTTP 服务（绑 127.0.0.1 随机端口），
用 starlette 的 ``request.is_disconnected()`` 在服务端检测客户端是否断开 —— 那才是
「连接被关闭」的可观测证据。

行为由 ``mode`` 控制，而不是路径
---------------------------
网关总是请求 ``{base_url}/chat/completions``，路径是固定的，没法靠路径区分行为。
所以用一个进程级可变的 ``mode``：测试在发请求前设好。门禁里的并发场景（5、7）所有
并发请求走**同一个** mode（排队是网关侧靠 upstream_max_concurrency=1 制造的，不需要
上游配合），所以共享 mode 是安全的。

这个文件是测试专用工具，放在 tests/ 下（项目纪律：测试专用代码留在测试工具里，
不进生产类）。
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route


def _free_port() -> int:
    """向 OS 要一个空闲端口。

    Returns:
        int: 一个当前空闲的 TCP 端口号。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _sse(text: str) -> str:
    """把一段文本编成 SSE data 帧。

    Args:
        text: 增量文本。

    Returns:
        str: 一帧 ``data: {...}\\n\\n``。
    """
    payload = {"choices": [{"delta": {"content": text}}]}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


_SSE_DONE = "data: [DONE]\n\n"


def _sse_usage(prompt: int, completion: int) -> str:
    """编一帧带 usage 的 SSE（C7：token 来自响应体）。

    Args:
        prompt: 输入 token。
        completion: 输出 token。

    Returns:
        str: 一帧 SSE。
    """
    payload = {
        "choices": [],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@dataclass
class _State:
    """假上游的可变状态（一个服务实例一份）。

    Attributes:
        mode: 当前行为，见 :class:`FakeUpstreamServer` 的文档。
        requests: 收到的请求数。
        disconnections: 服务端**检测到客户端断开**的次数（门禁 3 的核心证据）。
        slow_seconds: ``slow`` 模式下睡多久才吐首字。
        seen_auth: 收到的 Authorization 头（断言网关发的是解密后的明文 Key）。
        bodies: 收到的请求体（断言 stream=true 等）。
    """

    mode: str = "ok"
    requests: int = 0
    disconnections: int = 0
    slow_seconds: float = 10.0
    seen_auth: list[str] = field(default_factory=list)
    bodies: list[dict[str, object]] = field(default_factory=list)


class FakeUpstreamServer:
    """一个跑在子线程里的真实 HTTP 假上游。

    支持的 ``mode``：

    * ``ok`` —— 正常吐两段 delta + usage + done。
    * ``slow`` —— 先睡 ``slow_seconds`` 秒才吐首字（门禁 3：触发 6s 首字超时）。
      睡的时候**轮询客户端是否断开**，断开就计数并返回 —— 这就是「上游连接确实被
      关闭」的服务端证据。
    * ``429`` —— 直接返回 429（门禁：A8 降档、A9 可重试）。
    * ``401`` —— 直接返回 401（门禁 1：Key 填错）。
    * ``break`` —— 吐一段 delta 后**硬断开**连接（门禁 6：流中途断连）。
    * ``500`` —— 返回 500（A9 可重试的 5xx）。

    Attributes:
        base_url: 上游根地址，填进通道的 ``base_url``。
        state: 可变状态，测试读它做断言。
    """

    def __init__(self) -> None:
        """建服务（还没启动）。"""
        self.state = _State()
        self._port = _free_port()
        self.base_url = f"http://127.0.0.1:{self._port}/v1"
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------
    # HTTP handler
    # ------------------------------------------------------------------
    async def _handle_chat(self, request: Request) -> object:
        """``POST /v1/chat/completions`` 的处理器。

        Args:
            request: 传入请求。

        Returns:
            object: 一个 Starlette 响应。
        """
        self.state.requests += 1
        self.state.seen_auth.append(request.headers.get("authorization", ""))
        try:
            raw = await request.body()
            self.state.bodies.append(json.loads(raw.decode("utf-8")))
        except (ValueError, UnicodeDecodeError):
            self.state.bodies.append({})

        mode = self.state.mode
        if mode == "401":
            # 不回显 Authorization：真实上游也不会，且回显会让「Key 是否泄露」的
            # 断言失真。
            return JSONResponse({"error": {"message": "invalid api key"}}, status_code=401)
        if mode == "429":
            return JSONResponse({"error": {"message": "rate limited"}}, status_code=429)
        if mode == "500":
            return JSONResponse({"error": {"message": "boom"}}, status_code=500)
        if mode == "slow":
            return StreamingResponse(self._slow_stream(request), media_type="text/event-stream")
        if mode == "break":
            return StreamingResponse(self._break_stream(), media_type="text/event-stream")
        # ok
        return StreamingResponse(self._ok_stream(), media_type="text/event-stream")

    async def _ok_stream(self) -> AsyncIterator[str]:
        """正常流：两段 delta + usage + done（完整文本是「你好」）。

        刻意**不做**驻留与并发计数：本服务只用于**顺序**场景的证明（门禁 1 的 401
        路径、门禁 3 的断开检测），这两类都是单个请求的时间行为，真实 HTTP 才能证明
        （MockTransport 证明不了 TCP 连接被对端观测到关闭）。

        并发类门禁（2/5/7）走编排层的 mock harness：那里 ``upstream.requests == 1``
        已经完整证明了「第 2、3 条从未到达上游」—— 既然没到达，上游就不可能返回
        429，无需再在真实 HTTP 上赌并发时序。实测在真实 HTTP 上并发三路会偶发首字
        超时（线程化 uvicorn 的调度抖动），把它当验收判据会引入 flaky。

        Yields:
            AsyncIterator[str]: SSE 帧。
        """
        yield _sse("你")
        yield _sse("好")
        yield _sse_usage(11, 7)
        yield _SSE_DONE

    async def _slow_stream(self, request: Request) -> AsyncIterator[str]:
        """慢流：睡 ``slow_seconds`` 才吐首字，客户端断开时被 Starlette 取消（门禁 3）。

        为什么用「捕获取消」而不是 ``request.is_disconnected()`` 轮询
        ----------------------------------------------------------
        实测踩过：Starlette 的 ``StreamingResponse`` 在流式响应期间会并行跑一个
        ``listen_for_disconnect`` 任务，它**独占**了 ASGI 的 receive 通道。所以
        body 迭代器里调 ``request.is_disconnected()`` 永远读不到断开消息（那条消息
        被监听任务先消费了），轮询恒为 False。客户端真正断开时，Starlette 的做法是
        **取消** body 迭代器所在的任务 —— 于是 ``asyncio.CancelledError`` 才是服务端
        能观测到的、唯一可靠的「对端关闭」信号。

        Args:
            request: 请求（这里保留形参以匹配 handler 签名；断开靠取消检测，不靠它）。

        Yields:
            AsyncIterator[str]: 若客户端没断开，睡满后吐一段 delta + done。
        """
        _ = request  # 断开靠 CancelledError 检测，见 docstring；request 仅为签名一致。
        try:
            await asyncio.sleep(self.state.slow_seconds)
        except asyncio.CancelledError:
            # 客户端在睡满之前断开了（网关的首字超时 abort 了连接）—— 这正是门禁 3
            # 要观测的「上游连接确实被关闭」。计数后按取消协议重新抛出，不吞。
            self.state.disconnections += 1
            raise
        yield _sse("太晚了")
        yield _SSE_DONE

    async def _break_stream(self) -> AsyncIterator[str]:
        """吐一段后硬断开（门禁 6：流中途断连）。

        Yields:
            AsyncIterator[str]: 一段 delta，然后抛异常中断流。

        Raises:
            RuntimeError: 模拟连接被对端重置。
        """
        yield _sse("前半")
        # 抛异常会让 starlette 中断响应、关闭连接，客户端那边表现为流中途断开。
        raise RuntimeError("simulated upstream disconnect")

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> None:
        """在子线程里启动服务，并等它真的能接受连接。

        Raises:
            RuntimeError: 10 秒内没起来。
        """
        app = Starlette(routes=[Route("/v1/chat/completions", self._handle_chat, methods=["POST"])])
        # ws="none" 是必需的，不只是省内存：uvicorn 建 Config 时会导入 websocket
        # 协议实现，而本项目装的 websockets 版本在导入 ``websockets.legacy`` 时抛
        # DeprecationWarning。pyproject.toml 里
        # ``filterwarnings = ["error::DeprecationWarning"]`` 会把它升级成错误，于是
        # 这个与门禁毫无关系的警告会在线程里冒出来，让用真实 HTTP 的门禁（1、3）以
        # ERROR 收场。假上游只提供 HTTP SSE，用不到 websocket，直接关掉；
        # lifespan 同理（这个 Starlette app 没有 lifespan 处理器）。
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=self._port,
            log_level="warning",
            ws="none",
            lifespan="off",
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()

        # 轮询直到端口能连上（server.started 在无请求循环时也可能还没置位，直接探
        # TCP 最可靠）。
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self._port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("假上游 10 秒内未启动")

    def set_mode(self, mode: str, *, slow_seconds: float = 10.0) -> None:
        """设置下一次（及之后）请求的行为。

        Args:
            mode: 见类文档。
            slow_seconds: ``slow`` 模式睡多久才吐首字（用于触发 A2 首字超时）。
        """
        self.state.mode = mode
        self.state.slow_seconds = slow_seconds

    def reset_counters(self) -> None:
        """清零全部计数（每个门禁用例之间隔离）。"""
        self.state.requests = 0
        self.state.disconnections = 0
        self.state.seen_auth.clear()
        self.state.bodies.clear()

    def stop(self) -> None:
        """停服务并 join 线程。"""
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        self._server = None
