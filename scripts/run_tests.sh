#!/usr/bin/env bash

# TeamAgent Test Runner Script
# Supports:
#   1. Fast parallel tests (default)
#   2. Coverage reports (--cov)
#   3. Arbitrary pytest passthrough arguments

if [ -x ".venv/bin/pytest" ]; then
  PYTEST_BIN=".venv/bin/pytest"
else
  PYTEST_BIN="pytest"
fi

# Default options (Fast Mode)
OPTS=("-n" "auto" "--dist" "loadscope")
COV_OPTS=()
PASSTHROUGH=()

# 只装了 requirements.txt 的环境没有 pytest-xdist，此时 -n 会让 pytest 直接以 exit 4
# 退出（且报错信息很像用法写错，容易误判成脚本 bug）。这里探测插件是否存在，
# 缺失时自动退化为串行，保证默认命令在任何环境都能直接跑。
if ! "$PYTEST_BIN" -h 2>/dev/null | grep -q -- '--dist'; then
  echo "⚠️  pytest-xdist 未安装，自动改为串行执行（安装：$PYTEST_BIN -m pip install pytest-xdist）"
  OPTS=()
fi

# Parse arguments
for arg in "$@"; do
  case $arg in
    --cov)
      # Enable coverage for core source and TUI
      COV_OPTS=("--cov=src" "--cov=tui" "--cov-report=term-missing" "--cov-report=xml:test_data/coverage/coverage.xml")
      ;;
    --serial)
      # Run tests serially (no xdist)
      OPTS=()
      ;;
    --timeout=*|--timeout)
      # pytest-timeout 在 CI 单独安装；本地缺失时直接报错会打断整个脚本，
      # 这里显式提示后忽略该参数，让用例照常执行。
      if ! "$PYTEST_BIN" -h 2>/dev/null | grep -q -- '--timeout'; then
        echo "⚠️  pytest-timeout 未安装，已忽略 $arg"
        continue
      fi
      PASSTHROUGH+=("$arg")
      ;;
    *)
      PASSTHROUGH+=("$arg")
      ;;
  esac
done

# If no specific files/dirs are provided, default to unit, integration and lifecycle tests
if [ ${#PASSTHROUGH[@]} -eq 0 ]; then
  PASSTHROUGH=("tests/unit" "tests/integration" "tests/lifecycle")
fi

echo "🚀 Running tests with: ${PYTEST_BIN} ${OPTS[*]} ${COV_OPTS[*]} ${PASSTHROUGH[*]}"

# Run pytest
"${PYTEST_BIN}" "${OPTS[@]}" "${COV_OPTS[@]}" "${PASSTHROUGH[@]}"
EXIT_CODE=$?

if [ $EXIT_CODE -eq 0 ]; then
  echo "✅ Tests passed!"
else
  echo "❌ Tests failed with exit code $EXIT_CODE"
fi

exit $EXIT_CODE
