# 本地偏好示例（可提交的占位文件）

> 状态：example（本地偏好模板）

复制为 `project-preferences.local.md` 后填写本机信息。该文件已被 Git 忽略（`.docs/**/*.local.md`）。

**禁止**在这里写密码、Token、私钥、真实用户数据或含凭证的完整连接串。

```markdown
# 本机开发环境

## 仓库与解释器
- 仓库路径：/path/to/repo
- 虚拟环境：/path/to/repo/.venv（Python 3.x）

## 本地服务
- 后端：http://127.0.0.1:8180
- Mock LLM：http://127.0.0.1:<port>

## 调试方式
- 后端前台启动命令：
- 只看某模块日志：

## 环境注意事项
- 例：本机 `python3` 非 .venv 解释器，脚本需显式用 `.venv/bin/python3`
- 例：沙盒内跑 `tests/api` 需要提权（绑定 127.0.0.1 端口）
```
