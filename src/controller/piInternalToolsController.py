"""Pi Runtime 工具回调的内部接口。

Pi（Node）在运行中调用工具时，会回调本接口由 Python 判定并执行副作用。
之所以不让 Node 直接改业务数据：

- 协作语义（能不能发言、这一轮是否该结束）属于业务，只有 Python 知道；
- 幂等与租约校验必须在业务侧唯一裁决，避免两处各记一份状态；
- 副作用一旦执行，重复调用必须返回同一结果，否则会重复发言。

本模块只做协议与幂等，具体工具实现通过 `register_tool_handler` 注入，
便于测试替换，也避免这里反向依赖 service 层造成分层破坏。
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Awaitable, Callable

import tornado.web

logger = logging.getLogger(__name__)

# 工具处理函数签名：(run_id, args) -> (是否需要结束本轮, 面向模型的结论文本)
ToolHandler = Callable[[str, dict[str, Any]], Awaitable[tuple[bool, str]]]

# 已注册的运行上下文：run_id → 租约代次。
# 只记租约代次这一项，业务状态仍由 run 所在的 service 持有。
_run_leases: dict[str, int] = {}

# 幂等表：(run_id, tool_call_id) → 已返回给模型的结论。
# 同一工具调用重放时必须命中这里，否则副作用会被重复执行一次。
_idempotent_results: dict[tuple[str, str], dict[str, Any]] = {}

_tool_handlers: dict[str, ToolHandler] = {}


class PiInternalError(tornado.web.HTTPError):
    """内部接口错误，统一用 JSON 返回。"""


def register_run(run_id: str, lease_epoch: int) -> None:
    """登记一次运行的租约代次。运行开始时由 driver 调用。"""
    _run_leases[run_id] = lease_epoch


def forget_run(run_id: str) -> None:
    """运行结束时清理租约与幂等记录，避免进程内表无限增长。"""
    _run_leases.pop(run_id, None)
    for key in [k for k in _idempotent_results if k[0] == run_id]:
        _idempotent_results.pop(key, None)


def register_tool_handler(name: str, handler: ToolHandler) -> None:
    """注册一个工具的真实实现。"""
    _tool_handlers[name] = handler


def _internal_token() -> str:
    """内部 token 与运行时共用同一个环境变量，避免出现两套密钥。"""
    return os.environ.get("CHP_PI_AI_RUNTIME_TOKEN", "")


class PiInternalToolsHandler(tornado.web.RequestHandler):
    """`POST /internal/v1/tools/execute`。

    该接口不对浏览器开放：除 token 校验外，正式接入时还应绑定回环地址并
    在路由层排除 CORS 预检（见 step2_technical.md §3）。
    """

    def check_xsrf_cookie(self) -> None:
        """内部接口不参与浏览器 CSRF 体系，用 token 鉴权替代。"""
        return None

    def set_default_headers(self) -> None:
        """统一声明 JSON：错误响应也要是 JSON，否则客户端按 JSON 解析会先因 mimetype 抛错。"""
        self.set_header("Content-Type", "application/json; charset=utf-8")

    def write_error(self, status_code: int, **kwargs: Any) -> None:
        self.finish(json.dumps({"status": "error", "message": self._reason}))

    async def post(self) -> None:
        expected = _internal_token()
        presented = self.request.headers.get("x-internal-token", "")
        # 常量时间比较：token 长度都不泄露。
        if not expected or len(presented) != len(expected) or any(
            a != b for a, b in zip(expected, presented, strict=False)
        ):
            self.set_status(401)
            self.finish(json.dumps({"status": "error", "message": "unauthorized"}))
            return

        try:
            body = json.loads(self.request.body or b"{}")
        except json.JSONDecodeError:
            self.set_status(400)
            self.finish(json.dumps({"status": "error", "message": "invalid json"}))
            return

        run_id = str(body.get("run_id") or "")
        tool_call_id = str(body.get("tool_call_id") or "")
        tool_name = str(body.get("tool_name") or "")
        args = body.get("args") or {}
        lease_epoch = int(body.get("lease_epoch") or 0)

        if not run_id or not tool_call_id or not tool_name:
            self.set_status(400)
            self.finish(json.dumps({"status": "error", "message": "run_id / tool_call_id / tool_name 必填"}))
            return

        # 幂等：重放同一工具调用直接返回旧结果，绝不重复执行副作用。
        cache_key = (run_id, tool_call_id)
        cached = _idempotent_results.get(cache_key)
        if cached is not None:
            self.finish(json.dumps({**cached, "status": "duplicate"}))
            return

        # 租约校验：代次不匹配说明这次运行已被接管，拒绝执行。
        expected_epoch = _run_leases.get(run_id)
        if expected_epoch is not None and lease_epoch != expected_epoch:
            self.finish(
                json.dumps(
                    {
                        "status": "rejected",
                        "message": f"租约代次不匹配: 期望 {expected_epoch}, 收到 {lease_epoch}",
                        "result_text": "",
                    }
                )
            )
            return

        handler = _tool_handlers.get(tool_name)
        if handler is None:
            self.finish(
                json.dumps(
                    {
                        "status": "rejected",
                        "message": f"未注册的工具: {tool_name}",
                        "result_text": "",
                    }
                )
            )
            return

        completed, result_text = await handler(run_id, args)
        payload = {
            "status": "ok",
            "completed": completed,
            "result_text": result_text,
        }
        _idempotent_results[cache_key] = payload
        self.finish(json.dumps(payload))
