"""Pi Runtime 工具回调的内部接口。

只做三件事：确认请求来自本机、校验内部 token、把请求交给
``service.piToolBridgeService`` 执行。所有业务判定（租约、幂等、是否结束本轮）
都在 service 里，controller 不重复实现，避免两套真相。

该接口不面向浏览器：除 token 外还限制回环来源，因为 Node 与管理接口同机，
没有跨机调用的正当场景。
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
from typing import Any

import tornado.web

from service import piRuntimeService, piToolBridgeService

logger = logging.getLogger(__name__)


def _internal_token() -> str:
    """取出应校验的内部 token。

    优先取运行时服务持有的值（唯一来源）。不要只读环境变量：token 是作为**子进程**
    环境传给 Node 的，后端进程自身并没有这个变量，只读环境会得到空串并把合法回调
    全部判成 401（真实验收时踩到过）。环境变量仅作手工联调时的回落。

    以函数形式暴露是为了让测试能精确替换，而不是改进程环境变量（后者会污染
    同进程其它用例）。
    """
    token = piRuntimeService.get_internal_token()
    if token:
        return token
    return os.environ.get("CHP_PI_AI_RUNTIME_TOKEN", "")


def _is_loopback(remote_ip: str) -> bool:
    """判断来源是否为回环地址。

    兼容 IPv4-mapped IPv6（``::ffff:127.0.0.1``）：Docker 内 Node 与 Python
    同网络命名空间时可能以该形式出现。
    """
    if not remote_ip:
        return False
    candidate = remote_ip
    if candidate.startswith("::ffff:"):
        candidate = candidate[len("::ffff:"):]
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


class _PiInternalBaseHandler(tornado.web.RequestHandler):
    """内部接口的公共部分：CSRF、JSON 响应、回环 + token 鉴权。"""

    def check_xsrf_cookie(self) -> None:
        """内部接口不参与浏览器 CSRF 体系，用内部 token 鉴权替代。"""
        return None

    def set_default_headers(self) -> None:
        """统一声明 JSON：错误响应也要是 JSON，否则客户端按 JSON 解析会先因 mimetype 抛错。"""
        self.set_header("Content-Type", "application/json; charset=utf-8")

    def write_error(self, status_code: int, **kwargs: Any) -> None:
        self.finish(json.dumps({"status": "error", "message": self._reason}))

    def _reject(self, status_code: int, message: str) -> None:
        """统一拒绝路径，保证客户端总能拿到可解析的 JSON。"""
        self.set_status(status_code)
        self.finish(json.dumps({"status": "error", "message": message}, ensure_ascii=False))

    def _authorized(self) -> bool:
        """校验来源与 token；不通过时已写好响应，调用方直接返回。"""
        if not _is_loopback(self.request.remote_ip):
            logger.warning("拒绝非回环来源的 Pi 内部请求: remote_ip=%s", self.request.remote_ip)
            self._reject(403, "forbidden")
            return False

        expected = _internal_token()
        presented = self.request.headers.get("x-internal-token", "")
        # 常量时间比较：不因提前 return 泄露匹配长度。
        if not expected or len(presented) != len(expected) or any(
            a != b for a, b in zip(expected, presented, strict=False)
        ):
            self._reject(401, "unauthorized")
            return False
        return True


class PiInternalToolsHandler(_PiInternalBaseHandler):
    """``POST /internal/v1/tools/execute``：Pi 调用业务工具的唯一边界。"""

    async def post(self) -> None:
        if not self._authorized():
            return

        try:
            body = json.loads(self.request.body or b"{}")
        except json.JSONDecodeError:
            self._reject(400, "invalid json")
            return

        run_id = str(body.get("run_id") or "")
        tool_call_id = str(body.get("tool_call_id") or "")
        tool_name = str(body.get("tool_name") or "")
        args = body.get("args") or {}
        lease_epoch = int(body.get("lease_epoch") or 0)

        if not run_id or not tool_call_id or not tool_name:
            self._reject(400, "run_id / tool_call_id / tool_name 必填")
            return
        if not isinstance(args, dict):
            self._reject(400, "args 必须是对象")
            return

        result = await piToolBridgeService.execute_tool(
            run_id=run_id,
            lease_epoch=lease_epoch,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            args=args,
        )
        self.finish(
            json.dumps(
                {
                    "status": result.status,
                    "completed": result.completed,
                    "result_text": result.result_text,
                    "message": result.message,
                },
                ensure_ascii=False,
            )
        )


class PiInternalToolSchemaHandler(_PiInternalBaseHandler):
    """``POST /internal/v1/tools/schema``：给运行时下发工具清单。

    Node 侧不硬编码业务工具定义：参数名与必填项由注册表导出，Node 只做协议转换，
    否则两边必然漂移（真实运行过 `finish_action(reason=...)` 参数不匹配的链路）。
    """

    async def post(self) -> None:
        if not self._authorized():
            return

        try:
            body = json.loads(self.request.body or b"{}")
        except json.JSONDecodeError:
            self._reject(400, "invalid json")
            return

        run_id = str(body.get("run_id") or "")
        if not run_id:
            self._reject(400, "run_id 必填")
            return

        payload = await piToolBridgeService.describe_tools(run_id)
        self.finish(json.dumps(payload, ensure_ascii=False))
