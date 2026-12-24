import os
import sys

# 仓库根进 sys.path,测试里直接 import common/report/server
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))