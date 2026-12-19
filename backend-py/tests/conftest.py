"""backend-py 测试共享配置：确保 src 在 sys.path 上（不依赖 editable 安装）。"""
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
